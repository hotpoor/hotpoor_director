// Isolated Chromium and DB. The backend validates the request before the simulated provider runs.
const assert = require('node:assert/strict');
const {app, BrowserWindow} = require('electron');
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const {setTimeout: delay} = require('node:timers/promises');

const root = path.resolve(__dirname, '..');
const testData = path.join(root, '.test-data');
fs.mkdirSync(testData, {recursive:true});
const directory = fs.mkdtempSync(path.join(testData, 'generation-errors-'));
app.setPath('userData', path.join(directory, 'profile'));

app.whenReady().then(async () => {
  const backend = spawn(path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python'),
    ['tests/inference_backend.py', 'serve', '--port', '0', '--desktop'],
    {cwd:root, stdio:['pipe','pipe','inherit'], env:{...process.env, DIRECTOR_DATA_DIR:directory,
      DIRECTOR_BOOTSTRAP_TOKEN:'generation-errors-fixture'}});
  let status = 0;
  try {
    const port = await new Promise((resolve, reject) => {
      const lines = readline.createInterface({input:backend.stdout});
      const timer = setTimeout(() => reject(Error('Backend ready timeout')), 60000);
      lines.on('line', line => {
        let entry;
        try { entry = JSON.parse(line); } catch { return; }
        if (entry.event === 'ready') {
          clearTimeout(timer);
          resolve(entry.port);
        }
      });
      backend.once('exit', () => {clearTimeout(timer); reject(Error('Backend exited'));});
      backend.once('error', error => {clearTimeout(timer); reject(error);});
    });
    const origin = 'http://127.0.0.1:' + port;
    const window = new BrowserWindow({width:1180,height:860,show:false,
      webPreferences:{contextIsolation:true,sandbox:true,backgroundThrottling:false}});
    await window.webContents.session.cookies.set({url:origin,name:'director_bootstrap',
      value:'generation-errors-fixture',httpOnly:true,path:'/',sameSite:'strict'});
    window.webContents.session.webRequest.onBeforeRequest({urls:['https://fixture.example/*']},
      (_event, reply) => reply({cancel:true}));
    await window.loadURL(origin);
    const js = code => window.webContents.executeJavaScript(code,true);
    const wait = async code => {
      for (let i=0; i<175; i++) {
        if (await js(code)) return;
        await delay(100);
      }
      throw Error('Timed out: '+code);
    };
    await js(`(async()=>{
      const api=async(url,body)=>{
        const r=await fetch(url,{method:body===undefined?'GET':'POST',
          headers:{'Content-Type':'application/json','X-XSRFToken':decodeURIComponent(document.cookie.split('; ').find(x=>x.startsWith('_xsrf=')).slice(6))},
          body:body===undefined?undefined:JSON.stringify(body)});
        const payload=await r.json();
        if(!r.ok)throw Error(payload.error||'Request failed');
        return payload;
      };
      const account={login:'error-fixture',password:'generation-test-password-123'};
      await api('/api/setup',account);await api('/api/login',account);
      await directorStudio.enter(await api('/api/me'));
      const keys=await api('/api/settings/service-inference',{name:'Fixture key',api_key:'fake-ui-key-not-a-real-credential'});
      await directorStudio.refreshModels();
      const id=crypto.randomUUID().replaceAll('-',''),model='si:dola-seedream-5-0-pro-260628';
      const card={id,type:'image',mode:'edit',x:30,y:30,w:600,h:680,model,model_source:'cloud',
        credential_id:keys.active_key_id,drafts:{edit:{model,prompt:'Edit this still life',image_urls:''}}};
      const project=await api('/api/projects',{title:'Generation feedback',canvas:{viewport:{x:0,y:0,zoom:1},cards:[card]}});
      await directorStudio.openProject(project.block_id);
      const fetchResponse=window.fetch;
      let first=true;
      window.fetch=async(url,options)=>{
        const response=await fetchResponse(url,options);
        if(first&&String(url).endsWith('/generate')){
          first=false;
          window.generationRejectionStatus=response.status;
          await new Promise(resolve=>{window.releaseGenerationResponse=resolve;});
        }
        return response;
      };
      window.clickGenerate=async()=>{
        const button=document.querySelector('.generate');
        button.focus();
        if(!await directorEditing.claim('card:'+button.closest('[data-card]').dataset.card))throw Error('Could not edit generation card');
        button.click();
      };
      window.firstFeedback=document.querySelector('.card-feedback');
    })()`);
    await wait("!!document.querySelector('[data-field=image_urls]') && document.querySelector('#live-status').textContent==='协作已连接'");
    await js('window.clickGenerate()');
    await wait("typeof window.releaseGenerationResponse==='function'");
    assert.equal(await js('window.generationRejectionStatus'),400);
    await js('directorStudio.refreshModels()');
    assert(await js("!firstFeedback.isConnected && document.querySelector('.generate').disabled && document.querySelector('.card-feedback').textContent==='保存并提交…'"));
    await js('releaseGenerationResponse()');
    await wait("document.querySelector('.director-message-dialog[open] #director-message-body')?.textContent==='请填写至少一张公网参考图片 URL'");
    assert(await js("document.querySelector('.card-feedback.generation-error').textContent==='请填写至少一张公网参考图片 URL' && !document.querySelector('.generate').disabled"));
    await js("document.querySelector('.director-message-dialog[open] [data-accept]').click()");
    await wait("!document.querySelector('.director-message-dialog[open]')");
    await js('directorStudio.refreshModels()');
    assert(await js("document.querySelector('.card-feedback.generation-error').textContent==='请填写至少一张公网参考图片 URL'"));
    await js(`(async()=>{
      const input=document.querySelector('[data-field=image_urls]');
      input.focus();
      if(!await directorEditing.claim('card:'+input.closest('[data-card]').dataset.card))throw Error('Could not edit reference image');
      input.value='https://fixture.example/reference.png';
      input.dispatchEvent(new Event('input',{bubbles:true}));
      await window.clickGenerate();
    })()`);
    await wait("document.querySelector('.card-feedback').textContent.includes('提交到云端') && !document.querySelector('.card-feedback').classList.contains('generation-error')");
    assert(await js("!document.querySelector('.director-message-dialog[open]')"));
    window.destroy();
    console.log('PASS: real missing URL 400 is shown in a dialog and on a re-rendered card; corrected retry clears the error.');
  } catch (error) {
    console.error(error);
    status = 1;
  } finally {
    if (backend.exitCode === null && backend.pid) {
      const closed = new Promise(resolve => backend.once('exit', resolve));
      backend.stdin.end('shutdown\n');
      await closed;
    }
    app.exit(status);
  }
});
