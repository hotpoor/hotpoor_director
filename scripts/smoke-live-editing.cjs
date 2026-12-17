// Two real Chromium pages, one project, one account; no production data.
const {app,BrowserWindow}=require('electron');
const {spawn}=require('node:child_process'),fs=require('node:fs'),path=require('node:path'),readline=require('node:readline');
const root=path.resolve(__dirname,'..'),directory=fs.mkdtempSync(path.join(root,'.test-data/live-ui-'));
app.setPath('userData',path.join(directory,'profile'));let backend,failed=false;
app.whenReady().then(async()=>{
 backend=spawn(path.join(root,'.venv/bin/python'),['tests/inference_backend.py','serve','--port','0','--desktop'],{cwd:root,stdio:['pipe','pipe','pipe'],env:{...process.env,DIRECTOR_DATA_DIR:directory,DIRECTOR_BOOTSTRAP_TOKEN:'sync-ui-fixture'}});
 backend.stderr.on('data',d=>process.stderr.write(d));
 try{
  const port=await new Promise((resolve,reject)=>{readline.createInterface({input:backend.stdout}).on('line',line=>{try{const v=JSON.parse(line);if(v.event==='ready')resolve(v.port);}catch{}});backend.once('exit',()=>reject(Error('backend exited')));});
  const origin='http://127.0.0.1:'+port;
  const create=()=>new BrowserWindow({width:1440,height:1000,show:false,webPreferences:{contextIsolation:true,sandbox:true,backgroundThrottling:false}});
  const a=create(),b=create(),js=(w,code)=>w.webContents.executeJavaScript(code,true);
  const wait=async(w,code)=>{for(let n=0;n<200;n++){if(await js(w,code))return;await new Promise(r=>setTimeout(r,100));}throw Error('Timeout '+code+'; '+await js(w,"document.querySelector('#live-status').textContent+' / '+document.querySelector('#studio-message').textContent"));};
  const api=`window.api=async(url,body)=>{const r=await fetch(url,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf=')).slice(6))},body:body===undefined?undefined:JSON.stringify(body)});if(!r.ok)throw Error(await r.text());return r.json()};void 0;`;
  const observe=`(()=>{
    const fetchRequest=window.fetch, Socket=window.WebSocket;
    window.editingRequests=[];
    window.fetch=(url, options)=>{
      const pathname=new URL(url,location.href).pathname;
      if(pathname.startsWith('/api/projects/'))editingRequests.push([pathname,options?.method||'GET']);
      return fetchRequest(url,options);
    };
    window.WebSocket=class extends Socket {
      constructor(url) {
        super(url);
        if(new URL(url).pathname.startsWith('/api/live-editing/')){
          window.editingSocket=this;
          this.addEventListener('open',()=>{if(window.blockEditingSocket)this.close();});
        }
      }
    };
  })()`;
  await a.webContents.session.cookies.set({url:origin,name:'director_bootstrap',value:'sync-ui-fixture',httpOnly:true,path:'/',sameSite:'strict'});
  await a.loadURL(origin);await js(a,api);await js(a,observe);
  await js(a,`(async()=>{await api('/api/setup',{login:'collaborator',password:'test-live-password-123'});await api('/api/login',{login:'collaborator',password:'test-live-password-123'});await directorStudio.enter(await api('/api/me'));const p=await api('/api/projects',{title:'Live shared project'});await directorStudio.openProject(p.block_id);document.querySelector('#add-image').click();document.querySelector('#add-image').click();await directorStudio.save();})()`);
  const id=await js(a,'directorStudio.currentProject().block_id');
  await b.loadURL(origin);await js(b,api);await js(b,observe);await js(b,`directorStudio.openProject('${id}')`);
  await wait(a,"document.querySelector('#live-status').textContent==='协作已连接'");
  await wait(b,"document.querySelector('#live-status').textContent==='协作已连接'");
  await wait(b,"directorStudio.currentProject().body.canvas.cards.length===2");
  // A wheel burst, zoom and drag are private. Even a forced save during the drag
  // must not write an intermediate view or update the shared project.
  await js(a,`(async()=>{
    await new Promise(resolve=>setTimeout(resolve,550));
    const canvas=document.querySelector('#canvas'), p=directorStudio.currentProject();
    const url='/api/projects/'+p.block_id, revision=p.body.revision;
    const history=()=>api('/api/sync/projects/'+p.block_id+'/timeline');
    const before=await history();
    window.editingRequests=[];
    const count=path=>editingRequests.filter(([url,method])=>url===path&&method==='POST').length;
    for(let i=0;i<10;i++)canvas.dispatchEvent(new WheelEvent('wheel',{deltaX:5,deltaY:-9,bubbles:true,cancelable:true}));
    document.querySelector('#zoom-in').click();
    // Drive the pointer handlers directly as synthetic events cannot acquire pointer capture.
    const capture=canvas.setPointerCapture;
    canvas.setPointerCapture=()=>{};
    try {
      const pointer=(type,x)=>canvas.dispatchEvent(new PointerEvent(type,{button:0,bubbles:true,clientX:x,clientY:200}));
      pointer('pointerdown',100);
      pointer('pointermove',125);
      await directorStudio.save();
      await new Promise(resolve=>setTimeout(resolve,550));
      if(count(url)||count(url+'/viewport'))throw Error('Mid-drag viewport write');
      pointer('pointermove',225);
      pointer('pointerup',225);
    } finally {canvas.setPointerCapture=capture;}
    await new Promise(resolve=>setTimeout(resolve,850));
    const saved=await api(url);
    if(count(url)||count(url+'/viewport')!==1||saved.body.revision!==revision||
       !directorLiveMerge.same(saved.body.canvas.viewport,p.body.canvas.viewport)||
       !directorLiveMerge.same(await history(),before))throw Error('Viewport must save once without shared edits');
  })()`);
  const openMenu="document.querySelector('#presentation-button').click()";
  const present=openMenu+";document.querySelector('#present-toggle').click()";
  const follow=openMenu+";document.querySelector('#presenters button').click()";
  const view='directorStudio.currentProject().body.canvas.viewport';
  const center=`(()=>{const {x,y,zoom}=${view},c=document.querySelector('#canvas');return [x-c.clientWidth/2,y-c.clientHeight/2,zoom]})()`;
  const sameCenter=async()=>wait(b,`directorLiveMerge.same(${center},${JSON.stringify(await js(a,center))})`);
  await wait(a,"!document.querySelector('#presentation-button').hidden");
  b.setContentSize(1150,820);
  const original=await js(b,view);
  await js(b,"editingRequests=[];void 0");
  await js(a,present);
  await wait(b,"document.querySelector('#presenters button')?.textContent==='collaborator'");
  if(!await js(b,`directorLiveMerge.same(${view},${JSON.stringify(original)})`))throw Error('Unsolicited follow');
  await js(b,openMenu);
  await wait(b,"document.querySelector('#presentation-menu:popover-open #presenters button')?.offsetWidth>0");
  await new Promise(resolve=>setTimeout(resolve,120));
  const menuArea={x:0,y:0,width:1150,height:258};
  fs.writeFileSync(path.join(directory,'follow-menu.png'),(await b.webContents.capturePage(menuArea)).toPNG());
  await js(b,"document.querySelector('#presenters button').click()");
  await sameCenter();
  await js(b,openMenu);
  await wait(b,"document.querySelector('#presentation-menu:popover-open #presenters button[aria-checked=true]')?.offsetWidth>0");
  await new Promise(resolve=>setTimeout(resolve,120));
  fs.writeFileSync(path.join(directory,'following.png'),(await b.webContents.capturePage(menuArea)).toPNG());
  await js(b,openMenu);
  await js(a,"document.querySelector('#zoom-in').click()");
  await sameCenter();
  await js(a,present);
  await wait(b,"!document.querySelector('#presenters button')&&!document.querySelector('#presentation-ended').hidden");
  if(!await js(b,`directorLiveMerge.same(${view},${JSON.stringify(original)})`))throw Error('Follow did not restore the original view');
  if(await js(b,"editingRequests.some(([url])=>url.endsWith('/viewport'))"))throw Error('Ephemeral follow wrote a personal view');
  await js(b,"document.querySelector('#keep-last-view').click()");
  await sameCenter();
  await wait(b,"editingRequests.some(([url])=>url.endsWith('/viewport'))");
  await js(a,present);
  await wait(b,"document.querySelector('#presenters button')!==null");
  await js(b,follow);
  await sameCenter();
  await js(b,"document.querySelector('#zoom-out').click()");
  await wait(b,"!document.querySelector('#presentation-button').dataset.mode");
  await js(a,present);
  b.setContentSize(1440,1000);
  const hold=async(w,index)=>{await js(w,`(()=>{const c=document.querySelectorAll('.generation-card')[${index}];c.dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));})()`);await wait(w,`directorEditing.held().includes('card:'+directorStudio.currentProject().body.canvas.cards[${index}].id)`);};
  await hold(a,0);
  await wait(b,"document.querySelector('.generation-card').classList.contains('edit-locked')");
  if(!await js(b,"document.querySelector('.edit-lock-badge').textContent.includes('collaborator')"))throw Error('Missing editor identity');
  if(await js(b,"directorEditing.claim('card:'+directorStudio.currentProject().body.canvas.cards[0].id)"))throw Error('Second tab stole lock');
  await hold(b,1);
  await js(a,"directorStudio.currentProject().body.canvas.cards[0].title='A 编辑';directorStudio.changed();void 0");
  await js(b,"directorStudio.currentProject().body.canvas.cards[1].title='B 编辑';directorStudio.changed();void 0");
  await wait(a,"directorStudio.currentProject().body.canvas.cards[1].title==='B 编辑'");
  await wait(b,"directorStudio.currentProject().body.canvas.cards[0].title==='A 编辑'");
  await js(a,"window.editInput=document.querySelector('.generation-card textarea');editInput.focus();editInput.value='正在输入的草稿';editInput.dispatchEvent(new Event('input',{bubbles:true}));editInput.setSelectionRange(2,2);void 0");
  await js(b,"directorStudio.currentProject().body.canvas.cards[1].title='另一处新修改';directorStudio.changed();void 0");
  await wait(a,"directorStudio.currentProject().body.canvas.cards[1].title==='另一处新修改'");
  if(!await js(a,"document.activeElement===editInput&&editInput.isConnected&&editInput.selectionStart===2"))throw Error('Remote update interrupted typing');
  await js(a,"directorStudio.save()");
  await js(a,"window.blockEditingSocket=true;editingSocket.close();window.editingRequests=[];");
  await wait(a,"document.querySelector('#live-status').textContent.includes('协作断开')");
  await js(b,"directorStudio.currentProject().body.canvas.cards[1].title='断线期间修改';directorStudio.changed();directorStudio.save()");
  if(await js(a,"directorStudio.currentProject().body.canvas.cards[1].title==='断线期间修改'"))throw Error('Disconnected window still updated');
  await js(a,"window.blockEditingSocket=false;window.dispatchEvent(new Event('online'))");
  await wait(a,"directorStudio.currentProject().body.canvas.cards[1].title==='断线期间修改'");
  const projectReads=`editingRequests.filter(([url,method])=>url==='/api/projects/${id}'&&method==='GET').length`;
  if(await js(a,projectReads)!==1)throw Error('Reconnect must fetch the newer canvas exactly once');
  await js(a,"window.blockEditingSocket=true;editingSocket.close()");
  await wait(a,"document.querySelector('#live-status').textContent.includes('协作断开')");
  await js(a,"window.blockEditingSocket=false;window.dispatchEvent(new Event('online'))");
  await wait(a,"document.querySelector('#live-status').textContent==='协作已连接'");
  if(await js(a,projectReads)!==1)throw Error('Reconnect fetched a canvas whose revision had not changed');
  await js(a,"document.querySelector('#toggle-timeline').click();document.querySelector('#timeline-panel').dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));void 0");
  await wait(a,"directorEditing.held().includes('timeline:main')");
  await js(b,"document.querySelector('#toggle-timeline').click()");
  await wait(b,"document.querySelector('#timeline-panel').classList.contains('edit-locked')");
  await js(a,"document.querySelector('#tl-start').value='3';document.querySelector('#tl-start').dispatchEvent(new Event('change',{bubbles:true}));void 0");
  if(await js(a,"directorTimeline.data().start")!==3){
    throw Error('Local timeline edit failed: '+await js(a,"JSON.stringify({start:directorTimeline.data().start, held:directorEditing.held(), status:document.querySelector('#live-status').textContent})"));
  }
  await wait(b,"directorTimeline.data().start===3");
  fs.writeFileSync(path.join(directory,'live-locks.png'),(await b.webContents.capturePage()).toPNG());
  for(const page of [a,b]){
    if(await js(page,"editingRequests.some(([url,method])=>['/editing','/history'].some(suffix=>url.endsWith(suffix))&&method==='GET')"))throw Error('Editor still fetches /editing or /history');
  }
  a.destroy();
  await wait(b,"!document.querySelector('#timeline-panel').classList.contains('edit-locked')");
  await js(b,"document.querySelector('#timeline-panel').dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));void 0");
  await wait(b,"directorEditing.held().includes('timeline:main')");
  console.log('PASS: personal viewport, presentation opt-in, follow across window sizes, restore/keep, WebSocket lock and revision pushes, HTTP save/merge, revision-based reconnect, and crashed-tab lock expiry. '+directory);
 }catch(e){failed=true;console.error(e.stack||e);}
 finally{if(backend&&backend.exitCode===null){backend.stdin.end('shutdown\n');await new Promise(resolve=>backend.once('exit',resolve));}app.exit(failed?1:0);}
});
