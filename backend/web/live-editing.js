/* Short database leases: hovering/focusing a card or sequence reserves its edits. */
(() => {
  'use strict';
  const studio=window.directorStudio,client=crypto.randomUUID().replaceAll('-','');
  let projectId=null,leases={},held=new Set(),pending=new Map(),hover=null,focus=null;
  let socket=null,reconnectTimer=null,renewTimer=null,syncTimer=null,online=false,retry=500;
  let revision=0,leaseRevision=-1,maintenance=false,syncing=false,jobsVersion='';
  const label=document.createElement('span');label.id='live-status';label.setAttribute('role','status');document.querySelector('#save-status').after(label);
  const style=document.createElement('style');style.textContent=`
    #live-status{font-size:11px;color:#94a9b7;margin-left:12px}
    .timeline-panel{position:relative}
    .edit-lock-badge{position:absolute;right:38px;top:3px;z-index:12;max-width:70%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;background:#263a43;color:#bde8ff;padding:3px 8px;border-radius:4px;pointer-events:none}
    .edit-locked{outline:1px solid #bd9565}.edit-locked>.edit-lock-badge{background:#48351f;color:#ffdcab}
  `;document.head.append(style);
  const project=()=>studio.currentProject();
  const presentation=window.directorPresentation(studio,()=>socket);
  const editable=()=>project()&&!window.directorPublicShare&&(!project().permission||['owner','editor','admin'].includes(project().permission.role));
  const resource=target=>{const el=target?.closest?.('.generation-card[data-card],.timeline-panel');return el?.dataset.editResource||(el?.dataset.card?'card:'+el.dataset.card:null);};
  const mine=key=>held.has(key)&&leases[key]?.client===client&&leases[key].expires>Date.now()/1000+2;
  const active=id=>id===projectId&&id===project()?.block_id;
  const behind=()=>revision>(project()?.body.revision||1);
  async function api(id,body){
    const headers={'X-Director-Client':client,'Content-Type':'application/json',
      'X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf='))?.slice(6)||'')};
    const response=await fetch('/api/projects/'+id+'/editing',{method:'POST',headers,body:JSON.stringify(body)});
    const data=await response.json();
    if(active(id))updateStatus(data);
    if(!response.ok)throw Error(data.error||data.detail||'编辑连接中断');
  }
  function updateStatus(data){
    if(data.leases&&data.lease_revision>=leaseRevision){
      leases=data.leases;leaseRevision=data.lease_revision;paint();
    }
    if(Number.isInteger(data.revision))revision=Math.max(revision,data.revision);
    scheduleSync();
  }
  function scheduleSync(delay=0){
    if(!online||syncing||syncTimer!==null||!project()||!behind())return;
    syncTimer=setTimeout(()=>{syncTimer=null;void reconcile();},delay);
  }
  async function reconcile(){
    const id=projectId;
    if(!online||!active(id)||syncing||!behind())return;
    clearTimeout(syncTimer);syncTimer=null;
    if(studio.busy()){scheduleSync(250);return;}
    syncing=true;
    let result;
    try{result=await studio.refreshProject();}
    catch(error){
      if(active(id))label.textContent='协作同步失败 · '+error.message;
      return;
    }finally{if(active(id))syncing=false;}
    if(active(id)&&result!==null)scheduleSync(250);
  }
  function paint(){
    for(const el of document.querySelectorAll('.generation-card[data-card],.timeline-panel')){
      const key=resource(el),lease=leases[key],active=lease&&lease.expires>Date.now()/1000,own=active&&lease.client===client;
      el.classList.toggle('edit-locked',!!active&&!own);
      let badge=el.querySelector(':scope > .edit-lock-badge');
      if(!active){badge?.remove();continue;}
      if(!badge){badge=document.createElement('span');badge.className='edit-lock-badge';el.append(badge);}
      badge.textContent=own?'你正在编辑':lease.login+' 正在编辑'+'（其他窗口）';badge.title=badge.textContent;
    }
  }
  async function claim(key){
    if(!key||!editable()||!online)return false;
    if(mine(key))return true;
    if(leases[key]?.client!==client&&leases[key]?.expires>Date.now()/1000)return false;
    if(pending.has(key))return pending.get(key);
    const id=projectId;
    const promise=(async()=>{
      try{
        await studio.save();
        if(!active(id)||!online)return false;
        await api(id,{action:'claim',resource:key});
        if(!active(id)||leases[key]?.client!==client)return false;
        held.add(key);scheduleRenew();
        await reconcile();
        return active(id)&&online&&mine(key);
      }
      catch(error){label.textContent=error.message;return false;}
      finally{if(active(id))pending.delete(key);}
    })();pending.set(key,promise);return promise;
  }
  async function releaseUnused(id){
    if(studio.busy()||document.querySelector('dialog[open]'))return;
    for(const key of [...held]){
      if(key===hover||key===focus)continue;
      try{
        await studio.save();
        if(!active(id)||!online)return;
        if(key===hover||key===focus)continue;
        await api(id,{action:'release',resource:key});
        if(active(id))held.delete(key);
      }catch(error){if(active(id))label.textContent=error.message;}
    }
  }
  // Capture before card/timeline handlers. Unknown or expired leases fail closed.
  function gate(event){
    const key=resource(event.target);if(!key||!editable())return;
    // Downloading or retrying a saved job never edits the card itself.
    if(event.target.closest('.transfer-notice a,.transfer-notice button'))return;
    if(event.target.closest('video,audio,[data-tl=play],[data-tl=home],[data-tl=close],[data-edit-dimensions]'))return;
    if(event.type==='pointerdown'&&event.target.closest('[data-tl=scroll]')&&!event.target.closest('[data-id],[data-tl=origin]'))return;
    if(event.type==='keydown'&&(event.key==='Tab'||event.key==='Escape'))return;
    if(!mine(key)||!online){event.preventDefault();event.stopImmediatePropagation();void claim(key);label.textContent=leases[key]?.client!==client&&leases[key]?.expires>Date.now()/1000?leases[key].login+' 正在编辑':'正在取得编辑权限，请稍后操作';}
  }
  for(const type of ['pointerdown','click','dblclick','keydown','beforeinput','paste','drop','change'])document.addEventListener(type,gate,true);
  document.addEventListener('wheel',e=>{if(!e.target.closest('#canvas')&&(e.ctrlKey||e.metaKey))gate(e);},{capture:true,passive:false});
  document.addEventListener('pointerover',e=>{hover=resource(e.target);if(hover)void claim(hover);},true);
  document.addEventListener('pointerout',e=>{const next=resource(e.relatedTarget);if(hover!==next){hover=next;scheduleRenew(0);}},true);
  document.addEventListener('focusin',e=>{focus=resource(e.target);if(focus)void claim(focus);},true);
  document.addEventListener('focusout',e=>{const next=resource(e.relatedTarget);if(focus!==next){focus=next;scheduleRenew(0);}},true);
  function scheduleRenew(delay=5000){
    if(!online||maintenance||!held.size)return;
    if(renewTimer!==null&&delay!==0)return;
    clearTimeout(renewTimer);
    renewTimer=setTimeout(()=>{renewTimer=null;void renewLocks();},delay);
  }
  async function renewLocks(){
    const id=projectId;
    if(!online||!active(id)||!editable()||maintenance)return;
    maintenance=true;
    try{
      await releaseUnused(id);
      for(const key of [...held]){
        if(!active(id)||!online)return;
        if(leases[key]?.client===client&&leases[key].expires>Date.now()/1000+10)continue;
        try{await api(id,{action:'claim',resource:key});}
        catch(error){if(active(id)){held.delete(key);label.textContent=error.message;}}
      }
    }finally{if(active(id)){maintenance=false;scheduleRenew();}}
  }
  function connect(){
    const id=projectId;
    if(!active(id)||socket)return;
    clearTimeout(reconnectTimer);
    const url=new URL('/api/live-editing/'+id,location.href);
    url.protocol=location.protocol==='https:'?'wss:':'ws:';
    url.searchParams.set('jobs_version',jobsVersion);
    if(window.directorPublicShare)url.searchParams.set('share',window.directorPublicShare);
    if(!window.directorPublicShare)url.searchParams.set('presentation','1');
    const connection=new WebSocket(url);
    socket=connection;
    connection.onopen=()=>{
      if(socket!==connection||!active(id)||!window.directorPublicShare)return;
      retry=500;
      label.textContent='生成状态已连接';
    };
    connection.onmessage=event=>{
      if(socket!==connection||!active(id))return;
      let data;
      try{data=JSON.parse(event.data);}catch{return;}
      if(data.type==='presentations'||data.type==='viewport'){presentation.receive(data);return;}
      if(data.type==='jobs'){
        if(!data.history&&data.previous!==jobsVersion){jobsVersion='';connection.close();return;}
        studio.receiveJobHistory(data);
        jobsVersion=data.version;
        return;
      }
      if(!Number.isInteger(data.revision)||!data.leases)return;
      if(!online){
        online=true;retry=500;
        label.textContent='协作已连接';
        scheduleRenew();
      }
      updateStatus(data);
    };
    connection.onclose=event=>{
      if(socket!==connection)return;
      presentation.disconnect(true);
      socket=null;online=false;clearTimeout(renewTimer);renewTimer=null;
      if(!active(id))return;
      if(event.code===4401||event.code===4404){label.textContent='协作暂停 · 请重新打开画布';return;}
      label.textContent=window.directorPublicShare?'生成状态断开 · 正在重连…':'协作断开 · 正在重连…';
      reconnectTimer=setTimeout(connect,retry);
      retry=Math.min(retry*2,10000);
    };
  }
  function reset(){
    presentation.disconnect(false);
    for(const timer of [reconnectTimer,renewTimer,syncTimer])clearTimeout(timer);
    reconnectTimer=renewTimer=syncTimer=null;
    const previous=socket;
    socket=null;online=false;projectId=null;leases={};held.clear();pending.clear();
    hover=focus=null;revision=0;leaseRevision=-1;retry=500;maintenance=syncing=false;jobsVersion='';
    previous?.close();
  }
  window.addEventListener('director-project-opened',()=>{
    reset();projectId=project().block_id;
    label.textContent=window.directorPublicShare?'正在连接生成状态…':'正在连接协作…';
    connect();
  });
  window.addEventListener('director-project-closed',reset);
  window.addEventListener('director-project-updated',paint);
  window.addEventListener('director-changed',()=>queueMicrotask(paint));
  window.addEventListener('online',connect);
  window.directorEditing={client,claim,refresh:reconcile,held:()=>[...held],locks:()=>structuredClone(leases)};
})();
