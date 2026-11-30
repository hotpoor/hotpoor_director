// Real Electron and isolated PostgreSQL, with deterministic inference responses.
const {app, BrowserWindow} = require('electron');
const {spawn} = require('node:child_process');
const {mkdtempSync, writeFileSync} = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');

const root = path.resolve(__dirname, '..');
const directory = mkdtempSync(path.join(root, '.test-data', 'canvas-dialogue-'));
app.setPath('userData', path.join(directory, 'profile'));

app.whenReady().then(async () => {
  const backend = spawn(path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'),
    ['tests/inference_backend.py', 'serve', '--port', '0', '--desktop', '--dev'],
    {cwd: root, stdio: ['pipe', 'pipe', 'inherit'],
      env: {...process.env, DIRECTOR_DATA_DIR: directory, DIRECTOR_BOOTSTRAP_TOKEN: 'canvas-dialogue-smoke', DIRECTOR_TEST_STAGED_COMFY: '1'}});
  let result = 0;
  try {
    const port = await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(Error('Backend startup timeout')), 60000);
      readline.createInterface({input: backend.stdout}).on('line', line => {
        try {
          const event = JSON.parse(line);
          if (event.event === 'ready') {
            clearTimeout(timeout);
            resolve(event.port);
          }
        } catch {}
      });
      backend.once('exit', () => reject(Error('Backend stopped')));
    });
    const origin = 'http://127.0.0.1:' + port;
    const win = new BrowserWindow({width: 1220, height: 880, show: false,
      webPreferences: {contextIsolation: true, sandbox: true, backgroundThrottling: false}});
    await win.webContents.session.cookies.set({url: origin, name: 'director_bootstrap',
      value: 'canvas-dialogue-smoke', httpOnly: true, path: '/'});
    await win.loadURL(origin);
    const js = code => win.webContents.executeJavaScript(code, true);
    const wait = async code => {
      for (let attempt = 0; attempt < 300; attempt++) {
        if (await js(code)) return;
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      throw Error('Timed out: ' + code);
    };
    await wait("document.querySelector('#login-panel h2').textContent==='创建第一个账号'");
    await js(`(async()=>{
      window.$test=selector=>document.querySelector(selector);
      window.testApi=async(path,data)=>{
        const token=decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf='))?.slice(6)||'');
        const response=await fetch(path,{method:data?'POST':'GET',headers:{'Content-Type':'application/json','X-XSRFToken':token},body:JSON.stringify(data)});
        const body=await response.json();
        if(!response.ok)throw Error(JSON.stringify(body));
        return body;
      };
      const account={login:'canvas-dialogue',password:'fixture-password-123'};
      await testApi('/api/setup',account);
      await testApi('/api/login',account);
      const profile=await testApi('/api/settings/service-inference',{action:'save',id:'',name:'生成 AK',api_key:'fake-ui-key-not-a-real-credential'});
      window.generationKey=profile.active_key_id;
      const second=await testApi('/api/settings/service-inference',{action:'save',id:'',name:'对话 AK',api_key:'second-ui-key-not-real'});
      window.dialogueKey=second.active_key_id;
      await directorStudio.enter(await testApi('/api/me'));
      const project=await testApi('/api/projects',{title:'画布对话测试'});
      window.projectId=project.block_id;
      window.chatPath='/api/dialogue/canvas/'+projectId;
      await directorStudio.openProject(projectId);
      $test('#toggle-generation-chat').click();
    })()`);
    await wait("$test('#canvas-dialogue-model').options.length===1 && !$test('#canvas-dialogue-send').disabled");
    await js(`(()=>{
      const modelMenu=$test('#canvas-dialogue-model-picker');
      const settings=$test('#canvas-dialogue-settings');
      modelMenu.querySelector('summary').click();
      if(!modelMenu.open||settings.open)throw Error('Model selector is unavailable');
      if($test('#canvas-dialogue-pack-size').value!=='50')throw Error('Unexpected default pack size');
      const source=$test('#canvas-dialogue-key');source.value=dialogueKey;source.dispatchEvent(new Event('change'));
      const language=$test('#canvas-dialogue-model');
      if(language.options.length!==1||language.value!=='fixture-canvas-chat')throw Error('Not restricted to the selected application AK');
      if($test('#canvas-dialogue-model-label').textContent!==language.value)throw Error('Model label did not update');
      const image=$test('#canvas-dialogue-image-model'), video=$test('#canvas-dialogue-video-model');
      if(!image.options.length||!video.options.length||[...image.options].some(option=>option.value.endsWith('|'+dialogueKey)))
        throw Error('Unexpected media model inventory or AK');
      image.value='si:seedream-5-0-lite-260128|'+generationKey;
      image.dispatchEvent(new Event('change'));
      window.preferredVideo='si:dreamina-seedance-2-5-260628-max|'+dialogueKey;
      video.value=preferredVideo;
      video.dispatchEvent(new Event('change'));
      settings.querySelector('summary').click();
      if(!settings.open||modelMenu.open)throw Error('Composer tools overlap');
      $test('#canvas-dialogue-pack-size').value=1;
      $test('#canvas-dialogue-save-settings').click();
    })()`);
    await wait("$test('#canvas-dialogue-status').textContent==='分包设置已保存'");
    await js(`(()=>{
      $test('[data-canvas-chat-mode="documents"]').click();
      $test('#canvas-document-new').click();
    })()`);
    await wait("!$test('#canvas-document-form').hidden");
    await js("$test('#canvas-document-title').value='项目资料';$test('#canvas-document-content').value='资料正文';$test('#canvas-document-form').requestSubmit()");
    await wait("$test('#canvas-document-status').textContent==='文档已保存' && !$test('#canvas-document-content').readOnly");
    await js("$test('#canvas-document-content').value='资料正文改版';$test('#canvas-document-form').requestSubmit()");
    await wait("$test('#canvas-document-status').textContent==='文档已保存' && !$test('#canvas-document-content').readOnly");
    await js(`(()=>{
      $test('[data-canvas-chat-mode="generation"]').click();
      const source=$test('#generation-chat-source');source.value='cloud';source.dispatchEvent(new Event('change'));
      $test('#generation-chat-model').value='si:seedream-5-0-lite-260128|'+generationKey;
      $test('#generation-chat-prompt').value='  直接生成\\n原始提示词  ';
      $test('#generation-chat-form').requestSubmit();
      $test('[data-canvas-chat-mode="dialogue"]').click();
      $test('#canvas-dialogue-documents').open=true;
    })()`);
    await wait("!!$test('#canvas-dialogue-document-choices input')");
    await js(`(()=>{
      $test('#canvas-dialogue-document-choices input').click();
      if($test('#canvas-dialogue-reference-count').textContent!=='1')throw Error('Composer did not show the selected document');
      $test('#canvas-dialogue-question').value='读取项目资料';
      $test('#canvas-dialogue-form').requestSubmit();
    })()`);
    await wait("$test('.canvas-dialogue-answer strong')?.textContent==='使用了文档'");
    if(await js("!!$test('.canvas-dialogue-answer img') || !$test('#canvas-dialogue-reference-count').hidden"))throw Error('Unexpected Markdown resource or retained document selection');
    await js("$test('#canvas-dialogue-question').value='继续';$test('#canvas-dialogue-form').requestSubmit()");
    await wait("document.querySelectorAll('[data-dialogue-prompt]').length===2 && !!$test('[data-chat-job] img')");
    await js(`(async()=>{
      const latest=await testApi(chatPath);
      const older=await testApi(chatPath+'?cursor='+latest.body.prev_id);
      const referenced=older.body.turns[0].documents[0];
      if(older.body.next_id!==latest.body.pack_id||older.body.turns.length!==1||latest.body.turns.length!==1||
         referenced.revision!==2||latest.body.turns[0].documents)throw Error('Linked packs or document revisions were incorrect');
      const documents=await testApi(chatPath+'/documents');
      if(documents.documents[0].body.content!==undefined)throw Error('Document list unexpectedly included full text');
      const docPath=chatPath+'/documents/'+referenced.id;
      const token=decodeURIComponent(document.cookie.split('; ').find(value=>value.startsWith('_xsrf=')).slice(6));
      const stale=await fetch(docPath,{method:'POST',headers:{'Content-Type':'application/json','X-XSRFToken':token},
        body:JSON.stringify({title:'项目资料',content:'旧窗口覆盖',revision:1})});
      if(stale.status!==409||(await testApi(docPath)).body.content!=='资料正文改版')throw Error('Stale editor overwrote the document');
      const {history}=await testApi('/api/projects/'+projectId+'/history');
      if(history[0].body.params.prompt!=='  直接生成\\n原始提示词  ')throw Error('Generation prompt was modified');
      await directorStudio.openProject(projectId);
      $test('#toggle-generation-chat').click();
    })()`);
    await wait("!!$test('[data-dialogue-earlier]') && !!$test('[data-dialogue-prompt]')");
    await js("$test('[data-dialogue-prompt]').click()");
    await wait("$test('#generation-chat-prompt').value==='  继续生成\\n保留原始换行  '");
    await js("$test('[data-dialogue-earlier]').click()");
    await wait("document.querySelectorAll('[data-dialogue-prompt]').length===2");
    const actionId=await js(`(async()=>{
      const {history}=await testApi('/api/projects/'+projectId+'/history');
      window.priorJob=history[0].block_id;
      window.dialogueUploads=0;
      directorStorage.uploadFile=async()=>{
        dialogueUploads++;
        return {url:'https://fixture.example/dialogue-latest-image.png'};
      };
      $test('[data-canvas-chat-mode="dialogue"]').click();
      $test('#canvas-dialogue-question').value='帮我用 Seedream 5.5 EP 生成一张基于刚才那张图片的变化。\\n提示词：  保持上一张的构图，换成白兔睡衣。  ';
      $test('#canvas-dialogue-form').requestSubmit();
      for(let index=0;index<100;index++){
        const body=(await testApi(chatPath)).body;
        const latest=body.turns[0];
        if(latest.question.startsWith('帮我用'))return latest.id;
        await new Promise(resolve=>setTimeout(resolve,50));
      }
      throw Error('Canvas dialogue did not accept the generation request');
    })()`);
    try {
      await wait(`!!$test('[data-chat-job="${actionId}"] img') || !!$test('[data-dialogue-turn="${actionId}"] [data-state="error"]') || !!$test('[data-chat-job="${actionId}"] [data-state="error"]')`);
    } catch (error) {
      const state = await js(`(async()=>({turn:(await testApi(chatPath)).body.turns[0],
        action:$test('[data-dialogue-turn="${actionId}"]')?.textContent,
        job:$test('[data-chat-job="${actionId}"]')?.textContent,uploads:dialogueUploads,
        uiStatus:$test('#canvas-dialogue-status').textContent}))()`);
      throw Error(error.message + ' ' + JSON.stringify(state));
    }
    const actionError=await js(`$test('[data-dialogue-turn="${actionId}"] [data-state="error"], [data-chat-job="${actionId}"] [data-state="error"]')?.textContent`);
    if(actionError)throw Error('Assistant generation failed: '+actionError);
    await js(`(async()=>{
      const turn=(await testApi(chatPath)).body.turns[0];
      const {history}=await testApi('/api/projects/'+projectId+'/history');
      const job=history.find(row=>row.block_id==='${actionId}');
      if(turn.generation_plan.references[0]!=='output:'+priorJob+':0'||dialogueUploads!==1||
         job.body.model!=='si:dola-seedream-5-5-261028-ep'||job.body.mode!=='image'||history.length!==2)
        throw Error('The assistant generation did not use the selected model and latest image exactly once');
      await directorStudio.openProject(projectId);
      $test('#toggle-generation-chat').click();
    })()`);
    await wait(`!!$test('[data-chat-job="${actionId}"] img')`);
    if(!await js("dialogueUploads===1 && !$test('[data-dialogue-generate]')"))throw Error('Generation was repeated after reopening the project');
    await wait("$test('#canvas-dialogue-image-model').value==='si:dola-seedream-5-5-261028-ep|'+generationKey && $test('#canvas-dialogue-video-model').value===preferredVideo");
    await js(`(()=>{
      window.sendCanvasQuestion=message=>{
        $test('#canvas-dialogue-question').value=message;
        $test('#canvas-dialogue-form').requestSubmit();
      };
    })()`);
    for (const [question, id, key] of [
      ['生成一张兔子测试图', 'si:dola-seedream-5-5-261028-ep', 'generationKey'],
      ['生成一段兔子测试视频', 'si:dreamina-seedance-2-5-260628-max', 'dialogueKey'],
      ['帮我用 dreamina-seedance-2-0-260128-max 生成一段视频', 'si:dreamina-seedance-2-0-260128-max', 'dialogueKey']
    ]) {
      await wait("!$test('#canvas-dialogue-send').disabled");
      await js(`sendCanvasQuestion(${JSON.stringify(question)})`);
      await wait(`(async()=>{
        const {body}=await testApi(chatPath);
        const turn=body.turns.find(turn=>turn.question===${JSON.stringify(question)});
        if(turn?.error)throw Error(turn.question+' · '+turn.error);
        if(!turn?.generation_plan||$test('#canvas-dialogue-send').disabled)return false;
        const {history}=await testApi('/api/projects/'+projectId+'/history');
        const job=history.find(row=>row.block_id===turn.id);
        if(!job)return false;
        if(job.body.model!==${JSON.stringify(id)}||job.body.credential_name!==(${key}===dialogueKey?'对话 AK':'生成 AK'))
          throw Error('Wrong preferred model or application AK: '+job.body.model+' '+job.body.credential_name);
        return true;
      })()`);
    }
    await wait("$test('#canvas-dialogue-video-model').value==='si:dreamina-seedance-2-0-260128-max|'+dialogueKey");
    await js("sendCanvasQuestion('用 gpt-6-fixture-canvas 回答这一轮')");
    const switchedLanguage = `(async()=>{
      const {body}=await testApi(chatPath);
      const turn=body.turns.find(turn=>turn.question==='用 gpt-6-fixture-canvas 回答这一轮');
      if(turn?.error)throw Error(turn.model+' · '+turn.error);
      if(turn?.answer&&turn.answer!=='已使用指定的 LLM')throw Error('Unexpected LLM answer: '+turn.answer);
      const status=$test('#canvas-dialogue-status').textContent;
      if(!turn&&status&&status!=='正在提交…')throw Error('LLM switch: '+status+' · '+$test('#canvas-dialogue-model').value);
      return [...document.querySelectorAll('.canvas-dialogue-answer')].some(answer=>answer.textContent.trim()==='已使用指定的 LLM')
        && $test('#canvas-dialogue-key').value===generationKey;
    })()`;
    try { await wait(switchedLanguage); }
    catch (error) {
      const state = await js(`(async()=>({turn:(await testApi(chatPath)).body.turns[0],
        model:$test('#canvas-dialogue-model').value, key:$test('#canvas-dialogue-key').selectedOptions[0]?.textContent,
        draft:$test('#canvas-dialogue-question').value, disabled:$test('#canvas-dialogue-send').disabled,
        status:$test('#canvas-dialogue-status').textContent,
        answers:[...document.querySelectorAll('.canvas-dialogue-answer')].map(answer=>answer.textContent)}))()`);
      throw Error(error.message+' '+JSON.stringify(state));
    }
    await js(`(()=>{
      const image=$test('#canvas-dialogue-image-model');
      image.value='si:dola-seedream-5-5-261028|'+generationKey;
      image.dispatchEvent(new Event('change'));
      window.batchAttempts=[];
      window.batchFetch=window.fetch;
      window.fetch=(url,options)=>{
        if(String(url).endsWith('/generate')){
          const body=JSON.parse(options.body);
          if(body.prompt.startsWith('批量测试 ')){
            batchAttempts.push(body);
            if(batchAttempts.length===3)return Promise.resolve(Response.json({error:'批量测试提交中断'}, {status:503}));
          }
        }
        return batchFetch(url,options);
      };
      sendCanvasQuestion('按 01–08 的顺序直接生成八张独立的 2:3 竖版角色卡，不要拼图。');
    })()`);
    await wait("$test('[data-dialogue-generate]')?.textContent==='继续提交剩余 6 张' && !!$test('.canvas-dialogue-turn [data-state=error]')");
    await js(`(async()=>{
      const turn=(await testApi(chatPath)).body.turns[0];
      window.batchIds=turn.generation_plan.images.map(image=>image.request_id);
      if(new Set(batchIds).size!==8||batchAttempts.length!==3)throw Error('Incorrect batch plan or submission count');
      await directorStudio.openProject(projectId);
      $test('#toggle-generation-chat').click();
    })()`);
    await wait("$test('[data-dialogue-generate]')?.textContent==='继续提交剩余 6 张' && !$test('#canvas-dialogue-send').disabled");
    await js("$test('[data-dialogue-generate]').click()");
    await wait("batchIds.every(id=>!!$test('[data-chat-job=\"'+id+'\"] img'))");
    await js(`(async()=>{
      const {history}=await testApi('/api/projects/'+projectId+'/history');
      const jobs=history.filter(job=>batchIds.includes(job.block_id));
      const displayed=[...document.querySelectorAll('[data-chat-job]')].map(node=>node.dataset.chatJob).filter(id=>batchIds.includes(id));
      if(jobs.length!==8||jobs.some(job=>job.body.outputs.length!==1)||displayed.join()!==batchIds.join()||
         batchAttempts.map(body=>body.request_id).join()!==[...batchIds.slice(0,3),...batchIds.slice(2)].join()||
         batchAttempts.some(body=>body.model!=='si:dola-seedream-5-5-261028'||!body.prompt.includes('独立 2:3'))||
         $test('[data-dialogue-generate]'))throw Error('Batch order, output count, model, or retry is incorrect');
      window.fetch=batchFetch;
    })()`);
    await js(`(async()=>{
      sendCanvasQuestion('把生图模型换成 Seedream 5.0 Lite');
      if($test('#canvas-dialogue-image-model').value!=='si:seedream-5-0-lite-260128|'+generationKey)
        throw Error('Switch-only instruction did not update the preferred model');
      await directorStudio.openProject(projectId);
      $test('#toggle-generation-chat').click();
    })()`);
    await wait("$test('#canvas-dialogue-model').value==='gpt-6-fixture-canvas' && $test('#canvas-dialogue-image-model').value==='si:seedream-5-0-lite-260128|'+generationKey");
    await js(`(()=>{
      window.stagedAttempts=[]; window.stagedReads=[];
      window.stagedFetch=window.fetch;
      window.fetch=async(url,options)=>{
        if(String(url).endsWith('/generate')){
          const body=JSON.parse(options.body);
          if(body.generation_run_id)stagedAttempts.push(body);
        }
        if(String(url).startsWith('/api/outputs/')&&!options)stagedReads.push(String(url));
        return stagedFetch(url,options);
      };
      window.directorStorage.uploadFile=async()=>({url:'https://fixture.example/workflow-reference.png'});
      sendCanvasQuestion('先同时生成三张流程测试图，完成后用 B 的成品生成 D，再用 D 的成品在本地 Z Image Turbo 生成 E。每阶段等我确认。');
    })()`);
    await wait(`(async()=>{
      const turn=(await testApi(chatPath)).body.turns[0];
      if(turn?.error)throw Error(turn.error);
      if(!turn?.generation_plan?.run_id)return false;
      window.stagedRunPath='/api/projects/'+projectId+'/generation-runs/'+turn.generation_plan.run_id;
      return stagedAttempts.length===3 && !directorStudio.busy() && !!$test('[data-run-action="pause"]');
    })()`);
    await js(`(async()=>{
      const run=await testApi(stagedRunPath);
      window.stagedIds=Object.fromEntries(run.stages.flat().map(task=>[task.id,task.request_id]));
      const early=await fetch('/api/projects/'+projectId+'/generate',{
        method:'POST',headers:{'Content-Type':'application/json','X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf='))?.slice(6)||'')},
        body:JSON.stringify({...stagedAttempts[0],request_id:stagedIds.E,prompt:'过早提交阶段三'})});
      if(early.status!==409)throw Error('Backend accepted a job in a future stage: '+early.status);
      $test('[data-run-action="pause"]').click();
    })()`);
    await wait("$test('[data-generation-run] [role=status]')?.textContent.includes('已暂停')");
    await wait(`['A','B','C'].every(id=>!!$test('[data-chat-job="'+stagedIds[id]+'"] img'))`);
    await js("sendCanvasQuestion('用 gpt-6-fixture-canvas 回答这一轮（分包恢复）')");
    await wait(`(async()=>{
      const turn=(await testApi(chatPath)).body.turns[0];
      return turn?.question.endsWith('（分包恢复）') && turn?.status==='completed';
    })()`);
    await js(`(async()=>{
      const run=await testApi(stagedRunPath);
      if(run.state!=='paused'||stagedAttempts.filter(body=>body.prompt.startsWith('流程测试')).length!==3)
        throw Error('Paused run submitted a later stage');
      const blocked=await fetch('/api/projects/'+projectId+'/generate',{
        method:'POST',headers:{'Content-Type':'application/json','X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf='))?.slice(6)||'')},
        body:JSON.stringify({...stagedAttempts[0],request_id:stagedIds.D,prompt:'校验暂停',generation_run_revision:run.revision})});
      if(blocked.status!==409)throw Error('Paused run accepted a pending job');
      await directorStudio.openProject(projectId);
      $test('#toggle-generation-chat').click();
    })()`);
    await wait("!!$test('[data-run-task=D][data-run-action=edit]') && $test('[data-generation-run] [role=status]')?.textContent.includes('已完成 3/5')");
    await js(`$test('[data-run-task=D][data-run-action=edit]').click()`);
    await wait("!!$test('.director-message-dialog textarea:not([hidden])')");
    await js(`(()=>{
      $test('.director-message-dialog textarea').value='流程测试 D 修订\\n保留 @素材1 的构图';
      $test('.director-message-dialog form').requestSubmit();
    })()`);
    await wait(`(async()=>{
      const run=await testApi(stagedRunPath);
      return run.stages[1][0].prompt==='流程测试 D 修订\\n保留 @素材1 的构图'&&!$test('[data-run-action=resume]').disabled;
    })()`);
    await js("$test('[data-run-action=resume]').click()");
    await wait(`!!$test('[data-chat-job="'+stagedIds.D+'"] img') && $test('[data-generation-run] [role=status]')?.textContent.includes('等待确认下一阶段')`);
    await js(`(()=>{
      const dispatched=stagedAttempts.filter(body=>body.prompt.startsWith('流程测试'));
      if(dispatched.length!==4||!dispatched[3].prompt.includes('图1')||!stagedReads.includes('/api/outputs/'+stagedIds.B+'/0'))
        throw Error('Stage 2 did not use the edited prompt and the specific B result');
      $test('[data-run-action=resume]').click();
    })()`);
    await wait(`!!$test('[data-chat-job="'+stagedIds.E+'"] img') && $test('[data-generation-run] [role=status]')?.textContent.includes('已完成 5/5')`);
    await js(`(()=>{
      const dispatched=stagedAttempts.filter(body=>body.prompt.startsWith('流程测试'));
      if(dispatched.map(body=>body.request_id).join()!==Object.values(stagedIds).join()||
         dispatched.at(-1).model!=='z-image-turbo'||!stagedReads.includes('/api/outputs/'+stagedIds.D+'/0'))
        throw Error('Stage 3 used the wrong adapter or result, or repeated a job');
      window.fetch=stagedFetch;
    })()`);
    await js(`(()=>{
      $test('[data-canvas-chat-mode="dialogue"]').click();
      const history=$test('#generation-chat-history').getBoundingClientRect();
      const composer=$test('#canvas-dialogue-form').getBoundingClientRect();
      if(history.height<150||history.bottom>composer.top)throw Error('The desktop composer overlaps the transcript');
    })()`);
    if(process.env.DIRECTOR_CAPTURE_CANVAS_CHAT)writeFileSync(path.join(directory,'chat-desktop.png'),(await win.webContents.capturePage()).toPNG());
    win.setContentSize(430, 760);
    await wait("innerWidth===430");
    await js(`(()=>{
      const pane=$test('#generation-chat').getBoundingClientRect();
      const send=$test('#canvas-dialogue-send').getBoundingClientRect();
      if(pane.width!==innerWidth||send.right>pane.right||send.bottom>pane.bottom)throw Error('Narrow workspace clips the composer');
      const models=[...document.querySelectorAll('.canvas-preferred-model summary')].map(element=>element.getBoundingClientRect());
      if(models.length!==3||models.some(rect=>rect.width<50||rect.right>pane.right))throw Error('Narrow workspace clips the model selectors');
      const references=$test('#canvas-dialogue-documents');
      references.querySelector('summary').click();
      references.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
      if(references.open)throw Error('Escape did not close the reference picker');
    })()`);
    if(process.env.DIRECTOR_CAPTURE_CANVAS_CHAT){
      writeFileSync(path.join(directory,'chat-narrow.png'),(await win.webContents.capturePage()).toPNG());
      console.log('Screenshots:',directory);
    }
    win.destroy();
    console.log('Canvas dialogue: application AK, documents, linked packs, model routing, verbatim generation, ordered batch outputs, staged dependencies, persisted pause and prompt editing, and stage review verified.');
  } catch (error) {
    console.error(error);
    result = 1;
  } finally {
    if (backend.exitCode === null) {
      backend.stdin.end('shutdown\n');
      await new Promise(resolve => backend.once('exit', resolve));
    }
    app.exit(result);
  }
});
