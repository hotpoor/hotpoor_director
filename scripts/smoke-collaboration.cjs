// Actual Electron + disposable DB with a simulated collaboration gateway.
const {app,BrowserWindow}=require('electron');
const {spawn}=require('node:child_process');
const fs=require('node:fs'),path=require('node:path'),readline=require('node:readline');
const root=path.resolve(__dirname,'..');fs.mkdirSync(path.join(root,'.test-data'),{recursive:true});
const directory=fs.mkdtempSync(path.join(root,'.test-data','collaboration-ui-'));
app.setPath('userData',path.join(directory,'profile'));let backend,win,failed=false;
app.whenReady().then(async()=>{
  backend=spawn(path.join(root,'.venv',process.platform==='win32'?'Scripts/python.exe':'bin/python'),['tests/inference_backend.py','serve','--port','0','--desktop'],{cwd:root,stdio:['pipe','pipe','pipe'],env:{...process.env,DIRECTOR_DATA_DIR:directory,DIRECTOR_BOOTSTRAP_TOKEN:'sync-ui-fixture'}});
  backend.stderr.on('data',d=>process.stderr.write(d));
  try{
    const port=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(Error('Backend timeout')),60000);readline.createInterface({input:backend.stdout}).on('line',line=>{try{const v=JSON.parse(line);if(v.event==='ready'){clearTimeout(timer);resolve(v.port);}}catch{}});backend.once('exit',()=>reject(Error('Backend exited')));});
    const origin='http://127.0.0.1:'+port;
    win=new BrowserWindow({width:1440,height:1080,show:false,webPreferences:{contextIsolation:true,sandbox:true,backgroundThrottling:false}});
    const errors=[];win.webContents.on('console-message',(_e,level,msg)=>{if(level>=3)errors.push(msg);});
    const js=code=>win.webContents.executeJavaScript(code,true);
    const wait=async code=>{for(let n=0;n<200;n++){if(await js(code))return;await new Promise(r=>setTimeout(r,100));}throw Error('Timeout: '+code);};
    await win.webContents.session.cookies.set({url:origin,name:'director_bootstrap',value:'sync-ui-fixture',httpOnly:true,path:'/',sameSite:'strict'});
    await win.loadURL(origin);await wait("document.querySelector('#login-panel h2').textContent==='创建第一个账号'");
    await js(`window.testApi=async(url,body)=>{const r=await fetch(url,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf=')).slice(6))},body:body===undefined?undefined:JSON.stringify(body)});const d=await r.json();if(!r.ok)throw Error(d.error);return d;};void 0;`);
    await js(`(async()=>{await testApi('/api/setup',{login:'sync-demo',password:'sync-demo-password-123'});await testApi('/api/login',{login:'sync-demo',password:'sync-demo-password-123'});await directorStudio.enter(await testApi('/api/me'));const p=await testApi('/api/projects',{title:'雨夜来信 · 双端协作',subtitle:'保留每一次创作选择'});await directorStudio.openProject(p.block_id);})();`);
    const projectId=await js('directorStudio.currentProject().block_id');
    if(new URL(win.webContents.getURL()).searchParams.get('project')!==projectId)throw Error('Open project is missing from the page URL');
    await js(`Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async value=>{window.copiedProjectId=value;}}});document.querySelector('#project-menu-button').click()`);
    await wait("document.querySelector('#project-menu:popover-open #copy-project-id')?.offsetWidth > 0");
    await js("document.querySelector('#copy-project-id').click()");
    if(await js("!!document.querySelector('.canvas-menu:popover-open')"))throw Error('Project menu did not close');
    await wait(`window.copiedProjectId===${JSON.stringify(projectId)}`);
    await js("document.querySelector('#back-dashboard').click()");
    await wait("!document.querySelector('#dashboard').hidden && !new URL(location.href).searchParams.has('project')");
    await win.loadURL(origin+'/?project='+projectId+'&panel=studio');
    await wait(`directorStudio.currentProject()?.block_id===${JSON.stringify(projectId)} && !document.querySelector('#editor').hidden`);
    if(new URL(win.webContents.getURL()).searchParams.get('panel')!=='studio')throw Error('Opening the project removed another query parameter');
    for(const type of ['image','video']){
      await js("document.querySelector('#generation-menu-button').click()");
      await wait(`document.querySelector('#generation-menu:popover-open #add-${type}')?.offsetWidth > 0`);
      await js(`document.querySelector('#add-${type}').click()`);
      if(!await js(`!document.querySelector('.canvas-menu:popover-open') && directorStudio.currentProject().body.canvas.cards.at(-1).type==='${type}'`))throw Error('Generation menu failed: '+type);
    }
    await js("directorStudio.save()");
    await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
    await js(`
      window.directorCloud=true;
      window.memberRole='owner';
      window.collabRequests=[];
      window.pendingInvites=[];
      window.teamMembers=[];
      window.canvasBindings={};
      const nativeFetch=window.fetch;
      const json=data=>new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}});
      window.fetch=async(url,options)=>{
        const route=String(url);
        if(route.endsWith('/api/team'))return json({members:teamMembers,teams:[{owner_id:'d'.repeat(32),login:'email:team-owner@example.com'}]});
        if(route.endsWith('/api/team/members')){
          teamMembers=[{id:'e'.repeat(32),login:'email:'+JSON.parse(options.body).login,pending:true,email_status:'failed'}];
          return json({pending:true,email_status:'failed'});
        }
        if(route.endsWith('/api/team/members/'+'e'.repeat(32)+'/resend')){teamMembers[0].email_status='sent';return json({email_status:'sent'});}
        if(route.endsWith('/api/team/members/'+'e'.repeat(32))){teamMembers=[];return json({ok:true});}
        if(route.includes('/collaboration/')){
          if(options?.method==='POST'){
            const body=JSON.parse(options.body);
            collabRequests.push(body);
            if(route.endsWith('/members')&&body.login==='member@example.com'){
              pendingInvites=[{id:'c'.repeat(32),login:'email:'+body.login,role:body.role,can_generate:body.can_generate}];
              return json({ok:true,pending:true});
            }
            if(route.endsWith('/invitations/'+'c'.repeat(32)))pendingInvites=[];
            return json(route.endsWith('/links')?{token:'fixture-readonly-share',id:'a'.repeat(32)}:{ok:true});
          }
          if(route.endsWith('/members'))return json({members:[{user_id:'b'.repeat(32),login:'editor@example.com',role:'editor',can_generate:true}],invitations:pendingInvites});
          if(route.endsWith('/links'))return json({links:[]});
          return json({role:memberRole,can_generate:true});
        }
        if(route.endsWith('/resources')){
          if(options?.method==='POST')window.canvasBindings=JSON.parse(options.body);
          return json({bindings:canvasBindings,generation_keys:[{id:'canvas-key',name:'画布生成',enabled:true}],
            management_keys:[{id:'canvas-management',name:'画布管理',enabled:true}],storage_profiles:[{id:'canvas-storage',name:'画布存储'}]});
        }
        if(route.includes('/resources/report?'))return json({key_name:'画布管理',organization_id:'test-org',from:'2026-11-20',to:'2026-11-27',
          total_cost_usd:'4.25',unpriced_count:0,by_model:[],by_key:[]});
        if(route.includes('/api/projects/')&&route.endsWith('/models'))return nativeFetch('/api/models',options);
        return nativeFetch(url,options);
      };
      directorStudio.currentProject().permission={role:'owner',can_generate:true};
      window.dispatchEvent(new Event('director-project-opened'));
      window.dispatchEvent(new Event('director-cloud-ready'));
    `);
    await js("document.querySelector('#open-resource-team').click()");
    await wait("document.querySelector('#resource-team-sources').textContent.includes('team-owner@example.com')");
    await js(`{
      const form=document.querySelector('#resource-team-invite');
      form.elements.login.value='future-member@example.com';
      form.requestSubmit();
    }`);
    await wait("document.querySelector('#resource-team-members').textContent.includes('future-member@example.com · 待验证邮箱 · 邀请邮件发送失败')");
    await js("[...document.querySelectorAll('#resource-team-members button')].find(button=>button.textContent==='发送邀请邮件').click()");
    await wait("document.querySelector('#resource-team-message').textContent==='邀请邮件已发送'");
    await js("[...document.querySelectorAll('#resource-team-members button')].find(button=>button.textContent==='撤销邀请').click()");
    await wait("!document.querySelector('#resource-team-members').textContent.includes('future-member@example.com')");
    await js("[...document.querySelectorAll('#resource-team-sources button')].find(button=>button.textContent==='team-owner@example.com').click()");
    await wait("document.querySelector('#open-resource-team').textContent.includes('team-owner@example.com')");
    await wait("new URL(location.href).searchParams.get('team')==='d'.repeat(32)");
    await js("[...document.querySelectorAll('#resource-team-sources button')].find(button=>button.textContent==='我的资源').click()");
    await wait("document.querySelector('#resource-team-message').textContent==='已切换到我的资源'");
    await js("document.querySelector('#resource-team-close').click()");
    await js(`(async()=>{
      const link=new URL(location.href);
      link.searchParams.set('team','d'.repeat(32));
      history.replaceState(null,'',link);
      await directorResourceTeam.restore();
    })()`);
    await wait("document.querySelector('#open-resource-team').textContent.includes('team-owner@example.com')");
    await js("document.querySelector('#share-project').click()");await wait("document.querySelector('#collaboration-members').textContent.includes('editor@example.com')");
    await js(`{
      const form=document.querySelector('#collaboration-resources');
      form.querySelector('[name=generation_key_ids]').checked=true;
      form.elements.management_key_id.value='canvas-management';
      form.elements.storage_profile_id.value='canvas-storage';
      form.requestSubmit();
    }`);
    await wait("canvasBindings.generation_key_ids?.[0]==='canvas-key' && document.querySelector('#collaboration-message').textContent==='已完成'");
    if(!await js("canvasBindings.management_key_id==='canvas-management' && canvasBindings.storage_profile_id==='canvas-storage'"))throw Error('Canvas resource selections lost');
    await js("var f=document.querySelector('#collaboration-invite');f.elements.login.value='member@example.com';f.elements.role.value='editor';f.elements.can_generate.checked=true;f.querySelector('button').click()");await wait("window.collabRequests.length===1");
    if(!await js("collabRequests[0].role==='editor'&&collabRequests[0].can_generate===true"))throw Error('Member generation permission missing');
    await wait("document.querySelector('#collaboration-message').textContent==='邀请已保存，等待对方验证邮箱'");
    await js(`{
      const row=[...document.querySelectorAll('#collaboration-members p')].find(row=>row.textContent.includes('member@example.com'));
      if(!row.textContent.includes('待验证邮箱')||!row.textContent.includes('可编辑'))throw Error('Pending editor state missing');
      Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async text=>{window.inviteLink=text;}}});
      [...row.querySelectorAll('button')].find(button=>button.textContent==='复制邀请链接').click();
    }`);
    await wait(`new URL(window.inviteLink||location.href).pathname==='/hotpoor/director'&&new URL(window.inviteLink).searchParams.get('project')===${JSON.stringify(projectId)}&&document.querySelector('#collaboration-message').textContent==='邀请链接已复制'`);
    await js(`{
      const button=[...document.querySelectorAll('#collaboration-members button')].find(button=>button.textContent==='编辑权限');
      button.click();
      const form=document.querySelector('#collaboration-invite');
      if(form.elements.login.value!=='member@example.com'||!form.elements.can_generate.checked)throw Error('Pending invitation edit did not restore its fields');
      form.elements.role.value='viewer';
      form.elements.can_generate.checked=false;
      form.requestSubmit();
    }`);
    await wait("pendingInvites[0]?.role==='viewer'&&document.querySelector('#collaboration-message').textContent==='邀请已保存，等待对方验证邮箱'");
    await js("[...document.querySelectorAll('#collaboration-members button')].find(button=>button.textContent==='撤销邀请').click()");
    await wait("document.querySelector('#collaboration-message').textContent==='已完成'");
    if(await js("document.querySelector('#collaboration-members').textContent.includes('待验证邮箱')"))throw Error('Revoked invitation remains visible');
    await js("var f=document.querySelector('#collaboration-link');f.elements.label.value='客户审阅';f.elements.duration.value='never';f.querySelector('button').click()");await wait("document.querySelector('#collaboration-new-link a')!==null");
    if(!await js("collabRequests.at(-1).expires_at===null"))throw Error('Permanent share choice lost');
    fs.writeFileSync(path.join(directory,'collaboration.png'),(await win.webContents.capturePage()).toPNG());
    await wait("document.querySelector('#collaboration-message').textContent==='已完成'");
    await js(`document.querySelector('#collaboration-close').click();memberRole='editor';
      directorStudio.currentProject().permission={role:'editor',can_generate:true};
      document.querySelector('#share-project').click();`);
    await wait("!document.querySelector('#collaboration-report').hidden && document.querySelector('#collaboration-message').textContent==='已完成'");
    if(!await js("document.querySelector('#collaboration-resources').hidden"))throw Error('Editor can see owner resource controls');
    await js("document.querySelector('#collaboration-report').requestSubmit()");
    await wait("document.querySelector('#collaboration-report-result').textContent.includes('4.25')");
    await js("document.querySelector('#collaboration-close').click();window.dispatchEvent(new Event('director-project-opened'));document.querySelector('#project-cost-query').click()");
    if(!await js("!document.querySelector('#project-cost-query').hidden && document.querySelector('#collaboration-dialog[open] h2')?.textContent==='费用查询' && document.querySelector('#collaboration-report').getClientRects().length>0 && document.querySelector('#collaboration-invite').getClientRects().length===0"))throw Error('Editor cost shortcut did not open the report');
    await js("document.querySelector('#collaboration-report').elements.period.value='30d';document.querySelector('#collaboration-report').requestSubmit()");
    await wait("document.querySelector('#collaboration-report-result').textContent.includes('4.25')");
    await js("document.querySelector('#collaboration-close').click();memberRole='viewer';directorStudio.currentProject().permission={role:'viewer',can_generate:false};window.dispatchEvent(new Event('director-project-opened'));");
    if(!await js("document.querySelector('#generation-menu-button').disabled && document.querySelector('#add-image').disabled && document.querySelector('#add-video').disabled && document.querySelector('#edit-project').disabled && document.querySelector('#project-cost-query').hidden"))throw Error('Viewer controls not restricted');
    await js("document.querySelector('#share-project').click()");await wait("document.querySelector('#collaboration-role').textContent.includes('只读')");
    if(!await js("document.querySelector('#collaboration-report').hidden && document.querySelector('#collaboration-manage').hidden"))throw Error('Viewer can see collaboration controls');
    console.log('Project URL, ID copy, canvas resource bindings, editor cost shortcuts, member permissions and share links passed. Screenshot: '+path.join(directory,'collaboration.png'));
  }catch(e){failed=true;console.error(e.stack||e);}
  finally{if(win&&!win.isDestroyed())win.destroy();if(backend&&backend.exitCode===null){backend.stdin.end('shutdown\n');await new Promise(resolve=>backend.once('exit',resolve));}app.exit(failed?1:0);}
});
