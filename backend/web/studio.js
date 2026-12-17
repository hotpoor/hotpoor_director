(() => {
  'use strict';
  const $ = s => document.querySelector(s);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const uid = () => crypto.randomUUID().replaceAll('-', '');
  const date = v => new Date(v).toLocaleString('zh-CN', {hour12:false});
  const modelAvailability = window.directorModelAvailability;
  const state = {user:null, projects:[], project:null, models:[], history:[], version:0, saved:0, saving:null, timer:null, base:null, conflict:false};
  const stoppingJobs = new Set();
  const generationFeedback = new Map();
  window.addEventListener('director-project-closed', () => generationFeedback.clear());
  let reorderAvailable=false, queueMoving=false, queueDrag=null;
  let elapsedTicker = null, wireDrag = null, keyboardPort = null;
  let dialogCovers = [], editing = false, uploading = false, importing = false, drag = null;
  async function request(path, body, keepalive=false) {
    const headers = {};
    if(window.directorEditing)headers['X-Director-Client']=window.directorEditing.client;
    if (body !== undefined) headers['X-XSRFToken'] = decodeURIComponent(document.cookie.split('; ').find(x => x.startsWith('_xsrf='))?.slice(6) || '');
    if (body !== undefined && !(body instanceof FormData)) headers['Content-Type'] = 'application/json';
    const response = await fetch(path, {method:body === undefined ? 'GET':'POST', headers, keepalive, body:body === undefined ? undefined:body instanceof FormData ? body:JSON.stringify(body)});
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      const message = [data?.error, data?.detail].find(value => typeof value === 'string' && value.trim());
      const error = new Error(message || `请求失败（HTTP ${response.status}）`);
      error.status = response.status;
      throw error;
    }
    return response.json();
  }
  function tell(text) { $('#studio-message').textContent = text; $('#studio-message').hidden = !text; }
  function projectInUrl() {
    const query = new URLSearchParams(location.search);
    const id = query.get('project');
    return !query.has('share') && !window.directorPublicShare && /^[0-9a-f]{32}$/.test(id) ? id : null;
  }
  function updateProjectUrl(id) {
    if (window.directorPublicShare) return;
    const url = new URL(location.href);
    if (id) url.searchParams.set('project', id);
    else url.searchParams.delete('project');
    if (url.href !== location.href) history.replaceState(history.state, '', url);
  }
  for (const trigger of document.querySelectorAll('.canvas-toolbar [popovertarget]')) {
    const menu = trigger.popoverTargetElement;
    if (!menu) continue;
    const items = () => [...menu.querySelectorAll('button:enabled')].filter(button=>!button.closest('[hidden]'));
    const close = () => menu.hidePopover();
    menu.addEventListener('beforetoggle', event => {
      const open = event.newState === 'open';
      trigger.setAttribute('aria-expanded', String(open));
      if (!open) return;
      const rect = trigger.getBoundingClientRect();
      menu.style.setProperty('--menu-x', rect.left + 'px');
      menu.style.setProperty('--menu-y', rect.bottom + 5 + 'px');
    });
    // Dismiss before a menu action opens a dialog, so focus returns to its trigger.
    menu.addEventListener('click', event => {
      if (event.target.closest('button:enabled')) close();
    }, true);
    trigger.addEventListener('keydown', event => {
      if (!['ArrowDown','ArrowUp'].includes(event.key)) return;
      event.preventDefault();
      if (!menu.matches(':popover-open')) trigger.click();
      items().at(event.key === 'ArrowUp' ? -1 : 0)?.focus();
    });
    menu.addEventListener('keydown', event => {
      event.stopPropagation();
      if (event.key === 'Tab' || event.key === 'Escape') {
        close();
        return;
      }
      const choices = items(), index = choices.indexOf(document.activeElement);
      if (index < 0) return;
      const next = {ArrowDown:(index + 1) % choices.length, ArrowUp:index - 1, Home:0, End:-1};
      if (Object.hasOwn(next, event.key)) {
        event.preventDefault();
        choices.at(next[event.key]).focus();
      }
    });
    window.addEventListener('resize', close);
    window.addEventListener('director-project-closed', close);
  }
  const copyProjectId = $('#copy-project-id');
  copyProjectId.onclick = async () => {
    const id = state.project?.block_id;
    if (!id) return;
    try { await navigator.clipboard.writeText(id); tell('项目 ID 已复制'); }
    catch (error) { tell(error.message || '无法复制项目 ID'); }
  };
  function saveLabel(text) { $('#save-status').textContent = text; }
  function changed() {
    if(state.project?.permission&&!['owner','editor','admin'].includes(state.project.permission.role)){saveLabel('只读画布 · 本地浏览调整不保存');return;}
    state.version++;
    window.dispatchEvent(new Event('director-changed'));
    saveLabel('未保存…');
    clearTimeout(state.timer);
    state.timer = setTimeout(() => save().catch(error => tell(error.message)), 700);
  }
  async function save() {
    if(window.directorPublicShare){state.saved=state.version;saveLabel('公开分享 · 只读');return;}
    clearTimeout(state.timer);
    if (state.saving) { await state.saving; return save(); }
    if (!state.project || state.saved === state.version) return;
    if (state.conflict) throw new Error('保存冲突：请先导出 JSON 草稿，重新打开项目后合并修改。');
    const version = state.version;
    const snapshot = structuredClone(state.project.body);
    const projectId = state.project.block_id;
    saveLabel('正在保存…');
    const base = structuredClone(state.base);
    state.saving = (async()=>{
      let proposed=snapshot, ancestor=base;
      for(let attempt=0;attempt<4;attempt++){
        try{
          // A lock claim or an autosave can run mid-gesture. Never include a private view.
          const {viewport, ...canvas}=proposed.canvas;
          return await request('/api/projects/'+projectId,{...proposed,canvas});
        }
        catch(error){
          if(error.status!==409||attempt===3)throw error;
          const remote=await request('/api/projects/'+projectId);
          try{proposed=window.directorLiveMerge.merge(ancestor,proposed,remote.body);}catch(conflict){conflict.status=409;throw conflict;}
          ancestor=remote.body;
        }
      }
    })().then(result => {
      applyRemote(result,snapshot);
      state.base=structuredClone(result.body);
      state.saved = version;
      saveLabel(state.saved === state.version ? '已自动保存 · ' + new Date().toLocaleTimeString('zh-CN') : '未保存…');
    }).catch(error => {
      state.conflict = error.status === 409;
      saveLabel(state.conflict ? '保存冲突 · 请导出草稿' : '保存失败 · 修改保留在当前窗口');
      if (!state.conflict && error.status !== 401) state.timer = setTimeout(() => save().catch(e => tell(e.message)), 5000);
      throw error;
    }).finally(() => { state.saving = null; });
    await state.saving;
    if (state.saved !== state.version) return save();
  }
  function applyRemote(remote, ancestor=state.base) {
    if(!state.project||remote.block_id!==state.project.block_id)return;
    const old=state.project.body;
    const merged=window.directorLiveMerge.merge(ancestor,old,remote.body);
    // A viewport belongs to the local viewing session. Remote edits must not pan it.
    merged.canvas.viewport=old.canvas.viewport;
    const previous=new Map(old.canvas.cards.map(c=>[c.id,c]));
    merged.canvas.cards=merged.canvas.cards.map(c=>window.directorLiveMerge.same(previous.get(c.id),c)?previous.get(c.id):c);
    state.project.body=merged;state.project.updatetime=remote.updatetime;
    if(remote.permission)state.project.permission=remote.permission;
    for(const [id] of previous)if(!merged.canvas.cards.some(c=>c.id===id))document.querySelector('[data-card="'+id+'"]')?.remove();
    for(const card of merged.canvas.cards){
      if(previous.get(card.id)===card)continue;
      let el=document.querySelector('.generation-card[data-card="'+card.id+'"]');
      if(!el){el=document.createElement('article');el.className='generation-card';el.dataset.card=card.id;$('#canvas-world').append(el);}
      renderCard(card);
    }
    $('#project-title').textContent=merged.title;$('#canvas-empty').hidden=!!merged.canvas.cards.length;renderConnections();
    renderGenerationChat();
    window.dispatchEvent(new CustomEvent('director-project-updated',{detail:{before:old,after:merged}}));
  }
  async function refreshProject() {
    const project=state.project;if(!project||state.conflict)return null;
    if(state.saving)return false;
    const remote=await request('/api/projects/'+project.block_id);
    if(state.project!==project||state.conflict)return null;
    if(state.saving)return false;
    if((remote.body.revision||1)<=(state.base?.revision||1))return true;
    try{applyRemote(remote);state.base=structuredClone(remote.body);saveLabel(state.version===state.saved?'已实时同步 · '+new Date().toLocaleTimeString('zh-CN'):'未保存…');}
    catch(error){state.conflict=true;saveLabel('编辑冲突 · 草稿已保留');tell(error.message);throw error;}
    return true;
  }
  async function dashboard() {
    if(importing||window.directorComments?.busy())throw Error('请等待素材上传或评论发送完成');
    await save();
    await viewWriter?.flush();
    viewWriter=null;
    cancelBoxImport();
    resetGenerationChat();
    state.project = null;
    window.dispatchEvent(new Event('director-project-closed'));
    updateProjectUrl(null);
    updateElapsedClocks();
    $('#editor').hidden = true; $('#dashboard').hidden = false;
    state.projects = (await request('/api/projects')).projects;
    renderProjects();
  }
  function renderProjects() {
    const term = $('#project-search').value.toLowerCase();
    const list = state.projects.filter(p => [p.body.title,p.body.subtitle,p.body.description].some(x => x.toLowerCase().includes(term)));
    $('#project-count').textContent = String(state.projects.length).padStart(2,'0');
    $('#project-list').innerHTML = list.length ? list.map(p => `<button class="project-tile" data-project="${p.block_id}"><div class="project-cover">${p.body.covers.length ? `<img src="/api/assets/${p.body.covers[0]}" alt="${esc(p.body.title)} 的封面" loading="lazy">` : '<span>◧<small>UNTITLED FRAME / 等待你的第一帧</small></span>'}<b>${p.body.covers.length ? p.body.covers.length + ' 张封面' : 'DIRECTOR PROJECT'}</b></div><div class="project-copy"><h3>${esc(p.body.title)}</h3><p>${esc(p.body.subtitle || '为下一个故事留白')}</p><div class="project-description">${esc(p.body.description)}</div><small>${p.permission?'共享项目 · '+esc(({viewer:'只读',commenter:'可评论',editor:'可编辑',admin:'管理员'})[p.permission.role]||'')+'<br>':''}创建 ${date(p.createtime)}<br>更新 ${date(p.updatetime)}</small><code>${p.block_id}</code></div></button>`).join('') : '<div class="empty-projects"><span>01 / 第一部作品</span><h2>你的创作现场，尚未开场。</h2><p>创建项目，收集灵感，让画面和故事一起生长。</p><button id="empty-create">＋ 创建第一个项目</button></div>';
  }
  async function openProject(id) {
    if(importing||window.directorComments?.busy())throw Error('请等待素材上传或评论发送完成');
    await save();
    await viewWriter?.flush();
    const project = await request('/api/projects/' + id);
    let modelError;
    if (window.directorCloud && !window.directorPublicShare) {
      try { applyModels(await request(modelPath(project))); }
      catch (error) {
        applyModels({models: []});
        modelError = error.message;
      }
    }
    resetGenerationChat();
    generationFeedback.clear();
    viewWriter=window.directorPublicShare?null:viewportWriter(project);
    state.project = project; state.base = structuredClone(project.body); state.version = 0; state.saved = 0; state.conflict = false; state.history = []; state.jobHistoryReady = false; reorderAvailable=false;spending.close();$('#spending-notice').textContent='';
    updateProjectUrl(project.block_id);
    copyProjectId.title = project.block_id;
    if(!window.directorPublicShare)canvasDialogue.openProject(project.block_id);
    $('#dashboard').hidden = true; $('#editor').hidden = false; $('#project-title').textContent = project.body.title;
    saveLabel('已保存'); tell(modelError || state.modelError || ''); renderCanvas(); renderQueue(); window.dispatchEvent(new Event('director-project-opened'));
  }
  function openDialog(edit = false) {
    editing = edit; const body = edit ? state.project.body : {title:'',subtitle:'',description:'',covers:[]};
    const form = $('#project-form');
    for (const key of ['title','subtitle','description']) form.elements[key].value = body[key];
    dialogCovers = [...body.covers]; $('#cover-upload').value = ''; $('#project-form-error').textContent = '';
    $('#dialog-title').textContent = edit ? '项目设置' : '新建项目';
    $('#save-project').textContent = edit ? '保存设置' : '创建并进入画布';
    renderCovers(); $('#project-dialog').showModal();
  }
  function renderCovers() { $('#cover-list').innerHTML = dialogCovers.map((id,i) => `<div><img src="/api/assets/${id}" alt="封面 ${i+1}"><button type="button" data-remove-cover="${i}" aria-label="移除封面">✕</button><small>${i ? i+1:'主封面'}</small></div>`).join(''); }
  async function uploadMedia(file) {
    const limit=file.type.startsWith('image/')?20:200;
    if(file.size>limit*1024*1024)throw new Error(`${file.name} 不能超过 ${limit} MB`);
    if(window.directorCloud){const cloud=await window.directorStorage.uploadFile(file);return request('/api/assets/cloud',{upload_id:cloud.id});}
    const form=new FormData();form.append('file',file);return request('/api/assets',form);
  }
  async function upload(file) {
    if(!['image/png','image/jpeg','image/webp'].includes(file.type))throw Error('封面和参考图只支持 PNG、JPEG、WebP 图片');
    return (await uploadMedia(file)).id;
  }
  async function addCovers(files) {
    if(uploading)return;
    if(dialogCovers.length+files.length>20){$('#project-form-error').textContent='最多 20 张封面';return;}
    uploading=true;$('#save-project').disabled=true;
    try{for(const file of files){dialogCovers.push(await upload(file));renderCovers();}}
    catch(error){$('#project-form-error').textContent=error.message;}
    finally{uploading=false;$('#save-project').disabled=false;$('#cover-upload').value='';}
  }
  $('#cover-upload').onchange=event=>addCovers([...event.target.files]);
  $('#choose-covers').onclick=()=>$('#cover-upload').click();
  $('#cover-list').onclick = event => { const button = event.target.closest('[data-remove-cover]'); if (button) {dialogCovers.splice(Number(button.dataset.removeCover),1);renderCovers();} };
  $('#close-dialog').onclick = () => $('#project-dialog').close();
  $('#project-form').onsubmit = async event => {
    event.preventDefault(); if (uploading) return;
    const form = event.currentTarget; $('#save-project').disabled = true;
    try {
      const metadata = Object.fromEntries(new FormData(form)); metadata.covers = [...dialogCovers];
      if (editing) { Object.assign(state.project.body,metadata); changed(); await save(); $('#project-title').textContent = metadata.title; }
      else { const project = await request('/api/projects',metadata); await openProject(project.block_id); }
      $('#project-dialog').close();
    } catch (error) { $('#project-form-error').textContent = error.message; }
    finally { $('#save-project').disabled = false; }
  };
  const cards = () => state.project.body.canvas.cards;
  const cardById = id => cards().find(c => c.id === id);
  function availableRatios(model,mode) {
    const ratios=model?.ratios || [];
    const adaptive=mode==='reference' && (model?.kling_version?.startsWith('4.0') ||
      (model?.video_api==='h3' && !model.native_api && model.remote_model!=='minimax-h3-lite'));
    return adaptive && !ratios.includes('adaptive') ? [...ratios,'adaptive'] : ratios;
  }
  function draft(card) {
    card.drafts ||= {};
    const selectedModel = card.model || card.drafts[card.mode]?.model;
    const spec=state.models.find(m=>m.id===selectedModel);
    const standard = selectedModel === 'z-image';
    const prior=card.drafts[card.mode];
    const legacyH3=selectedModel==='minimax-h3'&&prior?.model===selectedModel&&!prior.h3_sampling&&prior.steps!=null&&![6,8].includes(prior.steps);
    const defaults = {h3_sampling:legacyH3?'legacy':'turbo',h3_sage:false,h3_sol:false,h3_upscale:1,h3_two_stage:false,h3_first_scale:.5,h3_refine_steps:3,turbo_mode:false,standard_steps:20,max_images:4,n:1,quality:'auto',background:'auto',output_format:spec?.output_formats?.[0] || 'jpeg',optimize_mode:'standard',watermark:true,size:spec?.sizes?.[0] || '1K',resolution:spec?.default_resolution || spec?.resolutions?.[0] || '480p',ratio:spec?.default_ratio || '16:9',generate_audio:spec?.native_api!=='kling',kling_hdr:false,image_urls:'',video_urls:'',audio_urls:'',first_frame:'',last_frame:'',negative_prompt:'', cfg:standard?4:1, model:card.type === 'image' ? 'z-image-turbo':'minimax-h3', prompt:'', width:spec?.default_width || (card.type === 'image' ? 1024:832), height:spec?.default_height || (card.type === 'image' ? 1024:480), steps:spec?.default_steps || (standard?40:8), seed:-1, denoise:.65, duration:spec?.default_duration || 2, refs:[]};
    if(card.model && card.drafts[card.mode]?.model && card.drafts[card.mode].model!==card.model){
      card.drafts[card.mode].steps=defaults.steps;card.drafts[card.mode].cfg=defaults.cfg;
      for(const k of ['width','height','duration','output_format','optimize_mode','quality','background','n','turbo_mode','standard_steps','h3_sampling','h3_sage','h3_sol','h3_upscale','h3_two_stage','h3_first_scale','h3_refine_steps'])card.drafts[card.mode][k]=defaults[k];
      if(spec?.provider==='service-inference')for(const key of ['resolution','ratio','generate_audio','kling_hdr','size','source_task_id'])card.drafts[card.mode][key]=defaults[key];
      if(spec?.provider==='service-inference')card.drafts[card.mode].refs=[];
      card.drafts[card.mode].refs=card.drafts[card.mode].refs.filter(r=>(spec?.ref_types||['image']).includes(refKind(card.drafts[card.mode],r))).slice(0,spec?.ref_limit || (card.type==='video'?2:1));
    }
    const current = {...defaults, ...card.drafts[card.mode], ...(card.model ? {model:card.model} : {})};
    if (prior?.model !== selectedModel || (spec && !spec.draft_final_resolutions?.length)) delete current.draft;
    if (spec?.video_api === 'wan') current.wan_allowlist = prior?.model === selectedModel && prior.wan_allowlist === true;
    else delete current.wan_allowlist;
    if(spec?.sizes?.length && !spec.sizes.includes(current.size))current.size=spec.sizes[0];
    if(spec?.qualities?.length && !spec.qualities.includes(current.quality))current.quality=spec.qualities[0];
    const ratios=availableRatios(spec,card.mode);
    if(ratios.length&&!ratios.includes(current.ratio))current.ratio=spec.default_ratio||ratios[0];
    if(spec?.type==='audio'){
      current.sample_rate ??= spec.default_sample_rate;
      current.target_language ||= 'en';
    }
    if(spec?.kling_motion)current.character_orientation ||= 'video';
    if(spec?.prompt_expansion_modes)current.prompt_expansion_mode ||= 'balanced';
    if(spec?.video_api==='h3'&&card.mode==='image'&&!current.first_frame&&current.image_urls){
      const frames=referenceUrls(current,'image_urls');
      if(frames.length<=2){[current.first_frame,current.last_frame='']=frames;current.image_urls='';}
    }
    if(spec?.resolutions?.length && !spec.resolutions.includes(current.resolution))current.resolution=defaults.resolution;
    if(spec?.native_api==='kling'&&spec.type==='video'){
      if(!spec.kling_last_frame)current.last_frame='';
      if(spec.kling_audio==='always')current.generate_audio=true;
      if(current.resolution==='720p')current.kling_hdr=false;
    }
    if(spec?.native_api==='aliyun-video'){
      if(!spec.ratios.includes(current.ratio))current.ratio=spec.ratios[0]||'adaptive';
      if(!spec.aliyun_all_in_one)current.last_frame='';
      if(!spec.video_ref_limit)current.video_urls='';
      if(!spec.audio_ref_limit)current.audio_urls='';
      current.aliyun_task_type ||= 'edit';
      if(!spec.aliyun_all_in_one&&current.duration===-1&&card.mode!=='edit')current.duration=spec.default_duration;
    }
    return card.drafts[card.mode] = current;
  }
  // Keep personal navigation independent of the content save/merge queue.
  let viewWriter=null;
  function viewportWriter(project) {
    let saved={...project.body.canvas.viewport}, pending=null, writing=null, timer=null;
    function schedule(dragging=false) {
      clearTimeout(timer);
      const {x,y,zoom}=project.body.canvas.viewport;
      pending={x,y,zoom};
      window.dispatchEvent(new Event('director-view-moved'));
      if(!dragging)timer=setTimeout(flush,400);
    }
    async function flush() {
      clearTimeout(timer);
      const view=pending;
      if(writing){
        await writing;
        // A newer gesture owns its own timer. Do not drain it mid-drag.
        if(view!==pending)return;
        return flush();
      }
      pending=null;
      if(!view||window.directorLiveMerge.same(view,saved))return;
      writing=request('/api/projects/'+project.block_id+'/viewport',view,true)
        .then(()=>{saved=view;})
        .catch(error=>{
          if(project!==state.project||pending)return;
          pending=view;
          tell('个人视角未保存 · '+error.message);
          if(!error.status||error.status>=500)timer=setTimeout(flush,5000);
        }).finally(()=>{writing=null;});
      await writing;
    }
    return {schedule,flush};
  }
  window.addEventListener('pagehide',()=>viewWriter?.flush());
  document.addEventListener('visibilitychange',()=>{if(document.hidden)viewWriter?.flush();});
  function moveViewport(dragging=false) {
    transform();
    viewWriter?.schedule(dragging);
  }
  function transform() {
    const {x,y,zoom} = state.project.body.canvas.viewport;
    $('#canvas-world').style.transform = `translate(${x}px,${y}px) scale(${zoom})`;
    $('#zoom-reset').textContent = Math.round(zoom*100)+'%';
    $('#canvas').style.backgroundSize = `${24*zoom}px ${24*zoom}px`;
    $('#canvas').style.backgroundPosition = `${x}px ${y}px`;
  }
  function renderCanvas() {
    cancelBoxImport();
    const liveChats=new Map([...document.querySelectorAll('.chat-card')].map(el=>[el.dataset.card,el]));
    $('#canvas-world').innerHTML = '<svg class="connection-layer" aria-label="卡片连接线"><defs><marker id="connection-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0 0 L8 4 L0 8" fill="#aaa"/></marker></defs><g class="connection-paths"></g></svg>';wireDrag=null;keyboardPort=null;
    for (const card of cards()) { const candidate=liveChats.get(card.id);const live=card.type==='chat'&&candidate?._commentCard===card?candidate:null;const el=live||document.createElement('article');if(!live){el.className='generation-card';el.dataset.card=card.id;}$('#canvas-world').append(el);if(live)position(card,el);else renderCard(card); }
    $('#canvas-empty').hidden = !!cards().length; transform();renderConnections();
  }
  function position(card, el) {
    Object.assign(el.style,{left:card.x+'px',top:card.y+'px',width:card.w+'px',height:card.h+'px'});
    if(['image','video','audio'].includes(card.type)){
      el.classList.toggle('generation-wide',card.w>=760);
      const toggle=el.querySelector('[data-card-layout]');
      if(toggle){toggle.textContent=card.w>=760?'上下布局':'左右布局';toggle.setAttribute('aria-label',card.w>=760?'收窄卡片，切换上下布局':'展开卡片，切换左右布局');}
    }
  }
  const connections=()=>state.project.body.canvas.connections ||= [];
  function referenceLimit(card){return state.models.find(m=>m.id===card.model)?.ref_limit || (card.mode==='reference'?8:card.type==='video'?2:1);}
  const cloudReferenceFields={image_urls:'image',video_urls:'video',audio_urls:'audio'};
  function referenceTypeLimit(model,kind){
    return model[`${kind}_ref_limit`] ?? (kind==='image'?model.ref_limit:['kling','aliyun-video'].includes(model.native_api)?0:3);
  }
  function referenceUrls(d,key){return String(d[key]||'').split(/\s+/).filter(Boolean);}
  function cloudReferenceCountError(model,mode,d,key,added){
    const limit=referenceTypeLimit(model,cloudReferenceFields[key]);
    if(referenceUrls(d,key).length+added>limit)return `此字段最多 ${limit} 项素材`;
    if(model.type==='video'&&mode==='reference'){
      const fields=model.native_api==='kling'?['image_urls','video_urls']:Object.keys(cloudReferenceFields);
      const total=fields.reduce((count,field)=>count+referenceUrls(d,field).length,added);
      if(total>model.ref_limit)return `混合参考最多 ${model.ref_limit} 项素材`;
    }
    return '';
  }
  function referenceLabel(card,i){if((card.model||'').startsWith('qwen-image-2.1'))return 'Image '+(i+1);if(card.mode==='reference'){const d=draft(card),kind=refKind(d,d.refs[i]);return `${{image:'Picture',video:'Video',audio:'Audio'}[kind]} ${d.refs.slice(0,i+1).filter(r=>refKind(d,r)===kind).length}`;}return card.type==='video'?(i?'尾帧':'首帧'):String(i+1);}
  function usesCloudFrames(model){return model.api_version==='v2'||['h3','wan'].includes(model.video_api)||['kling','aliyun-video'].includes(model.native_api);}
  function acceptsReference(card,mime){const spec=availableCardModel(card);if(!spec)return false;if(spec.type==='audio'||spec.h3_regeneration||spec.native_api==='aliyun-video')return referenceTypeLimit(spec,mime?.split('/')[0])>0;if(spec?.native_api==='kling')return ['image','video'].some(kind=>mime?.startsWith(kind+'/')&&(kind==='image'||spec.modes.includes('reference')));if(spec?.provider==='service-inference')return mime?.startsWith('image/')||(spec.type==='video'&&spec.modes.includes('reference')&&['video','audio'].includes(mime?.split('/')[0]));return (state.models.find(m=>m.id===card.model)?.ref_types || ['image']).includes(mime?.split('/')[0]);}
  function refKind(d,id){return d.ref_info?.[id]?.mime?.split('/')[0] || 'image';}
  function rememberRef(d,asset){(d.ref_info ||= {})[asset.id]={mime:asset.mime,name:asset.name};}
  function checkRefCount(card,d,mime){const kind=mime.split('/')[0];if(!acceptsReference(card,mime))throw Error('当前模型不支持此参考类型');if(d.refs.length>=referenceLimit(card))throw Error(`最多 ${referenceLimit(card)} 项参考素材`);if(kind!=='image'&&d.refs.filter(r=>refKind(d,r)===kind).length>=3)throw Error('视频和音频各最多 3 项');}
  function refPreview(d,id){const kind=refKind(d,id),url='/api/assets/'+esc(id);return kind==='image'?`<img src="${url}" alt="参考图片">`:`<${kind} src="${url}" controls preload="metadata"></${kind}>`;}
  const promptSelections=new WeakMap();
  function rememberPromptSelection(event){
    const input=event.target;
    if(!input.matches?.('textarea[data-field="prompt"]'))return;
    const card=cardById(input.closest('[data-card]')?.dataset.card);if(!card)return;
    promptSelections.set(card,{model:card.model,mode:card.mode,value:input.value,start:input.selectionStart,end:input.selectionEnd});
  }
  function insertReferenceMention(card,el,token){
    if(window.directorPublicShare||state.project?.permission&&!['owner','editor','admin'].includes(state.project.permission.role))return;
    const input=el.querySelector('textarea[data-field="prompt"]');if(!input)return;
    const saved=promptSelections.get(card);
    const valid=saved&&saved.model===card.model&&saved.mode===card.mode&&saved.value===input.value;
    const start=valid?saved.start:input.value.length,end=valid?saved.end:start;
    input.setRangeText(token,start,end,'end');
    input.focus({preventScroll:true});
    input.dispatchEvent(new Event('input',{bubbles:true}));
    rememberPromptSelection({target:input});
  }
  function localReferenceToken(d,index){
    if(['minimax-h3','minimax-h3-fast'].includes(d.model))return index?'尾帧':'首帧';
    if((d.model||'').startsWith('qwen-image-2.1'))return '<image'+(index+1)+'>';
    const kind=refKind(d,d.refs[index]);
    const number=d.refs.slice(0,index+1).filter(id=>refKind(d,id)===kind).length;
    if(d.model==='minimax-h3-ref2va')return '<'+({image:'Picture',video:'Video',audio:'Audio'}[kind])+' '+number+'>';
    return '@'+({image:'Image',video:'Video',audio:'Audio'}[kind]||'Image')+number;
  }
  function cloudReferenceMentions(d,key){
    const kind=key==='video_urls'?'Video':key==='audio_urls'?'Audio':'Image';
    return referenceUrls(d,key).map((url,index)=>{
      const number=key==='last_frame'?2:index+1;
      const klingId={first_frame:'first_frame_1',last_frame:'last_frame_1',image_urls:'image_'+number,video_urls:'video_'+number};
      const model=state.models.find(m=>m.id===d.model);
      const token=model?.video_api==='h3'||model?.image_api==='minimax'||model?.remote_model==='minimax-h3'?'<'+(kind==='Image'?'Picture':kind)+' '+number+'>':model?.native_api==='aliyun-video'?aliyunReferenceToken(model,kind,number,key):d.model?.startsWith('si:kling-')?'@'+klingId[key]:d.model?.startsWith('si:wan3.0-video')?({Image:'图',Video:'视频',Audio:'音频'}[kind])+number:'@'+kind+number;
      const privateObject=url.match(/^\/(?:hotpoor\/director\/)?api\/storage\/uploads\/([0-9a-f]{32})\/read$/);
      const previewURL=privateObject?'/api/storage/uploads/'+privateObject[1]+'/read':url;
      const safe=/^https?:\/\//i.test(url)||!!privateObject;
      let preview=`<span class="reference-media-kind">${kind==='Video'?'视频':kind==='Audio'?'音频':'图片'}</span>`;
      if(kind==='Image'&&safe)preview=`<img src="${esc(previewURL)}" alt="${token} 参考图片" loading="lazy" draggable="false">`;
      return `<button type="button" class="reference-mention quiet" data-ref-mention="${token}" title="插入 ${token} · ${esc(url)}">${preview}<strong>${token}</strong></button>`;
    }).join('');
  }
  function aliyunReferenceToken(model,kind,number,field){
    if(field==='first_frame'||field==='last_frame')return field==='first_frame'?'首帧':'尾帧';
    return model.aliyun_all_in_one?kind+' '+number:'['+kind+' '+number+']';
  }
  function refreshReferenceMentions(card,el,key){
    const list=el.querySelector(`[data-reference-field="${key}"]`);
    if(list)list.innerHTML=cloudReferenceMentions(draft(card),key);
  }
  function historyMaterials(body){
    const refs=body.refs || [],counts={image:0,video:0,audio:0};
    if(!refs.length)return '<p class="history-materials-empty">本次未使用参考素材</p>';
    return `<div class="history-materials">${refs.map((id,i)=>{
      const kind=refKind(body,id),info=body.ref_info?.[id],url='/api/assets/'+esc(id);
      const label=(body.model||'').startsWith('qwen-image-2.1')?'Image '+(i+1):body.mode==='reference'?`${{image:'Picture',video:'Video',audio:'Audio'}[kind]} ${++counts[kind]}`:body.type==='video'?(i?'尾帧':'首帧'):'输入图片';
      const name=info?.name || label;
      const media=kind==='image'?`<img src="${url}" data-preview="${url}" data-preview-title="${esc(label+' · '+name)}" alt="${esc(name)}" role="button" tabindex="0" loading="lazy">`:kind==='video'?`<video src="${url}" controls preload="metadata" aria-label="${esc(name)}"></video>`:`<div class="history-audio-icon" aria-hidden="true">♫</div><audio src="${url}" controls preload="metadata" aria-label="${esc(name)}"></audio>`;
      return `<figure>${media}<figcaption><strong>${label}</strong><span>${esc(name)}</span></figcaption></figure>`;
    }).join('')}</div>`;
  }
  function h3Options(card){
    const d=draft(card);if(!['minimax-h3','minimax-h3-ref2va','minimax-h3-fast'].includes(d.model))return '';
    return `<section class="h3-options"><strong>H3 生成策略</strong>${d.model==='minimax-h3'?`<label>采样模式<select data-field="h3_sampling">${d.h3_sampling==='legacy'?'<option value="legacy" selected>沿用旧 Turbo 步数</option>':''}<option value="turbo" ${d.h3_sampling==='turbo'?'selected':''}>Turbo 快速试片 · 6 / 8 步</option><option value="standard" ${d.h3_sampling==='standard'?'selected':''}>标准质量 · 默认 20 步</option></select></label>`:''}${d.model==='minimax-h3-fast'?`<label class="cloud-checkbox"><input data-field="h3_sol" type="checkbox" ${d.h3_sol?'checked':''}>Sol-Attn 稀疏计算 · 需安装扩展</label><p class="mode-note">3090 已验证稀疏内核执行；不保证每种尺寸都提速。首次运行需编译，短序列仍可能使用普通计算。</p>`:`<label class="cloud-checkbox"><input data-field="h3_sage" type="checkbox" ${d.h3_sage?'checked':''}>Sage Attention 加速（需兼容扩展）</label>`}${d.model!=='minimax-h3-fast'?`<label class="cloud-checkbox"><input data-field="h3_two_stage" type="checkbox" ${d.h3_two_stage?'checked':''}>潜空间双采 · 实验功能</label>${d.h3_two_stage?`<label>一采宽高比例<select data-field="h3_first_scale">${[.5,.75].map(n=>`<option value="${n}" ${d.h3_first_scale===n?'selected':''}>${n*100}% · 32 像素对齐</option>`).join('')}</select></label><label>二采精修步数<input data-field="h3_refine_steps" type="number" min="3" max="8" step="1" value="${d.h3_refine_steps||3}"></label><p class="mode-note">尺寸栏填写最终尺寸。一采低分辨率生成，H3 专用学习型超分后精修，保留一采音轨。需安装 LBH H3 Latent Upscaler 和 v1 BF16 权重；不支持 Ref2VA Turbo。尚未完成本机 GPU 画质与速度验证。</p>`:''}`:''}<label>生成后超分<select data-field="h3_upscale">${[1,2,4].map(n=>`<option value="${n}" ${d.h3_upscale===n?'selected':''}>${n===1?'关闭 · 原始尺寸':'RTX '+n+'× · 保留原片'}</option>`).join('')}</select></label><p class="h3-output-size mode-note">${h3OutputText(d)}</p><div><button type="button" class="quiet" data-h3-preset="832,480">横屏试片 832 × 480</button><button type="button" class="quiet" data-h3-preset="480,832">竖屏试片 480 × 832</button><button type="button" class="quiet" data-h3-preset="1120,640">横屏精细 1120 × 640</button></div><small>Sage 需 KJNodes 与兼容的 sageattention；RTX 超分需 NVIDIA RTX Nodes。提交前检查节点，缺失时不提交。加速效果取决于显卡；超分不等于原生高分辨率生成。</small></section>`;
  }
  function h3OutputText(d){return `${d.h3_two_stage?`一采 ${Math.max(32,Math.round(d.width*(d.h3_first_scale||.5)/32)*32)} × ${Math.max(32,Math.round(d.height*(d.h3_first_scale||.5)/32)*32)} → 双采精修 ${d.width} × ${d.height} · ${d.steps}＋${d.h3_refine_steps||3} 步；`:""}生成 ${d.width} × ${d.height} → 输出 ${d.width*(d.h3_upscale||1)} × ${d.height*(d.h3_upscale||1)} · 24 fps · 保留音轨${d.h3_upscale>1?'；同时保存原始视频':''}`;}
  function updateH3Output(card,el){const hint=el?.querySelector('.h3-output-size');if(hint)hint.textContent=h3OutputText(draft(card));}
  function sizeHelp(card,model){const l=model?.size_limits;if(!l)return '';return `<section class="size-help"><strong>推荐尺寸</strong><div>${l.presets.map(([w,h])=>`<button class="quiet" data-size-preset="${w},${h}">${w} × ${h}</button>`).join('')}</div><small>宽高各 ${l.minimum}–${l.maximum} px，${l.step} 的倍数；总像素 ≤ ${l.max_pixels.toLocaleString()}。这是当前工作台的本机限制；分辨率越高越耗显存。${card.type==='video'?'建议先用 512×320 短片测试。':''}</small><p class="size-error" role="status" hidden></p></section>`;}
  function checkSize(card){const d=draft(card),l=state.models.find(m=>m.id===d.model)?.size_limits;if(!l)return '';for(const [key,label] of [['width','宽度'],['height','高度']]){const n=d[key];if(!Number.isInteger(n)||n<l.minimum||n>l.maximum)return `${label}需为 ${l.minimum}–${l.maximum} px 的整数`;if(n%l.step)return `${label} ${n} px 不符合要求，需为 ${l.step} 的倍数`;}return d.width*d.height>l.max_pixels?`总像素 ${(d.width*d.height).toLocaleString()} 超过本机上限 ${l.max_pixels.toLocaleString()}，请减小宽高或选择推荐尺寸。`:'';}
  function updateSizeFeedback(card){const el=document.querySelector(`[data-card="${card.id}"]`),error=checkSize(card),hint=el?.querySelector('.size-error');if(hint){hint.textContent=error;hint.hidden=!error;}for(const key of ['width','height'])el?.querySelector(`[data-field="${key}"]`)?.setAttribute('aria-invalid',String(!!error));updateGenerationSummary(card);return error;}
  function cardPorts(){return '<button class="card-port port-input" data-port="input" aria-label="输入连接点，接收其他卡片素材" title="左侧输入：从其他卡片右侧拖线到这里"></button><button class="card-port port-output" data-port="output" aria-label="输出连接点，拖向另一张卡片左侧" title="右侧输出：拖向另一张卡片左侧"></button>';}
  function portPoint(card,side){return {x:side==='output'?card.x+card.w+15:card.x-15,y:card.y+card.h/2};}
  function wirePath(a,b){const bend=Math.max(70,Math.abs(b.x-a.x)*.45);return `M ${a.x} ${a.y} C ${a.x+bend} ${a.y}, ${b.x-bend} ${b.y}, ${b.x} ${b.y}`;}
  function renderConnections(){
    const group=$('.connection-paths');if(!group||!state.project)return;
    let html=connections().map(edge=>{const a=cardById(edge.source),b=cardById(edge.target);return a&&b?`<path class="connection-wire" d="${wirePath(portPoint(a,'output'),portPoint(b,'input'))}" marker-end="url(#connection-arrow)"/><path class="connection-hit" data-edge="${edge.id}" d="${wirePath(portPoint(a,'output'),portPoint(b,'input'))}"><title>双击断开连接</title></path>`:'';}).join('');
    if(wireDrag){const card=cardById(wireDrag.id);if(card){const fixed=portPoint(card,wireDrag.side);html+=`<path class="connection-wire draft-wire" d="${wireDrag.side==='output'?wirePath(fixed,wireDrag):wirePath(wireDrag,fixed)}"/>`;}}
    group.innerHTML=html;
  }
  function connectCards(source,target){
    if(source===target){tell('不能连接卡片自身');return;}
    if(connections().some(e=>e.source===source&&e.target===target)){tell('这两张卡片已经连接');return;}
    if(connections().length>=1000){tell('当前画布最多 1000 条连接线');return;}
    connections().push({id:uid(),source,target});renderConnections();renderLibraries();changed();tell('已连接，可在下游卡片的引入素材库中使用素材');
  }
  function disconnect(id){state.project.body.canvas.connections=connections().filter(e=>e.id!==id);renderConnections();renderLibraries();changed();}
  function upstreamMaterials(card){
    const materials=[],seen=new Set();
    for(const edge of connections().filter(e=>e.target===card.id)){
      const source=cardById(edge.source);if(!source)continue;
      if(source.type==='chat'){
        for(const a of window.directorComments.outputs(source.chat_id)){const key='comment:'+a.key;if(seen.has(key))continue;seen.add(key);materials.push({key,asset:a.source==='asset'?a.id:null,storage:a.source==='cloud'||a.source==='url'?'cloud':undefined,url:a.url,name:cardName(source)+' · '+a.commentLabel+' · '+a.name,mime:a.mime,review:a.review,reviewAttachment:a,commentText:a.commentText,attachment:a});}
      }else if(source.type==='asset'){
        const key='asset:'+source.asset_id;if(seen.has(key))continue;seen.add(key);
        materials.push({attachment:{source:source.storage==='cloud'?'cloud':'asset',id:source.asset_id,url:source.storage==='cloud'?source.url:'/api/assets/'+source.asset_id,mime:source.mime,name:cardName(source)},key,asset:source.storage==='cloud'?null:source.asset_id,storage:source.storage,copySource:source.storage==='cloud'?'/api/storage/uploads/'+source.asset_id+'/image':'',url:source.storage==='cloud'?source.url:'/api/assets/'+source.asset_id,name:cardName(source),mime:source.mime});
      }else{
        for(const job of state.history.filter(h=>h.body.card_id===source.id&&h.body.status==='completed'))for(const [index,output] of job.body.outputs.entries()){
          const key=job.block_id+':'+index;if(seen.has(key))continue;seen.add(key);
          materials.push({attachment:{source:'output',id:job.block_id,index,url:outputUrl(job,index),mime:output.mime||(job.body.type==='image'?'image/png':'video/mp4'),name:job.body.model},key,storage:output.remote_url?'cloud':undefined,url:output.remote_url||`/api/outputs/${job.block_id}/${index}`,name:cardName(source)+' · '+date(job.createtime)+' · 结果 '+(index+1),mime:output.mime||(job.body.type==='image'?'image/png':'video/mp4')});
        }
      }
    }
    return card.type==='chat'?materials.filter(m=>/^(image|video)\//.test(m.mime)):materials;
  }
  function renderLibrary(card){
    if(card.type==='chat')window.directorComments.refreshReferences(card.chat_id);
    const library=document.querySelector(`[data-card="${card.id}"] .imported-library`);if(!library)return;
    const incoming=connections().filter(e=>e.target===card.id),materials=upstreamMaterials(card);
    const html=`<summary>引入素材库 · ${materials.length}</summary><div class="upstream-links">${incoming.map(e=>`<span>${esc(cardById(e.source)?.name||e.source.slice(0,6))}<button class="quiet" data-disconnect="${e.id}" title="断开此来源">×</button></span>`).join('')}</div>${materials.length?`<div class="imported-items">${materials.map(m=>`<div class="imported-item">${m.reviewAttachment?window.directorReview.media(m.reviewAttachment):m.mime?.startsWith('image/')?`<img src="${m.url}" data-preview-copy="${esc(m.copySource||'')}" data-preview="${m.url}" data-preview-title="${esc(m.name)}" alt="${esc(m.name)}" tabindex="0" role="button" loading="lazy">`:m.mime?.startsWith('video/')?`<video src="${m.url}" controls preload="metadata"></video>`:`<audio src="${m.url}" controls preload="metadata"></audio>`}<small>${esc(m.name)}</small>${m.commentText?`<p class="imported-comment-text">${esc(m.commentText)}</p>`:''}${card.type==='chat'?`<button class="quiet" data-use-material="${m.key}">引用并评论</button>`:card.type!=='asset'?`<button class="quiet" data-use-material="${m.key}" ${(acceptsReference(card,m.mime)&&(m.storage!=='cloud'||state.models.find(model=>model.id===card.model)?.provider==='service-inference'))?'':'disabled'}>${(acceptsReference(card,m.mime)&&(m.storage!=='cloud'||state.models.find(model=>model.id===card.model)?.provider==='service-inference'))?'用作参考素材':(state.models.find(model=>model.id===card.model)?.provider==='service-inference'?'云端参考请填写公网 URL':'当前模型不支持此类输入')}</button>`:''}</div>`).join('')}</div>`:`<p>${incoming.length?'等待上游卡片生成素材。':'从其他卡片右侧拖线到本卡片左侧，引入素材。'}</p>`}`;
    if(library._markup!==html){library.innerHTML=html;library._markup=html;}
  }
  function renderLibraries(){if(state.project)for(const card of cards())renderLibrary(card);}
  async function useMaterial(card,key){
    if(importing)return;
    const material=upstreamMaterials(card).find(m=>m.key===key);if(!material)return;
    if(card.type==='chat'){window.directorComments.addAttachment(card.chat_id,material.attachment);return;}
    if(!acceptsReference(card,material.mime))return;
    const model=state.models.find(m=>m.id===card.model);
    if(model?.provider==='service-inference'){
      const kind=material.mime.split('/')[0];
      const previousMode=card.mode;
      const aliyun=model.native_api==='aliyun-video';
      const keepEdit=model.h3_regeneration||(model.type==='audio'&&((card.mode==='edit'&&kind==='audio')||(card.mode==='series'&&kind==='video')))||card.mode==='edit'&&(model.native_api==='kling'||model.video_api==='wan'&&kind==='video'||aliyun&&!model.aliyun_all_in_one||aliyun&&kind==='video');
      const keepFrame=(usesCloudFrames(model)||aliyun)&&card.mode==='image'&&kind==='image';
      card.mode=keepEdit||keepFrame?card.mode:aliyun&&model.modes.includes('edit')&&!model.modes.includes('reference')?'edit':model.type==='image'?'image':model.modes.includes('reference')?'reference':'image';
      const field=kind==='video'?'video_urls':kind==='audio'?'audio_urls':usesCloudFrames(model)&&model.type==='video'&&card.mode==='image'?'first_frame':'image_urls';
      if(material.storage==='cloud'){
        const d=draft(card);
        const single=field==='first_frame'||(model.type==='audio'&&card.mode!=='reference')||(!model.h3_regeneration&&card.mode==='edit'&&field==='video_urls');
        const urls=referenceUrls(d,field);
        const error=single||urls.includes(material.url)?'':cloudReferenceCountError(model,card.mode,d,field,1);
        if(error){card.mode=previousMode;tell(error);return;}
        d[field]=single?material.url:[...new Set([...urls,material.url])].join('\n');renderCard(card);changed();tell('已使用云存储 URL 作为参考素材');return;
      }
      draft(card);renderCard(card);changed();
      try{const response=await fetch(material.url);if(!response.ok)throw Error('无法读取上游素材');const blob=await response.blob();
        await addCloudReferences(card,field,[new File([blob],'upstream'+(kind==='video'?'.mp4':kind==='audio'?'.wav':'.png'),{type:material.mime})]);
      }catch(e){tell(e.message);}return;
    }
    if(!model?.modes.some(m=>m==='image'||m==='reference')){tell('当前模型不支持图片输入');return;}
    const project=state.project;
    card.mode=model.type==='image'?'image':model.modes.includes('reference')?'reference':'image';const d=draft(card),limit=referenceLimit(card);
    if(material.asset&&d.refs.includes(material.asset)){tell('这个素材已经在输入列表中');renderCard(card);changed();return;}
    if(d.refs.length>=limit){tell(`当前模式最多 ${limit} 项参考素材，请先移除已有输入`);renderCard(card);changed();return;}
    importing=true;
    try{
      checkRefCount(card,d,material.mime);
      let id=material.asset;
      if(!id){tell('正在载入上游生成素材…');const response=await fetch(material.url);if(!response.ok)throw Error('无法读取上游结果，请确认 ComfyUI 正在运行');const blob=await response.blob();const asset=await uploadMedia(new File([blob],material.mime.startsWith('video/')?'upstream.mp4':'upstream.png',{type:material.mime}));id=asset.id;rememberRef(d,asset);}
      if(state.project!==project||!cardById(card.id))return;
      if(material.asset)rememberRef(d,{id,mime:material.mime,name:material.name});
      d.refs.push(id);renderCard(card);changed();tell('已添加到参考素材；点击生成即可使用');
    }catch(error){tell(error.message);if(state.project===project){renderCard(card);changed();}}
    finally{importing=false;}
  }
  const sourceForModel = model => model.provider === 'service-inference' ? 'cloud' : 'local';
  function generationSource(card) {
    if (window.directorCloud || card.type === 'audio') return 'cloud';
    if (card.model_source === 'cloud' || card.model_source === 'local') return card.model_source;
    const savedModel = card.model || card.drafts?.[card.mode]?.model;
    return savedModel?.startsWith('si:') ? 'cloud' : 'local';
  }
  function availableCardModel(card) {
    return state.models.find(model => model.id === card.model && sourceForModel(model) === generationSource(card));
  }
  function sourceOptions(source) {
    return `<option value="local" ${source==='local'?'selected':''}>本地显卡</option><option value="cloud" ${source==='cloud'?'selected':''}>云端 Inference</option>`;
  }
  function cardCredentials(card) {
    const all=state.inferenceCredentials||{keys:[]};
    const keys=(all.keys||[]).filter(p=>(all.enabled_key_ids||[]).includes(p.id));
    if(!card.credential_id&&keys.length){
      const supports=p=>state.models.some(m=>m.type===card.type&&m.provider==='service-inference'&&(m.credential_ids||[]).includes(p.id));
      const active=keys.find(p=>p.id===all.active_key_id);
      const preferred=card.model||card.drafts?.[card.mode]?.model;
      const matching=keys.find(p=>state.models.some(m=>m.id===preferred&&(m.credential_ids||[]).includes(p.id)));
      card.credential_id=(active&&supports(active)?active:matching||keys.find(supports)||active||keys[0])?.id||'';
    }
    return {...all,keys};
  }
  function paintGenerationFeedback(cardId) {
    const attempt = generationFeedback.get(cardId);
    const el = $(`#canvas-world [data-card="${cardId}"]`);
    const feedback = el?.querySelector('.card-feedback');
    if (!attempt || !feedback) return;
    feedback.textContent = attempt.message;
    feedback.classList.toggle('generation-error', attempt.failed);
    for (const button of el.querySelectorAll('.generate, [data-finish-draft]')) {
      if (attempt.pending && !button.hasAttribute('data-generation-pending')) {
        button.dataset.generationPending = button.disabled ? 'disabled' : 'enabled';
        button.disabled = true;
      } else if (!attempt.pending && button.hasAttribute('data-generation-pending')) {
        button.disabled = button.dataset.generationPending === 'disabled' || !!button.closest('[data-draft-expired]');
        delete button.dataset.generationPending;
      }
    }
  }
  function renderCard(card) {
    const el = document.querySelector(`[data-card="${card.id}"]`); if (!el) return;
    position(card,el);
    if(card.type==='chat'){
      window.directorComments.mount(el,card,{request,changed,save,projectId:state.project.block_id,ownerId:state.user.user_id,materials:()=>commentMaterials(card),materialsChanged:()=>{if(state.project?.block_id===el._commentProject)renderLibraries();}});
      el._commentProject=state.project.block_id;el.insertAdjacentHTML('beforeend',cardPorts());renderLibrary(card);
      return;
    }
    if(card.type==='asset'){
      const url=esc(card.storage==='cloud'?card.url:'/api/assets/'+card.asset_id);
      const media=card.mime?.startsWith('image/')?`<img src="${url}" data-preview-copy="${card.storage==='cloud'?'/api/storage/uploads/'+card.asset_id+'/image':''}" data-preview="${url}" data-preview-title="${esc(card.name)}" data-chat-drag="canvas:${esc(card.id)}" role="button" tabindex="0" alt="${esc(card.name)}">`:card.mime?.startsWith('video/')?videoMedia(url):`<div class="audio-art">♫</div><audio src="${url}" controls preload="metadata"></audio>`;
      el.classList.add('asset-card');
      el.innerHTML=`<header class="card-heading"><span class="card-grip">⠿</span><strong title="${esc(cardName(card))}">${esc(cardName(card))}</strong><button class="quiet rename-card" title="重命名卡片" aria-label="重命名卡片">✎</button><button class="quiet remove-card" title="移除素材卡片">✕</button></header><div class="asset-content">${materialHandle('canvas:'+card.id)}${media}<small>${card.storage==='cloud'?'云存储 · ':''}${esc(card.mime)} · ${((card.size||0)/1024/1024).toFixed(2)} MB</small>${card.storage==='cloud'?mediaSource(card.url):'<small>本机素材，无公网源地址</small>'}<p class="media-error" hidden>浏览器无法播放此文件，请检查编码格式。</p></div>${['n','s','e','w','ne','nw','se','sw'].map(dir=>`<div class="resize-handle resize-${dir}" data-resize="${dir}"></div>`).join('')}`;
      el.insertAdjacentHTML('beforeend',cardPorts());el.querySelector('.asset-content').insertAdjacentHTML('beforeend','<details class="imported-library" open></details>');renderLibrary(card);
      return;
    }
    const source = generationSource(card);
    const preferred = card.model || card.drafts?.[card.mode]?.model;
    const credentials = source === 'cloud' ? cardCredentials(card) : null;
    const available = state.models.filter(model => model.type === card.type && sourceForModel(model) === source)
      .map(model => source === 'cloud' ? {...model, available: (model.credential_ids || []).includes(card.credential_id)} : model)
      .filter(model => model.available !== false || model.id === preferred);
    const selectedId = preferred || (source === 'local' ? draft(card).model : '');
    const model = available.find(model => model.id === selectedId) || (!preferred ? available[0] : null);
    if(model) {
      card.model = model.id;
      if(!model.modes.includes(card.mode) && model.modes.length) {
        card.mode = model.modes[0];
        changed();
      }
    }
    const d = model ? draft(card) : null, unsupported = model?.available===false||!model?.modes.includes(card.mode);
    const tabLabels = card.type === 'image' ? ['文生图','图生图','参考图'] : ['文生视频','图生视频','多元素参考'];
    el.innerHTML = `<header class="card-heading"><span class="card-grip">⠿</span><strong title="${esc(cardName(card))}">${esc(cardName(card))}</strong><button class="quiet rename-card" title="重命名卡片" aria-label="重命名卡片">✎</button><small>${card.id.slice(0,6).toUpperCase()}</small><button class="quiet remove-card" title="移除卡片">✕</button></header><div class="card-progress"></div><div class="card-content"><section class="card-results"></section><details class="imported-library" open></details>${!window.directorCloud&&card.type!=='audio'?`<label class="model-picker">生成方式<select data-model-source>${sourceOptions(source)}</select></label>`:''}${credentials?`<label class="model-picker">生成 AK<select data-credential><option value="">请选择生成 AK</option>${credentials.keys.map(p=>`<option value="${esc(p.id)}" ${p.id===card.credential_id?'selected':''}>${esc(p.name)}</option>`).join('')}${card.credential_id&&!credentials.keys.some(p=>p.id===card.credential_id)?'<option selected disabled>原 AK 在当前账号不可用，请重新选择</option>':''}</select></label>`:''}<label class="model-picker">${window.directorCloud?'云端模型':'模型'}<select data-field="model" ${available.length?'':'disabled'}>${!model?`<option value="" selected disabled>${available.length?'请选择模型':source==='cloud'?'暂无可用云端模型，请检查生成 AK':'暂无可用本地模型'}</option>`:''}${available.map(m=>`<option value="${m.id}" ${m.available===false?'disabled':''} ${m.id===model?.id?'selected':''}>${esc(m.name)}${m.available===false?'（所选 AK 不可用）':''}</option>`).join('')}</select></label><div class="generation-tabs" role="tablist">${['text','image','reference','edit','series'].map((m,i)=>model?.modes.includes(m)?`<button role="tab" aria-selected="${m===card.mode}" data-mode="${m}">${model?.mode_labels?.[m]|| (model?.type==='image'&&model?.provider==='service-inference'?({text:'文生图',image:'图片编辑',reference:'多图融合',edit:'交互编辑',series:'组图生成'}[m]):tabLabels[i])}</button>`:'').join('')}</div><div class="generation-settings">${model?`${model?.note?`<p class="mode-note">${esc(model.note)}</p>`:''}<label>提示词<textarea data-field="prompt" rows="3" placeholder="描述画面、镜头、光线与情绪…">${esc(d.prompt)}</textarea></label>${d.model==='z-image'?`<label>反向提示词<textarea data-field="negative_prompt" rows="2" placeholder="希望避免的内容…">${esc(d.negative_prompt)}</textarea></label>`:''}${card.mode!=='text' ? `<div class="ref-zone" tabindex="0"><span>${card.mode==='reference'?'参考素材（按类型编号）':card.type==='video'?(referenceLimit(card)>1?'首帧 / 尾帧（可选）':'首帧图片'):'输入图片'}</span><button class="quiet choose-ref">＋ 添加${model?.ref_types?'素材':'图片'} · 拖入 / 粘贴</button><input hidden class="ref-upload" type="file" accept="${model?.ref_types?'image/png,image/jpeg,image/webp,video/mp4,video/webm,audio/*':'image/png,image/jpeg,image/webp'}" ${card.type==='video'||card.mode==='reference'?'multiple':''}></div><div class="ref-list">${d.refs.map((r,i)=>`<div>${refKind(d,r)==='image'?`<button type="button" class="local-reference-mention" data-ref-mention="${esc(localReferenceToken(d,i))}" title="插入 ${esc(localReferenceToken(d,i))}">${refPreview(d,r)}</button>`:refPreview(d,r)}<button class="quiet" data-remove-ref="${i}" title="移除参考素材">✕</button><small>${referenceLabel(card,i)}</small><button type="button" class="quiet reference-token" data-ref-mention="${esc(localReferenceToken(d,i))}">${esc(localReferenceToken(d,i))}</button></div>`).join('')}</div>`:''}${sizeHelp(card,model)}${h3Options(card)}${model?.supports_turbo?`<label class="cloud-checkbox"><input data-field="turbo_mode" type="checkbox" ${d.turbo_mode?'checked':''}>Turbo 加速 · 4 步</label><p class="mode-note">更快预览，细节、动作和声音效果可能有变化；关闭后恢复标准步数。</p>`:''}<div class="parameter-grid"><label>宽度<input data-field="width" type="number" min="256" max="1536" step="${model?.dimension_step || (card.type==='image'?16:32)}" value="${d.width}"></label><label>高度<input data-field="height" type="number" min="256" max="1536" step="${model?.dimension_step || (card.type==='image'?16:32)}" value="${d.height}"></label><label>步数<input data-field="steps" type="number" min="1" max="${d.model==='z-image'?60:40}" value="${d.steps}" ${model?.fixed_steps||(model?.supports_turbo&&d.turbo_mode)?'readonly':''}></label>${d.model==='z-image'?`<label>CFG / 提示词引导<input data-field="cfg" type="number" min="1" max="20" step="0.5" value="${d.cfg}"></label>`:''}${card.type==='video'?`<label>时长 / 秒<input data-field="duration" type="number" min="1" max="15" step="1" value="${d.duration}"></label>`:(d.model||'').startsWith('qwen-image-2.1')?'':`<label>重绘强度<input data-field="denoise" type="number" min="0.01" max="1" step="0.05" value="${d.denoise}" ${card.mode==='text'?'disabled':''}></label>`}</div><label>种子 <small>−1 为随机</small><input data-field="seed" type="number" min="-1" max="9007199254740991" value="${d.seed}"></label><button class="generate" ${unsupported?'disabled':''}>${unsupported?'当前模式暂不可生成':'生成'+(card.type==='image'?'图片':'视频')+' ↗'}</button><p class="card-feedback" role="status"></p>`:'<button class="generate" disabled>请选择生成模型</button><p class="card-feedback" role="status"></p>'}</div></div>${['n','s','e','w','ne','nw','se','sw'].map(dir=>`<div class="resize-handle resize-${dir}" data-resize="${dir}"></div>`).join('')}`;
    el.insertAdjacentHTML('beforeend',cardPorts());
    if(model?.provider==='service-inference')el.querySelector('.generation-settings').innerHTML=cloudFields(card,model,d);
    arrangeGenerationCard(card, el, model);
    renderResults(card);renderLibrary(card);if(model)updateSizeFeedback(card);
    paintGenerationFeedback(card.id);
  }
  function arrangeGenerationCard(card,el,model){
    el.classList.add('generation-workbench');
    const preview=el.querySelector('.card-content'),settings=el.querySelector('.generation-settings');
    const workspace=document.createElement('div');workspace.className='generation-workspace';
    preview.before(workspace);workspace.append(preview);
    preview.classList.add('generation-preview');preview.setAttribute('aria-label','生成结果与素材');
    const editor=document.createElement('section');editor.className='generation-editor';editor.setAttribute('aria-label','提示词与生成参数');
    workspace.append(editor);
    for(const child of [...preview.children])if(!child.matches('.card-results,.imported-library'))editor.append(child);
    const models=document.createElement('div');models.className='generation-models';editor.prepend(models);
    editor.querySelectorAll(':scope > .model-picker').forEach(label=>models.append(label));
    const notes=document.createElement('details');notes.className='generation-notes';notes.innerHTML='<summary>模型与生成说明</summary>';
    settings.querySelectorAll(':scope > .mode-note').forEach(note=>notes.append(note));
    if(notes.children.length>1)settings.append(notes);
    const parameters=settings.querySelector('.parameter-grid');
    const prompt=settings.querySelector('[data-field="prompt"]')?.closest('label');
    const mentions=settings.querySelector('.reference-mentions');
    if(parameters&&prompt)(mentions||prompt).after(parameters);
    const footer=document.createElement('div');footer.className='generation-submit';
    if(model)footer.innerHTML='<button type="button" class="quiet generation-size-link" data-edit-dimensions title="查看并调整输出参数"><span class="generation-size-summary"></span><small>'+(card.type==='audio'?'调整格式':'调整尺寸')+' ↗</small></button>';
    footer.append(settings.querySelector('.generate'),settings.querySelector('.card-feedback'));
    workspace.after(footer);
    const toggle=document.createElement('button');toggle.type='button';toggle.className='quiet card-layout-toggle';toggle.dataset.cardLayout='';
    el.querySelector('.card-heading .remove-card').before(toggle);
    position(card,el);
  }
  function updateGenerationSummary(card){
    const el=document.querySelector(`[data-card="${card.id}"]`),output=el?.querySelector('.generation-size-summary');if(!output)return;
    const d=draft(card),model=state.models.find(m=>m.id===card.model);
    const kling=model?.native_api==='kling',edit=kling&&card.mode==='edit';
    if(card.type==='audio'){
      output.textContent=String(d.output_format).toUpperCase()+' · '+d.sample_rate+' Hz';
      return;
    }
    if(model?.output_type==='text'){output.textContent='提示词增强 · 文字结果';return;}
    const ratio=model?.kling_motion||model?.h3_regeneration||((kling||model?.video_api==='h3')&&['image','edit'].includes(card.mode))?'跟随素材':d.ratio;
    const size=model?.provider==='service-inference'?(card.type==='video'?`${d.draft ? '480p 样片' : d.resolution} · ${ratio}`:d.size):`${d.width} × ${d.height} px`;
    output.textContent=size+(card.type==='video'?(edit||d.duration===-1?' · 自动时长':` · ${d.duration} 秒`):'');
    el.querySelector('.generation-size-link').classList.toggle('size-invalid',!!checkSize(card));
  }
  function parameterSummary(body){const p=body.params;if(body.type==='audio')return (p.output_format||'mp3')+' · '+(p.sample_rate||44100)+' Hz';if(body.enhanced_prompt)return '提示词增强';if(body.provider==='service-inference')return body.type==='image'?`分辨率 ${p.size}`:`${p.draft ? '样片 · ' : body.draft_job_id ? '样片转成片 · ' : ''}${p.resolution} · ${p.ratio} · ${p.duration===-1?'自动时长':p.duration+' 秒'}`;return `${p.width} × ${p.height} · ${p.steps} 步${body.model==='minimax-h3-ref2va'?(p.turbo_mode?' · Turbo':' · 标准'):body.model==='minimax-h3-fast'?' · FastH3':body.model==='minimax-h3'?(p.h3_sampling==='standard'?' · 标准':' · Turbo'):''}${p.h3_two_stage?' · 潜空间双采 '+(p.h3_first_scale||.5)*100+'% / 精修 '+(p.h3_refine_steps||3)+' 步':''}${p.h3_sol?' · Sol-Attn':''}${p.h3_sage?' · Sage':''}${p.h3_upscale>1?' · RTX '+p.h3_upscale+'× → '+p.width*p.h3_upscale+' × '+p.height*p.h3_upscale:''} · seed ${p.seed}`;}
  function cloudFields(card,model,d){
    const videoOption = (key, label) => `<label class="video-generation-option"><input data-field="${key}" type="checkbox" ${d[key]?'checked':''}>${label}</label>`;
    const select=(key,label,values,labels={})=>`<label>${label}<select data-field="${key}">${values.map(v=>`<option value="${v}" ${d[key]===v?'selected':''}>${labels[v]??(key==='resolution'&&v==='4k'?'4K':v)}</option>`).join('')}</select></label>`;
    const wan=model.video_api==='wan',wanEdit=wan&&card.mode==='edit',kling=model.native_api==='kling';
    const klingEdit=kling&&card.mode==='edit';
    const aliyun=model.native_api==='aliyun-video',aliyunEdit=aliyun&&card.mode==='edit';
    const happywan=model.aliyun_all_in_one;
    const refs=(key,label,rows=2)=>{
      const accept=key==='video_urls'?((aliyun||wan||kling||model.video_api==='h3'||model.type==='audio'||model.remote_model==='minimax-h3')?'video/mp4,video/quicktime':'video/mp4,video/webm'):key==='audio_urls'?((aliyun||wan||model.video_api==='h3'||model.type==='audio'||model.remote_model==='minimax-h3')?'.mp3,.wav':'audio/*'):'image/png,image/jpeg,image/webp';
      return `<div class="cloud-ref-zone" data-cloud-field="${key}"><label>${label}<textarea data-field="${key}" rows="${rows}" placeholder="https://…">${esc(d[key]||'')}</textarea></label><button type="button" class="quiet" data-cloud-upload="${key}" data-cloud-accept="${accept}" ${rows>1?'data-cloud-multiple':''}>＋ 选择文件直传 · 拖入 / 粘贴</button>${cloudRetries.get(card.id+':'+key)?.model===card.model&&cloudRetries.get(card.id+':'+key)?.mode===card.mode?`<button class="quiet" data-cloud-retry="${key}">重试上次直传 / 确认</button>`:''}</div>`;
    };
    let html=`${model.available===false?'<p class="mode-note">当前 Key 的模型列表不包含此模型，请在设置中切换 Key 或重新选择模型。</p>':''}<p class="mode-note">${esc(model.note)}</p><label>提示词<textarea data-field="prompt" rows="3" placeholder="描述画面、镜头、光线与情绪…">${esc(d.prompt)}</textarea></label>`;
    if(model.type==='audio'){
      if(card.mode==='series')html='<p class="mode-note">'+esc(model.note)+'</p>';
      else html=html.replace('描述画面、镜头、光线与情绪…',card.mode==='edit'?'描述需要分离的人声、音乐和音效…':'写出要朗读的台词，并说明音色、语气与环境…');
      html+='<div class="parameter-grid">'+select('output_format','音频格式',model.output_formats)+select('sample_rate','采样率 / Hz',model.sample_rates);
      if(card.mode==='series')html+=select('target_language','翻配语言',model.target_languages,model.language_labels);
      html+=videoOption('watermark','音频水印')+'</div>';
      if(card.mode==='reference'){
        html+='<p class="reference-mention-help">可参考一张图，或一段视频与最多六段音频。图片需单独使用。</p>';
        html+=refs('image_urls','参考图片 URL',1)+refs('video_urls','参考视频 URL',1)+refs('audio_urls','参考音频 URL · 每行一段');
      }else if(card.mode==='edit')html+=refs('audio_urls','待分轨的音频 URL',1);
      else if(card.mode==='series')html+=refs('video_urls','待翻配的视频 URL',1);
      return html+'<button class="generate" '+(model.available===false?'disabled':'')+'>生成音频 ↗</button><p class="card-feedback" role="status"></p>';
    }
    if(card.mode!=='text'){
      const frames=model.type==='video'&&usesCloudFrames(model)&&card.mode==='image';
      const tail=aliyun?happywan:!kling||model.kling_last_frame;
      const videoReference=model.type==='video'&&(card.mode==='reference'||model.h3_regeneration);
      const referenceKeys=wanEdit||aliyunEdit&&happywan?['video_urls']:frames?['first_frame',...(tail?['last_frame']:[])]:['image_urls'];
      if(klingEdit||aliyunEdit&&!happywan||videoReference&&referenceTypeLimit(model,'video'))referenceKeys.push('video_urls');
      if(videoReference&&referenceTypeLimit(model,'audio'))referenceKeys.push('audio_urls');
      html+='<p class="reference-mention-help">选中提示词文字后点击素材替换为编号；也可在光标处插入。</p><div class="reference-mentions">'+referenceKeys.map(key=>`<div data-reference-field="${key}">${cloudReferenceMentions(d,key)}</div>`).join('')+'</div>';
      html+='<p class="mode-note">填写公网直链（每行一项），或选择文件直传到已配置的云存储。</p>';
      if(model.h3_regeneration)html+='<label>原生视频任务 ID（与原片素材二选一）<input data-field="source_task_id" maxlength="200" value="'+esc(d.source_task_id||'')+'"></label><p class="reference-mention-help">用素材重制时，视频第一行填 768P 原片，其余行填原参考视频。</p>';
      if(wanEdit)html+=refs('video_urls','原视频 URL',1)+'<p class="mode-note">在提示词里写明编辑或延长意图，提交时使用自适应画幅。</p>';
      else if(frames){
        if(happywan)html+='<p class="mode-note">请提供首帧、尾帧或两张图片。画幅随素材调整。</p>';
        html+=refs('first_frame','首帧图片 URL',1)+(tail?refs('last_frame',happywan?'尾帧图片 URL':'尾帧图片 URL（可选）',1):'');
      }else{
        if(aliyunEdit||klingEdit)html+=refs('video_urls','待编辑视频 URL',1);
        if(referenceKeys.includes('image_urls'))html+=refs('image_urls',`参考图片 URL · 最多 ${referenceTypeLimit(model,'image')} 张（依填写顺序编号）`);
        if(videoReference){
          if(referenceKeys.includes('video_urls'))html+=refs('video_urls',`参考视频 URL · 最多 ${referenceTypeLimit(model,'video')} 段`);
          if(referenceKeys.includes('audio_urls'))html+=refs('audio_urls',`参考音频 URL · 最多 ${referenceTypeLimit(model,'audio')} 段`);
          if(referenceKeys.length>1)html+=`<p class="mode-note">混合参考最多 ${model.ref_limit} 项</p>`;
        }
      }
    }
    if(model.type==='image'&&card.mode==='edit'&&model.image_api!=='openai')html+='<p class="mode-note">上传已圈选、涂鸦标记的图片，在提示词中说明编辑位置；也可填写 &lt;point&gt; 或 &lt;bbox&gt; 坐标标签。此处使用已有标记图，尚无内置画笔。</p>';
    if(model.remote_model==='minimax-h3'&&card.mode==='reference')html+=`<p class="mode-note">参考视频和音频各自总时长不超过15秒，单段2–15秒。音频限MP3/WAV、每个≤15MB，须搭配图片或视频。保留音色时请写明：&lt;Audio 1&gt;仅参考音色，不复用原台词。服务端负责校验远程素材。</p>`;
    if(!kling&&model.type==='image'&&card.mode==='reference')html+='<p class="mode-note">至少两张参考图，提示词按上传顺序使用「图1」「图2」描述融合关系。</p>';
    if(!kling&&model.type==='image'&&card.mode==='series')html+='<p class="mode-note">可不填参考图。模型根据提示词生成关联组图，实际张数可能少于上限；参考图 + 最多生成张数不能超过 15。</p>';
    html+='<div class="parameter-grid">';
    if(['gemini','minimax'].includes(model.image_api)){
      html+=select('size','图片分辨率',model.sizes)+select('ratio','画面比例',model.ratios);
      if(model.image_api==='minimax'){
        html+=select('output_format','输出格式',model.output_formats);
        html+='<label>生成张数<input data-field="n" type="number" min="1" max="10" step="1" value="'+esc(d.n)+'"></label>';
      }
    }
    else if(model.image_api==='grok'){
      html+=select('size','图片分辨率',model.sizes)+select('ratio','画面比例',model.ratios);
      if(model.qualities.length)html+=select('quality','画质',model.qualities);
      html+=`<label>生成张数<input data-field="n" type="number" min="1" max="10" step="1" value="${d.n}"></label>`;
    }
    else if(model.type==='image'){
      html+=select('size','图片分辨率',model.sizes)+select('output_format','输出格式',model.output_formats);
      if(model.optimize_modes?.includes('fast'))html+=select('optimize_mode','提示词优化',model.optimize_modes);
      if(card.mode==='series')html+=`<label>${kling?'组图张数':'最多生成张数'}<input data-field="max_images" type="number" min="${kling?2:1}" max="${kling?10:15}" step="1" value="${d.max_images}"></label>`;
      if(model.image_api==='openai')html+=select('quality','画质',model.qualities)+select('background','背景',['auto','opaque','transparent'])+`<label>生成张数<input data-field="n" type="number" min="1" max="10" step="1" value="${d.n}"></label><p class="mode-note">透明背景请选择 PNG 或 WebP。</p>`;
      else if(kling){
        html+=select('ratio','画面比例',model.ratios);
        if(card.mode!=='series')html+=`<label>生成张数<input data-field="n" type="number" min="1" max="9" step="1" value="${d.n}"></label>`;
      }
      else html+=`<label class="cloud-checkbox"><input data-field="watermark" type="checkbox" ${d.watermark?'checked':''}>AI 生成水印</label>`;
    }
    else if(model.kling_motion){
      html+=select('resolution','视频分辨率',model.resolutions)+select('character_orientation','人物朝向', ['video','image'],{image:'跟随图片 · 最多 10 秒',video:'跟随视频 · 最多 30 秒'});
    }
    else if(kling){
      if(model.draft_final_resolutions?.length)html+=videoOption('draft','样片模式 · 480p');
      html+=d.draft?'<label>视频分辨率<select data-field="resolution" disabled><option value="480p">480p</option></select></label>':select('resolution','视频分辨率',model.resolutions);
      if(['text','reference'].includes(card.mode)){
        html+=select('ratio','画面比例',availableRatios(model,card.mode));
      }
      if(!klingEdit){
        const durations=model.duration_options.length?model.duration_options:(model.kling_version==='o1'&&card.mode!=='reference'?[5,10]:[]);
        html+=durations.length?select('duration','时长 / 秒',durations):`<label>时长 / 秒<input data-field="duration" type="number" min="${model.min_duration}" max="${model.max_duration}" step="1" value="${d.duration}"></label>`;
      }
      if(model.kling_audio==='optional')html+=videoOption('generate_audio', '生成音频');
      if(model.kling_hdr)html+=`<label class="cloud-checkbox"><input data-field="kling_hdr" type="checkbox" ${d.kling_hdr?'checked':''} ${d.resolution==='720p'?'disabled':''}>HDR（1080p / 4K）</label>`;
    }
    else if(model.video_api==='h3'){
      html+=select('resolution',model.h3_regeneration?'重制分辨率':'视频分辨率',model.resolutions);
      if(!model.h3_regeneration){
        if(card.mode!=='image')html+=select('ratio','画面比例',availableRatios(model,card.mode));
        html+='<label>时长 / 秒<input data-field="duration" type="number" min="'+model.min_duration+'" max="'+model.max_duration+'" value="'+esc(d.duration)+'"></label>';
        if(model.prompt_expansion_modes)html+=select('prompt_expansion_mode','提示词扩展',model.prompt_expansion_modes,{balanced:'均衡',disabled:'关闭',quality:'质量优先'});
      }
    }
    else if(aliyun){
      html+=select('resolution','视频分辨率',model.resolutions);
      if(happywan&&aliyunEdit)html+=select('aliyun_task_type','操作',['edit','extend'],{edit:'编辑',extend:'延长'});
      if(!aliyunEdit&&card.mode!=='image')html+=select('ratio','画面比例',model.ratios);
      if(!aliyunEdit||happywan&&d.aliyun_task_type==='extend'){
        html+=`<label>时长 / 秒${happywan?'（-1 为智能时长）':''}<input data-field="duration" type="number" min="${happywan?-1:model.min_duration}" max="${model.max_duration}" step="1" value="${d.duration}"></label>`;
      }
      if(happywan)html+=videoOption('generate_audio', '生成音频');
    }
    else{
      const seedanceEdit=card.mode==='reference'&&model.remote_model.includes('-seedance-2-5-');
      if(seedanceEdit)html+='<p class="video-edit-note">编辑原视频时，添加一段 4–30 秒的视频，并选择 adaptive，提交时会沿用原画幅和时长。</p>';
      if (model.draft_final_resolutions?.length) {
        html+=`<div class="video-generation-options" role="group" aria-label="生成选项">
          ${videoOption('draft', '样片模式 · 480p')}
          ${videoOption('generate_audio', '生成音频')}
        </div>`;
      }
      html+=(d.draft ? '<label>视频分辨率<select data-field="resolution" disabled><option value="480p">480p</option></select></label>' : select('resolution','视频分辨率',model.resolutions))+(wanEdit?'':select('ratio','画面比例',['16:9','4:3','1:1','3:4','9:16','21:9',...((model.api_version==='v1'&&card.mode==='image')||wan||seedanceEdit?['adaptive']:[])]))+`<label>时长 / 秒${wan?'（-1 为智能时长）':''}<input data-field="duration" type="number" min="${wan?-1:(model.min_duration||4)}" max="${model.max_duration||15}" step="1" value="${d.duration}"></label>`;
      if (!model.draft_final_resolutions?.length && (model.api_version==='v2'||wan)) {
        html+=videoOption('generate_audio', '生成音频');
      }
      if(wan)html+=videoOption('wan_allowlist', '开白（需所选 AK 已获授权）');
    }
    const delivery=kling?'已受理的任务可在重启后继续查询。结果按提交时选定的位置归档。费用在 TokenMart 账单查看。':'图片请求完成前请保持应用开启。提交后由云端计费并处理。结果按提交时选择保存到本机或云存储；在线版保存到云存储。视频可在重启后继续查询。云端接口暂不支持取消任务。';
    return html+'</div><p class="mode-note">'+delivery+'</p><button class="generate" '+(model.available===false?'disabled':'')+'>生成'+(card.type==='image'?'图片':model.output_type==='text'?'增强提示词':d.draft?'样片':'视频')+' ↗</button><p class="card-feedback" role="status"></p>';
  }
  function videoFrameTools(url){
    return `<div class="video-frame-tools" data-frame-url="${esc(url)}" role="group" aria-label="视频提帧"><span class="frame-tools-caption">提帧</span><button class="quiet" data-extract-frame="last" title="提取视频最后一帧">最后一帧</button><span class="frame-tools-divider" aria-hidden="true"></span><div class="frame-time-group"><label class="frame-time-input"><input class="frame-seconds" type="number" min="0" step="0.1" value="0" aria-label="提取帧的秒数"><span>秒</span></label><button class="quiet" data-extract-frame="time" title="提取指定秒数的画面">按秒提取</button></div></div>`;
  }
  function videoMedia(url){
    return `<div class="video-preview"><video src="${esc(url)}" controls preload="metadata"></video></div>${videoFrameTools(url)}`;
  }
  async function extractFrame(source,button){
    if(importing)return;
    if(cards().length>=200){tell('当前画布最多 200 张卡片');return;}
    const project=state.project,bar=button.closest('.video-frame-tools');
    const last=button.dataset.extractFrame==='last',seconds=Number(bar.querySelector('.frame-seconds').value);
    if(!last&&(!Number.isFinite(seconds)||seconds<0||bar.querySelector('.frame-seconds').value==='')){tell('请输入有效的非负秒数');return;}
    importing=true;button.disabled=true;tell('正在读取视频帧…');
    const video=document.createElement('video');video.crossOrigin='anonymous';video.muted=true;video.preload='auto';
    const wait=(event,action)=>new Promise((resolve,reject)=>{
      const done=error=>{clearTimeout(timer);video.removeEventListener(event,ok);video.removeEventListener('error',fail);error?reject(error):resolve();};
      const ok=()=>done(),fail=()=>done(Error('视频无法读取：请检查云存储是否允许当前网站跨域读取，以及视频格式是否支持。'));
      const timer=setTimeout(()=>done(Error('读取视频帧超时，请重试')),30000);
      video.addEventListener(event,ok,{once:true});video.addEventListener('error',fail,{once:true});try{action?.();}catch(error){done(error);}
    });
    try{
      await wait('loadedmetadata',()=>{video.src=bar.dataset.frameUrl;video.load();});
      if(!Number.isFinite(video.duration)||video.duration<=0)throw Error('无法确定视频时长');
      if(!last&&seconds>video.duration)throw Error(`秒数不能超过视频时长 ${video.duration.toFixed(3)} 秒`);
      const target=Math.min(last?video.duration:seconds,Math.max(0,video.duration-0.001));
      if(target!==video.currentTime)await wait('seeked',()=>{video.currentTime=target;});
      if(video.readyState<2)await wait('loadeddata');
      if(!video.videoWidth||!video.videoHeight)throw Error('视频没有可提取的画面');
      const canvas=document.createElement('canvas');canvas.width=video.videoWidth;canvas.height=video.videoHeight;canvas.getContext('2d').drawImage(video,0,0);
      const blob=await new Promise((resolve,reject)=>canvas.toBlob(b=>b?resolve(b):reject(Error('图片编码失败')),'image/png'));
      const asset=await uploadMedia(new File([blob],`frame-${last?'last':seconds+'s'}.png`,{type:'image/png'}));
      if(state.project!==project)throw Error('项目已切换，已停止添加帧');
      const card={id:uid(),type:'asset',mode:'media',asset_id:asset.id,name:asset.name,mime:asset.mime,size:asset.size,x:Math.max(...cards().map(c=>c.x+c.w))+80,y:source.y,w:420,h:360};
      cards().push(card);renderCanvas();const v=project.body.canvas.viewport;v.x=40-card.x*v.zoom;v.y=40-card.y*v.zoom;moveViewport();changed();await save();tell('已提取为图片素材卡片，可连线用于下一次生成');
    }catch(error){tell(error.name==='SecurityError'?'云存储未允许跨域提帧，请为视频域名配置当前网站的跨域读取权限。':error.message);}
    finally{video.pause();video.removeAttribute('src');video.load();importing=false;button.disabled=false;}
  }
  function publicMediaUrl(value){
    try{const url=new URL(value);return ['http:','https:'].includes(url.protocol)&&!url.username&&!url.password?url.href:'';}catch{return '';}
  }
  function outputUrl(row,index=0){
    return publicMediaUrl(row.body.outputs[index]?.remote_url)||`/api/outputs/${row.block_id}/${index}`;
  }
  function mediaSource(url,label='源地址'){
    const source=publicMediaUrl(url);if(!source)return '';
    return `<div class="media-source"><span>${esc(label)}</span><a href="${esc(source)}" target="_blank" rel="noopener noreferrer" title="${esc(source)}">${esc(source)}</a><button class="quiet" data-copy-source="${esc(source)}">复制地址</button></div>`;
  }
  const transferRequests = new Set();
  function transferLabel(body){
    if(body?.provider!=='service-inference'||body.type!=='video'||body.outputs?.length)return '';
    if(body.status==='failed'&&body.transfer_status==='failed')return '转存失败';
    if(body.status==='running'&&body.transfer_status==='retrying')return '重新转存中';
    if(body.status==='running'&&body.remote_status==='waiting_for_cdn'&&!body.error)return '等待转存';
    return '';
  }
  function transferSources(body){
    const sources=body.pending_outputs?.length?body.pending_outputs:body.source_outputs;
    return Array.isArray(sources)?sources.map(item=>publicMediaUrl(typeof item==='string'?item:item?.url)):[];
  }
  function canRetryTransfer(row){
    const b=row.body,project=state.project,urls=transferSources(b);
    return !!(project&&!window.directorPublicShare&&(!project.permission||['owner','admin','editor'].includes(project.permission.role))
      &&(!b.project_id||b.project_id===project.block_id)&&/^[a-f0-9]{32}$/.test(row.block_id)
      &&transferLabel(b)&&b.transfer_status==='failed'&&!b.imported&&b.output_storage==='cloud'
      &&b.storage_profile_id&&b.storage_profile_fingerprint&&urls.length&&urls.length<=15&&urls.every(Boolean));
  }
  function transferNotice(row,showAddress=false){
    const b=row.body,label=transferLabel(b);
    if(!label)return '';
    const urls=transferSources(b).filter(Boolean),retry=canRetryTransfer(row),busy=transferRequests.has(row.block_id);
    const failed=b.transfer_status==='failed';
    const waiting=b.remote_status==='waiting_for_cdn'&&!failed;
    const message=waiting?'视频生成后会预留 30 秒让 CDN 同步，随后自动转存到云存储。'
      : b.error||(failed?'自动转存已停止。':'正在将原视频保存到云存储。');
    const links=urls.map((url,index)=>showAddress?mediaSource(url,`结果 ${index+1} · 打开 / 下载`):
      `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">手动下载结果 ${index+1}</a>`).join('');
    return `<section class="transfer-notice" data-state="${waiting?'waiting':failed?'failed':'retrying'}">
      <strong>视频已生成，${label}</strong><p>${esc(message)}</p>
      ${retry?`<div class="transfer-actions"><button type="button" data-retry-transfer="${esc(row.block_id)}" ${busy?'disabled':''}>${busy?'提交中…':'再存一次'}</button><span>只重试转存到原云存储，不会重新生成。</span></div><p role="status" class="transfer-message"></p>`:''}
      ${urls.length?`<p>原始链接可能过期，请及时下载。${b.source_received_at?' 收到时间：'+esc(date(b.source_received_at)):''}</p>${links}`:''}
    </section>`;
  }
  function setTransferBusy(id,busy,message=''){
    for(const button of document.querySelectorAll(`[data-retry-transfer="${id}"]`)){
      button.disabled=busy;
      button.textContent=busy?'提交中…':'再存一次';
      button.closest('.transfer-notice').querySelector('.transfer-message').textContent=message;
    }
  }
  async function retryTransfer(row){
    if(!row||!canRetryTransfer(row)||transferRequests.has(row.block_id))return;
    const project=state.project,id=row.block_id;
    const before=state.history.find(job=>job.block_id===id);
    transferRequests.add(id);
    setTransferBusy(id,true);
    let message='';
    try{
      const result=await request(`/api/generations/${id}/retry-transfer`,{});
      if(state.project!==project)return;
      if(result.block_id!==id||!result.body||result.body.project_id&&result.body.project_id!==project.block_id)throw Error('转存记录不匹配，请刷新查看。');
      // A live update can arrive before the POST response, even after archival.
      const current=state.history.find(job=>job.block_id===id);
      if(current===before||current?.updatetime<result.updatetime){
        receiveJobHistory({changed:[result],removed:[],reorder_available:reorderAvailable});
      }
    }catch(error){
      message=error.message||'提交转存失败，请刷新查看。';
    }finally{
      transferRequests.delete(id);
      if(state.project?.block_id===project.block_id)setTransferBusy(id,false,state.project===project?message:'');
    }
  }
  function pendingOutputSources(row){
    if(!row||row.body.outputs?.length)return '';
    const notice=transferNotice(row,true);
    if(notice)return `<section class="pending-output-sources">${notice}</section>`;
    const urls=transferSources(row.body).filter(Boolean);
    if(!urls.length)return '';
    return `<section class="pending-output-sources"><p>${row.body.transfer_status==='failed'?'自动转存已停止。可打开原始结果手动下载，上游链接可能有时效。':'生成结果已返回，可先打开 / 下载。转存仍在继续，上游链接可能有时效。'}</p>${row.body.source_received_at?'<p>收到时间：'+esc(new Date(row.body.source_received_at).toLocaleString())+'</p>':''}${urls.map((url,index)=>mediaSource(url,`结果 ${index+1} · 打开 / 下载`)).join('')}</section>`;
  }
  function upstreamOutputSources(row){
    const urls=(row.body.source_outputs||[]).map(output=>typeof output==='string'?output:output?.url).filter(url=>publicMediaUrl(url));
    return urls.length?`<section class="upstream-output-sources"><p>上游原始结果链接 · 可能存在时效</p><p>收到时间：${row.body.source_received_at?esc(new Date(row.body.source_received_at).toLocaleString()):'未记录'}</p>${urls.map((url,index)=>mediaSource(url,`原始结果 ${index+1} · 可能存在时效`)).join('')}</section>`:'';
  }
  function generationTimeline(body){
    if(body.provider!=='service-inference')return '';
    const events=body.generation_timeline||[];
    if(!events.length)return '<p class="generation-timeline">此历史任务未记录各阶段时间。</p>';
    const labels={submitted:'提交生成',requesting_upstream:'开始请求上游',upstream_accepted:'收到上游响应',source_received:'本端收到生成结果',transfer_failed:'转存失败',retry_transfer:'手动重试转存',downloading:'开始保存本机',reading_output:'开始读取结果',uploading_output:'开始上传云存储',fetching_output:'开始云端抓取',verifying_output:'开始校验归档',archived:'归档完成'};
    return `<section class="generation-timeline"><strong>阶段时间 · 当前浏览器时区</strong><p>相邻节点间为该阶段耗时；等待上游结果包含请求与轮询时间。</p><ol>${events.map((event,index)=>{const next=events[index+1],duration=next?Math.max(0,next.at-event.at):null;return `<li><time datetime="${new Date(event.at).toISOString()}">${esc(new Date(event.at).toLocaleString())}.${String(event.at%1000).padStart(3,'0')}</time> · ${esc(labels[event.stage]||event.stage)}${event.stage==='transfer_failed'&&event.reason?' · '+esc(event.reason):''}${event.item?' · 结果 '+event.item:''}${duration!==null?' · 至下一节点 '+(duration/1000).toFixed(3)+' 秒':event.stage==='archived'?'':['failed','cancelled'].includes(body.status)?' · 未完成':' · 进行中'}</li>`;}).join('')}</ol></section>`;
  }
  function outputSources(row){
    return `<div class="output-sources">${row.body.outputs.map((output,index)=>{
      let source=publicMediaUrl(output.remote_url);
      if(!source&&row.body.provider!=='service-inference'&&publicMediaUrl(row.body.comfy_url)&&output.filename){
        const url=new URL(row.body.comfy_url.replace(/\/$/,'')+'/view');
        for(const key of ['filename','subfolder','type'])if(output[key]!=null)url.searchParams.set(key,output[key]);
        source=url.href;
      }
      return source?mediaSource(source,`结果 ${index+1} · 源地址`):`<small>结果 ${index+1} · 本机文件，无公网源地址</small>`;
    }).join('')}${upstreamOutputSources(row)}</div>`;
  }
  function jobMedia(row,index=0,mini=false,frames=true) {
    const source = outputUrl(row,index);
    const url = esc(source);
    if(row.body.type==='audio')return mini?'<span>♫ 音频</span>':window.directorAudio.markup(source,`output:${row.block_id}:${index}`,'生成音频');
    return row.body.type === 'video' ? (!mini&&frames?videoMedia(outputUrl(row,index)):`<video src="${url}" ${mini?'preload="none"':'controls preload="metadata"'}></video>`) : `<img src="${url}" data-preview="${url}" data-preview-copy="/api/outputs/${row.block_id}/${index}" data-preview-title="${esc(row.body.model)} · ${date(row.createtime)}" ${mini?'':'role="button" tabindex="0"'} title="${mini?'点击切换当前图片':'点击放大预览'}" alt="生成图片" loading="lazy">`;
  }
  function formatDuration(milliseconds){
    if(milliseconds==null||!Number.isFinite(milliseconds))return '待返回';
    const seconds=Math.max(0,Math.floor(milliseconds/1000));
    const days=Math.floor(seconds/86400),hours=Math.floor(seconds/3600)%24,minutes=Math.floor(seconds/60)%60;
    if(days)return `${days}天 ${hours}小时 ${minutes}分钟 ${seconds%60}秒（${seconds}秒）`;
    if(seconds>=3600)return `${hours}小时 ${minutes}分钟 ${seconds%60}秒（${seconds}秒）`;
    if(seconds>=60)return `${minutes}分钟 ${seconds%60}秒（${seconds}秒）`;
    return `${seconds}秒`;
  }
  function elapsedText(start){return formatDuration(Date.now()-start);}
  function updateElapsedClocks(){
    const clocks=state.project?[...document.querySelectorAll('.generation-elapsed')]:[];
    for(const clock of clocks){
      if(clock.dataset.transferAt){
        const seconds=Math.ceil((Number(clock.dataset.transferAt)-Date.now())/1000);
        clock.textContent=seconds>0 ? seconds+' 秒后自动转存' : '准备转存…';
      }else clock.textContent='已等待 '+elapsedText(Number(clock.dataset.started));
    }
    if(clocks.length&&!elapsedTicker)elapsedTicker=setInterval(updateElapsedClocks,1000);
    if(!clocks.length&&elapsedTicker){clearInterval(elapsedTicker);elapsedTicker=null;}
  }
  let draftExpiryTimer;
  function refreshDraftExpiry() {
    clearTimeout(draftExpiryTimer);
    if (!state.project) return;
    const now = Date.now();
    let next = Infinity;
    for (const result of document.querySelectorAll('[data-draft-expires-at]:not([data-draft-expired])')) {
      const expiresAt = Number(result.dataset.draftExpiresAt);
      if (now < expiresAt) {
        next = Math.min(next, expiresAt);
        continue;
      }
      result.dataset.draftExpired = '';
      result.querySelector('.draft-expiry-status').textContent = '样片已过期 · ';
      for (const control of result.querySelectorAll('select, button')) control.disabled = true;
    }
    if (Number.isFinite(next)) draftExpiryTimer = setTimeout(refreshDraftExpiry, next - now);
  }
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){updateElapsedClocks();refreshDraftExpiry();}});
  const pinEvents=new WeakMap();
  function pinVideos(card){return [...document.querySelectorAll(`[data-card="${card.id}"] .pinned-results video`)];}
  function pinAction(video,event,action){const expected=pinEvents.get(video)||new Set();expected.add(event);pinEvents.set(video,expected);try{const result=action();if(result?.catch)result.catch(()=>{expected.delete(event);tell('部分视频暂不能播放，请等待加载后再点击播放。');});}catch(error){expected.delete(event);tell(error.message);}}
  function alignPin(video,time){if(video.readyState<1){video.addEventListener('loadedmetadata',()=>{if(video.isConnected)alignPin(video,time);},{once:true});return;}const target=Math.min(time,Number.isFinite(video.duration)?video.duration:time);if(Math.abs(video.currentTime-target)>.08)pinAction(video,'seeking',()=>{video.currentTime=target;});}
  function startPins(card){for(const video of pinVideos(card)){alignPin(video,0);if(video.paused)pinAction(video,'play',()=>video.play());}}
  for(const event of ['play','pause','seeking','ratechange'])$('#canvas-world').addEventListener(event,e=>{
    const source=e.target;if(!state.project||!source.isConnected||source.tagName!=='VIDEO'||!source.closest('.pinned-results'))return;
    const expected=pinEvents.get(source);if(expected?.has(event)){expected.delete(event);return;}
    const card=cardById(source.closest('[data-card]').dataset.card);if(!card?.syncPinPlayback)return;
    if(event==='pause'&&source.ended)return;
    for(const video of pinVideos(card)){if(video===source)continue;
      if(event==='play'||event==='seeking')alignPin(video,source.currentTime);
      if(event==='play'&&video.paused&&(!Number.isFinite(video.duration)||source.currentTime<video.duration))pinAction(video,'play',()=>video.play());
      if(event==='pause'&&!video.paused)pinAction(video,'pause',()=>video.pause());
      if(event==='ratechange'&&video.playbackRate!==source.playbackRate)pinAction(video,'ratechange',()=>{video.playbackRate=source.playbackRate;});
    }
  },true);
  function cloudPhase(body) {
    const p=body.progress || {}, destination=body.output_storage==='cloud'?'云存储':'本机';
    if(body.error)return body.error;
    const phases={preparing:'云端正在准备参考素材',pending:'云端排队中',processing:'云端生成中',
      waiting_for_cdn:'视频已生成，正在等待 CDN 同步',
      downloading:'正在保存生成结果到'+destination,reading_output:'正在读取生成结果，准备转存云存储',
      fetching_output:'云存储正在直接抓取生成视频',uploading_output:'正在上传生成结果到云存储',verifying_output:'正在校验云存储结果'};
    let text=phases[body.remote_status] || (body.status==='submitting'?'正在提交到云端':'等待云端返回结果');
    if(p.phase==='remote') {
      const stages={downloading:'读取参考素材',uploading:'上传参考素材',validating:'校验参考素材',preparing:'处理参考素材',processing:'生成',pending:'排队'};
      if(stages[p.stage])text+=' · '+stages[p.stage];
      if(Number.isFinite(p.value)&&p.maximum>0)text+=` · ${p.value} / ${p.maximum}（${Math.floor(p.value/p.maximum*100)}%）`;
      else if(body.remote_status==='preparing')text+=' · 上游尚未提供逐项进度';
      if(p.checked_at)text+=' · 最近查询 '+new Date(p.checked_at).toLocaleTimeString();
    }
    if(p.phase==='saving'&&p.item)text+=` · 第 ${p.item} / ${p.maximum} 个结果`;
    if(p.bytes)text+=` · ${body.remote_status==='uploading_output'?'已发送':'已读取'} ${(p.bytes/1024/1024).toFixed(1)} MB${p.total_bytes?' / '+(p.total_bytes/1024/1024).toFixed(1)+' MB':''}`;
    return text+'…';
  }
  const renderedResultParts = new WeakMap();
  function updateResultParts(container, source, keyOf = part => part.dataset.resultPart || part.className || part.localName) {
    const incoming = [...source.children];
    const keys = new Set(incoming.map(keyOf));
    const existing = new Map();
    for (const part of [...container.children]) {
      const key = keyOf(part);
      if (keys.has(key)) existing.set(key,part);
      else part.remove();
    }
    let before = container.firstElementChild;
    for (const part of incoming) {
      const current = existing.get(keyOf(part));
      const markup = part.outerHTML;
      if (current&&current!==before) container.insertBefore(current,before);
      let updated = current;
      if (!current || renderedResultParts.get(current)!==markup) {
        const keyOfChild = part.matches('.pinned-results') ? pin => pin.dataset.pinnedJob
          : part.matches('.history-strip') ? item => item.dataset.history || item.localName : undefined;
        if (keyOfChild || part.matches('.history-details,.generation-chat-turn')) {
          updated = current || part.cloneNode(false);
          updateResultParts(updated,part,keyOfChild);
          if (part.localName==='details') updated.open=part.open;
        } else updated = part;
        if (!current) container.insertBefore(updated,before);
        else if (updated!==current) current.replaceWith(updated);
      }
      renderedResultParts.set(updated,markup);
      before = updated.nextElementSibling;
    }
  }
  function renderResults(card, progressOnly=false) {
    const el = document.querySelector(`[data-card="${card.id}"] .card-results`); if (!el) return;
    const scroller = el.closest('.card-content'), scrollTop = scroller.scrollTop;
    const detailScroll = el.querySelector('.history-details')?.scrollTop || 0;
    const allRows = state.history.filter(h => h.body.card_id === card.id);
    const hidden = new Set(card.hiddenJobs || []);
    const rows = allRows.filter(h=>!hidden.has(h.block_id));
    const hiddenRows = allRows.filter(h=>hidden.has(h.block_id));
    const selected = rows.find(h => h.block_id === card.selected) || rows[0];
    const pins = (card.pins || []).map(id=>rows.find(h=>h.block_id===id)).filter(h=>h?.body.outputs.length);
    const labels = {completed:'已完成',failed:'失败',submitting:'提交中',queued:'排队中',running:'生成中',stopping:'正在停止',cancelled:'已停止'};
    const activeRows = allRows.filter(h=>['submitting','queued','running','stopping'].includes(h.body.status));
    const active = activeRows.find(h=>['running','stopping'].includes(h.body.status)) || activeRows.at(-1);
    const stopButton = job => job.body.provider==='service-inference'?'<small>云端任务不支持取消</small>':`<button class="quiet stop-generation" data-cancel-job="${job.block_id}" ${stoppingJobs.has(job.block_id)||['submitting','stopping'].includes(job.body.status)?'disabled':''}>${job.body.status==='stopping'||stoppingJobs.has(job.block_id)?'正在停止…':job.body.status==='submitting'?'提交中…':job.body.status==='queued'?'取消排队':'停止生成'}</button>`;
    const p = active?.body.progress;
    const samplerNodes=active?.body.params?.h3_two_stage?['11','66']:state.models.find(m=>m.id===active?.body.model)?.sampler_nodes || [active?.body.type==='image'?'8':'11'];
    const sampler = active && samplerNodes.includes(String(p?.node));
    const determinate = (active?.body.provider==='service-inference' ? p?.phase==='remote' : sampler && p?.phase==='sampling') && Number.isFinite(p?.value) && p.maximum>0 && p.value<=p.maximum;
    const percent = determinate ? Math.floor(p.value/p.maximum*100) : null;
    const phase = active?.body.provider==='service-inference' ? cloudPhase(active.body) : active?.body.status==='stopping' ? '已请求停止，等待模型释放当前任务…' : p?.phase==='unavailable' ? '进度暂不可用，正在等待结果' : determinate ? `${samplerNodes.length>1?'阶段 '+(samplerNodes.indexOf(String(p.node))+1)+'/'+samplerNodes.length+' · ':''}采样 ${p.value} / ${p.maximum} · ${percent}%` : sampler && p?.value>=p?.maximum && samplerNodes.indexOf(String(p.node))<samplerNodes.length-1 ? '第一阶段采样完成，正在放大…' : p?.phase==='finishing' || (sampler && p?.value>=p?.maximum) ? '采样完成，正在处理输出…' : active?.body.status==='submitting' ? '正在提交…' : active?.body.status==='queued' ? '排队等待生成…' : '正在生成 / 加载模型或处理媒体…';
    const retrying=active?.body.transfer_status==='retrying';
    const started=active&&Number((retrying&&active.body.transfer_started_at)||active.body.submitted_at||active.createtime);
    const jobLabel=body=>transferLabel(body)||labels[body.status]||body.status;
    const transferAt=active?.body.remote_status==='waiting_for_cdn'&&!active.body.error&&p?.transfer_at;
    const clock=active && (Number.isFinite(transferAt)
      ? `<span class="generation-elapsed" data-transfer-at="${transferAt}"></span>`
      : `<span class="generation-elapsed" data-started="${started}" title="${retrying?'从本次重新转存开始累计':'从任务提交开始累计，包含排队、加载和生成时间'}">已等待 ${elapsedText(started)}</span>`);
    const progress = active ? `<div class="generation-progress"><div class="generation-status"><span title="${esc(phase)}">${esc(phase)}</span>${clock}${stopButton(active)}</div><progress max="100" ${determinate?`value="${percent}"`:''} aria-label="${esc(phase)}"></progress>${activeRows.length>1?`<details class="generation-queue"><summary>本卡片还有 ${activeRows.length-1} 个任务</summary><div>${activeRows.filter(h=>h!==active).map(h=>`<div><span>${esc(jobLabel(h.body))} · ${h.block_id.slice(0,6)}</span>${stopButton(h)}</div>`).join('')}</div></details>`:''}</div>` : '';
    const progressEl=el.closest('[data-card]').querySelector('.card-progress');
    const queueOpen=progressEl.querySelector('.generation-queue')?.open;
    progressEl.innerHTML=progress;
    if(queueOpen&&progressEl.querySelector('.generation-queue'))progressEl.querySelector('.generation-queue').open=true;
    updateElapsedClocks();
    if(progressOnly)return;
    let draftAction = '';
    if (selected?.body.provider === 'service-inference' && selected.body.status === 'completed' &&
        selected.body.params.draft === true && selected.body.remote_task_id) {
      const expiresAt = selected.body.draft_expires_at;
      const resolutions = state.models.find(model => model.id === selected.body.model)?.draft_final_resolutions;
      const canFinish = resolutions?.length && !window.directorPublicShare &&
        (!state.project.permission || ['owner','editor','admin'].includes(state.project.permission.role));
      if (Number.isFinite(expiresAt)) {
        const expired = Date.now() >= expiresAt;
        const expires = new Date(expiresAt);
        const controls = canFinish ? `<label>成片分辨率<select data-draft-resolution ${expired?'disabled':''}>${resolutions.map(value => `<option value="${esc(value)}">${value === '4k' ? '4K' : esc(value)}</option>`).join('')}</select></label>
          <button type="button" class="quiet" data-finish-draft="${esc(selected.block_id)}" ${expired?'disabled':''}>生成高清成片</button>` : '';
        draftAction = `<div class="draft-result" data-draft-expires-at="${expiresAt}" ${expired?'data-draft-expired':''}>
          <div><strong>480p 样片</strong><small><span class="draft-expiry-status">${expired?'样片已过期 · ':'可转成片至 '}</span><time datetime="${expires.toISOString()}">${esc(expires.toLocaleString())}</time></small></div>
          ${controls}</div>`;
      }
    }
    const savedPins=new Map([...el.querySelectorAll('[data-pinned-job]')].map(node=>[node.dataset.pinnedJob,{node,playing:!node.querySelector('video')?.paused}]));
    el.innerHTML = `<div class="result-stage" ${transferLabel(selected?.body)?'hidden':''}>${selected?.body.enhanced_prompt?`<textarea aria-label="增强后的提示词" readonly rows="9">${esc(selected.body.enhanced_prompt)}</textarea>`:selected?.body.outputs.length ? jobMedia(selected,0,false,false) : `<div class="result-placeholder"><span>${card.type==='image'?'◧':card.type==='audio'?'♫':'▷'}</span><p>${selected ? esc(selected.body.provider==='service-inference'&&['submitting','queued','running'].includes(selected.body.status)?cloudPhase(selected.body):jobLabel(selected.body)) : '你的下一帧，从这里诞生'}</p></div>`}</div>${selected?.body.enhanced_prompt?'<button type="button" class="quiet" data-copy-enhanced>复制增强提示词</button>':''}${selected?.body.outputs.length?materialHandle('output:'+selected.block_id+':0'):''}${draftAction}${pendingOutputSources(selected)||pendingOutputSources(active)}${selected?.body.outputs.length>1&&(selected.body.type!=='video'||selected.body.params.h3_upscale>1)?`<div class="group-output-heading">${selected.body.type==='audio'?'分轨音频':selected.body.type==='image'?'组图 · '+selected.body.outputs.length+' 张，点击查看':'超分成片 / 原始视频'}</div><div class="group-outputs">${selected.body.outputs.map((_,i)=>`<div>${jobMedia(selected,i,false,false)}<small>第 ${i+1} ${selected.body.type==='audio'?'轨':'张'}</small></div>`).join('')}</div>`:''}${selected?.body.type==='video'&&selected.body.outputs.length?videoFrameTools(`/api/outputs/${selected.block_id}/0`):''}${selected?.body.outputs.length?outputSources(selected):''}${selected?.body.outputs.length?`<label class="hide-result"><input type="checkbox" data-hide-job="${selected.block_id}"> 隐藏当前生成结果</label>`:''}<div class="pin-toolbar"><span>PIN / 对比位</span>${card.type==='video'?`<label class="sync-pins-label" title="至少固定两个视频；联动播放、暂停、进度和倍速"><input type="checkbox" class="sync-pins" ${card.syncPinPlayback?'checked':''} ${pins.length<2?'disabled':''}> 同时播放</label>`:''}<input class="pin-limit" aria-label="对比位数量" type="number" min="0" max="8" value="${card.pinLimit ?? 2}"><button class="quiet pin-current" ${selected?.body.outputs.length?'':'disabled'}>＋ 固定当前</button></div>${pins.length?`<div class="pinned-results">${pins.map(h=>`<div data-pinned-job="${h.block_id}">${jobMedia(h,0,false,false)}<button class="quiet" data-unpin="${h.block_id}" title="取消固定">✕</button></div>`).join('')}</div>`:''}<div class="history-heading"><span>生成历史 / ${rows.length}</span><small>最新在左</small></div><div class="history-cost-summary">${esc(costTotals(allRows))} · 云端费用未知 ${allRows.filter(h=>h.body.provider==='service-inference'&&!h.body.cost).length} 条（含隐藏记录）</div><div class="history-strip">${rows.map(h=>`<button data-history="${h.block_id}" class="${h===selected?'selected':''}" title="${esc(jobLabel(h.body))} · ${date(h.createtime)}">${h.body.outputs.length?jobMedia(h,0,true):`<span>${esc(jobLabel(h.body))}</span>`}</button>`).join('') || '<small>还没有生成记录</small>'}</div><details class="hidden-history" ${card.hiddenOpen?'open':''}><summary>已隐藏 / ${hiddenRows.length}</summary><div class="hidden-items">${hiddenRows.map(h=>`<div class="hidden-item">${jobMedia(h,0,false,false)}<small>${esc(h.body.model)} · ${date(h.createtime)}</small><button data-restore-job="${h.block_id}">恢复到生成历史</button></div>`).join('')||'<p>没有隐藏的结果</p>'}</div></details><details class="history-details" ${card.detailsOpen?'open':''}><summary>生成信息${selected?' · '+esc(jobLabel(selected.body)):''}</summary>${selected?`<dl><dt>模型</dt><dd>${esc(selected.body.model)}</dd><dt>创建时间</dt><dd>${date(selected.createtime)}</dd><dt>参数</dt><dd>${esc(parameterSummary(selected.body))}</dd>${selected.body.model==='z-image'?`<dt>CFG</dt><dd>${selected.body.params.cfg ?? 4}</dd><dt>反向提示词</dt><dd>${esc(selected.body.params.negative_prompt || '未填写')}</dd>`:''}<dt>耗时</dt><dd title="${selected.body.elapsed_ms!=null?esc(selected.body.elapsed_ms+' 毫秒'):''}">${formatDuration(selected.body.elapsed_ms)}</dd><dt>费用</dt><dd>${esc(costText(selected.body))}${selected.body.provider==='service-inference'&&selected.body.type==='video'&&selected.body.remote_task_id?` <button class="quiet query-cost" data-cost-job="${selected.block_id}" ${['submitting','queued','running'].includes(selected.body.status)?'disabled':''}>查询费用</button>`:''}</dd><dt>Tokens / 用量</dt><dd>${selected.body.usage.tokens ?? '未提供'}</dd><dt>提示词</dt><dd>${esc(selected.body.params.prompt)}</dd>${selected.body.provider==='service-inference'?`<dt>使用 Key</dt><dd>${esc(selected.body.credential_name||'原有 Key')}</dd><dt>结果保存位置</dt><dd>${esc(selected.body.output_storage==='cloud'?'云存储 · '+(selected.body.storage_profile_name||'已选配置'):'本机')}</dd><dt>云端任务 ID</dt><dd>${esc(selected.body.remote_task_id||(selected.body.type==='audio'?'同步音频请求':'同步图片请求'))}</dd><dt>服务用量</dt><dd>${esc(JSON.stringify(selected.body.usage))}</dd><dt>参考 URL</dt><dd>${esc(['first_frame','last_frame','image_urls','video_urls','audio_urls'].map(k=>selected.body.params[k]||'').filter(Boolean).join('\n')||'无')}</dd>`:''}${selected.body.error?`<dt>错误</dt><dd>${esc(selected.body.error)}</dd>`:''}</dl>${generationTimeline(selected.body)}<div class="history-materials-heading">本次使用素材 · ${(selected.body.refs || []).length}</div>${historyMaterials(selected.body)}<button class="quiet reuse-params" data-job="${selected.block_id}">复用这次参数</button>`:'<p>选择一条历史查看模型、参数和用量。</p>'}</details>`;
    for(const node of el.querySelectorAll('[data-pinned-job]')){const previous=savedPins.get(node.dataset.pinnedJob);if(previous){node.replaceWith(previous.node);const video=previous.node.querySelector('video');if(previous.playing&&video?.paused)pinAction(video,'play',()=>video.play());}}
    refreshDraftExpiry();
    paintGenerationFeedback(card.id);
    scroller.scrollTop = scrollTop;
    el.querySelector('.history-details').scrollTop = detailScroll;
  }
  function completedMedia(rows) {
    return rows.filter(({body})=>body.status==='completed'&&body.outputs.length)
      .map(({block_id,createtime,body})=>[block_id,createtime,body.card_id,body.type,body.model,body.outputs]);
  }
  function historyByCard(rows) {
    const byCard = new Map();
    for(const row of rows){
      const id=row.body.card_id;
      if(!byCard.has(id))byCard.set(id,[]);
      byCard.get(id).push(row);
    }
    return byCard;
  }
  function resultHistory(rows) {
    return rows.map(({updatetime,body:{progress,queue_position,cost_checked_at,...body},...row})=>({...row,body}));
  }
  function applyHistory(rows, selectedCard) {
    const previous=state.history;
    const oldByCard=historyByCard(previous),newByCard=historyByCard(rows);
    state.history=rows;
    if($('#project-album')?.open){
      const oldTransfers=new Map(previous.map(row=>[row.block_id,transferLabel(row.body)]));
      if(rows.some(row=>transferLabel(row.body)!==(oldTransfers.get(row.block_id)||''))){
        window.dispatchEvent(new Event('director-transfer-updated'));
      }
    }
    for(const card of cards()){
      const before=oldByCard.get(card.id)||[],after=newByCard.get(card.id)||[];
      if(card!==selectedCard&&JSON.stringify(before)===JSON.stringify(after))continue;
      const progressOnly=card!==selectedCard&&JSON.stringify(resultHistory(before))===JSON.stringify(resultHistory(after));
      renderResults(card,progressOnly);
    }
    if(JSON.stringify(completedMedia(previous))!==JSON.stringify(completedMedia(rows))){
      renderLibraries();
      window.dispatchEvent(new Event('director-materials-ready'));
    }
  }
  function receiveJobHistory(update) {
    state.jobHistoryReady = true;
    let rows=update.history;
    if(!rows){
      const history=new Map(state.history.map(row=>[row.block_id,row]));
      for(const id of update.removed)history.delete(id);
      for(const row of update.changed)history.set(row.block_id,row);
      rows=[...history.values()].sort((a,b)=>b.createtime-a.createtime||b.block_id.localeCompare(a.block_id));
    }
    reorderAvailable=!!update.reorder_available;
    if(JSON.stringify(rows)!==JSON.stringify(state.history))applyHistory(rows);
    renderQueue();renderSpending();renderGenerationChat();
    canvasDialogue.jobsChanged();
  }
  function costText(body){return body.cost ? `${body.cost.currency} ${body.cost.amount}（${body.cost.source==='provider_log'?'控制台账单':'服务返回'}）` : body.provider==='service-inference'?'费用未提供':'本地生成 · 未统计电费/设备成本';}
  function costTotals(rows){
    const totals=new Map();
    for(const h of rows){const c=h.body.cost;if(!c)continue;const n=Number(c.amount);if(Number.isFinite(n))totals.set(c.currency,(totals.get(c.currency)||0)+n);}
    return totals.size ? '已知费用 '+[...totals].map(([c,n])=>`${c} ${n.toFixed(6).replace(/0+$/,'').replace(/\.$/,'')}`).join(' / ') : '暂无已知费用';
  }
  const spending=document.createElement('dialog');spending.id='spending-dialog';
  spending.innerHTML='<div class="dialog-heading"><h2>历史生成 · 费用汇总</h2><button class="quiet spending-close" aria-label="关闭">✕</button></div><p>当前项目全部生成记录，包含已隐藏结果和已移除卡片的历史。按币种分别汇总服务返回的费用；未提供费用的记录不计为零元。本地生成的电费和设备成本未统计。</p><div class="spending-actions"><a href="https://console.service-inference.ai/logs" target="_blank" rel="noopener">打开服务商日志</a><button class="quiet" id="spending-import">导入费用账单</button><input hidden type="file" id="spending-file" accept=".ndjson,.jsonl"><small>在控制台「下载 → NDJSON」，按视频任务 ID 精确回填费用；新图片按请求 ID 匹配。</small></div><div class="spending-filters"><label>查询<input id="spending-search" placeholder="模型、Key、提示词、任务 ID"></label><label>类型<select id="spending-type"><option value="">全部</option><option value="video">视频</option><option value="image">图片</option><option value="audio">音频</option></select></label><label>状态<select id="spending-status"><option value="">全部</option><option value="completed">已完成</option><option value="failed">失败</option><option value="running">生成中</option><option value="queued">排队中</option><option value="submitting">提交中</option><option value="cancelled">已停止</option></select></label><label>开始日期<input type="date" id="spending-from"></label><label>结束日期<input type="date" id="spending-to"></label></div><p id="spending-summary" aria-live="polite"></p><div id="spending-models"></div><div class="spending-table"><table><thead><tr><th>创建时间</th><th>模型 / Key</th><th>状态 / 参数</th><th>费用</th><th>操作</th></tr></thead><tbody id="spending-rows"></tbody></table></div><p id="spending-notice" role="status"></p>';
  $('#studio').append(spending);
  const spendingButton=document.createElement('button');spendingButton.className='quiet';spendingButton.textContent='生成记录 / 费用汇总';$('.canvas-bottom').prepend(spendingButton);
  spendingButton.onclick=()=>{spending.showModal();renderSpending();};
  spending.querySelector('.spending-close').onclick=()=>spending.close();
  $('#spending-import').onclick=()=>$('#spending-file').click();
  $('#spending-file').onchange=async event=>{
    const file=event.target.files[0];event.target.value='';if(!file)return;
    const projectId=state.project?.block_id;if(!projectId)return;
    const button=$('#spending-import');button.disabled=true;
    try{if(file.size>5*1024*1024)throw Error('账单文件需小于 5 MB');const r=await request(`/api/projects/${projectId}/cost-import`,{text:await file.text()});if(state.project?.block_id!==projectId)return;$('#spending-notice').textContent=r.message;}
    catch(error){if(state.project?.block_id===projectId)$('#spending-notice').textContent=error.message;}
    finally{button.disabled=false;}
  };
  spending.querySelectorAll('input,select').forEach(el=>el.addEventListener('input',renderSpending));
  function renderSpending(){
    if(!spending.open)return;
    const search=$('#spending-search').value.trim().toLowerCase(),type=$('#spending-type').value,status=$('#spending-status').value;
    const from=$('#spending-from').value,to=$('#spending-to').value;
    const day=value=>{const d=new Date(value);return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;};
    const rows=state.history.filter(h=>{const b=h.body,d=day(h.createtime);return (!type||b.type===type)&&(!status||b.status===status)&&(!from||d>=from)&&(!to||d<=to)&&(!search||[b.model,b.credential_name,b.params?.prompt,b.remote_task_id,h.block_id].join(' ').toLowerCase().includes(search));});
    const unknown=rows.filter(h=>h.body.provider==='service-inference'&&!h.body.cost).length;
    $('#spending-summary').textContent=`筛选结果 ${rows.length} / ${state.history.length} 条 · ${costTotals(rows)} · 云端费用未知 ${unknown} 条`;
    const grouped=new Map();for(const h of rows){const model=h.body.model;if(!grouped.has(model))grouped.set(model,[]);grouped.get(model).push(h);}
    $('#spending-models').innerHTML=[...grouped].map(([model,jobs])=>`<p>${esc(state.models.find(m=>m.id===model)?.name||model)} · ${jobs.length} 条 · ${esc(costTotals(jobs))}</p>`).join('');
    const labels={completed:'已完成',failed:'失败',running:'生成中',queued:'排队中',submitting:'提交中',cancelled:'已停止',stopping:'正在停止'};
    $('#spending-rows').innerHTML=rows.map(h=>{const b=h.body;return `<tr><td>${date(h.createtime)}<small>${esc(b.remote_task_id||h.block_id)}</small></td><td>${esc(state.models.find(m=>m.id===b.model)?.name||b.model)}<small>${esc(b.credential_name||'本地')}</small></td><td>${esc(labels[b.status]||b.status)}<small>${esc(parameterSummary(b))}</small></td><td>${esc(costText(b))}${b.cost?.effective_per_1m_tokens?`<small>本次折算单价 ${esc(b.cost.currency)} ${Number(b.cost.effective_per_1m_tokens).toFixed(4)} / 百万视频 Tokens</small>`:''}</td><td>${b.provider==='service-inference'&&b.type==='video'&&b.remote_task_id?`<button class="quiet query-cost" data-cost-job="${h.block_id}" ${['submitting','queued','running'].includes(b.status)?'disabled':''}>查询费用</button>`:''}</td></tr>`;}).join('')||'<tr><td colspan="5">没有符合条件的生成记录</td></tr>';
  }
  $('#studio').addEventListener('click',event=>{
    const button=event.target.closest('[data-retry-transfer]');
    if(button&&!button.disabled)void retryTransfer(state.history.find(row=>row.block_id===button.dataset.retryTransfer));
  });
  document.addEventListener('click',async event=>{
    const button=event.target.closest('[data-cost-job]');if(!button)return;
    const projectId=state.project?.block_id;button.disabled=true;
    try{const r=await request(`/api/generations/${button.dataset.costJob}/cost`,{});if(state.project?.block_id!==projectId)return;const h=state.history.find(h=>h.block_id===button.dataset.costJob);if(h&&r.cost)h.body.cost=r.cost;if(h)h.body.cost_checked_at=r.checked_at;for(const c of cards())renderResults(c);renderSpending();$('#spending-notice').textContent=r.message;tell(r.message);}
    catch(error){if(state.project?.block_id===projectId){$('#spending-notice').textContent=error.message;tell(error.message);}}
    finally{if(button.isConnected)button.disabled=false;}
  });
  function queueRows(){return state.history.filter(h=>['submitting','queued','running','stopping'].includes(h.body.status)).sort((a,b)=>{
    const rank=h=>h.body.status==='running'||h.body.status==='stopping'?0:h.body.queue_position?1:2;
    return rank(a)-rank(b)||(a.body.queue_position||0)-(b.body.queue_position||0)||a.createtime-b.createtime;
  });}
  function pendingQueue(){return queueRows().filter(h=>h.body.status==='queued'&&h.body.queue_position).map(h=>h.block_id);}
  function renderQueue(){
    const rows=queueRows();$('#queue-count').textContent=rows.length;
    $('#queue-notice').textContent=(rows.some(h=>h.body.provider==='service-inference')?'云端任务仅支持查看和定位，不支持取消或排序。':'')+(reorderAvailable?'拖动待执行任务调整顺序，也可用 ↑ ↓。其他项目或用户任务保留原队列位置。':'本地 ComfyUI 排序扩展尚未加载。');
    if(queueDrag)return;
    const pending=pendingQueue(),labels={running:'生成中',queued:'排队中',submitting:'提交中',stopping:'正在停止'};
    const html=rows.map(h=>{const b=h.body,index=pending.indexOf(h.block_id),movable=index>=0&&reorderAvailable&&!queueMoving;
      return `<article class="queue-item" data-queue-job="${h.block_id}" draggable="${movable}"><div class="queue-item-heading"><span>${movable?'⠿ ':''}${transferLabel(b)||labels[b.status]}${b.queue_position?' · 第 '+b.queue_position+' 位':''}</span><code>${h.block_id.slice(0,6)}</code></div><strong>${esc(state.models.find(m=>m.id===b.model)?.name||b.model)}</strong><p>${esc(b.params.prompt)}</p><small>${esc(parameterSummary(b))}</small><div class="queue-actions"><button class="quiet" data-locate-card="${b.card_id}" ${cardById(b.card_id)?'':'disabled'}>定位卡片</button><button class="quiet" data-queue-stop="${h.block_id}" ${b.provider==='service-inference'||stoppingJobs.has(h.block_id)||['submitting','stopping'].includes(b.status)?'disabled':''}>${b.provider==='service-inference'?'云端不支持取消':b.status==='queued'?'取消排队':b.status==='stopping'?'正在停止':'停止生成'}</button><button class="quiet" data-queue-up="${h.block_id}" aria-label="上移任务" ${movable&&index>0?'':'disabled'}>↑</button><button class="quiet" data-queue-down="${h.block_id}" aria-label="下移任务" ${movable&&index<pending.length-1?'':'disabled'}>↓</button></div></article>`;
    }).join('')||'<div class="queue-empty">暂无排队任务<br><small>从画布卡片提交生成后会显示在这里。</small></div>';
    if($('#queue-items')._markup!==html){$('#queue-items').innerHTML=html;$('#queue-items')._markup=html;}
  }
  function toggleQueue(open){if(open)toggleGenerationChat(false);$('#queue-panel').hidden=!open;$('#toggle-queue').setAttribute('aria-expanded',String(open));}
  $('#toggle-queue').onclick=()=>toggleQueue($('#queue-panel').hidden);
  $('#close-queue').onclick=()=>toggleQueue(false);
  async function moveQueue(id,target){
    if(queueMoving||!reorderAvailable)return;
    const previous=pendingQueue(),order=[...previous],from=order.indexOf(id),to=order.indexOf(target);
    if(from<0||to<0||from===to)return;
    order.splice(from,1);order.splice(to,0,id);
    queueMoving=true;renderQueue();
    try{await request('/api/projects/'+state.project.block_id+'/queue-order',{order,previous});tell('执行顺序已更新');}
    catch(error){tell(error.message);}
    finally{queueMoving=false;renderQueue();}
  }
  $('#queue-items').onclick=async event=>{
    const button=event.target.closest('button');if(!button||button.disabled)return;
    if(button.dataset.locateCard){const card=cardById(button.dataset.locateCard);if(!card)return;const v=state.project.body.canvas.viewport;
      v.zoom=Math.min(1,Math.max(.15,($('#canvas').clientWidth-60)/card.w,0));v.x=30-card.x*v.zoom;v.y=30-card.y*v.zoom;moveViewport();return;}
    if(button.dataset.queueStop){const id=button.dataset.queueStop;if(stoppingJobs.has(id))return;stoppingJobs.add(id);renderQueue();
      try{await request('/api/generations/'+id+'/cancel',{});}catch(error){tell(error.message);}finally{stoppingJobs.delete(id);renderQueue();}return;}
    const id=button.dataset.queueUp||button.dataset.queueDown,order=pendingQueue(),index=order.indexOf(id);
    if(index>=0)await moveQueue(id,order[index+(button.dataset.queueUp?-1:1)]);
  };
  $('#queue-items').ondragstart=event=>{const item=event.target.closest('[data-queue-job]');if(!item||item.draggable!==true)return;queueDrag=item.dataset.queueJob;event.dataTransfer.setData('text/plain',queueDrag);event.dataTransfer.effectAllowed='move';};
  $('#queue-items').ondragover=event=>{if(queueDrag){event.preventDefault();event.dataTransfer.dropEffect='move';}};
  $('#queue-items').ondrop=event=>{if(!queueDrag)return;event.preventDefault();const id=queueDrag,target=event.target.closest('[data-queue-job]')?.dataset.queueJob;queueDrag=null;moveQueue(id,target);};
  $('#queue-items').ondragend=()=>{queueDrag=null;renderQueue();};
  function cardName(card) {
    return card.title?.trim() || (card.type==='asset'||card.type==='chat' ? card.name : '') || ({image:'图片生成',video:'视频生成',audio:'音频生成',chat:'评论区',asset:'素材'}[card.type]+' · '+card.id.slice(0,6).toUpperCase());
  }
  function describeMedia(media) {
    const candidates=commentMaterials().filter(m=>m.source===media.source && (m.source==='url'?m.url===media.url:m.id===media.id) && (m.source!=='output'||m.index===media.index));
    return candidates[0] || null;
  }
  async function renameCard(card) {
    const project=state.project;
    if(window.directorPublicShare||(project.permission&&!['owner','admin','editor'].includes(project.permission.role)))return;
    const name=await window.directorDialogs.prompt('为卡片起一个好辨认的名字，例如「镜头 02 · 书房采访」。留空恢复默认名称。',{title:'重命名卡片',value:card.title||''});
    if(name===null||state.project!==project||!cards().includes(card))return;
    if(name.trim().length>160){tell('卡片名称最多 160 个字符');return;}
    card.title=name.trim();
    for(const clip of [project.body.canvas.timeline,...(project.body.canvas.timelines||[])].flatMap(t=>t?.clips||[])){const source=describeMedia(clip.media);if(source)clip.source_name=source.name;}
    const heading=document.querySelector(`[data-card="${card.id}"] .card-heading strong`);
    if(heading){heading.textContent=cardName(card);heading.title=cardName(card);}
    changed();renderLibraries();window.directorTimeline?.render();
  }
  $('#canvas-world').addEventListener('click',event=>{const button=event.target.closest('.rename-card');if(button){const card=cardById(button.closest('[data-card]').dataset.card);renameCard(card).catch(e=>tell(e.message));}});
  function commentMaterials(target) {
    const result=[];
    for(const card of cards())if(card.type==='asset'&&/^(image|video)\//.test(card.mime))result.push({source:card.storage==='cloud'?'cloud':'asset',id:card.asset_id,url:card.storage==='cloud'?card.url:'/api/assets/'+card.asset_id,mime:card.mime,name:cardName(card)});
    for(const job of state.history.filter(h=>h.body.type!=='audio'&&h.body.status==='completed'&&cards().some(c=>c.id===h.body.card_id)))for(const [index] of job.body.outputs.entries())result.push({source:'output',id:job.block_id,index,url:outputUrl(job,index),mime:job.body.type==='image'?'image/png':'video/mp4',name:cardName(cardById(job.body.card_id))+' · '+date(job.createtime)+' · 结果 '+(index+1)+' ['+job.block_id.slice(0,6).toUpperCase()+']'});
    for(const card of cards())if(card.type==='chat'&&card.id!==target?.id)for(const a of window.directorComments.outputs(card.chat_id))result.push({...a,name:cardName(card)+' · '+a.commentLabel+' · '+a.name+(a.review?.kind==='video'?' · 原片 '+a.review.start.toFixed(2)+'–'+a.review.end.toFixed(2)+' s':'')});
    if(target){const linked=upstreamMaterials(target).filter(m=>m.attachment).map(m=>({...m.attachment,name:'已关联 · '+m.name}));return [...linked,...result];}
    return result;
  }
  async function addChat() {
    if(cards().length>=200)throw Error('当前画布最多 200 张卡片');
    const project=state.project;await save();const id=uid();
    await request('/api/projects/'+project.block_id+'/chats',{chat_id:id,batch_size:50});
    if(state.project!==project)return;
    const v=project.body.canvas.viewport;
    const card={id:uid(),chat_id:id,name:'评论区',type:'chat',mode:'chat',x:(50-v.x)/v.zoom,y:(40-v.y)/v.zoom,w:560,h:Math.max(520,Math.min(820,($('#canvas').clientHeight-60)/v.zoom))};
    if(cards().length)card.x=Math.max(...cards().map(c=>c.x+c.w))+80;
    cards().push(card);renderCanvas();changed();await save();
    v.x=40-card.x*v.zoom;v.y=30-card.y*v.zoom;moveViewport();
  }
  function addCard(type) {
    if(cards().length>=200){tell('当前画布最多 200 张卡片');return;}
    const {clientWidth:width,clientHeight:height}=$('#canvas');
    const viewport=state.project.body.canvas.viewport;
    const centerX=(width/2-viewport.x)/viewport.zoom;
    const centerY=(height/2-viewport.y)/viewport.zoom;
    const w=920, h=Math.max(520,Math.min(720,(height-80)/viewport.zoom));
    const y=centerY-h/2;
    let x=centerX-w/2;
    const gap=80;
    const row=cards().filter(card=>card.y<y+h && card.y+card.h>y).sort((a,b)=>a.x-b.x);
    for(const card of row){
      if(card.x>=x+w+gap)break;
      if(card.x+card.w+gap>x)x=card.x+card.w+gap;
    }
    const card={id:uid(),type,mode:'text',x,y,w,h,drafts:{},pins:[],pinLimit:2};
    const zoom=Math.max(.15,Math.min(viewport.zoom,(width-48)/w,(height-48)/h));
    Object.assign(viewport,{zoom,x:width/2-(x+w/2)*zoom,y:height/2-centerY*zoom});
    cards().push(card);renderCanvas();viewWriter?.schedule();changed();
  }
  for(const type of ['select','focusout','keyup','pointerup','input'])$('#canvas-world').addEventListener(type,rememberPromptSelection,true);
  $('#canvas-world').addEventListener('pointerdown',event=>{
    if(event.button!==0||!event.target.closest('[data-ref-mention]'))return;
    const input=document.activeElement;
    if(input?.matches('textarea[data-field="prompt"]')&&input.closest('[data-card]')===event.target.closest('[data-card]')){
      rememberPromptSelection({target:input});event.preventDefault();
    }
  },true);
  $('#canvas-world').addEventListener('input',event=>{
    const el=event.target.closest('[data-card]');if(!el)return;const card=cardById(el.dataset.card);
    if(event.target.dataset.field && event.target.dataset.field!=='model'){
      const key=event.target.dataset.field,d=draft(card);
      if(key==='h3_sampling'){
        if(event.target.value==='standard')d.steps=d.standard_steps||20;
        else {d.standard_steps=d.steps;d.steps=8;}
      }
      if(key==='turbo_mode'){
        if(event.target.checked){d.h3_two_stage=false;d.standard_steps=d.steps;d.steps=4;}
        else d.steps=d.standard_steps||20;
      }
      if(key==='h3_two_stage' && event.target.checked && d.turbo_mode){d.turbo_mode=false;d.steps=d.standard_steps||20;}
      d[key]=event.target.type==='checkbox'?event.target.checked:['h3_sampling','model','prompt','negative_prompt','size','resolution','ratio','image_urls','video_urls','audio_urls','first_frame','last_frame','output_format','optimize_mode','quality','background','aliyun_task_type','character_orientation','prompt_expansion_mode','source_task_id','target_language'].includes(key)?event.target.value:Number(event.target.value);
      changed();updateGenerationSummary(card);updateH3Output(card,el);if(['image_urls','video_urls','audio_urls','first_frame','last_frame'].includes(key))refreshReferenceMentions(card,el,key);if(['width','height'].includes(key))updateSizeFeedback(card);
    }
  });
  $('#canvas-world').addEventListener('change',async event=>{
    const el=event.target.closest('[data-card]');if(!el)return;const card=cardById(el.dataset.card);
    if((state.models.find(model=>model.id===card.model)?.kling_hdr&&event.target.dataset.field==='resolution')||['turbo_mode','h3_sampling','h3_upscale','h3_two_stage','h3_first_scale','aliyun_task_type','draft'].includes(event.target.dataset.field)){const field=event.target.dataset.field;const top=el.querySelector('.card-content').scrollTop;renderCard(card);el.querySelector('.card-content').scrollTop=top;el.querySelector('[data-field='+field+']').focus({preventScroll:true});return;}
    if(event.target.hasAttribute('data-credential')){
      card.credential_id=event.target.value;changed();renderCard(card);return;
    }
    if(event.target.hasAttribute('data-model-source') || event.target.dataset.field==='model'){
      const switchingSource=event.target.hasAttribute('data-model-source');
      if(switchingSource){
        if(window.directorCloud || !['local','cloud'].includes(event.target.value))return;
        card.model_source=event.target.value;
      }else{
        const model=state.models.find(m=>m.id===event.target.value&&m.type===card.type);
        if(!model || sourceForModel(model)!==generationSource(card))return;
        card.model=model.id;
      }
      const top=el.querySelector('.card-content').scrollTop,editorTop=el.querySelector('.generation-editor')?.scrollTop||0;
      renderCard(card);el.querySelector('.card-content').scrollTop=top;el.querySelector('.generation-editor').scrollTop=editorTop;
      el.querySelector(switchingSource?'[data-model-source]':'[data-field=model]').focus({preventScroll:true});changed();
    }
    if(event.target.dataset.hideJob){const id=event.target.dataset.hideJob;card.hiddenJobs=[...new Set([...(card.hiddenJobs||[]),id])];card.pins=(card.pins||[]).filter(p=>p!==id);if(card.selected===id)delete card.selected;renderResults(card);changed();}
    if(event.target.classList.contains('sync-pins')){card.syncPinPlayback=event.target.checked;changed();if(card.syncPinPlayback)startPins(card);}
    if(event.target.classList.contains('pin-limit')){card.pinLimit=Math.max(0,Math.min(8,Number(event.target.value)||0));card.pins=(card.pins||[]).slice(0,card.pinLimit);changed();renderResults(card);}
    if(event.target.classList.contains('ref-upload')){await addReferences(card,[...event.target.files]);}
  });
  $('#canvas-world').addEventListener('toggle',event=>{if(event.target.isConnected&&event.target.classList.contains('hidden-history')){cardById(event.target.closest('[data-card]').dataset.card).hiddenOpen=event.target.open;}if(event.target.isConnected&&event.target.classList.contains('history-details')){const card=cardById(event.target.closest('[data-card]').dataset.card);card.detailsOpen=event.target.open;}},true);
  $('#canvas-world').addEventListener('click',async event=>{
    const button=event.target.closest('button'),el=event.target.closest('[data-card]');if(!button||!el)return;
    const card=cardById(el.dataset.card);
    if(button.hasAttribute('data-card-layout')){
      if(window.directorPublicShare||state.project?.permission&&!['owner','editor','admin'].includes(state.project.permission.role))return;
      card.w=card.w>=760?480:920;position(card,el);renderConnections();changed();return;
    }
    if(button.hasAttribute('data-copy-enhanced')){
      const result=el.querySelector('.result-stage textarea');
      if(result)try{await navigator.clipboard.writeText(result.value);tell('增强提示词已复制');}
      catch{result.focus();result.select();tell('请复制已选中的提示词');}
      return;
    }
    if(button.hasAttribute('data-edit-dimensions')){
      const field=el.querySelector('.parameter-grid :is(select,input:not([type=checkbox])):enabled:not([readonly])');
      field?.scrollIntoView({block:'nearest',inline:'nearest',container:'nearest'});
      field?.focus({preventScroll:true});
      return;
    }
    if(button.dataset.h3Preset){const d=draft(card),[w,h]=button.dataset.h3Preset.split(',').map(Number);d.width=w;d.height=h;renderCard(card);changed();return;}
    if(button.dataset.refMention){insertReferenceMention(card,el,button.dataset.refMention);return;}
    if(button.dataset.copySource){try{await navigator.clipboard.writeText(button.dataset.copySource);tell('源地址已复制');}catch(e){tell('复制失败：'+e.message);}return;}
    if(button.classList.contains('copy-cloud-url')){try{await navigator.clipboard.writeText(card.url);tell('公网 URL 已复制');}catch(e){tell('复制失败：'+e.message);}return;}
    if(button.dataset.sizePreset){const [w,h]=button.dataset.sizePreset.split(',').map(Number);Object.assign(draft(card),{width:w,height:h});el.querySelector('[data-field=width]').value=w;el.querySelector('[data-field=height]').value=h;updateSizeFeedback(card);changed();return;}
    if(button.dataset.extractFrame){await extractFrame(card,button);return;}
    if(button.dataset.restoreJob){card.hiddenJobs=(card.hiddenJobs||[]).filter(id=>id!==button.dataset.restoreJob);card.selected=button.dataset.restoreJob;renderResults(card);changed();return;}
    if(button.dataset.disconnect){disconnect(button.dataset.disconnect);return;}
    if(button.dataset.cancelJob){
      const id=button.dataset.cancelJob;if(stoppingJobs.has(id))return;
      stoppingJobs.add(id);renderResults(card,true);
      try{await request('/api/generations/'+id+'/cancel',{});}
      catch(error){tell(error.message);}
      finally{stoppingJobs.delete(id);if(state.project&&cardById(card.id))renderResults(card,true);}
      return;
    }
    if(button.dataset.cloudRetry){const retry=cloudRetries.get(card.id+':'+button.dataset.cloudRetry);if(retry)await addCloudReferences(card,button.dataset.cloudRetry,[retry.file]);return;}
    if(button.dataset.cloudUpload){chooseCloudReferences(card,button);return;}
    if(button.dataset.useMaterial){await useMaterial(card,button.dataset.useMaterial);return;}
    if(button.classList.contains('choose-ref'))el.querySelector('.ref-upload').click();
    if(button.dataset.mode){if(!state.models.find(m=>m.id===card.model)?.modes.includes(button.dataset.mode))return;card.mode=button.dataset.mode;draft(card);renderCard(card);changed();}
    if(button.classList.contains('remove-card')){if(window.directorComments?.busy()){tell('请等待评论发送或上传完成');return;}const project=state.project;if(!await window.directorDialogs.confirm(card.type==='chat'?'移除此评论区卡片？评论记录仍会保留。':card.type==='asset'?'移除此素材卡片？':'移除此卡片？项目中的生成历史仍会保留。',{title:'移除卡片',acceptLabel:'移除卡片'}))return;if(state.project!==project||cardById(card.id)!==card)return;if(window.directorComments?.busy()){tell('请等待评论发送或上传完成');return;}state.project.body.canvas.connections=connections().filter(e=>e.source!==card.id&&e.target!==card.id);state.project.body.canvas.cards=cards().filter(c=>c.id!==card.id);renderCanvas();changed();}
    if(button.dataset.history){card.selected=button.dataset.history;card.detailsOpen=true;renderResults(card);changed();}
    if(button.dataset.unpin){card.pins=card.pins.filter(id=>id!==button.dataset.unpin);renderResults(card);changed();}
    if(button.classList.contains('pin-current')){const selected=card.selected||state.history.find(h=>h.body.card_id===card.id&&!(card.hiddenJobs||[]).includes(h.block_id))?.block_id;card.pins||=[];if(card.pins.includes(selected))return;if(card.pins.length>=(card.pinLimit??2)){tell('对比位已满，可增加数量或取消已有固定。');return;}card.pins.push(selected);renderResults(card);changed();}
    if(button.dataset.removeRef!==undefined){draft(card).refs.splice(Number(button.dataset.removeRef),1);renderCard(card);changed();}
    if(button.classList.contains('reuse-params')){const h=state.history.find(h=>h.block_id===button.dataset.job);const source=h.body.model.startsWith('si:')?'cloud':'local';if(window.directorCloud&&source==='local'){tell('请在桌面端复用本地显卡参数');return;}if(h.body.params?.source_task_id&&h.body.credential_id)card.credential_id=h.body.credential_id;card.model_source=source;card.model=h.body.model;card.mode=h.body.mode;card.drafts[card.mode]={...h.body.params,model:h.body.model,refs:[...h.body.refs],ref_info:h.body.ref_info||{}};renderCard(card);changed();}
    const draftJobId = button.dataset.finishDraft;
    if (draftJobId || button.classList.contains('generate')) {
      if (generationFeedback.get(card.id)?.pending) return;
      const draftJob = draftJobId && state.history.find(row => row.block_id === draftJobId && row.body.card_id === card.id);
      if (draftJobId && !draftJob) return;
      if (draftJob && Date.now() >= draftJob.body.draft_expires_at) { refreshDraftExpiry(); return; }
      const finalResolution = draftJob && button.closest('.draft-result').querySelector('[data-draft-resolution]').value;
      if (!draftJob) {
        if(!availableCardModel(card)){tell('请选择当前生成方式可用的模型');return;}
        const dimensionError=updateSizeFeedback(card);if(dimensionError){el.querySelector('.size-help').scrollIntoView({block:'center'});tell(dimensionError);return;}
      }
      const project=state.project;
      const attempt={pending:true,failed:false,message:'保存并提交…'};
      generationFeedback.set(card.id,attempt);
      paintGenerationFeedback(card.id);
      const outputStorage=window.directorCloud||$('#asset-import-mode').value==='cloud'?'cloud':'local';
      try{
        await save();
        if(state.project!==project||!cardById(card.id))return;
        const params = draftJob
          ? {model: draftJob.body.model, draft_job_id: draftJobId, resolution: finalResolution}
          : {...structuredClone(draft(card)), credential_id: card.credential_id, mode: card.mode};
        // Switching providers may hide references. Keep them in the saved
        // draft, but never send hidden media to the newly selected model.
        if(!draftJob && params.model?.startsWith('si:')){
          for(const field of ['image_urls','video_urls','audio_urls','first_frame','last_frame','source_task_id']){
            if(!el.querySelector('[data-field="'+field+'"]'))delete params[field];
          }
        }
        const row = await request(`/api/projects/${project.block_id}/generate`, {
          ...params, card_id: card.id, request_id: uid(), output_storage: outputStorage
        });
        const currentCard=state.project===project&&cardById(card.id);
        if(!currentCard)return;
        currentCard.selected=row.block_id;
        changed();
        const exists=state.history.some(item=>item.block_id===row.block_id);
        applyHistory(exists?state.history:[row,...state.history],currentCard);
        renderQueue();
        attempt.failed=!!row.body.error;
        attempt.message=row.body.error||(row.body.provider==='service-inference'?`已使用 AK「${row.body.credential_name||'原有 Key'}」提交到云端；结果会自动保存到${row.body.output_storage==='cloud'?'云存储'+(row.body.storage_profile_name?'（'+row.body.storage_profile_name+'）':''):'本机'}。`:'已提交到本地 ComfyUI，结果会自动出现。');
      }catch(error){
        attempt.failed=true;
        attempt.message=error.message||'提交生成失败';
      }finally{
        attempt.pending=false;
        if(state.project===project)paintGenerationFeedback(card.id);
      }
      if(attempt.failed&&state.project===project&&cardById(card.id)){
        await window.directorDialogs.alert(attempt.message,{title:'生成失败'});
      }
    }
  });
  // Selection is transient; only the resulting connections are saved.
  let boxImport = null;
  const boxButton = $('#box-import');
  const boxOverlay = document.createElement('div');
  boxOverlay.className = 'canvas-selection-box';
  boxOverlay.hidden = true;
  $('#canvas').append(boxOverlay);
  function canBoxImport() {
    return state.project && !window.directorPublicShare && !state.conflict &&
      (!state.project.permission || ['owner','editor','admin'].includes(state.project.permission.role));
  }
  function cancelBoxImport() {
    if(boxImport?.pointer!==undefined && $('#canvas').hasPointerCapture(boxImport.pointer))$('#canvas').releasePointerCapture(boxImport.pointer);
    boxImport = null; boxOverlay.hidden = true;
    boxButton.setAttribute('aria-pressed','false');
    $('#canvas').classList.remove('box-import-active');
    for(const el of document.querySelectorAll('.box-import-selected'))el.classList.remove('box-import-selected');
  }
  function toggleBoxImport() {
    if(boxImport){cancelBoxImport();tell('已取消框选引入');return;}
    if(!canBoxImport()){tell('当前画布不可编辑');return;}
    if(drag || wireDrag)return;
    boxImport={project:state.project.block_id,phase:'select',ids:[]};
    keyboardPort=null;
    boxButton.setAttribute('aria-pressed','true');
    $('#canvas').classList.add('box-import-active');
    $('#canvas').focus({preventScroll:true});
    tell('拖动框选来源卡片，然后点击目标卡片引入；B 或 Esc 取消');
  }
  function boxPoint(event) {
    const r=$('#canvas').getBoundingClientRect(),v=state.project.body.canvas.viewport;
    return {x:(event.clientX-r.left-v.x)/v.zoom,y:(event.clientY-r.top-v.y)/v.zoom};
  }
  function updateBoxImport(event) {
    const end=boxPoint(event),start=boxImport.start;
    const rect={x:Math.min(start.x,end.x),y:Math.min(start.y,end.y),w:Math.abs(start.x-end.x),h:Math.abs(start.y-end.y)};
    const v=state.project.body.canvas.viewport;
    Object.assign(boxOverlay.style,{left:(rect.x*v.zoom+v.x)+'px',top:(rect.y*v.zoom+v.y)+'px',width:(rect.w*v.zoom)+'px',height:(rect.h*v.zoom)+'px'});
    boxImport.ids=cards().filter(c=>c.x<rect.x+rect.w && c.x+c.w>rect.x && c.y<rect.y+rect.h && c.y+c.h>rect.y).map(c=>c.id);
    for(const el of document.querySelectorAll('.generation-card[data-card]'))el.classList.toggle('box-import-selected',boxImport.ids.includes(el.dataset.card));
  }
  function importBoxSelection(target) {
    if(!canBoxImport() || boxImport?.project!==state.project.block_id){cancelBoxImport();return;}
    const sources=boxImport.ids.filter(id=>id!==target && cardById(id) && !connections().some(e=>e.source===id&&e.target===target));
    if(!sources.length){tell('没有可新增的来源，请选择其他目标卡片，或按 B 重新框选');return;}
    if(connections().length+sources.length>1000){tell('连接线超过 1000 条，请减少选择或断开已有连线');return;}
    for(const source of sources)connections().push({id:uid(),source,target});
    cancelBoxImport();renderConnections();renderLibraries();changed();
    tell('已引入 '+sources.length+' 张来源卡片，可在目标卡片的引入素材库中使用');
  }
  boxButton.onclick=toggleBoxImport;
  document.addEventListener('keydown',event=>{
    if($('#editor').hidden || !state.project || document.querySelector('dialog[open]'))return;
    if(event.key==='Escape' && boxImport){event.preventDefault();cancelBoxImport();tell('已取消框选引入');return;}
    if(event.target.closest('input,textarea,select,[contenteditable]:not([contenteditable="false"])') || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || event.repeat)return;
    if(event.key.toLowerCase()==='b'){event.preventDefault();toggleBoxImport();}
  });
  $('#canvas').addEventListener('pointerdown',event=>{
    if(!boxImport)return;
    if(!canBoxImport() || boxImport.project!==state.project?.block_id){cancelBoxImport();return;}
    if(event.button!==0)return;
    event.preventDefault();event.stopImmediatePropagation();
    if(boxImport.phase==='target'){boxImport.suppressClick=false;return;}
    boxImport.start=boxPoint(event);boxImport.pointer=event.pointerId;boxImport.phase='drawing';
    boxOverlay.hidden=false;$('#canvas').setPointerCapture(event.pointerId);updateBoxImport(event);
  },true);
  $('#canvas').addEventListener('pointermove',event=>{
    if(boxImport?.phase!=='drawing' || event.pointerId!==boxImport.pointer)return;
    event.preventDefault();event.stopImmediatePropagation();updateBoxImport(event);
  },true);
  $('#canvas').addEventListener('pointerup',event=>{
    if(!boxImport)return;
    event.preventDefault();event.stopImmediatePropagation();
    if(boxImport.phase!=='drawing' || event.pointerId!==boxImport.pointer)return;
    updateBoxImport(event);boxOverlay.hidden=true;
    if($('#canvas').hasPointerCapture(event.pointerId))$('#canvas').releasePointerCapture(event.pointerId);
    boxImport.phase=boxImport.ids.length?'target':'select';boxImport.suppressClick=true;
    tell(boxImport.ids.length?'已选 '+boxImport.ids.length+' 张卡片，请点击目标卡片引入；Esc 取消':'未选中卡片，请重新拖动框选');
  },true);
  $('#canvas').addEventListener('click',event=>{
    if(!boxImport)return;
    event.preventDefault();event.stopImmediatePropagation();
    if(boxImport.suppressClick){boxImport.suppressClick=false;return;}
    const target=event.target.closest('.generation-card[data-card]');
    if(boxImport.phase==='target' && target)importBoxSelection(target.dataset.card);
  },true);
  $('#canvas').addEventListener('pointercancel',()=>{if(boxImport){cancelBoxImport();tell('已取消框选引入');}},true);
  $('#canvas').onpointerdown=event=>{
    if(event.button!==0&&event.button!==1)return;
    const cardEl=event.target.closest('[data-card]'),handle=event.target.closest('[data-resize]');
    const port=event.target.closest('[data-port]');
    if(port&&event.button===0){event.preventDefault();const c=cardById(cardEl.dataset.card);wireDrag={id:c.id,side:port.dataset.port,...portPoint(c,port.dataset.port)};$('#canvas').setPointerCapture(event.pointerId);renderConnections();return;}
    const heading=event.target.closest('.card-heading');
    if(cardEl&&!handle&&(!heading||event.target.closest('button')))return;
    if(!cardEl&&event.target!==$('#canvas')&&event.target!==$('#canvas-world'))return;
    event.preventDefault();
    const card=cardEl?cardById(cardEl.dataset.card):null;
    drag={px:event.clientX,py:event.clientY,card,el:cardEl,dir:handle?.dataset.resize,original:structuredClone(card||state.project.body.canvas.viewport)};
    $('#canvas').setPointerCapture(event.pointerId);if(cardEl)cardEl.style.zIndex=10;
  };
  $('#canvas').onpointermove=event=>{
    if(wireDrag){const v=state.project.body.canvas.viewport,r=$('#canvas').getBoundingClientRect();wireDrag.x=(event.clientX-r.left-v.x)/v.zoom;wireDrag.y=(event.clientY-r.top-v.y)/v.zoom;renderConnections();return;}
    if(!drag)return;const v=state.project.body.canvas.viewport,dx=(event.clientX-drag.px)/v.zoom,dy=(event.clientY-drag.py)/v.zoom,o=drag.original,c=drag.card;
    if(!c){
      if(!drag.moved&&event.clientX===drag.px&&event.clientY===drag.py)return;
      drag.moved=true;
      v.x=o.x+event.clientX-drag.px;v.y=o.y+event.clientY-drag.py;
      moveViewport(true);
      return;
    }
    if(!drag.dir){c.x=o.x+dx;c.y=o.y+dy;}else{
      if(drag.dir.includes('e'))c.w=Math.max(380,Math.min(3000,o.w+dx));
      if(drag.dir.includes('s'))c.h=Math.max(c.type==='asset'?200:520,Math.min(4000,o.h+dy));
      if(drag.dir.includes('w')){c.w=Math.max(380,Math.min(3000,o.w-dx));c.x=o.x+o.w-c.w;}
      if(drag.dir.includes('n')){c.h=Math.max(c.type==='asset'?200:520,Math.min(4000,o.h-dy));c.y=o.y+o.h-c.h;}
    }position(c,drag.el);renderConnections();
  };
  function finishDrag(){
    if(!drag)return;
    const {card,el,moved}=drag;
    if(el)el.style.zIndex='';
    drag=null;
    if(card)changed();
    else if(moved)viewWriter?.schedule();
  }
  $('#canvas').onpointerup=event=>{
    if(wireDrag){const port=document.elementFromPoint(event.clientX,event.clientY)?.closest('[data-port]'),start=wireDrag;wireDrag=null;
      if(port&&port.dataset.port!==start.side){const other=port.closest('[data-card]').dataset.card;connectCards(start.side==='output'?start.id:other,start.side==='output'?other:start.id);}
      renderConnections();return;
    }finishDrag();
  };
  $('#canvas').onpointercancel=()=>{wireDrag=null;renderConnections();finishDrag();};
  $('#canvas-world').addEventListener('dblclick',event=>{const line=event.target.closest('[data-edge]');if(line)disconnect(line.dataset.edge);});
  $('#canvas-world').addEventListener('keydown',event=>{
    if(event.key==='Escape'){wireDrag=null;keyboardPort=null;renderConnections();return;}
    const port=event.target.closest('[data-port]');if(!port||!['Enter',' '].includes(event.key))return;event.preventDefault();
    const selected={id:port.closest('[data-card]').dataset.card,side:port.dataset.port};
    if(keyboardPort&&keyboardPort.side!==selected.side){connectCards(selected.side==='input'?keyboardPort.id:selected.id,selected.side==='input'?selected.id:keyboardPort.id);keyboardPort=null;}
    else{keyboardPort=selected;tell('已选连接点，请聚焦另一张卡片的对应连接点并按 Enter');}
  });
  const zoomSensitivityKey='director-canvas-zoom-sensitivity';
  const zoomSensitivityOptions=[1,2,4,6,8,12,20];
  const desktopZoomPreference=!!window.directorDesktop?.isDesktop;
  let zoomSensitivity=6;
  try{
    // Desktop uses a new loopback port on launch; cookies survive that port change.
    const stored=desktopZoomPreference?document.cookie.split('; ').find(row=>row.startsWith(zoomSensitivityKey+'='))?.split('=')[1]:localStorage.getItem(zoomSensitivityKey);
    const saved=Number(stored);
    if(zoomSensitivityOptions.includes(saved))zoomSensitivity=saved;
  }catch{}
  $('#zoom-sensitivity').value=String(zoomSensitivity);
  $('#zoom-sensitivity').onchange=event=>{
    const value=Number(event.target.value);
    if(!zoomSensitivityOptions.includes(value))return;
    zoomSensitivity=value;
    try{
      if(desktopZoomPreference){
        document.cookie=zoomSensitivityKey+'='+value+'; Path=/; Max-Age=31536000; SameSite=Strict';
        if(!document.cookie.split('; ').includes(zoomSensitivityKey+'='+value))throw Error('Preference unavailable');
      }else localStorage.setItem(zoomSensitivityKey,String(value));
    }
    catch{tell('缩放灵敏度已生效，但当前浏览器无法保存设置。');}
  };
  function zoom(factor,px,py){const v=state.project.body.canvas.viewport,old=v.zoom;v.zoom=Math.max(.15,Math.min(3,old*factor));v.x=px-(px-v.x)*v.zoom/old;v.y=py-(py-v.y)*v.zoom/old;moveViewport();}
  $('#canvas').addEventListener('wheel',event=>{
    if(!state.project)return;
    if(boxImport?.phase==='drawing'){event.preventDefault();return;}
    if(event.target.closest('textarea')){
      // Keep native text scrolling, including at its boundaries; never pan/zoom here.
      if(event.ctrlKey||event.metaKey)event.preventDefault();
      return;
    }
    // Card content owns native scrolling; its padding also scrolls the outer card.
    if(!event.ctrlKey&&event.target.closest('.card-content,.generation-editor,.generation-submit,.asset-content,.imported-items,.ref-list,.history-strip,.pinned-results,.hidden-items'))return;
    event.preventDefault();
    const canvas=$('#canvas'),r=canvas.getBoundingClientRect();
    const unit=event.deltaMode===1?16:event.deltaMode===2?canvas.clientHeight:1;
    // Trackpad pinch is delivered as Ctrl+wheel; two-finger scrolling pans.
    if(event.ctrlKey){zoom(Math.exp(-event.deltaY*unit*.001*zoomSensitivity),event.clientX-r.left,event.clientY-r.top);return;}
    const v=state.project.body.canvas.viewport;
    v.x-=event.deltaX*(event.deltaMode===2?canvas.clientWidth:unit);
    v.y-=event.deltaY*unit;
    moveViewport();
  },{passive:false});
  $('#zoom-in').onclick=()=>zoom(1.2,$('#canvas').clientWidth/2,$('#canvas').clientHeight/2);
  $('#zoom-out').onclick=()=>zoom(1/1.2,$('#canvas').clientWidth/2,$('#canvas').clientHeight/2);
  $('#zoom-reset').onclick=()=>zoom(1/state.project.body.canvas.viewport.zoom,$('#canvas').clientWidth/2,$('#canvas').clientHeight/2);
  $('#fit-cards').onclick=()=>{if(!cards().length)return;const minX=Math.min(...cards().map(c=>c.x)),minY=Math.min(...cards().map(c=>c.y)),maxX=Math.max(...cards().map(c=>c.x+c.w)),maxY=Math.max(...cards().map(c=>c.y+c.h));const z=Math.max(.15,Math.min(1,($('#canvas').clientWidth-100)/(maxX-minX),($('#canvas').clientHeight-80)/(maxY-minY)));Object.assign(state.project.body.canvas.viewport,{zoom:z,x:50-minX*z,y:40-minY*z});moveViewport();};
  $('#export-draft').onclick=()=>{const url=URL.createObjectURL(new Blob([JSON.stringify(state.project,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download=state.project.block_id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
  $('#new-project').onclick=()=>openDialog();$('#edit-project').onclick=()=>openDialog(true);
  $('#studio-message').onclick=()=>tell('');
  $('#project-list').onclick=event=>{const tile=event.target.closest('[data-project]');if(tile)openProject(tile.dataset.project).catch(e=>tell(e.message));if(event.target.closest('#empty-create'))openDialog();};
  $('#project-search').oninput=renderProjects;
  $('#back-dashboard').onclick=()=>dashboard().catch(e=>tell(e.message));
  async function addReferences(card,files){
    if(importing)return;
    const project=state.project,d=draft(card),limit=referenceLimit(card);
    if(d.refs.length+files.length>limit){tell(`当前模式最多 ${limit} 项参考素材`);return;}
    importing=true;
    try{for(const file of files){checkRefCount(card,d,file.type);const asset=await uploadMedia(file);if(state.project!==project)throw Error('项目已切换，已停止添加参考素材');rememberRef(d,asset);d.refs.push(asset.id);changed();}renderCard(card);}
    catch(error){tell(error.message);if(state.project===project)renderCard(card);}
    finally{importing=false;}
  }
  async function importAssets(files,point){
    if(!state.project||importing)return;
    if(cards().length+files.length>200){tell('当前画布最多 200 张卡片');return;}
    const cloud=window.directorCloud||$('#asset-import-mode').value==='cloud';
    const project=state.project,v=project.body.canvas.viewport,r=$('#canvas').getBoundingClientRect();
    const x=point?(point.x-r.left-v.x)/v.zoom:cards().length?Math.max(...cards().map(c=>c.x+c.w))+80:(40-v.x)/v.zoom;
    const y=point?(point.y-r.top-v.y)/v.zoom:(40-v.y)/v.zoom;
    importing=true;$('#add-assets').disabled=true;
    try{
      for(let i=0;i<files.length;i++){
        tell(`正在导入 ${i+1}/${files.length}：${files[i].name}`);
        const asset=cloud?await window.directorStorage.uploadFile(files[i],tell,project.block_id,{index:i+1,total:files.length}):await uploadMedia(files[i]);
        if(state.project!==project)throw Error('项目已切换，已停止导入');
        const card={id:uid(),type:'asset',mode:'media',asset_id:asset.id,...(cloud?{storage:'cloud',url:asset.url,provider:asset.provider}:{}),name:asset.name,mime:asset.mime,size:asset.size,x:x+(i%3)*500,y:y+Math.floor(i/3)*400,w:420,h:asset.mime.startsWith('audio/')?240:360};
        cards().push(card);const el=document.createElement('article');el.className='generation-card';el.dataset.card=card.id;$('#canvas-world').append(el);renderCard(card);changed();$('#canvas-empty').hidden=true;
      }
      if(!point){v.x=40-x*v.zoom;v.y=40-y*v.zoom;moveViewport();}
      tell('');await save();
    }catch(error){tell(error.message);}
    finally{importing=false;$('#add-assets').disabled=false;$('#asset-upload').value='';}
  }
  const cloudRetries=new Map();
  // Keep the picker outside the canvas so a save or collaboration refresh cannot replace it.
  const cloudPicker = document.createElement('input');
  cloudPicker.type = 'file';
  cloudPicker.id = 'cloud-reference-picker';
  cloudPicker.hidden = true;
  document.body.append(cloudPicker);
  function chooseCloudReferences(card, button) {
    const project = state.project, {id, model, mode} = card, key = button.dataset.cloudUpload;
    cloudPicker.accept = button.dataset.cloudAccept;
    cloudPicker.multiple = button.hasAttribute('data-cloud-multiple');
    cloudPicker.value = '';
    cloudPicker.onchange = async () => {
      const files = [...cloudPicker.files];
      cloudPicker.value = '';
      cloudPicker.onchange = null;
      if (!files.length) return;
      const currentCard = () => state.project === project && cardById(id);
      if (!currentCard()) return;
      if (window.directorEditing && !await window.directorEditing.claim('card:' + id)) {
        tell('未取得此卡片的编辑权限，请重试');
        return;
      }
      const current = currentCard();
      if (current?.model !== model || current?.mode !== mode) {
        tell('项目或卡片模式已切换，请重新选择文件');
        return;
      }
      await addCloudReferences(current, key, files);
    };
    cloudPicker.oncancel = () => { cloudPicker.onchange = null; };
    cloudPicker.click();
  }
  async function addCloudReferences(card,key,files){
    if(importing||!files.length)return;
    const d=draft(card),project=state.project,mode=card.mode,model=card.model,spec=state.models.find(m=>m.id===model);
    const single=['first_frame','last_frame'].includes(key)||(spec.type==='audio'&&(mode!=='reference'||key!=='audio_urls'))||((spec.video_api==='wan'||['kling','aliyun-video'].includes(spec.native_api))&&mode==='edit'&&key==='video_urls');
    const kind=(cloudReferenceFields[key]||'image')+'/';
    if(files.some(f=>!f.type.startsWith(kind))){tell('请选择对应类型的素材');return;}
    const countError=single?(files.length>1?'此字段最多 1 项素材':''):cloudReferenceCountError(spec,mode,d,key,files.length);
    if(countError){tell(countError);return;}
    importing=true;
    try{for(const file of files){
      cloudRetries.set(card.id+':'+key,{file,model,mode:card.mode});
      const result=await window.directorStorage.uploadFile(file,tell,project.block_id,{index:files.indexOf(file)+1,total:files.length});
      cloudRetries.delete(card.id+':'+key);
      if(state.project!==project||!cardById(card.id)||card.model!==model||card.mode!==mode)throw Error('素材已上传；卡片已切换，请在原模式重新选择文件');
      const current=draft(card);
      const error=single?'':cloudReferenceCountError(spec,mode,current,key,1);
      if(error)throw Error(error);
      current[key]=single?result.url:[current[key],result.url].filter(Boolean).join('\n');changed();
    }tell('直传完成，公网 URL 已填入参考素材');}
    catch(e){tell(e.message);}finally{importing=false;if(state.project===project&&cardById(card.id))renderCard(card);}
  }
  function receiveFiles(files,target,point){
    if($('#project-dialog').open){addCovers(files);return;}
    if(!state.project)return;
    const cloud=target.closest('.cloud-ref-zone');if(cloud){addCloudReferences(cardById(cloud.closest('[data-card]').dataset.card),cloud.dataset.cloudField,files);return;}
    const ref=target.closest('.ref-zone');
    if(ref){addReferences(cardById(ref.closest('[data-card]').dataset.card),files);return;}
    importAssets(files,point);
  }
  $('#asset-import-mode').onchange=()=>{$('#add-assets').textContent=$('#asset-import-mode').value==='cloud'?'＋ 选择素材直传':'＋ 导入素材';};
  $('#add-assets').onclick=()=>$('#asset-upload').click();
  $('#asset-upload').onchange=event=>importAssets([...event.target.files]);
  document.addEventListener('dragover',event=>{
    if(event.target.closest('#generation-chat')||!event.dataTransfer?.types.includes('Files'))return;
    event.preventDefault();event.dataTransfer.dropEffect='copy';
    const zone=event.target.closest('.ref-zone')||($('#project-dialog').open?$('#project-dialog'):state.project?$('#canvas'):null);
    document.querySelectorAll('.file-dragover').forEach(el=>{if(el!==zone)el.classList.remove('file-dragover');});zone?.classList.add('file-dragover');
  });
  document.addEventListener('dragleave',event=>{if(!event.relatedTarget)document.querySelectorAll('.file-dragover').forEach(el=>el.classList.remove('file-dragover'));});
  document.addEventListener('drop',event=>{
    document.querySelectorAll('.file-dragover').forEach(el=>el.classList.remove('file-dragover'));
    if(event.target.closest('#generation-chat'))return;
    const files=[...(event.dataTransfer?.files||[])];if(!files.length)return;
    event.preventDefault();receiveFiles(files,event.target,{x:event.clientX,y:event.clientY});
  });
  document.addEventListener('paste',event=>{
    if(event.target.closest('#generation-chat'))return;
    const files=[...(event.clipboardData?.files||[])];if(!files.length)return;
    if(!state.project&&!$('#project-dialog').open)return;
    event.preventDefault();receiveFiles(files,event.target);
  });
  $('#canvas-world').addEventListener('error',event=>{const el=event.target.closest('.asset-card');if(el)el.querySelector('.media-error').hidden=false;},true);
  $('#add-chat').onclick=async()=>{const b=$('#add-chat');b.disabled=true;try{await addChat();}catch(e){tell(e.message);}finally{b.disabled=false;}};
  $('#add-image').onclick=()=>addCard('image');$('#add-video').onclick=()=>addCard('video');$('#add-audio').onclick=()=>addCard('audio');
  $('.studio-brand').onclick=event=>{event.preventDefault();dashboard().catch(e=>tell(e.message));};
  const generationChat = $('#generation-chat');
  const chatForm = $('#generation-chat-form');
  const chatPrompt = $('#generation-chat-prompt');
  const chatModel = $('#generation-chat-model');
  const chatModelLabel = $('#generation-chat-model-label');
  const chatWanOption = $('#generation-chat-wan-option');
  const chatWanAllowlist = $('#generation-chat-wan-allowlist');
  const chatSource = $('#generation-chat-source');
  const chatStatus = $('#generation-chat-status');
  const chatHistory = $('#generation-chat-history');
  const chatPicker = $('#generation-chat-picker');
  const dialogueForm = $('#canvas-dialogue-form');
  const documentsPanel = $('#canvas-documents');
  const chatModes = $('#canvas-chat-modes');
  const materialDragType = 'application/x-director-canvas-material';
  const chatMediaKinds = {image:'图片',video:'视频',audio:'音频'};
  const preferredMedia = Object.fromEntries(['image','video'].map(type => [type, {
    select: $('#canvas-dialogue-'+type+'-model'), label: $('#canvas-dialogue-'+type+'-label'),
    name: type==='image'?'生图':'视频', options: new Map()
  }]));
  let chatReferences = [], chatReferenceNumber = 0, chatHistoryMarkup = null;
  let chatModelOptions = new Map(), pendingChatRequest = null, sendingChat = false;
  let chatMode = 'dialogue';
  const canvasDialogue = window.createCanvasDialogue({request, esc, uid, date, changed: renderGenerationChat,
    showDocuments: () => selectChatMode('documents'), usePrompt: useGenerationPrompt,
    generationContext: canvasGenerationContext, materials: generationChatMaterials, executeGeneration: executeDialogueGeneration, executeRunTask,
    generationJobs: () => new Map(state.history.map(row=>[row.block_id,row])), canRunGeneration: () => state.jobHistoryReady && dialogueCanGenerate(),
    generationBusy: () => sendingChat||importing,
    requestedModel, modelPreference: dialogueModelPreference, switchMediaModel});
  chatModes.onclick = event => {
    const button = event.target.closest('[data-canvas-chat-mode]');
    if (button) selectChatMode(button.dataset.canvasChatMode);
  };

  function closeChatTools() {
    for (const tool of generationChat.querySelectorAll('.canvas-composer-tool[open]')) tool.open = false;
  }
  document.addEventListener('pointerdown', event => {
    if (!generationChat.hidden && !event.target.closest('.canvas-composer-tool')) closeChatTools();
  });
  generationChat.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    const tool = generationChat.querySelector('form:not([hidden]) .canvas-composer-tool[open]');
    if (!tool) return;
    event.preventDefault();
    event.stopPropagation();
    tool.open = false;
    tool.querySelector('summary').focus();
  });
  function selectChatMode(mode){
    if (chatMode !== mode) closeChatTools();
    chatMode = mode;
    renderGenerationChat();
    if(mode==='dialogue')canvasDialogue.activate();
    if(mode==='documents')canvasDialogue.openDocuments();
  }
  async function useGenerationPrompt(content){
    if(!canBoxImport()||sendingChat)return;
    const project=state.project;
    if(!content.trim()||content.length>chatPrompt.maxLength){tell('生成提示词需为 1–12000 字符');return;}
    if(chatPrompt.value&&chatPrompt.value!==content&&!await window.directorDialogs.confirm('替换当前生成提示词？',
      {title:'用作提示词',acceptLabel:'替换'}))return;
    if(state.project!==project||sendingChat||!canBoxImport())return;
    selectChatMode('generation');
    chatPrompt.value=content;
    chatPrompt.focus();
  }

  function materialHandle(key) {
    return `<button type="button" class="quiet generation-chat-drag" draggable="true" data-chat-material="${esc(key)}" title="拖到生成聊天，或点击添加">＋ 参考</button>`;
  }
  function chatCloudReference(value){
    return typeof value==='string'&&/^\/(?:hotpoor\/director\/)?api\/storage\/uploads\/[0-9a-f]{32}\/read$/.test(value)?value.replace(/^\/hotpoor\/director/,''):publicMediaUrl(value);
  }
  function generationChatMaterials() {
    const materials = new Map();
    const canvasCards = new Map(cards().map(card => [card.id,card]));
    for(const card of canvasCards.values()){
      if(card.type!=='asset'||!chatMediaKinds[card.mime?.split('/')[0]])continue;
      const key = 'canvas:'+card.id;
      materials.set(key,{key,name:cardName(card),mime:card.mime,asset:card.storage==='cloud'?null:card.asset_id,
        url:card.storage==='cloud'?chatCloudReference(card.url):'/api/assets/'+card.asset_id,cloud:card.storage==='cloud',
        previewUrl:card.storage==='cloud'&&card.mime.startsWith('image/')?'/api/storage/uploads/'+card.asset_id+'/image':null});
    }
    for(const row of state.history){
      if(row.body.status!=='completed'||!canvasCards.has(row.body.card_id))continue;
      for(const [index,output] of row.body.outputs.entries()){
        const key = 'output:'+row.block_id+':'+index;
        const remote=chatCloudReference(output.remote_url);
        materials.set(key,{key,name:cardName(canvasCards.get(row.body.card_id))+' · '+date(row.createtime)+' · 结果 '+(index+1),
          mime:output.mime||(row.body.type==='video'?'video/mp4':'image/png'),url:remote||outputUrl(row,index),
          cloud:Boolean(remote),previewUrl:remote?.startsWith('/api/storage/uploads/')?remote.replace(/\/read$/,'/image'):null});
      }
    }
    return materials;
  }
  function renderChatPicker(){
    if(generationChat.hidden||!chatPicker.open||!state.project)return;
    const candidates = [...generationChatMaterials().values()].filter(m=>m.url);
    const markup = (!window.directorPublicShare?'<button type="button" class="quiet" data-chat-inspect-materials>用 LLM 查看画布素材</button>':'')+
      (candidates.map(m=>`<button type="button" class="quiet" data-chat-material="${esc(m.key)}" draggable="true" title="${esc(m.name)}">${chatMediaKinds[m.mime.split('/')[0]]} · ${esc(m.name)}</button>`).join('')||'<small>画布暂无素材</small>');
    const target = $('#generation-chat-materials');
    if(target._markup!==markup){target.innerHTML=markup;target._markup=markup;}
    for(const button of target.querySelectorAll('button'))button.disabled=sendingChat||chatReferences.some(ref=>ref.key===button.dataset.chatMaterial);
  }
  function renderChatReferences(){
    $('#generation-chat-references').innerHTML=chatReferences.map(ref=>{
      const preview = ref.mime.startsWith('image/')?`<img src="${esc(ref.url)}" alt="" loading="lazy">`:'';
      return `<div class="generation-chat-reference">${preview}<button type="button" class="quiet" data-chat-insert="${ref.number}" title="${esc(ref.name)}" ${sendingChat?'disabled':''}><span>@素材${ref.number}</span><span>${esc(ref.name)}</span></button><button type="button" class="quiet" data-chat-remove="${ref.number}" aria-label="移除素材${ref.number}" ${sendingChat?'disabled':''}>✕</button></div>`;
    }).join('');
    renderChatPicker();
  }
  function generationSelections(source){
    const inventory=state.inferenceCredentials;
    const keys=(inventory?.keys||[]).filter(key=>inventory.enabled_key_ids?.includes(key.id));
    const choices = [];
    for(const model of state.models){
      if(model.type==='audio'||model.output_type==='text'||model.h3_regeneration)continue;
      if(source&&sourceForModel(model)!==source)continue;
      const compatible = model.provider==='service-inference'?keys.filter(key=>model.credential_ids?.includes(key.id)):[null];
      for(const key of compatible)choices.push({model,key});
    }
    return choices;
  }
  function dialogueModelPreference(type,value){
    if(!state.user?.user_id||!state.project?.block_id)return;
    const storageKey='director.canvas-model:'+state.user.user_id+':'+state.project.block_id+':'+type;
    try{
      if(value!==undefined)localStorage.setItem(storageKey,JSON.stringify(value));
      return JSON.parse(localStorage.getItem(storageKey));
    }catch{}
  }
  function requestedModel(message,models,switchOnly=false){
    const instruction=message.split(/(?:^|\n)[ \t]*(?:提示词|prompt)[ \t]*[：:]/i)[0];
    if(!switchOnly&&/^\s*(?:怎么|如何|能否|是否可以|(?:what|how)\b)/i.test(instruction))return;
    const cue=switchOnly
      ? /^\s*(?:请\s*)?(?:(?:把|将)?\s*(?:LLM|对话|生图|图片|视频)(?:模型)?\s*)?(?:切换(?:到|为|成)?|改用|换用|换成|设置为|switch\s+to)\s*/i
      : /(?:^|[，,。；;\n]|并|然后)\s*(?:(?:请|帮我|给我|替我|这轮|本轮|麻烦|直接|再)\s*)*(?:(?:LLM|对话|生图|图片|视频)\s*)?(?:切换(?:到|为|成)?|改用|换用|模型\s*[：:=]|使用|用|use\b|switch\s+to\b)\s*/gi;
    const tails=(switchOnly?[instruction.match(cue)].filter(Boolean):[...instruction.matchAll(cue)])
      .map(match=>instruction.slice(match.index+match[0].length).replace(/^\s*[`"'“「『]?\s*/,''));
    if(!tails.length)return;
    const matches=new Map();
    for(const model of models){
      const id=model.id.replace(/^si:/,'');
      const shortId=id.replace(/^(?:dola-)/i,'').replace(/-\d{6,8}(?=-|$)/g,'');
      const aliases=new Set([model.id,id,model.remote_model,model.name,shortId]);
      for(const alias of aliases){
        const words=alias?.replace(/\s*·\s*云端$/,'').match(/[A-Za-z0-9]+/g);
        if(!words?.length)continue;
        const length=words.join('').length;
        const pattern=new RegExp('^'+words.join('[\\s_.:/\\-‐‑–—]*')+'(?![A-Za-z0-9_.:/-])','i');
        if(tails.some(tail=>{
          const match=pattern.exec(tail);
          return match&&(!switchOnly||/^[`"'”」』]?\s*(?:模型)?\s*[。！!]?\s*$/.test(tail.slice(match[0].length)));
        }))matches.set(model.id,Math.max(matches.get(model.id)||0,length));
      }
    }
    const longest=Math.max(...matches.values());
    const best=[...matches].filter(([,length])=>length===longest);
    if(best.length===1)return best[0][0];
  }
  function mediaChoiceValue({model,key}){
    return model.id+'|'+(key?.id||'');
  }
  function syncPreferredMedia(type,save=false){
    const {select,label,name,options}=preferredMedia[type];
    const choice=options.get(select.value);
    if(save&&choice)dialogueModelPreference(type,select.value);
    label.textContent=choice?.model.name||(options.size?'重新选择':'未配置');
    const trigger=label.closest('summary');
    trigger.title=select.selectedOptions[0]?.textContent||'选择优选'+name+'模型';
    trigger.setAttribute('aria-label',choice?'优选'+name+'模型 '+choice.model.name+'，切换模型或应用 AK':'选择优选'+name+'模型');
  }
  function refreshPreferredMedia(){
    const choices=dialogueCanGenerate()?generationSelections(window.directorCloud?'cloud':null):[];
    for(const [type,control] of Object.entries(preferredMedia)){
      const {select,name}=control;
      const previous=dialogueModelPreference(type)||select.value;
      control.options=new Map(choices.filter(({model})=>model.type===type).map(choice=>[mediaChoiceValue(choice),choice]));
      const available=control.options.has(previous);
      const placeholder=new Option(control.options.size?'请选择优选'+name+'模型':'没有可用的'+name+'模型','');
      placeholder.disabled=true;
      select.replaceChildren(placeholder,...[...control.options].map(([value,{model,key}])=>
        new Option(model.name+(key?' · '+key.name:' · 本地显卡'),value)));
      if(available)select.value=previous;
      else if(!previous)select.value=control.options.keys().next().value||'';
      select.disabled=!control.options.size;
      syncPreferredMedia(type);
    }
  }
  for(const [type,{select}] of Object.entries(preferredMedia))select.onchange=()=>syncPreferredMedia(type,true);
  function switchMediaModel(message){
    if(!dialogueCanGenerate())return;
    const choices=generationSelections(window.directorCloud?'cloud':null);
    const id=requestedModel(message,choices.map(choice=>choice.model),true);
    if(!id)return;
    const selection=dialogueMediaSelection(id);
    const type=selection.model.type;
    preferredMedia[type].select.value=mediaChoiceValue(selection);
    syncPreferredMedia(type,true);
    return '已切换'+preferredMedia[type].name+'模型为 '+selection.model.name;
  }
  function dialogueCanGenerate(){
    return canBoxImport()&&state.project.permission?.can_generate!==false;
  }
  function canvasGenerationContext(message){
    if(!dialogueCanGenerate())return {};
    const choices=generationSelections(window.directorCloud?'cloud':null);
    if(!choices.length)return {};
    const canvasCards=new Map(cards().map(card=>[card.id,card]));
    const images=state.history.filter(row=>canvasCards.has(row.body.card_id)&&row.body.type==='image'&&
      row.body.status==='completed'&&row.body.outputs.length);
    const lastImage=images.find(row=>canvasCards.get(row.body.card_id).generation_chat===true);
    const lastCanvasImage=images[0];
    const models=[...new Set(choices.map(({model})=>model.id))];
    const modelTypes={}, preferredModels={}, selections={};
    for(const [type,{select,options}] of Object.entries(preferredMedia)){
      modelTypes[type]=[...new Set(choices.filter(({model})=>model.type===type).map(({model})=>model.id))];
      const selection=options.get(select.value);
      preferredModels[type]=modelTypes[type].includes(selection?.model.id)?selection.model.id:null;
      selections[type]=select.value;
    }
    const requested=requestedModel(message,choices.map(choice=>choice.model));
    return {context:{models,model_types:modelTypes,preferred_models:preferredModels,requested_model:requested,
      latest_image:lastImage?'output:'+lastImage.block_id+':0':null,
      latest_canvas_image:lastCanvasImage?'output:'+lastCanvasImage.block_id+':0':null},selections};
  }
  function dialogueMediaSelection(id,selections){
    const choices=generationSelections(window.directorCloud?'cloud':null).filter(({model})=>model.id===id);
    const type=choices[0]?.model.type;
    if(!type)return;
    const preferred=selections?.[type]??preferredMedia[type].select.value;
    const [preferredId,preferredKey]=preferred.split('|');
    if(preferredId===id)return choices.find(choice=>mediaChoiceValue(choice)===preferred);
    return choices.find(({key})=>key?.id===preferredKey)||
      choices.find(({key})=>key?.id===state.inferenceCredentials?.active_key_id)||choices[0];
  }
  async function executeDialogueGeneration(turn,report,selections){
    if(!dialogueCanGenerate())throw Error('当前画布不允许生成');
    const existing=new Set(state.history.map(row=>row.block_id));
    const requests=canvasDialogue.generationRequests(turn).filter(item=>!existing.has(item.request_id));
    if(!requests.length)return;
    const plan=turn.generation_plan;
    await executeDialogueRequests(plan.model,requests,plan.references,report,selections);
  }
  async function executeRunTask(runId,run,task,report){
    if(!dialogueCanGenerate())throw Error('当前画布不允许生成');
    const tasks=new Map(run.stages.flat().map(item=>[item.id,item]));
    const references=task.references.map(ref=>ref.material||`output:${tasks.get(ref.task).request_id}:${ref.output_index}`);
    const meta={generation_run_id:runId,generation_run_revision:run.revision};
    await executeDialogueRequests(task.model,[task],references,report,run.selections,meta);
  }
  async function executeDialogueRequests(model,requests,references,report,selections,meta){
    const selected=dialogueMediaSelection(model,selections);
    if(!selected)throw Error('指定模型在此画布没有可用的应用 AK 或本地配置');
    const materials=generationChatMaterials();
    const refs=references.map((id,index)=>{
      const material=materials.get(id);
      if(!material?.url)throw Error('本轮引用的素材已不可用');
      return {...material,number:index+1};
    });
    await submitChatGeneration({selection:selected,requests,refs,report,meta});
    if(meta)return;
    const type=selected.model.type;
    const control=preferredMedia[type];
    if(selections?.[type]===control.select.value&&mediaChoiceValue(selected)!==control.select.value&&
        control.options.has(mediaChoiceValue(selected))){
      control.select.value=mediaChoiceValue(selected);
      syncPreferredMedia(type,true);
    }
  }
  function refreshGenerationChatModels(){
    const previous = chatModel.value;
    const source = window.directorCloud ? 'cloud' : chatSource.value;
    chatSource.closest('label').hidden = Boolean(window.directorCloud);
    chatModelOptions = new Map(generationSelections(source).map(choice=>[mediaChoiceValue(choice),choice]));
    chatModel.replaceChildren(new Option('选择图片或视频模型','',true,true));
    chatModel.options[0].disabled=true;
    for(const [value,{model,key}] of chatModelOptions){
      chatModel.add(new Option((model.type==='image'?'图片':'视频')+' · '+model.name+(key?' · '+key.name:''),value));
    }
    if(chatModelOptions.has(previous))chatModel.value=previous;
    else if(chatModelOptions.size)chatModel.value=chatModelOptions.keys().next().value;
    chatForm.querySelector('[type=submit]').disabled=sendingChat||!chatModelOptions.size;
    syncGenerationModelLabel();
  }
  function syncGenerationModelLabel(){
    const selection=chatModelOptions.get(chatModel.value);
    chatWanOption.hidden=selection?.model.video_api!=='wan';
    if(chatWanOption.hidden||chatWanAllowlist.dataset.selection!==chatModel.value)chatWanAllowlist.checked=false;
    chatWanAllowlist.dataset.selection=chatModel.value;
    chatModelLabel.textContent=selection?.model.name||'选择模型';
    const trigger=chatModelLabel.closest('summary');
    trigger.title=chatModel.selectedOptions[0]?.textContent||'选择生成模型';
    trigger.setAttribute('aria-label',selection?'生成模型：'+selection.model.name+'，切换生成模型或应用 AK':'选择生成模型');
  }
  function renderGenerationChat(){
    if(generationChat.hidden||!state.project)return;
    const canGenerate=canBoxImport();
    const privateChat=!window.directorPublicShare;
    chatModes.hidden=!privateChat;
    for(const button of chatModes.querySelectorAll('button')){
      const mode=button.dataset.canvasChatMode;
      button.setAttribute('aria-pressed',String(chatMode===mode));
      button.disabled=mode==='generation'&&!canGenerate;
    }
    chatForm.hidden=chatMode!=='generation'||!canGenerate;
    dialogueForm.hidden=chatMode!=='dialogue'||!privateChat;
    if(!dialogueForm.hidden)canvasDialogue.refreshMaterials();
    documentsPanel.hidden=chatMode!=='documents'||!privateChat;
    chatHistory.hidden=!documentsPanel.hidden;
    $('#canvas-document-use').hidden=!canGenerate;
    if(chatHistory.hidden)return;
    renderChatPicker();
    const chatCardIds=new Set(cards().filter(card=>card.generation_chat===true).map(card=>card.id));
    const labels={completed:'已完成',failed:'生成失败',queued:'排队中',submitting:'提交中',running:'生成中',stopping:'正在停止',cancelled:'已停止'};
    const turns=canvasDialogue.history(dialogueCanGenerate(),new Map(state.history.map(row=>[row.block_id,row])));
    const batches=new Map(turns.flatMap(({time,images})=>images?.map(({request_id,id},index)=>
      [request_id,{time,order:index+1,label:id||`${index+1}/${images.length}`}])||[]));
    for(const row of state.history){
      if(!chatCardIds.has(row.body.card_id))continue;
      const batch=batches.get(row.block_id);
      const label=transferLabel(row.body)||labels[row.body.status]||row.body.status;
      turns.push({time:batch?.time??row.createtime,order:batch?.order??0,
        markup:`<article class="generation-chat-turn" data-chat-job="${row.block_id}">
        <p class="generation-chat-message">${esc(row.body.params?.prompt)}</p>
        <small class="canvas-turn-meta" title="${esc(row.body.credential_name)}"><strong class="canvas-turn-model">${esc(String(row.body.model??'').replace(/^si:/,''))}</strong><time>${date(row.createtime)}</time><span class="canvas-turn-status" data-state="${esc(row.body.status)}">${batch?`${esc(batch.label)} · `:''}${esc(label)}</span></small>
        ${transferNotice(row)||(row.body.error?`<p class="canvas-response-state" data-state="error" data-result-part="error">${esc(row.body.error)}</p>`:'')}
        ${row.body.outputs.map((_,index)=>`<div data-result-part="output:${index}">${jobMedia(row,index,false,false)}${materialHandle('output:'+row.block_id+':'+index)}</div>`).join('')}
      </article>`});
    }
    const earlier=canvasDialogue.earlier()?'<button type="button" class="quiet" data-dialogue-earlier>加载更早的对话</button>':'';
    const markup=earlier+turns.sort((a,b)=>a.time-b.time||(a.order??0)-(b.order??0)).map(turn=>turn.markup).join('');
    if(markup===chatHistoryMarkup)return;
    const atBottom=chatHistory.scrollHeight-chatHistory.scrollTop-chatHistory.clientHeight<40;
    const template=document.createElement('template');
    template.innerHTML=markup||'<p class="canvas-chat-empty">还没有消息</p>';
    updateResultParts(chatHistory,template.content,part=>part.dataset.chatJob?'generation:'+part.dataset.chatJob:
      part.dataset.dialogueTurn?'dialogue:'+part.dataset.dialogueTurn:part.localName);
    chatHistoryMarkup=markup;
    if(atBottom)chatHistory.scrollTop=chatHistory.scrollHeight;
  }
  function toggleGenerationChat(open){
    if(open&&!state.project)return;
    generationChat.hidden=!open;
    $('#editor').classList.toggle('generation-chat-open',open);
    $('#toggle-generation-chat').setAttribute('aria-expanded',String(open));
    if(open){
      cancelBoxImport();
      toggleQueue(false);
      refreshGenerationChatModels();
      refreshPreferredMedia();
      renderGenerationChat();
      if(!window.directorPublicShare){
        canvasDialogue.open(state.project.block_id);
        if(chatMode==='documents')canvasDialogue.openDocuments();
        const focusTarget=chatMode==='documents'?$('#canvas-document-list'):chatMode==='generation'?chatPrompt:dialogueForm.querySelector('textarea');
        focusTarget.focus();
      }
    }else{
      closeChatTools();
      canvasDialogue.hide();
    }
  }
  function resetGenerationChat(){
    toggleGenerationChat(false);
    canvasDialogue.reset();
    chatMode='dialogue';
    chatPrompt.value='';
    chatModel.value='';
    chatWanAllowlist.checked=false;
    for(const {select,options} of Object.values(preferredMedia)){
      select.replaceChildren();
      options.clear();
    }
    chatStatus.textContent='';
    chatPicker.open=false;
    chatReferences=[];
    chatReferenceNumber=0;
    pendingChatRequest=null;
    chatHistoryMarkup=null;
    chatHistory.replaceChildren();
    renderChatReferences();
  }
  function addChatReference(key){
    if(generationChat.hidden||!canBoxImport()||sendingChat)return;
    const material=generationChatMaterials().get(key);
    if(!material?.url){chatStatus.textContent='找不到这项画布素材';return;}
    if(chatReferences.some(ref=>ref.key===key||ref.url===material.url)){chatStatus.textContent='这项素材已在本轮引用中';return;}
    const model=chatModelOptions.get(chatModel.value)?.model;
    const videoReference=model?.type==='video'&&(model.modes.includes('reference')||model.native_api==='aliyun-video');
    const limit=videoReference?model.ref_limit:16;
    if(chatReferences.length>=limit){chatStatus.textContent=`一轮最多添加 ${limit} 项素材`;return;}
    if(videoReference){
      const kind=material.mime.split('/')[0], maximum=referenceTypeLimit(model,kind);
      if(chatReferences.filter(ref=>ref.mime.startsWith(kind+'/')).length>=maximum){
        chatStatus.textContent=maximum?`${chatMediaKinds[kind]}参考最多 ${maximum} 项`:`所选模型不支持${chatMediaKinds[kind]}参考`;
        return;
      }
    }
    chatReferences.push({...material,number:++chatReferenceNumber});
    selectChatMode('generation');
    chatStatus.textContent='已添加 '+material.name;
    renderChatReferences();
  }
  async function prepareChatGeneration(card, model, refs, requests, project, report){
    const cloud=model.provider==='service-inference';
    const kinds=refs.map(ref=>ref.mime.split('/')[0]);
    const kling=model.native_api==='kling';
    const aliyun=model.native_api==='aliyun-video';
    const mode=!refs.length?'text':aliyun&&model.modes.length===1?model.modes[0]:model.type==='image'&&cloud&&refs.length===1&&model.modes.includes('image')?'image':model.modes.includes('reference')?'reference':'image';
    if(!model.modes.includes(mode))throw Error(refs.length?'所选模型不支持参考素材':'所选模型需要添加参考素材');
    if(aliyun&&mode==='edit'&&kinds.filter(kind=>kind==='video').length!==1)throw Error('视频编辑需要恰好一段原视频');
    const config={...card,model:model.id,model_source:sourceForModel(model),mode,drafts:{}};
    const params=draft(config);
    const installation=modelAvailability?.selected(model,mode,params);
    if(modelAvailability?.blocked(installation))throw Error(modelAvailability.details(installation)||'请先连接 ComfyUI 并刷新安装状态');
    const limit=referenceLimit(config);
    if(refs.length>limit)throw Error(`所选模型最多支持 ${limit} 项参考素材`);
    if(refs.some(ref=>!acceptsReference(config,ref.mime)))throw Error('所选模型不支持本轮的素材类型');
    if(model.type==='image'&&cloud&&mode==='reference'&&refs.length<2)throw Error('这个模型的多图融合模式至少需要两张图');
    if((model.video_api==='h3'||model.remote_model==='minimax-h3')&&kinds.every(kind=>kind==='audio')&&kinds.length)throw Error('H3 音频参考须搭配图片或视频');
    const counts={image:0,video:0,audio:0};
    const tokens=new Map();
    const cloudFields={image:'image_urls',video:'video_urls',audio:'audio_urls'};
    const referenceField=(kind,index)=>usesCloudFrames(model)&&model.type==='video'&&mode==='image'?(index?'last_frame':'first_frame'):cloudFields[kind];
    for(const [index,ref] of refs.entries()){
      const kind=kinds[index], number=++counts[kind];
      const maximum=kling&&model.type==='video'&&mode==='image'&&kind==='image'?(model.kling_last_frame?2:1):referenceTypeLimit(model,kind)??limit;
      if(number>maximum)throw Error(`${chatMediaKinds[kind]}参考最多 ${maximum} 项`);
      const token=kling?'@'+(model.type==='video'&&mode==='image'?(index?'last_frame_1':'first_frame_1'):kind+'_'+number):model.id==='minimax-h3-ref2va'||model.video_api==='h3'||model.image_api==='minimax'||model.remote_model==='minimax-h3'?'<'+{image:'Picture',video:'Video',audio:'Audio'}[kind]+' '+number+'>':
        aliyun?aliyunReferenceToken(model,{image:'Image',video:'Video',audio:'Audio'}[kind],number,referenceField(kind,index)):
        cloud&&model.type==='image'?'图'+number:
        cloud?'@'+{image:'Image',video:'Video',audio:'Audio'}[kind]+number:
        model.id.startsWith('qwen-image-2.1')?'<image'+number+'>':
        model.type==='video'?(index?'尾帧':'首帧'):'参考图'+number;
      tokens.set(ref.number,token);
    }
    const prepared=requests.map(({request_id,prompt})=>{
      const resolved=prompt.replace(/@素材(\d+)/g,(_,number)=>{
        const token=tokens.get(Number(number));
        if(!token)throw Error(`@素材${number} 已移除，请更新提示词中的引用`);
        return token;
      });
      if(resolved.length>12000)throw Error('替换引用后的提示词最多 12000 字符');
      return {request_id,prompt:resolved};
    });
    for(const [index,ref] of refs.entries()){
      if(cloud&&ref.cloud){
        const key=referenceField(kinds[index],index);
        params[key]=[params[key],ref.url].filter(Boolean).join('\n');
        continue;
      }
      if(!cloud&&ref.asset){
        params.refs.push(ref.asset);
        continue;
      }
      report(`正在准备素材 ${index+1}/${refs.length}`);
      const response=await fetch(ref.url);
      if(!response.ok)throw Error('无法读取素材：'+ref.name);
      const blob=await response.blob();
      const mime=blob.type.startsWith(kinds[index]+'/')?blob.type:ref.mime;
      const extension=mime.split('/')[1].split(';')[0];
      const file=new File([blob],'reference-'+ref.number+'.'+extension,{type:mime});
      if(cloud){
        const uploaded=await window.directorStorage.uploadFile(file,report,project.block_id);
        const key=referenceField(kinds[index],index);
        params[key]=[params[key],uploaded.url].filter(Boolean).join('\n');
      }else{
        params.refs.push((await uploadMedia(file)).id);
      }
    }
    return prepared.map(item=>({...params,mode,...item}));
  }
  $('#toggle-generation-chat').onclick=()=>toggleGenerationChat(generationChat.hidden);
  $('#close-generation-chat').onclick=()=>{toggleGenerationChat(false);$('#toggle-generation-chat').focus();};
  chatPicker.ontoggle=renderChatPicker;
  chatModel.onchange=syncGenerationModelLabel;
  chatPrompt.onkeydown=event=>{
    if(event.key!=='Enter'||(!event.ctrlKey&&!event.metaKey)||event.isComposing||chatForm.querySelector('[type=submit]').disabled)return;
    event.preventDefault();
    chatForm.requestSubmit();
  };
  generationChat.addEventListener('submit',event=>{
    if(event.target.classList.contains('canvas-composer'))closeChatTools();
  });
  chatHistory.onclick=event=>{
    const button=event.target.closest('[data-dialogue-earlier],[data-dialogue-prompt],[data-dialogue-save-document],[data-dialogue-generate],[data-dialogue-run]');
    if(!button)return;
    if(button.hasAttribute('data-dialogue-earlier')){
      const height=chatHistory.scrollHeight;
      button.disabled=true;
      canvasDialogue.loadOlder().then(()=>{chatHistory.scrollTop+=Math.max(0,chatHistory.scrollHeight-height);})
        .finally(()=>{button.disabled=false;});
      return;
    }
    if(button.dataset.dialogueRun){
      void canvasDialogue.controlRun(button.dataset.dialogueRun,button.dataset.runAction,button.dataset.runTask);
      return;
    }
    if(button.dataset.dialogueGenerate){canvasDialogue.submitGeneration(button.dataset.dialogueGenerate);return;}
    const turn=canvasDialogue.turn(button.dataset.dialoguePrompt||button.dataset.dialogueSaveDocument);
    if(!turn?.answer)return;
    if(button.dataset.dialoguePrompt)useGenerationPrompt(turn.answer);
    else canvasDialogue.startDocument(turn.answer, Array.from(turn.question).slice(0,80).join(''));
  };
  window.addEventListener('director-materials-ready',renderChatPicker);
  $('#editor').addEventListener('dragstart',event=>{
    const source=event.target.closest('[data-chat-material],[data-chat-drag]');
    if(!source||generationChat.hidden||!canBoxImport())return;
    const key=source.dataset.chatMaterial||source.dataset.chatDrag;
    event.dataTransfer.setData(materialDragType,JSON.stringify({project:state.project.block_id,key}));
    event.dataTransfer.effectAllowed='copy';
  });
  chatForm.addEventListener('dragover',event=>{
    if(sendingChat||!canBoxImport()||!event.dataTransfer.types.includes(materialDragType))return;
    event.preventDefault();
    event.dataTransfer.dropEffect='copy';
    chatForm.classList.add('is-dragover');
  });
  chatForm.addEventListener('dragleave',event=>{
    if(!chatForm.contains(event.relatedTarget))chatForm.classList.remove('is-dragover');
  });
  chatForm.addEventListener('drop',event=>{
    chatForm.classList.remove('is-dragover');
    const raw=event.dataTransfer.getData(materialDragType);
    if(!raw)return;
    event.preventDefault();
    try{
      const material=JSON.parse(raw);
      if(material.project===state.project?.block_id)addChatReference(material.key);
    }catch{chatStatus.textContent='无法识别拖入的画布素材';}
  });
  $('#editor').addEventListener('click',event=>{
    if(event.target.closest('[data-chat-inspect-materials]')){
      selectChatMode('dialogue');
      const picker=$('#canvas-dialogue-material-picker');
      picker.open=true;picker.querySelector('summary').focus();
      return;
    }
    const button=event.target.closest('[data-chat-material],[data-chat-remove],[data-chat-insert]');
    if(!button||sendingChat)return;
    if(button.dataset.chatMaterial){addChatReference(button.dataset.chatMaterial);return;}
    if(button.dataset.chatRemove){
      chatReferences=chatReferences.filter(ref=>ref.number!==Number(button.dataset.chatRemove));
      renderChatReferences();
      chatStatus.textContent=chatPrompt.value.match(new RegExp('@素材'+button.dataset.chatRemove+'(?![0-9])'))?'请更新提示词中已移除的引用':'已移除素材';
      return;
    }
    const token='@素材'+button.dataset.chatInsert+' ';
    if(chatPrompt.value.length+token.length-(chatPrompt.selectionEnd-chatPrompt.selectionStart)>chatPrompt.maxLength)return;
    chatPrompt.setRangeText(token,chatPrompt.selectionStart,chatPrompt.selectionEnd,'end');
    chatPrompt.focus();
  });
  chatSource.onchange = refreshGenerationChatModels;
  async function submitChatGeneration({selection,requests,refs,report,signature,meta,wanAllowlist=false}){
    if(sendingChat||importing)throw Error('请等待当前生成提交或素材上传完成');
    if(!canBoxImport())throw Error('当前画布不可编辑');
    const {model,key}=selection, project=state.project;
    let card=cards().find(candidate=>candidate.generation_chat===true&&candidate.type===model.type);
    if(!card&&cards().length>=200)throw Error('当前画布最多 200 张卡片');
    const newCard=!card;
    if(newCard){
      const viewport=project.body.canvas.viewport;
      card={id:uid(),type:model.type,model:model.id,mode:model.modes[0],credential_id:key?.id||'',
        title:model.type==='image'?'生成聊天 · 图片':'生成聊天 · 视频',generation_chat:true,drafts:{},
        x:cards().length?Math.min(1e7,Math.max(...cards().map(c=>c.x+c.w))+80):(40-viewport.x)/viewport.zoom,
        y:(40-viewport.y)/viewport.zoom,w:920,h:620};
    }
    sendingChat=importing=true;
    chatPrompt.readOnly=chatModel.disabled=chatSource.disabled=chatWanAllowlist.disabled=true;
    chatForm.querySelector('[type=submit]').disabled=true;
    renderChatReferences();
    try{
      const pending=signature&&pendingChatRequest?.signature===signature&&pendingChatRequest.body.card_id===card.id;
      let bodies=pending?[pendingChatRequest.body]:null;
      if(!bodies){
        if(signature)pendingChatRequest=null;
        const prepared=await prepareChatGeneration(card,model,refs,requests,project,report);
        if(state.project!==project||!canBoxImport())throw Error('项目已切换或不可编辑');
        if(newCard){
          if(cards().length>=200)throw Error('当前画布最多 200 张卡片');
          cards().push(card);
          renderCanvas();
          changed();
        }
        const outputStorage=window.directorCloud||$('#asset-import-mode').value==='cloud'?'cloud':'local';
        bodies=prepared.map(params=>({...params,...meta,...(model.video_api==='wan'?{wan_allowlist:wanAllowlist}:{}),
          card_id:card.id,credential_id:key?.id,output_storage:outputStorage}));
        if(signature)pendingChatRequest={signature,body:bodies[0]};
      }
      report('保存并提交…');
      await save();
      const rows=[];
      for(const body of bodies){
        if(state.project!==project||!canBoxImport())throw Error('项目已切换或不可编辑');
        const row=await request(`/api/projects/${project.block_id}/generate`,body);
        if(state.project!==project)throw Error('项目已切换');
        rows.push(row);
        if(!state.history.some(item=>item.block_id===row.block_id))state.history.unshift(row);
        renderResults(card);
        renderQueue();
        renderGenerationChat();
        window.dispatchEvent(new Event('director-materials-ready'));
      }
      return rows;
    }finally{
      importing=sendingChat=false;
      canvasDialogue.jobsChanged();
      chatPrompt.readOnly=chatModel.disabled=chatSource.disabled=chatWanAllowlist.disabled=false;
      refreshGenerationChatModels();
      renderChatReferences();
    }
  }
  chatForm.onsubmit=async event=>{
    event.preventDefault();
    const selection=chatModelOptions.get(chatModel.value), prompt=chatPrompt.value;
    if(sendingChat||!canBoxImport()||!selection)return;
    if(!prompt.trim()){chatStatus.textContent='请填写生成指令';return;}
    if(importing){chatStatus.textContent='请等待当前素材上传完成';return;}
    const project=state.project;
    chatStatus.classList.remove('generation-error');
    const wanAllowlist=selection.model.video_api==='wan'&&chatWanAllowlist.checked;
    const signature=JSON.stringify([chatModel.value,prompt,chatReferences,window.directorCloud||$('#asset-import-mode').value==='cloud',wanAllowlist]);
    const report=message=>{chatStatus.textContent=message;};
    let failure='';
    try{
      const [row]=await submitChatGeneration({selection,requests:[{prompt,request_id:uid()}],refs:chatReferences,report,signature,wanAllowlist});
      pendingChatRequest=null;
      chatPrompt.value='';
      chatReferences=[];
      chatReferenceNumber=0;
      renderChatReferences();
      chatHistory.scrollTop=chatHistory.scrollHeight;
      failure=row.body.error||'';
      chatStatus.textContent=failure||'已提交生成';
    }catch(error){
      if(error.status&&error.status<500)pendingChatRequest=null;
      failure=error.message||'提交生成失败';
    }
    if(failure&&state.project===project){
      chatStatus.textContent=failure;
      chatStatus.classList.add('generation-error');
      await window.directorDialogs.alert(failure,{title:'生成失败'});
    }
  };
  $('#studio-logout').onclick=async()=>{try{if(importing||window.directorComments?.busy())throw Error('请等待素材上传或评论发送完成');await save();await viewWriter?.flush();await request('/api/logout',{});location.reload();}catch(e){tell(e.message);}};
  window.addEventListener('beforeunload',event=>{if(importing||uploading||window.directorComments?.busy()||state.version!==state.saved){event.preventDefault();event.returnValue='';}});
  function modelPath(project) {
    return window.directorCloud && project && !window.directorPublicShare
      ? '/api/projects/' + project.block_id + '/models'
      : '/api/models';
  }
  function applyModels(data) {
    state.models = data.models;
    state.inferenceCredentials = data.inference_credentials || {keys: []};
    state.modelError = data.model_error;
  }
  window.directorStudio={
    showViewport(view,keep=false){
      Object.assign(state.project.body.canvas.viewport,view);
      transform();
      if(keep)viewWriter?.schedule();
    },
    addSpeechAsset:async(asset,projectId)=>{
      if(!state.project||state.project.block_id!==projectId)throw Error('项目已切换，请回到原项目添加配音');
      if(cards().some(c=>c.type==='asset'&&c.asset_id===asset.id))return;
      if(cards().length>=200)throw Error('当前画布最多 200 张卡片');
      const card={id:uid(),type:'asset',mode:'media',asset_id:asset.id,name:asset.name,mime:asset.mime,size:asset.size,x:cards().length?Math.max(...cards().map(c=>c.x+c.w))+80:40,y:40,w:420,h:240};
      cards().push(card);const el=document.createElement('article');el.className='generation-card';el.dataset.card=card.id;$('#canvas-world').append(el);renderCard(card);changed();$('#canvas-empty').hidden=true;await save();
    },
    transferLabel, transferNotice, retryTransfer,
    changed, describeMedia, cardName, materials:()=>state.project ? commentMaterials() : [],
    save, openProject, refreshProject, receiveJobHistory, busy:()=>!!(drag||wireDrag||boxImport||uploading||importing||window.directorComments?.busy()||[...(window.directorTimeline?.instances.values()||[])].some(i=>i.busy())), dirty:()=>state.version!==state.saved, currentProject:()=>state.project,
    async refreshModels(){const project=state.project;const data=await request(modelPath(project));if(state.project!==project)return;applyModels(data);if(data.model_error)tell(data.model_error);if(project){renderCanvas();refreshGenerationChatModels();refreshPreferredMedia();await canvasDialogue.refreshModels();}},
    async enter(user) {
      state.user = user;
      document.body.classList.add('studio-active');
      $('#studio').hidden = false;
      $('#studio-account').textContent = user.login;
      const id = projectInUrl();
      try {
        const data = await request('/api/models');
        applyModels(data);
        if (!data.online && !window.directorCloud) tell('ComfyUI 未连接，仅影响本地模型；云端模型可通过 service-inference 设置使用。');
        if (id) {
          try { await openProject(id); return; }
          catch (error) { await dashboard(); tell(error.message); return; }
        }
        await dashboard();
      } catch (error) { tell(error.message); }
    },
    leave(){resetGenerationChat();cancelBoxImport();clearTimeout(state.timer);state.user=null;state.project=null;window.dispatchEvent(new Event('director-project-closed'));updateElapsedClocks();refreshDraftExpiry();state.version=state.saved=0;$('#studio').hidden=true;document.body.classList.remove('studio-active');}
  };
})();
