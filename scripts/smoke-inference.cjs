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
    remoteImages=require('node:http').createServer((req,res)=>{res.writeHead(200,{'Content-Type':'image/png'});res.end(fs.readFileSync(path.join(root,'assets/icon.png')));});
    await new Promise(resolve=>remoteImages.listen(0,'127.0.0.1',resolve));
    const remoteImageURL='http://127.0.0.1:'+remoteImages.address().port+'/image.png';
    const win=new BrowserWindow({width:1180,height:820,show:false,webPreferences:{contextIsolation:true,sandbox:true,backgroundThrottling:false}});
    win.webContents.on('console-message',(_event,level,message)=>{if(level>=3)console.error('Renderer:',message);});
    await win.webContents.session.cookies.set({url:origin,name:'director_bootstrap',value:'inference-ui-bootstrap',httpOnly:true,path:'/',sameSite:'strict'});
    win.webContents.session.webRequest.onBeforeRequest({urls:['https://cdn.example.com/*','https://cdn.example/*']},(details,callback)=>callback({redirectURL:remoteImageURL}));
    await win.loadURL(origin);
    const js=async code=>{try{return await win.webContents.executeJavaScript(code,true);}catch(error){throw Error(error.message+' in '+code.slice(0,240));}};
    const wait=async code=>{for(let n=0;n<300;n++){if(await js(code))return;await new Promise(r=>setTimeout(r,100));}throw Error('Timed out: '+code);};
    // Opening a project resets local ownership even if the server still shows
    // our lease. Keep the pointer over the card while its controls are rebuilt.
    const editCard=async index=>{
      const key=await js(`(()=>{
        const card=document.querySelectorAll('[data-card]')[${index}];
        card.dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));
        return 'card:'+card.dataset.card;
      })()`);
      await wait(`directorEditing.claim('${key}')`);
    };
    await wait("document.querySelector('#login-panel h2').textContent==='创建第一个账号'");
    await js(`window.smokeApi=async(path,body)=>{const r=await fetch(path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf=')).slice(6))},body:body===undefined?undefined:JSON.stringify(body)});const d=await r.json();if(!r.ok)throw Error(JSON.stringify(d));return d;};void 0;`);
    await js(`(async()=>{await smokeApi('/api/setup',{login:'cloud-ui',password:'cloud-ui-password-123'});await smokeApi('/api/login',{login:'cloud-ui',password:'cloud-ui-password-123'});await window.directorStudio.enter(await smokeApi('/api/me'));})()`);
    if(process.argv.includes('--seedance-draft')){
      await js("smokeApi('/api/settings/service-inference',{name:'Seedance',api_key:'fake-ui-key-not-a-real-credential'})");
      await js('directorStudio.refreshModels()');
      await js("document.querySelector('#new-project').click();document.querySelector('#project-form').elements.title.value='Seedance 样片验证';document.querySelector('#project-form').requestSubmit()");
      await wait("!document.querySelector('#editor').hidden");
      await js("document.querySelector('#add-video').click();document.querySelector('#fit-cards').click()");
      await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
      const cardId=await js("document.querySelector('[data-card]').dataset.card");
      await js(`document.querySelector('[data-card="${cardId}"] [data-field=model]').focus();directorEditing.claim('card:${cardId}');`);
      await wait(`directorEditing.held().includes('card:${cardId}') && directorEditing.locks()['card:${cardId}']?.client===directorEditing.client`);
      await js(`
        window.videoField=selector=>document.querySelector('[data-card="${cardId}"] '+selector);
        window.setVideoField=(selector,value)=>{
          const field=videoField(selector);
          field.value=value;
          if(field.value!==value)throw Error('Missing '+selector+' '+value);
          field.dispatchEvent(new Event('input',{bubbles:true}));
          field.dispatchEvent(new Event('change',{bubbles:true}));
        };
        setVideoField('[data-model-source]','cloud');
        const framed = label => label?.matches('.video-generation-option') && getComputedStyle(label).borderTopWidth === '1px';
        for(const model of ['si:kling-3.0','si:happywan','si:dreamina-seedance-2-5-flash-261115-max']){
          setVideoField('[data-field=model]',model);
          const audioLabel=videoField('[data-field=generate_audio]')?.closest('label');
          if(!framed(audioLabel)||videoField('[data-field=draft]'))throw Error('Missing independent audio box for '+model);
        }
        setVideoField('[data-field=model]','si:dreamina-seedance-2-5-260628-max');
        videoField('[data-mode=reference]').click();
        const options=videoField('.video-generation-options');
        const draft=videoField('[data-field=draft]').closest('label');
        const audio=videoField('[data-field=generate_audio]').closest('label');
        if(!options.contains(draft)||!options.contains(audio)||!framed(draft)||!framed(audio)||
            getComputedStyle(options).borderTopWidth!=='0px')
          throw Error('Draft and audio should have separate borders');
        if(draft.offsetTop!==audio.offsetTop||draft.getBoundingClientRect().right>=audio.getBoundingClientRect().left)
          throw Error('Wide options should share a row with a gap');
        options.style.maxWidth='240px';
        if(draft.offsetTop>=audio.offsetTop)throw Error('Narrow options should stack');
        options.style.maxWidth='';
        videoField('[data-mode=text]').click();
        setVideoField('[data-field=resolution]','720p');
        const audioToggle=videoField('[data-field=generate_audio]');
        if(!audioToggle.checked)audioToggle.closest('label').click();
        videoField('[data-field=generate_audio]').closest('label').click();
        if(videoField('[data-field=generate_audio]').checked||videoField('[data-field=draft]').checked)
          throw Error('Clicking the audio option changed the draft option');
        videoField('[data-field=draft]').click();
        if(!videoField('[data-field=resolution]').disabled||videoField('[data-field=resolution]').value!=='480p')throw Error('Draft resolution is not locked');
        if(videoField('[data-field=generate_audio]').checked)throw Error('Toggling Draft changed the audio choice');
        videoField('[data-field=draft]').click();
        if(videoField('[data-field=resolution]').disabled||videoField('[data-field=resolution]').value!=='720p')throw Error('Turning Draft off did not restore the resolution');
        videoField('[data-field=draft]').click();
        setVideoField('[data-field=prompt]','生成有效样片');
        videoField('.generate').click();
      `);
      await wait("!!videoField('[data-finish-draft]:enabled')");
      const draftId=await js("videoField('[data-finish-draft]').dataset.finishDraft");
      await js("setVideoField('[data-draft-resolution]','4k');videoField('[data-finish-draft]').click()");
      const projectId=await js('directorStudio.currentProject().block_id');
      const history=`smokeApi('/api/projects/${projectId}/history').then(value=>value.history)`;
      await wait(`${history}.then(rows=>rows.some(row=>row.body.draft_job_id==='${draftId}'&&row.body.status==='completed'&&row.body.params.resolution==='4k'))`);
      await js("setVideoField('[data-field=prompt]','已过期的样片');videoField('.generate').click()");
      await wait("!!videoField('[data-draft-expired] [data-finish-draft]:disabled')");
      const expiredId=await js("videoField('[data-finish-draft]').dataset.finishDraft");
      await js(`(async()=>{
        const rejected=await smokeApi('/api/projects/${projectId}/generate',{
          model:'si:dreamina-seedance-2-5-260628-max',card_id:'${cardId}',draft_job_id:'${expiredId}',
          request_id:crypto.randomUUID().replaceAll('-',''),resolution:'1080p'
        }).then(()=>'',error=>error.message);
        if(!rejected.includes('样片已过期'))throw Error('Expired draft was not blocked by the API');
      })()`);
      console.log('Seedance Draft UI verified: model gating, 480p lock, 4K promotion, expiry and API rejection.');
      win.destroy();
      return;
    }
    if(process.argv.includes('--grok-imagine')){
      const key=await js("smokeApi('/api/settings/service-inference',{name:'Grok',api_key:'fake-ui-key-not-a-real-credential'}).then(x=>x.active_key_id)");
      await js('directorStudio.refreshModels()');
      await js("document.querySelector('#new-project').click();document.querySelector('#project-form').elements.title.value='Grok Imagine 验证';document.querySelector('#project-form').requestSubmit()");
      await wait("!document.querySelector('#editor').hidden");
      await js("document.querySelector('#add-image').click();document.querySelector('#fit-cards').click()");
      await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
      const id=await js("document.querySelector('[data-card]').dataset.card");
      await js(`document.querySelector('[data-card="${id}"] [data-field=model]').focus(); directorEditing.claim('card:${id}');`);
      await wait(`directorEditing.held().includes('card:${id}') && directorEditing.locks()['card:${id}']?.client===directorEditing.client`);
      await js(`(()=>{
        const card=document.querySelector('[data-card="${id}"]');
        const set=(selector,value)=>{
          const field=card.querySelector(selector);
          field.value=value;
          if(field.value!==value)throw Error('Unavailable '+selector+' '+value);
          field.dispatchEvent(new Event('input',{bubbles:true}));
          field.dispatchEvent(new Event('change',{bubbles:true}));
        };
        set('[data-model-source]','cloud');
        set('[data-credential]','${key}');
        set('[data-field=model]','si:grok-imagine-image');
        if(card.querySelector('[data-field=quality]'))throw Error('Grok 1.0 has a quality selector');
        set('[data-field=model]','si:grok-imagine-image-2.0');
        card.querySelector('[data-mode=reference]').click();
        set('[data-field=prompt]','合并两张参考图');
        set('[data-field=size]','1.5k');
        set('[data-field=quality]','medium');
        set('[data-field=ratio]','3:2');
        set('[data-field=image_urls]','https://cdn.example/a.png\\nhttps://cdn.example/b.png');
        card.querySelector('.generate').click();
      })()`);
      await wait(`!!document.querySelector('[data-card="${id}"] .result-stage img')`);
      console.log('Grok Imagine UI verified: two model variants, parameters, multi-image edit and stored result.');
      win.destroy();
      return;
    }
    if(process.argv.includes('--aliyun-video')){
      const settings=await js("smokeApi('/api/settings/service-inference',{name:'Aliyun Video',api_key:'second-ui-key-not-real'})");
      await js('directorStudio.refreshModels()');
      await js("document.querySelector('#new-project').click();document.querySelector('#project-form').elements.title.value='阿里云视频验证';document.querySelector('#project-form').requestSubmit()");
      await wait("!document.querySelector('#editor').hidden");
      await js("document.querySelector('#add-video').click();document.querySelector('#fit-cards').click()");
      await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
      const cardId=await js("document.querySelector('[data-card]').dataset.card");
      await js(`document.querySelector('[data-card="${cardId}"] [data-field=model]').focus();directorEditing.claim('card:${cardId}');`);
      await wait(`directorEditing.held().includes('card:${cardId}') && directorEditing.locks()['card:${cardId}']?.client===directorEditing.client`);
      await js(`(()=>{
        const card=document.querySelector('[data-card="${cardId}"]');
        const find=selector=>card.querySelector(selector);
        const change=(field,value)=>{
          const input=find(field);
          input.value=value;
          if(input.value!==value)throw Error('Missing '+field+' '+value);
          input.dispatchEvent(new Event('input',{bubbles:true}));
          input.dispatchEvent(new Event('change',{bubbles:true}));
        };
        change('[data-model-source]','cloud');
        change('[data-credential]','${settings.active_key_id}');
        change('[data-field=model]','si:happyhorse-1.0-r2v');
        if(find('[data-field=video_urls]')||find('[data-field=audio_urls]')||find('[data-field=resolution] option[value="480p"]'))
          throw Error('HappyHorse 1.0 R2V shows unsupported controls');
        change('[data-field=image_urls]','https://cdn.example/figure.png');
        if(!find('[data-ref-mention="[Image 1]"]'))throw Error('Wrong HappyHorse image mention');
        change('[data-field=model]','si:happyhorse-1.1-i2v');
        if(!find('[data-field=first_frame]')||find('[data-field=last_frame]')||find('[data-field=ratio]'))
          throw Error('Wrong HappyHorse first-frame controls');
        change('[data-field=model]','si:happywan-prime');
        find('[data-mode=image]').click();
        if(!find('[data-field=last_frame]'))throw Error('HappyWan tail frame is missing');
        find('[data-mode=edit]').click();
        if(find('[data-field=duration]'))throw Error('HappyWan edit prompts for fixed duration');
        change('[data-field=aliyun_task_type]','extend');
        if(find('[data-field=duration]').max!=='45')throw Error('HappyWan extension duration controls are missing');
        change('[data-field=duration]','12');
        change('[data-field=prompt]','向后延长原镜头');
        change('[data-field=video_urls]','https://cdn.example/source.mp4');
        find('.generate').click();
      })()`);
      const project=await js("directorStudio.currentProject().block_id");
      try{
        await wait(`smokeApi('/api/projects/${project}/history').then(result=>result.history.some(h=>h.body.model==='si:happywan-prime'&&['completed','failed'].includes(h.body.status)))`);
      }catch(error){
        const feedback=await js(`document.querySelector('[data-card="${cardId}"] .card-feedback')?.textContent`);
        throw Error(error.message+' · '+feedback);
      }
      const history=await js(`smokeApi('/api/projects/${project}/history')`);
      const job=history.history.find(h=>h.body.model==='si:happywan-prime');
      if(job?.body.status!=='completed'||job.body.params.aliyun_task_type!=='extend'||job.body.usage.output_video_duration!==12)
        throw Error('Aliyun job or settings were not saved · '+(job?.body.error||job?.body.status));
      await js(`(()=>{
        const card=document.querySelector('[data-card="${cardId}"]');
        const field=key=>card.querySelector('[data-field='+key+']');
        if(field('wan_allowlist'))throw Error('HappyWan shows the Wan3 allowlist option');
        field('model').value='si:wan3.0-video';
        field('model').dispatchEvent(new Event('change',{bubbles:true}));
        card.querySelector('[data-mode=text]').click();
        if(field('wan_allowlist')?.checked!==false)throw Error('Wan3 allowlist should default off');
        field('wan_allowlist').click();
        field('prompt').value='Wan3 开白验证';
        field('prompt').dispatchEvent(new Event('input',{bubbles:true}));
        card.querySelector('.generate').click();
      })()`);
      await wait(`smokeApi('/api/projects/${project}/history').then(result=>result.history.some(h=>h.body.model==='si:wan3.0-video'&&h.body.remote_task_id&&h.body.params.wan_allowlist===true))`);
      await js(`(()=>{
        const get=id=>document.getElementById(id);
        get('toggle-generation-chat').click();
        document.querySelector('[data-canvas-chat-mode=generation]').click();
        const source=get('generation-chat-source'), model=get('generation-chat-model');
        source.value='cloud';
        source.dispatchEvent(new Event('change'));
        model.value='si:happywan-prime|${settings.active_key_id}';
        model.dispatchEvent(new Event('change'));
        const option=get('generation-chat-wan-option'), checkbox=get('generation-chat-wan-allowlist');
        if(!option.hidden)throw Error('HappyWan chat shows the Wan3 allowlist option');
        model.value='si:wan3.0-video-prime|${settings.active_key_id}';
        model.dispatchEvent(new Event('change'));
        if(option.hidden||checkbox.checked)throw Error('Wan3 Prime chat allowlist should be visible and default off');
        checkbox.click();
        get('generation-chat-prompt').value='Wan3 开白验证';
        get('generation-chat-form').requestSubmit();
      })()`);
      await wait(`smokeApi('/api/projects/${project}/history').then(result=>result.history.some(h=>h.body.model==='si:wan3.0-video-prime'&&h.body.remote_task_id&&h.body.params.wan_allowlist===true))`);
      console.log('Aliyun video UI verified, including Wan3 allowlist submissions from cards and generation chat.');
      win.destroy();
      return;
    }
    if(process.argv.includes('--kling')){
      const settings=await js("smokeApi('/api/settings/service-inference',{name:'Kling 国内站',api_key:'second-ui-key-not-real'})");
      const klingKey=settings.active_key_id;
      await js('directorStudio.refreshModels()');
      await js("document.querySelector('#new-project').click();document.querySelector('#project-form').elements.title.value='Kling 验证';document.querySelector('#project-form').requestSubmit()");
      await wait("!document.querySelector('#editor').hidden");
      await js("document.querySelector('#add-video').click();document.querySelector('#fit-cards').click()");
      await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
      const cardId=await js("document.querySelector('[data-card]').dataset.card");
      await js(`document.querySelector('[data-card="${cardId}"] [data-field=model]').focus();directorEditing.claim('card:${cardId}');`);
      await wait(`directorEditing.held().includes('card:${cardId}') && directorEditing.locks()['card:${cardId}']?.client===directorEditing.client`);
      await js(`(()=>{
        const card=document.querySelector('[data-card="${cardId}"]'),source=card.querySelector('[data-model-source]');
        source.value='cloud';source.dispatchEvent(new Event('change',{bubbles:true}));
        const credential=card.querySelector('[data-credential]');
        credential.value='${klingKey}';if(!credential.value)throw Error('Kling credential is missing');
        credential.dispatchEvent(new Event('change',{bubbles:true}));
        const select=card.querySelector('[data-field=model]');select.value='si:kling-4.0-cn';
        if(!select.value)throw Error('Kling CN is missing');
        select.dispatchEvent(new Event('change',{bubbles:true}));card.querySelector('[data-mode=reference]').click();
        for(const [key,value] of [['prompt','跟随 @video_1 的镜头'],['video_urls','https://cdn.example/ref.mp4']]){
          const input=card.querySelector('[data-field='+key+']');input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));
        }
        card.querySelector('[data-field=kling_hdr]').click();card.querySelector('.generate').click();
      })()`);
      await wait(`!!document.querySelector('[data-card="${cardId}"] .result-stage video')`);
      const project=await js("directorStudio.currentProject().block_id");
      const history=await js(`smokeApi('/api/projects/${project}/history')`);
      const job=history.history.find(h=>h.body.model==='si:kling-4.0-cn');
      if(job?.body.status!=='completed'||job.body.usage.output_duration!=='10')throw Error('Kling video job was not saved');
      console.log('Kling CN UI verified: model selection, reference video, HDR, WebSocket result and video archive.');
      win.destroy();
      return;
    }
    await js(`window.uploadCalls=[];window.rawFetch=window.fetch;window.fetch=async(url,options)=>{if(String(url).startsWith('https://')&&/qiniup.com|aliyuncs.com|myqcloud.com/.test(String(url))){if(options.credentials!=='omit')throw Error('Direct upload carries cookies');uploadCalls.push({url:String(url),method:options.method,size:options.body instanceof FormData?options.body.get('file').size:options.body.size});return new Response('{}',{status:200});}return rawFetch(url,options);};void 0;`);
    await js(`window.progressStates=[];window.XMLHttpRequest=class{constructor(){this.upload={};this.headers={};}open(method,url){this.method=method;this.url=url;}setRequestHeader(k,v){this.headers[k]=v;}send(body){if(this.withCredentials!==false)throw Error('Upload carries cookies');const size=body instanceof FormData?body.get('file').size:body.size;uploadCalls.push({url:this.url,method:this.method,size});setTimeout(()=>{this.upload.onprogress({lengthComputable:true,loaded:size/2,total:size});progressStates.push(document.querySelector('#upload-progress-stage').textContent);setTimeout(()=>{this.upload.onload();this.status=200;this.onload();},30);},30);}};void 0;`);
    await js("document.querySelector('#open-storage-settings').click()");
    await wait("document.querySelector('#storage-status').textContent.includes('正在填写新配置')");
    for(const [provider,region,label] of [['qiniu','z0','AccessKey（AK）'],['aliyun','cn-hangzhou','AccessKeyId'],['tencent','ap-guangzhou','SecretId']]){
      await js(`(()=>{const f=document.querySelector('#storage-form');f.elements.provider.value='${provider}';f.elements.provider.dispatchEvent(new Event('change'));if(document.querySelector('#storage-key-label').textContent!=='${label}')throw Error('Wrong vendor fields');f.elements.access_key_id.value='fake-access-id';f.elements.access_key_secret.value='fake-secret-value';f.elements.bucket_name.value='fixture-1250000000';f.elements.region.value='${region}';f.elements.domain.value='https://cdn.example.com';f.elements.path_prefix.value='/smoke/${provider}/';document.querySelector('#storage-auto-endpoint').click();f.requestSubmit();})()`);
      await wait("document.querySelector('#storage-status').textContent.includes('保存完成')");
      if(!await js("document.querySelector('#storage-form').elements.access_key_secret.value===''") )throw Error('Storage secret not cleared');
      const uploaded=await js("directorStorage.uploadFile(new File(['test'],'fixture.png',{type:'image/png'}),message=>progressStates.push(message))");
      if(!uploaded.url.startsWith('https://cdn.example.com/smoke/'+provider+'/'))throw Error('Missing confirmed public URL');
    }
    const stages=await js('progressStates');
    if(!stages.some(s=>s.includes('校验 MD5')&&s.includes('100%'))||!stages.some(s=>s.includes('正在上传到云存储')&&s.includes('50%'))||!stages.some(s=>s.includes('确认文件与读取策略')))throw Error('Upload progress stages missing');
    if(!await js("document.querySelector('#upload-progress').dataset.state==='done' && document.querySelector('#upload-progress-bar').value===100"))throw Error('Completion progress not visible');
    const storage=await js("smokeApi('/api/settings/storage')");
    if(Object.keys(storage.profiles).length!==3||JSON.stringify(storage).includes('fake-secret')||JSON.stringify(storage).includes('fake-access'))throw Error('Profile isolation/disclosure failed');
    const uploads=await js('uploadCalls');
    if(uploads.map(x=>x.method).join(',')!=='POST,PUT,PUT'||uploads.some(x=>x.size!==4))throw Error('Wrong direct upload payload');
    const initialStorage=await js("smokeApi('/api/settings/storage')");
    const firstQiniu=Object.entries(initialStorage.profiles).find(([,p])=>p.provider==='qiniu')[0];
    await js("document.querySelector('#storage-add').click();(()=>{const f=document.querySelector('#storage-form');f.elements.provider.value='qiniu';f.elements.provider.dispatchEvent(new Event('change'));f.elements.name.value='七牛 · 视频归档';f.elements.access_key_id.value='second-fake-access-id';f.elements.access_key_secret.value='second-fake-secret-value';f.elements.bucket_name.value='video-archive';f.elements.domain.value='https://cdn.example.com';f.elements.path_prefix.value='archive/videos';document.querySelector('#storage-save-only').click();})()");
    await wait("document.querySelectorAll('#storage-profile-list input').length===4 && document.querySelector('#storage-status').textContent.includes('保存完成')");
    const addedStorage=await js("smokeApi('/api/settings/storage')");
    if(addedStorage.active_profile_id!==initialStorage.active_profile_id)throw Error('Save-only switched active profile');
    const secondQiniu=Object.entries(addedStorage.profiles).find(([,p])=>p.name==='七牛 · 视频归档')[0];
    await js(`(()=>{const r=document.querySelector('#storage-profile-list input[value="${secondQiniu}"]');r.checked=true;r.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    await wait("document.querySelector('#storage-status').textContent.includes('保存完成') && document.querySelector('#storage-active').textContent.includes('视频归档')");
    const secondUpload=await js("directorStorage.uploadFile(new File(['other'],'other.png',{type:'image/png'}))");
    if(!secondUpload.url.startsWith('https://cdn.example.com/archive/videos/'))throw Error('Wrong active profile prefix');
    await js(`document.querySelector('[data-storage-edit="${firstQiniu}"]').click()`);
    if(await js("document.querySelector('#storage-form').elements.path_prefix.value")!=='smoke/qiniu')throw Error('Same provider overwrote old profile');
    await js(`(()=>{const r=document.querySelector('#storage-profile-list input[value="${firstQiniu}"]');r.checked=true;r.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    await wait("document.querySelector('#storage-status').textContent.includes('保存完成') && document.querySelector('#storage-form').elements.path_prefix.value==='smoke/qiniu'");
    if((await js("smokeApi('/api/settings/storage')")).active_profile_id!==firstQiniu)throw Error('Failed switching original profile');
    fs.writeFileSync(path.join(directory,'storage.png'),(await win.webContents.capturePage()).toPNG());
    await js(`(()=>{const r=document.querySelector('#storage-profile-list input[value="${initialStorage.active_profile_id}"]');r.checked=true;r.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    await wait("document.querySelector('#storage-status').textContent.includes('保存完成') && document.querySelector('#storage-form').elements.provider.value==='tencent'");
    await js("document.querySelector('#close-storage').click()");
    await js("document.querySelector('#open-inference-settings').click()");
    await wait("document.querySelector('#inference-status').textContent.includes('尚未配置')");
    await wait("document.querySelector('#management-status').textContent.includes('请添加管理 AK')");
    await js("document.querySelector('#management-form').elements.name.value='主组织管理';document.querySelector('#management-form').elements.api_key.value='sk-mgmt-v1-ui-main-management-key';document.querySelector('#management-form').requestSubmit()");
    await wait("document.querySelector('#management-status').textContent.includes('管理配置已保存') && document.querySelector('#inference-form').elements.management_key_id.options.length===2");
    const managementFirst=(await js("smokeApi('/api/settings/service-inference/management')")).active_key_id;
    await js(`document.querySelector('#inference-form').elements.management_key_id.value='${managementFirst}'`);
    await js("document.querySelector('#inference-form').elements.api_key.value='fake-ui-key-not-a-real-credential';document.querySelector('#test-inference').click()");
    await wait("document.querySelector('#inference-status').textContent.includes('验证通过')");
    await js("document.querySelector('#inference-form').requestSubmit()");
    await wait("document.querySelector('#inference-status').textContent.includes('已保存')");
    if(!await js("document.querySelector('#inference-form').elements.api_key.value===''") )throw Error('Key was not cleared from form');
    const settings=await js("smokeApi('/api/settings/service-inference')");
    if(!settings.configured||'api_key' in settings)throw Error('Settings leak or not saved');
    fs.writeFileSync(path.join(directory,'settings.png'),(await win.webContents.capturePage()).toPNG());
    await js("document.querySelector('#close-inference-settings').click();document.querySelector('#new-project').click();document.querySelector('#project-form').elements.title.value='云端接口验证';document.querySelector('#project-form').requestSubmit()");
    await wait("!document.querySelector('#editor').hidden");
    await js("document.querySelector('#add-image').click();document.querySelector('#add-video').click();document.querySelector('#fit-cards').click()");
    for(const index of [0,1]){
      await editCard(index);
      await js(`(()=>{
        const input=document.querySelectorAll('[data-card]')[${index}].querySelector('[data-model-source]');
        input.value='cloud';input.dispatchEvent(new Event('change',{bubbles:true}));
      })()`);
    }
    await js(`window.selectCloud=(index,id)=>{const c=document.querySelectorAll('[data-card]')[index],s=c.querySelector('[data-field=model]');s.value=id;s.dispatchEvent(new Event('change',{bubbles:true}));};window.setCloud=(index,key,value)=>{const el=document.querySelectorAll('[data-card]')[index].querySelector('[data-field='+key+']');el.value=value;el.dispatchEvent(new Event('input',{bubbles:true}));};void 0;`);
    await editCard(1);
    await js("selectCloud(1,'si:dreamina-seedance-2-0-260128-max');setCloud(1,'prompt','电影镜头');");
    await editCard(0);
    await js("selectCloud(0,'si:dola-seedream-5-0-pro-260628');setCloud(0,'prompt','静物摄影');");
    await js(`(async()=>{
      const card=document.querySelectorAll('[data-card]')[0];
      card.querySelector('[data-mode=image]').click();
      const input=document.querySelector('#cloud-reference-picker'),dt=new DataTransfer();
      const open=input.click;input.click=()=>{};
      try{card.querySelector('[data-cloud-upload=image_urls]').click();}finally{input.click=open;}
      dt.items.add(new File(['test'],'ref.png',{type:'image/png'}));input.files=dt.files;input.dispatchEvent(new Event('change',{bubbles:true}));
    })()`);
    await wait("document.querySelectorAll('[data-card]')[0].querySelector('[data-field=image_urls]')?.value.includes('https://cdn.example.com/smoke/tencent/')");
    await js("setCloud(0,'prompt','静物摄影');");
    if(await js("!!document.querySelector('[data-field=steps]')"))throw Error('Local sampler controls shown for cloud');
    await editCard(1);
    await js("document.querySelectorAll('[data-card]')[1].querySelector('[data-mode=image]').click();setCloud(1,'prompt','电影镜头从首帧移动到尾帧');setCloud(1,'first_frame','https://cdn.example/first.png');setCloud(1,'last_frame','https://cdn.example/last.png');");
    await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
    await editCard(0);
    await js("document.querySelectorAll('[data-card]')[0].querySelector('.generate').click()");
    await wait("!!document.querySelectorAll('[data-card]')[0].querySelector('.result-stage img')?.naturalWidth");
    await editCard(1);
    await js("document.querySelectorAll('[data-card]')[1].querySelector('.generate').click()");
    await wait("document.querySelectorAll('[data-card]')[1].querySelector('.result-stage video')?.readyState>=1");
    const mediaURL=await js("document.querySelectorAll('[data-card]')[1].querySelector('.result-stage video').getAttribute('src')");
    const range=await js(`fetch(${JSON.stringify(mediaURL)},{headers:{Range:'bytes=0-15'}}).then(async r=>({status:r.status,length:(await r.arrayBuffer()).byteLength}))`);
    if(range.status!==206||range.length!==16)throw Error('Saved video range response failed');
    const project=await js("smokeApi('/api/projects').then(r=>r.projects[0])");
    const history=await js(`smokeApi('/api/projects/${project.block_id}/history')`);
    if(history.history.filter(h=>h.body.status==='completed').length!==2)throw Error('Cloud generation history incomplete');
    if(JSON.stringify(history).includes('fake-ui-key'))throw Error('Key leaked in history');
    const billedVideo=history.history.find(h=>h.body.type==='video');
    const bill={method:'POST',endpoint:'/v2/video/generate',model:billedVideo.body.model.slice(3),metadata:{taskId:billedVideo.body.remote_task_id},requestId:'mock-bill-request',cost:1.008164,usage:{video_tokens:96475},dimensions:{bucket:'480p_no_ref'}};
    await js("[...document.querySelectorAll('.canvas-bottom button')].find(b=>b.textContent==='生成记录 / 费用汇总').click()");
    await wait("document.querySelector('#spending-dialog').open && document.querySelectorAll('#spending-rows tr').length===2");
    await js(`(()=>{const input=document.querySelector('#spending-file'),dt=new DataTransfer();dt.items.add(new File([${JSON.stringify(JSON.stringify(bill)+'\n'+JSON.stringify(bill))}],'billing.ndjson',{type:'application/x-ndjson'}));input.files=dt.files;input.dispatchEvent(new Event('change'));})()`);
    await wait("document.querySelector('#spending-notice').textContent.includes('已回填 1 条') && document.querySelector('#spending-summary').textContent.includes('USD 1.008164')");
    const billedHistory=await js(`smokeApi('/api/projects/${project.block_id}/history')`);
    if(billedHistory.summary.totals.USD!=='1.008164'||billedHistory.summary.known_count!==1||billedHistory.summary.unknown_count!==1)throw Error('Cost summary counts or deduplication failed');
    await js("document.querySelector('#spending-type').value='image';document.querySelector('#spending-type').dispatchEvent(new Event('input'))");
    if(!await js("document.querySelector('#spending-summary').textContent.includes('筛选结果 1 / 2 条') && !document.querySelector('#spending-summary').textContent.includes('USD')"))throw Error('Filtered costs include another media type');
    await js("document.querySelector('#spending-type').value='';document.querySelector('#spending-type').dispatchEvent(new Event('input'))");
    fs.writeFileSync(path.join(directory,'spending-summary.png'),(await win.webContents.capturePage()).toPNG());
    await js("document.querySelector('.spending-close').click()");

    fs.writeFileSync(path.join(directory,'canvas.png'),(await win.webContents.capturePage()).toPNG());
    await js("document.querySelector('#back-dashboard').click()");
    await wait("!document.querySelector('#dashboard').hidden && !!document.querySelector('.project-tile')");
    await js("document.querySelector('.project-tile').click()");
    await wait("!document.querySelector('#editor').hidden && document.querySelectorAll('[data-card]').length===2");
    if(!await js("document.querySelectorAll('[data-card]')[1].querySelector('[data-field=first_frame]').value==='https://cdn.example/first.png'"))throw Error('Cloud draft did not persist');
    await editCard(1);
    await js("selectCloud(1,'si:minimax-h3');document.querySelectorAll('[data-card]')[1].querySelector('[data-mode=text]').click();setCloud(1,'prompt','海岸线');");
    if(!await js("document.querySelectorAll('[data-card]')[1].querySelector('[data-field=resolution]').value==='768P'"))throw Error('MiniMax resolution not reset');
    await editCard(1);
    await js("document.querySelectorAll('[data-card]')[1].querySelector('.generate').click()");
    await wait(`smokeApi('/api/projects/${project.block_id}/history').then(r=>r.history.filter(h=>h.body.status==='completed').length===3)`);
    await js("selectCloud(1,'si:doubao-seedance-2-0-fast-260128-max');document.querySelectorAll('[data-card]')[1].querySelector('[data-mode=reference]').click();setCloud(1,'prompt','@Image1 参考 @Video1 运镜');setCloud(1,'image_urls','https://cdn.example/image.png');setCloud(1,'video_urls','https://cdn.example/video.mp4');");
    await editCard(1);
    await js("document.querySelectorAll('[data-card]')[1].querySelector('.generate').click()");
    await wait(`smokeApi('/api/projects/${project.block_id}/history').then(r=>r.history.filter(h=>h.body.status==='completed').length===4)`);
    await wait("document.querySelectorAll('[data-card]')[1].querySelectorAll('.history-strip button').length===3 && !document.querySelector('.generation-progress')");
    await js("document.querySelectorAll('.card-content').forEach(el=>el.scrollTop=el.scrollHeight)");
    await new Promise(r=>setTimeout(r,300));
    fs.writeFileSync(path.join(directory,'parameters.png'),(await win.webContents.capturePage()).toPNG());
    const surfaced=await js(`(async()=>{const original=window.fetch;window.fetch=async(url,options)=>String(url)==='/api/storage/uploads'?new Response(JSON.stringify({error:'模拟上传确认错误'}),{status:502}):original(url,options);try{await directorStorage.uploadFile(new File(['error-test'],'error.png',{type:'image/png'}));return 'missing error';}catch(e){return e.message;}finally{window.fetch=original;}})()`);
    if(surfaced!=='模拟上传确认错误')throw Error('Grant error was masked: '+surfaced);
    if(!await js("document.querySelector('#upload-progress').dataset.state==='error' && document.querySelector('#upload-progress-detail').textContent==='模拟上传确认错误'"))throw Error('Progress error is not visible');
    const beforeImports=await js('uploadCalls.length');
    await js("document.querySelector('#asset-import-mode').value='cloud';document.querySelector('#asset-import-mode').dispatchEvent(new Event('change'));window.addCloudAsset=(name)=>{const input=document.querySelector('#asset-upload'),dt=new DataTransfer();dt.items.add(new File(['cloud-asset-test'],name,{type:'image/png'}));input.files=dt.files;input.dispatchEvent(new Event('change'));};addCloudAsset('one.png');");
    await wait("document.querySelectorAll('.asset-card').length===1 && !document.querySelector('#add-assets').disabled");
    await js("addCloudAsset('renamed.png')");
    await wait("document.querySelectorAll('.asset-card').length===2 && !document.querySelector('#add-assets').disabled");
    if(!await js("document.querySelector('#upload-progress-stage').textContent.includes('已复用相同文件')"))throw Error('Dedup progress missing');
    if(await js('uploadCalls.length')!==beforeImports+1)throw Error('Repeated file was uploaded twice');
    await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
    const savedCloud=await js(`smokeApi('/api/projects/${project.block_id}')`);
    const cloudCards=savedCloud.body.canvas.cards.filter(c=>c.storage==='cloud');
    const digest=require('node:crypto').createHash('md5').update('cloud-asset-test').digest('hex');
    if(cloudCards.length!==2||cloudCards[0].asset_id!==cloudCards[1].asset_id||!cloudCards[0].url.endsWith('/'+project.block_id+'/'+digest+'.png'))throw Error('MD5 asset naming / persistence failed');
    await js("document.querySelector('#back-dashboard').click()");
    await wait("!document.querySelector('#dashboard').hidden");
    await js("document.querySelector('.project-tile').click()");
    await wait("document.querySelectorAll('.asset-card').length===2 && [...document.querySelectorAll('.asset-card img')].every(i=>i.naturalWidth>0)");
    fs.writeFileSync(path.join(directory,'cloud-assets.png'),(await win.webContents.capturePage()).toPNG());
    if(!await js("(()=>{const c=document.createElement('canvas');c.getContext('2d').drawImage(document.querySelector('.asset-card img'),0,0);try{c.toDataURL();return false;}catch(e){return e.name==='SecurityError';}})()"))throw Error('Cloud fixture did not reproduce a tainted canvas');
    await editCard(2);
    await js("Object.defineProperty(navigator,'clipboard',{configurable:true,value:{write:async items=>{window.copiedPng=[...new Uint8Array(await(await items[0].getType('image/png')).arrayBuffer())];}}});document.querySelector('.asset-card img').click()");
    await wait("document.querySelector('#image-preview').open && !document.querySelector('[data-action=copy]').disabled");
    await js("document.querySelector('[data-action=out]').click();document.querySelector('[data-action=copy]').click()");
    await wait("document.querySelector('.preview-copy-status').textContent.includes('已复制')");
    const copied=nativeImage.createFromBuffer(Buffer.from(await js('copiedPng'))),original=nativeImage.createFromPath(path.join(root,'assets/icon.png'));
    if(!copied.toBitmap().equals(original.toBitmap()))throw Error('Cloud clipboard pixels differ from source');
    await js("document.querySelector('[data-action=close]').click()");

    await editCard(0);
    await js("selectCloud(0,'si:dola-seedream-5-0-pro-260628');document.querySelectorAll('[data-card]')[0].querySelector('[data-mode=edit]').click();");
    if(!await js("!document.querySelectorAll('[data-card]')[0].querySelector('[data-mode=series]') && !!document.querySelectorAll('[data-card]')[0].querySelector('[data-field=optimize_mode]')"))throw Error('Pro mode capabilities wrong');
    await js("selectCloud(0,'si:seedream-5-0-lite-260128');document.querySelectorAll('[data-card]')[0].querySelector('[data-mode=series]').click();setCloud(0,'prompt','三个关联镜头');setCloud(0,'max_images','3');setCloud(0,'output_format','png');");
    if(await js("!!document.querySelectorAll('[data-card]')[0].querySelector('[data-mode=edit]')"))throw Error('Lite incorrectly offers interaction editing');
    await editCard(0);
    await js("document.querySelectorAll('[data-card]')[0].querySelector('.generate').click()");
    await wait("document.querySelectorAll('[data-card]')[0].querySelectorAll('.group-outputs img').length===3");
    await wait("document.querySelector('#save-status').textContent.startsWith('已自动保存')");
    const groupSaved=await js(`smokeApi('/api/projects/${project.block_id}')`);
    if(groupSaved.body.canvas.cards[0].mode!=='series'||groupSaved.body.canvas.cards[0].drafts.series.max_images!==3)throw Error('Group draft not saved');
    await js("document.querySelectorAll('[data-card]')[0].querySelector('.card-content').scrollTop=10000");
    fs.writeFileSync(path.join(directory,'seedream-series.png'),(await win.webContents.capturePage()).toPNG());
    await editCard(1);
    for(const family of ['doubao','dreamina']){
      await js(`selectCloud(1,'si:${family}-seedance-2-5-260628-max');document.querySelectorAll('[data-card]')[1].querySelector('[data-mode=text]').click();setCloud(1,'prompt','30 秒长镜头');setCloud(1,'duration','30');`);
      if(!await js("document.querySelectorAll('[data-card]')[1].querySelector('[data-field=duration]').max==='30'"))throw Error('Seedance 2.5 UI still capped at 15');
    }
    await editCard(1);
    await js("document.querySelectorAll('[data-card]')[1].querySelector('.generate').click()");
    await wait(`smokeApi('/api/projects/${project.block_id}/history').then(r=>r.history.some(h=>h.body.model==='si:dreamina-seedance-2-5-260628-max'&&h.body.status==='completed'&&h.body.params.duration===30))`);
    await js("selectCloud(1,'si:dreamina-seedance-2-0-260128-max')");
    if(!await js("document.querySelectorAll('[data-card]')[1].querySelector('[data-field=duration]').max==='15'"))throw Error('Old model duration limit changed');
    const firstKey=(await js("smokeApi('/api/settings/service-inference')")).active_key_id;
    const previousImageModel=await js("document.querySelectorAll('[data-card]')[0].querySelector('[data-field=model]').value");
    await js("document.querySelector('#open-inference-settings').click()");
    await wait("document.querySelector('#inference-status').textContent.includes('已配置')");
    await js(`document.querySelector('#new-inference-key').click();document.querySelector('#inference-form').elements.name.value='视频专用';document.querySelector('#inference-form').elements.api_key.value='second-ui-key-not-real';document.querySelector('#inference-form').elements.management_key_id.value='${managementFirst}';document.querySelector('#inference-form').requestSubmit()`);
    await wait("document.querySelector('#inference-status').textContent.includes('已保存') && document.querySelectorAll('#inference-key-list input[name=active_key]').length===2 && !document.querySelectorAll('[data-card]')[0].querySelector('.generate').disabled");
    const secondSettings=await js("smokeApi('/api/settings/service-inference')");
    if(!secondSettings.keys.every(p=>p.management_key_id===managementFirst))throw Error('Generation management bindings not preserved');
    await js("document.querySelector('#new-management-key').click();document.querySelector('#management-form').elements.name.value='另一组织';document.querySelector('#management-form').elements.api_key.value='sk-mgmt-v1-ui-other-management-key';document.querySelector('#management-form').requestSubmit()");
    await wait("document.querySelector('#management-status').textContent.includes('管理配置已保存') && document.querySelectorAll('#management-key-list input[name=active_management]').length===2");
    await js("document.querySelector('#query-bound-management').click()");
    await wait("document.querySelector('#management-report').textContent.includes('组织 org-main') && document.querySelector('#management-report').textContent.includes('近似分摊费用')");
    if((await js("smokeApi('/api/settings/service-inference/management')")).active_key_id===managementFirst)throw Error('Second management key not activated');
    await js("document.querySelector('#query-management-report').click()");
    await wait("document.querySelector('#management-report').textContent.includes('2 个组织') && document.querySelector('#management-report').textContent.includes('org-other')");
    fs.writeFileSync(path.join(directory,'management-binding.png'),(await win.webContents.capturePage()).toPNG());

    if(secondSettings.active_key_id===firstKey||JSON.stringify(secondSettings).includes('second-ui-key-not-real'))throw Error('Multi key selection or secret disclosure');
    if(await js("document.querySelectorAll('[data-card]')[0].querySelector('[data-field=model]').value")!==previousImageModel)throw Error('Switching keys replaced saved model');
    if(!await js("document.querySelector('#inference-model-list').textContent.includes('此 Key 的列表中没有此类模型')"))throw Error('Per-key image list not filtered');
    fs.writeFileSync(path.join(directory,'multi-keys.png'),(await win.webContents.capturePage()).toPNG());
    await js(`(()=>{const radio=document.querySelector('#inference-key-list input[value="${firstKey}"]');radio.checked=true;radio.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    await wait("document.querySelector('#inference-status').textContent.includes('已保存') && !document.querySelectorAll('[data-card]')[0].querySelector('.generate').disabled");
    if(!(await js("smokeApi('/api/settings/service-inference')")).enabled_key_ids.includes(firstKey))throw Error('Checkbox failed to enable first Key');
    await js("document.querySelector('#close-inference-settings').click()");
    await editCard(1);
    await js(`(()=>{const select=document.querySelectorAll('[data-card]')[1].querySelector('[data-credential]');select.value='${secondSettings.active_key_id}';select.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    if(await js("document.querySelectorAll('[data-card]')[0].querySelector('[data-credential]').value")!==firstKey)throw Error('Video AK choice changed image AK');
    await editCard(1);
    await js("document.querySelectorAll('[data-card]')[1].querySelector('.generate').click()");
    await wait(`smokeApi('/api/projects/${project.block_id}/history').then(r=>r.history.some(h=>h.body.credential_id==='${secondSettings.active_key_id}'&&h.body.status==='completed'))`);
    const mixedHistory=await js(`smokeApi('/api/projects/${project.block_id}/history')`);
    if(!mixedHistory.history.some(h=>h.body.credential_id===firstKey&&h.body.type==='image'))throw Error('Mixed image history missing');
    const mixedProject=await js(`smokeApi('/api/projects/${project.block_id}')`);
    if(mixedProject.body.canvas.cards[0].credential_id!==firstKey||mixedProject.body.canvas.cards[1].credential_id!==secondSettings.active_key_id)throw Error('Per-card AK not persisted');
    await js("document.querySelector('#fit-cards').click();document.querySelectorAll('.generation-card [data-credential]').forEach(el=>el.closest('.generation-editor').scrollTop=el.offsetTop-100)");
    fs.writeFileSync(path.join(directory,'card-aks.png'),(await win.webContents.capturePage()).toPNG());
    if(process.argv.includes('--readme'))await require('./capture-readme-scenes.cjs')({win,js,wait,directory});
    win.setContentSize(640,760);
    await new Promise(r=>setTimeout(r,200));
    if(await js('document.documentElement.scrollWidth>innerWidth'))throw Error('Narrow layout overflow');
    fs.writeFileSync(path.join(directory,'narrow.png'),(await win.webContents.capturePage()).toPNG());
    console.log('Cloud UI verified: key save/test/no disclosure; Seedream, Dreamina, Doubao, MiniMax generation; local media and seeking; autosave/reopen; narrow layout. Artifacts:',directory);
    win.destroy();
  }catch(error){failed=true;console.error(error);}
  finally{
    if(backend.exitCode===null){backend.stdin.end('shutdown\n');await new Promise(resolve=>backend.once('exit',resolve));}
    if(remoteImages)remoteImages.close();
    app.exit(failed?1:0);
  }
});
