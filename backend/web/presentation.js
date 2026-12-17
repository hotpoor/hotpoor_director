/* Personal views persist separately. A presentation lives only for this socket. */
window.directorPresentation = (studio, connection) => {
  'use strict';
  const $=id=>document.getElementById(id);
  const canvas=$('canvas'), trigger=$('presentation-button'), toggle=$('present-toggle');
  const list=$('presenters'), ended=$('presentation-ended');
  const view=()=>studio.currentProject().body.canvas.viewport;
  let self=null, presenters=new Map(), canPresent=false, presenting=false, following=null, original=null;
  let sendTimer=null, noticeTimer=null, lastView=null;

  // The wire origin is the canvas center, independent of the viewer's window size.
  const bound=value=>Math.max(-1e7,Math.min(1e7,value));
  function centered() {
    const {x,y,zoom}=view();
    return {x:bound(x-canvas.clientWidth/2),y:bound(y-canvas.clientHeight/2),zoom};
  }
  function local({x,y,zoom}) {
    return {x:bound(x+canvas.clientWidth/2),y:bound(y+canvas.clientHeight/2),zoom};
  }
  function send(message) {
    const socket=connection();
    if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify(message));
  }
  function publish() {
    sendTimer=null;
    if(!presenting)return;
    if(connection()?.bufferedAmount>16384){schedule();return;}
    send({type:'present',viewport:centered()});
  }
  function schedule() {
    if(presenting&&sendTimer===null)sendTimer=setTimeout(publish,70);
  }
  function dismiss() {
    clearTimeout(noticeTimer);
    ended.hidden=true;
    lastView=null;
  }
  function render() {
    const others=[...presenters.values()].filter(p=>p.id!==self);
    trigger.hidden=!self;
    trigger.textContent=presenting?'演示中':following?'跟随中':others.length?'演示 · '+others.length:'演示';
    trigger.title=following?'正在跟随 '+presenters.get(following).login+'，移动画布可退出跟随':
      presenting?'其他项目成员可以跟随你的视角':'演示与跟随视角';
    if(presenting||following)trigger.dataset.mode=presenting?'present':'follow';
    else delete trigger.dataset.mode;
    toggle.hidden=!canPresent||!!following;
    toggle.textContent=presenting?'结束演示':'开启演示';
    $('follow-actions').hidden=!following;
    $('presenters-heading').hidden=presenting;
    list.hidden=presenting;
    list.replaceChildren();
    for(const person of others){
      const button=document.createElement('button'), label=document.createElement('span');
      button.type='button';
      button.tabIndex=-1;
      button.setAttribute('role','menuitemradio');
      button.setAttribute('aria-checked',String(person.id===following));
      label.textContent=person.login;
      button.title=person.login;
      button.append(label);
      button.onclick=()=>{
        if(person.id===following){leave(false);return;}
        dismiss();
        if(!following)original={...view()};
        following=person.id;
        follow();
        render();
      };
      list.append(button);
    }
  }
  function follow() {
    const presenter=presenters.get(following);
    if(presenter)studio.showViewport(local(presenter.viewport));
  }
  function leave(keep,notify=false) {
    if(!following)return;
    const final={...view()};
    following=null;
    studio.showViewport(keep?final:original,keep);
    original=null;
    if(notify){
      lastView=final;
      ended.hidden=false;
      noticeTimer=setTimeout(dismiss,12000);
    }
    render();
  }
  $('follow-return').onclick=()=>leave(false);
  $('follow-keep').onclick=()=>leave(true);
  $('dismiss-view').onclick=dismiss;
  $('keep-last-view').onclick=()=>{
    if(lastView)studio.showViewport(lastView,true);
    dismiss();
  };
  toggle.onclick=()=>{
    dismiss();
    if(!canPresent||following)return;
    if(presenting){
      clearTimeout(sendTimer);
      sendTimer=null;
      send({type:'stop'});
      presenting=false;
    }else{
      presenting=true;
      publish();
    }
    render();
  };
  window.addEventListener('director-view-moved',()=>{
    dismiss();
    // Deliberate local navigation takes control without jumping back.
    if(following){following=null;original=null;render();}
    schedule();
  });
  new ResizeObserver(()=>{if(following)follow();else schedule();}).observe(canvas);

  function receive(data) {
    if(data.type==='viewport'){
      const presenter=presenters.get(data.id);
      if(presenter)presenter.viewport=data.viewport;
      if(data.id===following)follow();
      return;
    }
    self=data.self;
    canPresent=data.can_present;
    presenters=new Map(data.presenters.map(person=>[person.id,person]));
    if(!canPresent)presenting=false;
    if(following&&!presenters.has(following)){leave(false,true);return;}
    if(following)follow();
    render();
  }
  function disconnect(restore) {
    clearTimeout(sendTimer);
    sendTimer=null;
    dismiss();
    if(restore&&following&&studio.currentProject())leave(false,true);
    presenting=canPresent=false;
    self=following=original=null;
    presenters.clear();
    render();
    $('presentation-menu').hidePopover?.();
  }
  return {receive,disconnect};
};
