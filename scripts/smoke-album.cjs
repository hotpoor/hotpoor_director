// Isolated UI + real local DB + simulated cloud responses. No real key or paid API calls.
const {app,BrowserWindow,nativeImage}=require('electron');
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
const readline=require('node:readline');
const root=path.resolve(__dirname,'..');
const directory=fs.mkdtempSync(path.join(root,'.test-data','inference-ui-'));
app.setPath('userData',path.join(directory,'profile'));
let backend,remoteImages,failed=false;
app.whenReady().then(async()=>{
  backend=spawn(path.join(root,'.venv',process.platform==='win32'?'Scripts/python.exe':'bin/python'),
    ['tests/inference_backend.py','serve','--port','0','--desktop','--dev'],{cwd:root,stdio:['pipe','pipe','pipe'],
      env:{...process.env,DIRECTOR_DATA_DIR:directory,DIRECTOR_BOOTSTRAP_TOKEN:'inference-ui-bootstrap'}});
  backend.stderr.on('data',data=>process.stderr.write(data));
  try{
    const port=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('Backend timeout')),60000);
      readline.createInterface({input:backend.stdout}).on('line',line=>{try{const v=JSON.parse(line);if(v.event==='ready'){clearTimeout(timer);resolve(v.port);}}catch{}});
      backend.once('exit',()=>{clearTimeout(timer);reject(Error('Backend exited'));});
    });
    const origin=`http://127.0.0.1:${port}`;
    remoteImages=require('node:http').createServer((req,res)=>{if(req.url.startsWith('/signed-read')){res.writeHead(302,{Location:'/image.png','Cache-Control':'no-store'});res.end();return;}res.writeHead(200,{'Content-Type':'image/png'});res.end(fs.readFileSync(path.join(root,'assets/icon.png')));});
    await new Promise(resolve=>remoteImages.listen(0,'127.0.0.1',resolve));
    const remoteImageURL='http://127.0.0.1:'+remoteImages.address().port+'/image.png';
    const win=new BrowserWindow({width:1180,height:820,show:false,webPreferences:{contextIsolation:true,sandbox:true,backgroundThrottling:false}});
    win.webContents.on('console-message',(_event,level,message)=>{if(level>=3)console.error('Renderer:',message);});
    await win.webContents.session.cookies.set({url:origin,name:'director_bootstrap',value:'inference-ui-bootstrap',httpOnly:true,path:'/',sameSite:'strict'});
    win.webContents.session.webRequest.onBeforeRequest({urls:['https://cdn.example.com/*',origin+'/api/storage/uploads/*/read',origin+'/api/outputs/*']},(details,callback)=>callback({redirectURL:details.url.startsWith(origin)?remoteImageURL.replace('/image.png','/signed-read?token=fixture'):remoteImageURL}));
    await win.loadURL(origin);
    const js=async code=>{try{return await win.webContents.executeJavaScript(code,true);}catch(error){throw Error(error.message+' in '+code.slice(0,240));}};
    const wait=async code=>{for(let n=0;n<300;n++){if(await js(code))return;await new Promise(r=>setTimeout(r,100));}throw Error('Timed out: '+code);};
    await wait("document.querySelector('#login-panel h2').textContent==='创建第一个账号'");
    await js(`window.smokeApi=async(path,body)=>{const r=await fetch(path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf=')).slice(6))},body:body===undefined?undefined:JSON.stringify(body)});const d=await r.json();if(!r.ok)throw Error(JSON.stringify(d));return d;};void 0;`);
    await js(`(async()=>{await smokeApi('/api/setup',{login:'cloud-ui',password:'cloud-ui-password-123'});await smokeApi('/api/login',{login:'cloud-ui',password:'cloud-ui-password-123'});await window.directorStudio.enter(await smokeApi('/api/me'));})()`);

    await js(`(async()=>{
      const first=await smokeApi('/api/settings/service-inference',{action:'save',id:'',name:'视频 AK A',api_key:'fake-ui-key-not-a-real-credential'});window.firstKey=first.active_key_id;
      const second=await smokeApi('/api/settings/service-inference',{action:'save',id:'',name:'视频 AK B',api_key:'second-ui-key-not-real'});window.secondKey=second.active_key_id;
      const withoutDefault=await smokeApi('/api/settings/service-inference',{action:'delete',id:secondKey});
      if(withoutDefault.active_key_id!==null||!withoutDefault.enabled_key_ids.includes(firstKey))throw Error('Missing-default fixture failed');
      await directorStudio.refreshModels();
      document.querySelector('#new-project').click();document.querySelector('#project-form').elements.title.value='新视频卡 AK 验证';document.querySelector('#project-form').requestSubmit();
    })()`);
    await wait("!document.querySelector('#editor').hidden");
    await js("document.querySelector('#add-video').click();document.querySelector('#fit-cards').click()");
    await js(`(async()=>{
      const picker=document.querySelector('[data-model-source]');
      const resource='card:'+picker.closest('[data-card]').dataset.card;
      picker.focus();
      if(!await directorEditing.claim(resource))throw Error('Could not edit the generation card');
      const input=document.querySelector('[data-model-source]');
      input.value='cloud';input.dispatchEvent(new Event('change',{bubbles:true}));
    })()`);
    if(!await js("document.querySelector('[data-card] [data-credential]')?.value===firstKey"))throw Error('New card has no usable AK selector with null default');
    if(!await js("[...document.querySelector('[data-card] [data-field=model]').options].some(o=>o.value.startsWith('si:')&&!o.disabled)"))throw Error('No selectable video model');
    await js("document.querySelector('[data-credential]').focus();directorEditing.claim('card:'+document.querySelector('[data-card]').dataset.card)");
    await js(`(()=>{const model=document.querySelector('[data-field=model]');model.value='si:dreamina-seedance-2-0-260128-max';model.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    await wait("!!document.querySelector('[data-field=resolution]')");
    await js(`(async()=>{const second=await smokeApi('/api/settings/service-inference',{action:'save',id:'',name:'视频 AK B',api_key:'second-ui-key-not-real'});window.secondKey=second.active_key_id;await directorStudio.refreshModels();})()`);
    await js("document.querySelector('[data-credential]').focus();directorEditing.claim('card:'+document.querySelector('[data-card]').dataset.card)");
    await js("(()=>{const ak=document.querySelector('[data-credential]');ak.value=secondKey;ak.dispatchEvent(new Event('change',{bubbles:true}));})()");
    if(!await js("document.querySelector('[data-credential]').value===secondKey"))throw Error('AK change was lost');
    await js("directorStudio.save()");
    const project=await js("directorStudio.currentProject()");
    await js(`(()=>{const original=window.fetch;window.albumFixtures=Array.from({length:30},(_,i)=>({block_id:(i+100).toString(16).padStart(32,'0'),createtime:1700000000000+i*1000,body:{kind:'generation',provider:'service-inference',card_id:i===0?'d'.repeat(32):directorStudio.currentProject().body.canvas.cards[0].id,type:i===1?'video':'image',model:'fixture-model',status:i===2?'failed':'completed',submitted_at:1700000000000,params:{prompt:i===0?'相册专用提示词 <img src=x onerror=alert(1)>':'第 '+i+' 次创作',size:'1K'},refs:[],outputs:i===2?[]:Array.from({length:i===0?2:1},()=>({remote_url:'https://cdn.example.com/result.png'})),source_received_at:1700000001000,source_outputs:['https://cdn.example.com/provider.png'],generation_timeline:[{stage:'source_received',at:1700000001000},{stage:'archived',at:1700000002250}],usage:{tokens:null},elapsed_ms:2250,error:i===2?'模拟失败':null}}));window.fetch=async(...args)=>{const response=await original(...args);if(String(args[0]).endsWith('/history')&&response.ok){const data=await response.json();data.history=structuredClone(albumFixtures);return new Response(JSON.stringify(data),{status:200,headers:{'Content-Type':'application/json'}});}return response;};})()`);
    if(!await js("document.querySelector('.canvas-toolbar > #open-project-album')?.offsetWidth > 0"))throw Error('Album must stay visible outside the Project menu');
    await js("document.querySelector('#open-project-album').click()");
    await wait("document.querySelectorAll('.album-record').length===24");
    if(!await js("document.querySelector('.album-summary').textContent.includes('30 / 30')"))throw Error('Project album totals missing');
    await js("document.querySelector('.album-more').click()");
    await wait("document.querySelectorAll('.album-record').length===30");
    await js("(()=>{const input=document.querySelector('.album-status');input.value='failed';input.dispatchEvent(new Event('input'));})()");
    if(!await js("document.querySelectorAll('.album-record').length===1&&document.querySelector('.album-record').textContent.includes('模拟失败')"))throw Error('Failed history missing');
    await js("(()=>{const s=document.querySelector('.album-status');s.value='';s.dispatchEvent(new Event('input'));const t=document.querySelector('.album-type');t.value='video';t.dispatchEvent(new Event('input'));})()");
    if(!await js("document.querySelectorAll('.album-record').length===1&&!!document.querySelector('.album-record video')"))throw Error('Video filter failed');
    await js("document.querySelector('[data-album-view=list]').click()");
    if(!await js("document.querySelector('.album-items').dataset.view==='list'"))throw Error('List view failed');
    await js("(()=>{const t=document.querySelector('.album-type');t.value='';t.dispatchEvent(new Event('input'));const input=document.querySelector('.album-search');input.value='相册专用';input.dispatchEvent(new Event('input'));document.querySelector('[data-album-view=grid]').click();})()");
    if(!await js("document.querySelectorAll('.album-record').length===1&&document.querySelectorAll('.album-record figure').length===2&&document.querySelector('.album-record').textContent.includes('原卡片已移除')&&document.querySelector('.album-record').textContent.includes('可能存在时效')&&document.querySelector('.album-record').textContent.includes('1.250 秒')&&!document.querySelector('.album-prompt img')"))throw Error('Album record details or escaping failed');
    await js("document.querySelector('.album-record details').open=true;document.querySelector('.album-record img').scrollIntoView({block:'center'})");
    await wait("document.querySelector('.album-record img').naturalWidth>0");
    await js("document.querySelector('.album-record img').click()");
    await wait("document.querySelector('#image-preview').open");
    if(!await js("document.querySelector('.preview-counter').textContent.includes('1 / 2')"))throw Error('Album image navigation missing');
    await js("document.querySelector('#image-preview [data-action=next]').click()");
    await wait("document.querySelector('.preview-counter').textContent.includes('2 / 2')");
    await js("document.querySelector('#image-preview [data-action=close]').click()");
    await wait("!document.querySelector('#image-preview').open");
    await js("document.querySelector('.album-record details').open=false;document.querySelector('#project-album').scrollTop=0");
    await new Promise(r=>setTimeout(r,150));
    fs.writeFileSync(path.join(directory,'project-album.png'),(await win.webContents.capturePage()).toPNG());
    win.setContentSize(390,820);
    await new Promise(r=>setTimeout(r,200));
    if(!await js("document.querySelector('#project-album').scrollWidth<=document.querySelector('#project-album').clientWidth+2"))throw Error('Mobile album horizontal overflow');
    fs.writeFileSync(path.join(directory,'project-album-mobile.png'),(await win.webContents.capturePage()).toPNG());
    await js(`(()=>{
      Object.assign(albumFixtures[0].body,{type:'video',outputs:[],status:'running',remote_status:'waiting_for_cdn',
        source_outputs:['https://cdn.example.com/provider.mp4'],progress:{phase:'saving',transfer_at:Date.now()+30000}});
      document.querySelector('.album-refresh').click();
    })()`);
    await wait("document.querySelector('.album-badge')?.textContent==='等待转存'");
    if(!await js("document.querySelector('.album-record .transfer-notice')?.textContent.includes('30 秒') && !document.querySelector('.album-record [data-retry-transfer]')"))throw Error('Album CDN wait incorrectly shown as a failed transfer');
    await js("document.querySelector('.album-close').click()");
    if(!await js("!document.querySelector('#project-album').open"))throw Error('Album close failed');
    console.log('Project album UI passed: pagination, status/type/search filters, multi-output images, video, list/grid, removed-card history, links, timestamps, escaping and enlarged image preview. Artifacts:',directory);
    win.destroy();
  }catch(error){failed=true;console.error(error);}
  finally{
    if(backend.exitCode===null){backend.stdin.end('shutdown\n');await new Promise(resolve=>backend.once('exit',resolve));}
    if(remoteImages)remoteImages.close();
    app.exit(failed?1:0);
  }
});
