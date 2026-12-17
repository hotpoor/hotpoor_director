// Run with node_modules/.bin/electron scripts/smoke-extra-models.cjs.
// Use a fresh test database, a loopback-only renderer, and provider fixtures.
const {app, BrowserWindow} = require('electron');
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const root = path.resolve(__dirname, '..');
const scratch = path.join(root, '.test-data');
fs.mkdirSync(scratch, {recursive: true});
const directory = fs.mkdtempSync(path.join(scratch, 'extra-models-'));
app.setPath('userData', path.join(directory, 'profile'));

// Keep the shared test server and add the new response shapes before it starts.
const fixtures = String.raw`
import base64, runpy, wave
from pathlib import Path
from unittest.mock import patch
from backend.__main__ import main
with patch('backend.__main__.main'):
    server = runpy.run_path('tests/inference_backend.py')
from backend import inference, vendor_images
png = Path('assets/icon.png').read_bytes()
encoded = base64.b64encode(png).decode()

async def reference(url, limit):
    assert url in ('https://fixtures.example/a.png', 'https://fixtures.example/b.png')
    return png

async def download(url, dest):
    if url == 'https://fixtures.example/stem.wav':
        with wave.open(str(dest), 'wb') as w:
            w.setparams((1, 2, 24000, 0, 'NONE', ''))
            w.writeframes(bytes(4800))
        return
    await server['fake_download'](url, dest)

async def mock(key, endpoint, data=None, **kwargs):
    assert key == server['fake_key']
    if endpoint == '/v1beta/models/gemini-nano-banana-3:generateContent':
        assert data['generationConfig']['imageConfig'] == dict(imageSize='4K', aspectRatio='3:2')
        parts = data['contents'][0]['parts']
        assert len(parts) == 3 and parts[-1]['text'] == 'combine'
        assert all(p['inlineData']['data'] == encoded for p in parts[:2])
        return dict(candidates=[dict(content=dict(parts=parts[:1]))])
    if endpoint == '/v1/images/edits':
        assert data['model'] == 'MiniMax-H3-Image-Highspeed'
        assert data['images'] == [dict(image_url='https://fixtures.example/a.png')]
        assert data['area'] == '2K' and data['aspect_ratio'] == '16:9' and data['n'] == 2
        return dict(data=[dict(b64_json=encoded)] * 2, output_format='png')
    if endpoint == '/v1/images/generations':
        assert data['model'] == 'gpt-image-2.6-flare' and data['quality'] == 'high'
        assert data['size'] == '1536x1024'
    if endpoint == '/motion-control/kling-3.0-cn':
        assert data['settings'] == dict(resolution='1080p', character_orientation='image')
        assert [c['type'] for c in data['contents']] == ['image', 'video']
        return dict(code=0, data=dict(id='native-video', status='submitted'))
    if endpoint == '/v2/h3_context_ir':
        assert data['model'] == 'MiniMax-H3' and data['content'][0]['text'] == 'rewrite'
        return dict(task_id='h3-ir')
    if endpoint == '/v2/query/video_generation/h3-ir':
        return dict(task=dict(id='h3-ir', status='succeeded', task_type='h3_context_ir',
                              content=dict(prompt='Enhanced shot'), usage=dict(total_tokens=12)))
    if endpoint == '/api/v3/contents/generations':
        assert data['model'] == 'doubao-seed-audio-1-5-261128'
        assert data['output_format'] == 'wav' and data['audio_config']['sample_rate'] == 24000
        assert data['content'] == [dict(type='text', text='gentle rain')]
        return dict(content=dict(audios=[dict(url='https://fixtures.example/stem.wav')]))
    return await server['fake_api'](key, endpoint, data, **kwargs)

vendor_images._read_reference = reference
inference.api = mock
inference.download = download
main()
`;

async function exercise() {
  const $ = selector => document.querySelector(selector);
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const wait = async (check, message) => {
    for (let n = 0; n < 200; n++) {
      if (await check()) return;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    throw Error(message + ' / ' + ($('#studio-message')?.textContent || ''));
  };
  async function api(url, body) {
    const response = await fetch(url, {
      method: body ? 'POST' : 'GET',
      headers: {'Content-Type': 'application/json', 'X-XSRFToken': decodeURIComponent(document.cookie.match(/_xsrf=([^;]+)/)[1])},
      body: body ? JSON.stringify(body) : undefined
    });
    const result = await response.json();
    assert(response.ok, url + ' ' + result.error);
    return result;
  }
  await wait(() => $('#login-panel h2')?.textContent === '创建第一个账号', 'setup');
  const local = {login: 'extra-models', password: 'extra-models-ui-password'};
  await api('/api/setup', local);
  await api('/api/login', local);
  await directorStudio.enter(await api('/api/me'));
  await api('/api/settings/service-inference', {name: 'Fixture', api_key: 'fake-ui-key-not-a-real-credential'});
  await directorStudio.refreshModels();
  $('#new-project').click();
  $('#project-form').elements.title.value = '扩展模型 UI 回归';
  $('#project-form').requestSubmit();
  await wait(() => !$('#editor').hidden, 'open project');
  const project = '/api/projects/' + directorStudio.currentProject().block_id;

  let id;
  const find = selector => $('#canvas-world [data-card="' + id + '"] ' + selector);
  function change(selector, value) {
    const field = find(selector);
    assert(field && !field.disabled, 'Missing or disabled ' + selector);
    field.value = value;
    assert(field.value === value, 'Missing option ' + value);
    for (const type of ['input', 'change']) field.dispatchEvent(new Event(type, {bubbles: true}));
  }
  const set = (key, value) => change('[data-field="' + key + '"]', value);
  const mode = name => find('[data-mode="' + name + '"]').click();
  async function card(type, model) {
    $('#add-' + type).click();
    id = directorStudio.currentProject().body.canvas.cards.at(-1).id;
    await wait(() => $('#save-status').textContent.startsWith('已自动保存'), 'save ' + type);
    find('[data-field=model]').focus();
    directorEditing.claim('card:' + id);
    await wait(() => directorEditing.locks()['card:' + id]?.client === directorEditing.client, 'lock ' + type);
    if (type !== 'audio') change('[data-model-source]', 'cloud');
    set('model', 'si:' + model);
  }
  async function generate(selector, count = 1) {
    const model = find('[data-field=model]').value;
    assert(find('.generate:enabled'), 'No generation button for ' + model);
    find('.generate').click();
    await wait(async () => {
      const error = find('.card-feedback.generation-error');
      if (error) throw Error(model + ': ' + error.textContent);
      const rows = (await api(project + '/history')).history.filter(r => r.body.card_id === id);
      assert(rows.length <= 1, 'Duplicate generation for ' + model);
      const body = rows[0]?.body;
      if (body?.status === 'failed') throw Error(model + ': ' + body.error);
      if (body?.status !== 'completed') return false;
      assert(body.model === model && body.outputs.length === count, 'Wrong result for ' + model);
      return !!find('.result-stage ' + selector);
    }, 'Complete ' + model);
  }

  await card('image', 'gemini-nano-banana-3');
  mode('reference');
  set('prompt', 'combine');
  set('size', '4K');
  set('ratio', '3:2');
  set('image_urls', 'https://fixtures.example/a.png\nhttps://fixtures.example/b.png');
  await generate('img');
  await card('image', 'MiniMax-H3-Image-Highspeed');
  mode('image');
  set('prompt', 'edit');
  set('image_urls', 'https://fixtures.example/a.png');
  set('ratio', '16:9');
  set('size', '2K');
  set('n', '2');
  await generate('img', 2);
  await card('image', 'gpt-image-2.6-flare');
  set('prompt', 'a bird');
  set('quality', 'high');
  set('size', '1536x1024');
  await generate('img');
  await card('video', 'kling-motion-control-3.0-cn');
  assert(!find('[data-field=duration]') && !find('[data-field=ratio]'), 'Motion control exposes fixed duration or ratio');
  set('character_orientation', 'image');
  set('resolution', '1080p');
  set('image_urls', 'https://fixtures.example/a.png');
  set('video_urls', 'https://fixtures.example/action.mp4');
  await generate('video');
  await card('video', 'minimax-h3-context-ir');
  set('prompt', 'rewrite');
  await generate('textarea', 0);
  assert(find('.result-stage textarea').value === 'Enhanced shot', 'Missing Context IR prompt');
  await card('audio', 'doubao-seed-audio-1-5-261128');
  mode('series');
  assert(find('[data-field=target_language]') && find('[data-field=video_urls]'), 'Missing dubbing settings');
  mode('edit');
  assert(find('[data-field=audio_urls]') && !find('[data-field=video_urls]'), 'Wrong separation inputs');
  mode('text');
  set('prompt', 'gentle rain');
  set('output_format', 'wav');
  set('sample_rate', '24000');
  await generate('audio');
  const player = find('.result-stage audio');
  player.load();
  await wait(() => player.readyState >= 1, 'Load saved waveform');
  await directorStudio.save();
  const saved = await api(project);
  assert(saved.body.canvas.cards.some(c => c.id === id && c.type === 'audio'), 'Audio card missing from saved project');
}

app.whenReady().then(async () => {
  const python = path.join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
  const child = spawn(python, ['-c', fixtures, 'serve', '--port', '0', '--desktop', '--dev'], {
    cwd: root, env: {...process.env, DIRECTOR_DATA_DIR: directory, DIRECTOR_BOOTSTRAP_TOKEN: 'extra-models-bootstrap'},
    stdio: ['pipe', 'pipe', 'inherit']
  });
  let win, failed = false;
  try {
    const port = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('Backend timeout')), 60000);
      readline.createInterface({input: child.stdout}).on('line', line => {
        if (line.startsWith('{') && JSON.parse(line).event === 'ready') {
          clearTimeout(timer);
          resolve(JSON.parse(line).port);
        }
      });
      child.once('error', reject);
      child.once('exit', () => { clearTimeout(timer); reject(Error('Backend exited')); });
    });
    const origin = 'http://127.0.0.1:' + port;
    win = new BrowserWindow({show: false, width: 1280, height: 800, webPreferences: {sandbox: true, backgroundThrottling: false}});
    const session = win.webContents.session;
    session.webRequest.onBeforeRequest(({url}, done) => {
      const remote = /^(https?|wss?):/.test(url) && !url.startsWith(origin + '/') && !url.startsWith('ws://127.0.0.1:' + port + '/');
      done({cancel: remote});
    });
    await session.cookies.set({url: origin, name: 'director_bootstrap', value: 'extra-models-bootstrap', httpOnly: true, path: '/', sameSite: 'strict'});
    await win.loadURL(origin);
    await win.webContents.executeJavaScript('(' + exercise.toString() + ')()', true);
    console.log('Verified Gemini, MiniMax H3 Image, GPT Image 2.6, Kling Motion Control, Context IR and Seed Audio.');
  } catch (error) {
    failed = true;
    console.error(error);
  } finally {
    if (child.pid && child.exitCode === null && child.signalCode === null) {
      child.stdin.end('shutdown\n');
      await new Promise(resolve => child.once('exit', resolve));
    }
    win?.destroy();
    app.exit(failed ? 1 : 0);
  }
});
