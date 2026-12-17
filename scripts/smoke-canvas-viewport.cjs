// Run with node_modules/.bin/electron scripts/smoke-canvas-viewport.cjs.
// Load the real editor from disk, with a temporary profile and no API calls.
const {app, BrowserWindow} = require('electron');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {pathToFileURL} = require('node:url');

const web = path.resolve(__dirname, '../backend/web');
const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'director-viewport-'));
app.setPath('userData', temp);
const fixture = path.join(temp, 'canvas.html');
const html = fs.readFileSync(path.join(web, 'index.html'), 'utf8')
  .replace(/<script src="\/static\/(?!canvas-dialogue\.js|canvas-viewport\.js|studio\.js|timeline\.js|sync\.js)[^"]+"><\/script>/g, '')
  .replaceAll('/static/', pathToFileURL(web + path.sep).href);
fs.writeFileSync(fixture, html);

async function run() {
  const win = new BrowserWindow({show:false, frame:false, enableLargerThanScreen:true,
    webPreferences:{sandbox:true, backgroundThrottling:false}});
  const js = code => win.webContents.executeJavaScript(code, true);
  const errors = [];
  win.webContents.on('console-message', data => {
    if (data.level === 'error') errors.push(data.message);
  });
  async function open() {
    await win.loadFile(fixture);
    await js("window.$ = s => document.querySelector(s); document.body.classList.add('studio-active');" +
      "$('#studio').hidden = $('#editor').hidden = false; $('#dashboard').hidden = true;" +
      "$('#project-title').textContent='窗口测试'; $('#studio-account').textContent='账户';" +
      "window.mock = (obj, props) => Object.entries(props).forEach(([k, value]) => " +
      "Object.defineProperty(obj, k, {value, configurable:true}));" +
      "mock(window, {screenY:100}); mock(screen, {availTop:0, availHeight:1200, height:1240});" +
      "window.dispatchEvent(new Event('resize'));");
    assert(await js("!!$('#toggle-timeline') && !!$('#move-canvas-tools') && !!window.directorStudio"), errors.join('\n'));
  }
  async function check(width, height, covered, top=false) {
    const stats = await js('(' + function measure() {
      const footer=$('.canvas-bottom'), rect=footer.getBoundingClientRect();
      const canvas=$('#canvas').getBoundingClientRect();
      const blocked=[];
      for(const b of footer.querySelectorAll('button,select')) {
        b.scrollIntoView({block:'nearest'});
        const r=b.getBoundingClientRect();
        if(r.left<0 || r.right>innerWidth || r.top<rect.top-1 || r.bottom>rect.bottom+1 ||
           !b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))) blocked.push(b.id || b.textContent);
      }
      footer.scrollTop=0;
      return {width:innerWidth, height:innerHeight, covered:Math.round(innerHeight-Math.max(canvas.bottom,rect.bottom)),
        top:rect.bottom<=canvas.top, canvas:canvas.height, footer:rect.height,
        overflow:footer.scrollWidth-footer.clientWidth, blocked};
    } + ')()');
    console.log(JSON.stringify(stats));
    assert.equal(stats.width, width);
    assert.equal(stats.height, height);
    assert.equal(stats.covered, covered);
    assert.equal(stats.top, top);
    assert.equal(stats.overflow, 0);
    assert.deepEqual(stats.blocked, []);
    assert(stats.canvas>50);
  }
  async function toggle() {
    assert(await js("$('#project-menu-button').click(); !!$('#project-menu:popover-open #move-canvas-tools')"));
    assert(await js("$('#move-canvas-tools').click(); !$('#project-menu:popover-open')"));
  }
  await open();
  for (const [w,h] of [[1440,900],[1366,640],[1024,556],[800,380],[640,480],[390,676],[320,480],[320,320]]) {
    win.setContentSize(w,h);
    await js('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))');
    await check(w,h,0);
  }
  win.setContentSize(1200,620);
  await js('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))');
  await js("mock(window,{outerHeight:720,outerWidth:1200,screenY:118}); mock(screen,{availTop:32,availHeight:768,height:838});" +
    "window.dispatchEvent(new Event('focus'));");
  await check(1200,620,38);
  await js("$('#timeline-workspace').hidden=false; $('#timeline-workspace').style.height='600px'");
  assert(await js("$('.canvas-bottom').getBoundingClientRect().bottom <= 582"));
  await js("$('#timeline-workspace').hidden=true; mock(window,{outerWidth:1500}); window.dispatchEvent(new Event('resize'))");
  await check(1200,620,31);
  await js("mock(screen,{availTop:0,height:768}); window.dispatchEvent(new Event('resize'))");
  await check(1200,620,0);
  await js("mock(screen,{availTop:32,height:838}); mock(window,{outerWidth:1200,screenY:88}); document.documentElement.dispatchEvent(new Event('pointerenter'))");
  await check(1200,620,0);
  // A delayed OS bounds update may arrive without another resize event.
  await js("window.dispatchEvent(new Event('resize')); mock(window,{screenY:118}); new Promise(resolve=>setTimeout(resolve,250))");
  await check(1200,620,38);
  await js("mock(window,{screenY:88})");
  await js("mock(visualViewport,{height:448,offsetTop:18,scale:1}); visualViewport.dispatchEvent(new Event('resize'))");
  await check(1200,620,154);
  await js("mock(visualViewport,{scale:2}); visualViewport.dispatchEvent(new Event('scroll'))");
  await check(1200,620,0);
  await js("window.fit=$('#fit-cards')");
  await toggle();
  await check(1200,620,0,true);
  assert(await js("window.fit === $('#fit-cards') && document.querySelectorAll('#fit-cards').length===1"));
  await open();
  await check(1200,620,0,true);
  await toggle();
  await check(1200,620,0);
  assert.deepEqual(errors, []);
  win.destroy();
  console.log('PASS: canvas work area, zoom, viewport, narrow windows, timeline and toolbar position.');
}

app.whenReady().then(run).then(()=>app.exit(0),error=>{console.error(error);app.exit(1);});
app.on('quit',()=>fs.rmSync(temp,{recursive:true,force:true,maxRetries:3}));
