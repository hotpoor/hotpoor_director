(() => {
  'use strict';
  const $=s=>document.querySelector(s), base='/hotpoor/director/api';
  const originalFetch=window.fetch.bind(window);
  window.fetch=(input,options={})=>{
    const url=new URL(typeof input==='string'?input:input.url,location.href),project=window.directorStudio?.currentProject();
    if(window.directorCloud&&project&&url.origin===location.origin&&url.pathname.startsWith(base+'/')&&!/^\/(settings|models|collaboration)(\/|$)/.test(url.pathname.slice(base.length))&&url.pathname!==base+'/projects'){
      const headers=new Headers(options.headers||input.headers);headers.set('X-Director-Project',project.block_id);options={...options,headers};
    }
    if(window.directorPublicShare&&url.origin===location.origin&&url.pathname.startsWith(base+'/')){const headers=new Headers(options.headers||input.headers);headers.set('X-Director-Share',window.directorPublicShare);options={...options,headers};}
    return originalFetch(input,options);
  };
  const labels={owner:'所有者',admin:'管理员',editor:'可编辑',commenter:'可评论',viewer:'只读'};
  const text=(tag,value)=>{const e=document.createElement(tag);e.textContent=value;return e;};
  async function api(path,body){const response=await fetch(base+'/collaboration/'+path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const result=await response.json();if(!response.ok)throw Error(result.detail||result.error||'操作失败');return result;}
  const dialog=document.createElement('dialog');dialog.id='collaboration-dialog';dialog.innerHTML=`<div class="dialog-heading"><h2>分享与成员</h2><button class="quiet" id="collaboration-close">✕</button></div><p id="collaboration-role"></p><p>画布编辑成员可以调用所有者为本画布绑定的配置。生成前需要获得生成权限。</p><div class="sync-actions"><button id="collaboration-my-models" class="quiet">我的模型 AK</button><button id="collaboration-my-storage" class="quiet">我的云存储</button></div><section id="collaboration-manage"><h3>邀请成员</h3><form id="collaboration-invite"><label>已注册并验证的邮箱<input name="login" type="email" required></label><label>权限<select name="role"><option value="viewer">只读</option><option value="commenter">可评论</option><option value="editor">可编辑</option><option value="admin">管理员</option></select></label><label><input name="can_generate" type="checkbox">允许发起生成（仅编辑 / 管理员）</label><button>添加 / 更新成员</button></form><div id="collaboration-members"></div><h3>只读分享链接</h3><p>未登录也可打开链接观看，访客不能评论。登录后的评论仍需成员评论权限。撤销或到期会收回通过该链接获得的访问权。</p><form id="collaboration-link"><label>链接名称<input name="label" required maxlength="80" placeholder="例如 客户审阅"></label><label>有效期<select name="duration" required><option value="">请选择</option><option value="7">7 天</option><option value="30">30 天</option><option value="custom">自定义日期</option><option value="never">永不过期</option></select></label><label id="collaboration-date" hidden>到期日期<input name="date" type="date"></label><button>创建只读链接</button></form><p id="collaboration-new-link"></p><div id="collaboration-links"></div></section><p id="collaboration-message" role="status"></p>`;
  const resources=document.createElement('section');
  resources.className='collaboration-resources-panel';
  resources.innerHTML=`<h3>画布共享资源</h3>
    <form id="collaboration-resources" hidden>
      <p>生成 AK 与云存储留空时，继续使用成员自己的配置。共享生成产生的费用计入所选 AK 所属账号。</p>
      <fieldset><legend>生成 AK</legend><div id="collaboration-generation-keys"></div></fieldset>
      <label>查询费用的管理 AK<select name="management_key_id"></select></label>
      <label>素材和生成结果的云存储<select name="storage_profile_id"></select></label>
      <button type="submit">保存画布共享资源</button>
    </form>
    <form id="collaboration-report" hidden>
      <p>管理 AK 返回整个组织的费用和用量。画布编辑成员可以查看这份报表。</p>
      <label>费用查询范围<select name="period"><option value="7d">7 天</option><option value="24h">24 小时</option><option value="30d">30 天</option><option value="90d">90 天</option><option value="all">全部历史</option></select></label>
      <button type="submit" class="quiet">查询画布绑定的组织费用</button>
      <div id="collaboration-report-result" aria-live="polite"></div>
    </form>`;
  resources.hidden=true;
  $('#studio').append(dialog);$('#collaboration-my-storage').parentElement.after(resources);
  $('#collaboration-close').onclick=()=>dialog.close();$('#collaboration-my-models').onclick=()=>{dialog.close();$('#open-inference-settings').click();};$('#collaboration-my-storage').onclick=()=>{dialog.close();$('#open-storage-settings').click();};
  const resourceForm=$('#collaboration-resources'),reportForm=$('#collaboration-report');
  async function resourceApi(suffix='',body,id=projectId){
    const response=await fetch(base+'/projects/'+id+'/resources'+suffix,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
    const result=await response.json();
    if(!response.ok)throw Error(result.detail||result.error||'操作失败');
    return result;
  }
  function renderResources(result){
    const {bindings,generation_keys,management_keys,storage_profiles}=result;
    const selected=bindings.generation_key_ids||[];
    const generation=[...generation_keys,...selected.filter(id=>!generation_keys.some(key=>key.id===id)).map(id=>({id,name:'原生成 AK 已删除'}))];
    $('#collaboration-generation-keys').replaceChildren(...generation.map(key=>{
      const label=text('label','');
      const checkbox=document.createElement('input');
      checkbox.type='checkbox';
      checkbox.name='generation_key_ids';
      checkbox.value=key.id;
      checkbox.checked=selected.includes(key.id);
      checkbox.disabled=!key.enabled&&!checkbox.checked;
      label.append(checkbox, key.name+(key.enabled?'':'（不可用）'));
      return label;
    }));
    if(!generation.length)$('#collaboration-generation-keys').textContent='请先在「我的模型 AK」中添加并启用生成 AK。';
    function options(field,available,empty){
      const value=bindings[field]||'';
      const select=resourceForm.elements[field];
      select.replaceChildren(new Option(empty,''),...available.map(profile=>new Option(profile.name,profile.id)));
      if(value&&!available.some(profile=>profile.id===value))select.add(new Option('原配置不可用',value));
      select.value=value;
    }
    options('management_key_id',management_keys.filter(key=>key.enabled),'不共享管理 AK');
    options('storage_profile_id',storage_profiles,'使用成员自己的云存储');
  }
  resourceForm.onsubmit=e=>{
    e.preventDefault();
    work(async()=>{
      const data=new FormData(resourceForm);
      renderResources(await resourceApi('',{generation_key_ids:data.getAll('generation_key_ids'),management_key_id:data.get('management_key_id'),storage_profile_id:data.get('storage_profile_id')}));
      await window.directorStudio.refreshModels();
    });
  };
  reportForm.onsubmit=e=>{
    e.preventDefault();
    const project=window.directorStudio.currentProject();
    if(!mayQueryFees(project))return;
    work(async()=>{
      const output=$('#collaboration-report-result');
      output.textContent='查询组织费用…';
      try{
        const query=new URLSearchParams({period:reportForm.elements.period.value});
        const report=await resourceApi('/report?'+query,undefined,project.block_id);
        if(!dialog.open||window.directorStudio.currentProject()!==project)return;
        output.replaceChildren(
          text('p',report.key_name+' · 组织 '+report.organization_id),
          text('p',report.from+' → '+report.to+' · UTC · 组织总费用 USD '+report.total_cost_usd),
          text('p','未定价模型 '+(report.unpriced_count??'未提供')),
          text('h4','按模型'),
          ...report.by_model.map(row=>text('p',row.model+' · USD '+row.total_cost_usd)),
          text('h4','按生成 AK 近似分摊'),
          ...report.by_key.map(row=>text('p',row.apiKeyId+' · USD '+row.total_cost_usd)),
        );
      }catch(error){if(dialog.open&&window.directorStudio.currentProject()===project)output.textContent=error.message;}
    });
  };
  const button=text('button','分享与成员');button.className='quiet';button.id='share-project';button.hidden=true;$('#edit-project').after(button);let projectId;
  const fees=text('button','费用查询');fees.type='button';fees.className='quiet';fees.id='project-cost-query';fees.hidden=true;button.after(fees);
  const mayQueryFees=project=>Boolean(window.directorCloud&&!window.directorPublicShare&&project&&
    ['owner','admin','editor'].includes(project.permission?.role||'owner'));
  function showDialog(view){
    dialog.dataset.view=view;
    dialog.querySelector('h2').textContent=view==='fees'?'费用查询':'分享与成员';
    $('#collaboration-report-result').replaceChildren();
    dialog.showModal();
  }
  fees.onclick=()=>{
    const project=window.directorStudio.currentProject();
    if(!mayQueryFees(project))return;
    projectId=project.block_id;
    resources.hidden=false;
    resourceForm.hidden=true;
    reportForm.hidden=false;
    showDialog('fees');
  };
  async function load(){const project=window.directorStudio.currentProject();if(!project)throw Error('请先打开项目');projectId=project.block_id;const p=await api(projectId);$('#collaboration-role').textContent='你的权限：'+labels[p.role]+(p.can_generate?' · 可发起生成':'');
    resources.hidden=!['owner','admin','editor'].includes(p.role);
    reportForm.hidden=resources.hidden;
    resourceForm.hidden=true;
    if(p.role==='owner'){renderResources(await resourceApi());resourceForm.hidden=false;}
    $('#collaboration-manage').hidden=!['owner','admin'].includes(p.role);if($('#collaboration-manage').hidden)return;
    const members=await api(projectId+'/members');$('#collaboration-members').replaceChildren(...members.members.map(m=>{const row=text('p',m.login+' · '+labels[m.role]+(m.can_generate?' · 允许生成':''));const remove=text('button','移除');remove.className='quiet';remove.onclick=()=>work(async()=>{await api(projectId+'/members/'+m.user_id,{});await load();});row.append(remove);return row;}));
    const links=await api(projectId+'/links');$('#collaboration-links').replaceChildren(...links.links.map(l=>{const row=text('p',l.label+' · '+(l.revoked_at?'已撤销':l.expires_at===null?'永不过期':new Date(l.expires_at).toLocaleString()));if(!l.revoked_at){const revoke=text('button','撤销');revoke.className='quiet';revoke.onclick=()=>work(async()=>{await api(projectId+'/links/'+l.id,{});await load();});row.append(revoke);}return row;}));
  }
  let busy=false;async function work(fn){if(busy)return;busy=true;$('#collaboration-message').textContent='正在处理…';try{await fn();$('#collaboration-message').textContent='已完成';}catch(e){$('#collaboration-message').textContent=e.message;}finally{busy=false;}}
  button.onclick=()=>{resources.hidden=true;showDialog('share');work(load);};
  $('#collaboration-invite').onsubmit=e=>{e.preventDefault();const f=e.target;work(async()=>{await api(projectId+'/members',{login:f.elements.login.value,role:f.elements.role.value,can_generate:f.elements.can_generate.checked});await load();});};
  $('#collaboration-link').elements.duration.onchange=e=>{$('#collaboration-date').hidden=e.target.value!=='custom';$('#collaboration-link').elements.date.required=e.target.value==='custom';};
  $('#collaboration-link').onsubmit=e=>{e.preventDefault();const f=e.target;work(async()=>{const duration=f.elements.duration.value;const expires=duration==='never'?null:duration==='custom'?new Date(f.elements.date.value+'T23:59:59.999').getTime():Date.now()+Number(duration)*86400000;const r=await api(projectId+'/links',{label:f.elements.label.value,expires_at:expires});const link=text('a','打开只读分享链接');link.href=location.origin+'/hotpoor/director?share='+encodeURIComponent(r.token);const copy=text('button','复制链接');copy.className='quiet';copy.onclick=()=>work(async()=>{await navigator.clipboard.writeText(link.href);});$('#collaboration-new-link').replaceChildren(link,copy);await load();});};
  function permissions(){if(!window.directorCloud)return;button.hidden=!!window.directorPublicShare;const project=window.directorStudio.currentProject(),p=project?.permission;const edit=!p||['owner','editor','admin'].includes(p.role),comment=edit||p?.role==='commenter',generate=edit&&(!p||p.can_generate);
    fees.hidden=!mayQueryFees(project);
    $('#studio').classList.toggle('project-readonly',!edit);
    for(const id of ['edit-project','add-assets','add-image','add-video','add-chat'])$('#'+id).disabled=!edit;
    document.querySelectorAll('.generation-card input,.generation-card select,.generation-card textarea,.remove-card,.chat-save-settings').forEach(e=>{if(!edit)e.disabled=true;});
    document.querySelectorAll('.generate').forEach(e=>{if(!generate)e.disabled=true;});
    document.querySelectorAll('.query-cost').forEach(e=>{e.hidden=!edit;});
    document.querySelectorAll('.chat-composer input,.chat-composer select,.chat-composer textarea,.chat-composer button').forEach(e=>{if(!comment)e.disabled=true;});
    document.querySelectorAll('.chat-rich').forEach(e=>e.contentEditable=String(comment));
  }
  new MutationObserver(permissions).observe($('#canvas-world'),{childList:true,subtree:true});
  window.addEventListener('director-project-opened',permissions);
  window.addEventListener('director-cloud-ready',()=>{permissions();if(window.directorPublicShare)return;const token=new URLSearchParams(location.search).get('share');if(!token)return;const join=document.createElement('dialog');join.id='collaboration-join';join.innerHTML='<h2>加入只读项目</h2><p>使用当前账号查看分享的项目，不会获得项目所有者的密钥。</p>';const accept=text('button','加入并打开'),close=text('button','暂不加入'),notice=text('p','');close.className='quiet';close.onclick=()=>join.close();accept.onclick=async()=>{accept.disabled=true;try{const r=await api('join',{token});history.replaceState(null,'','/hotpoor/director');join.close();await window.directorStudio.openProject(r.project_id);}catch(e){notice.textContent=e.message;accept.disabled=false;}};join.append(accept,close,notice);$('#studio').append(join);join.showModal();});
})();
