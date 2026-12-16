"""Standalone mocked backend for UI smoke tests; never loaded by the application."""
import asyncio
import base64
import json
import os
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from backend.config import load_config
from backend import inference, management
from backend.__main__ import main

config=load_config()
# Each smoke invocation owns an isolated database port and data directory.
if not (config['data_dir']/'postgres').exists():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));config['postgres']['port']=sock.getsockname()[1]
    (config['data_dir']/'config.json').write_text(json.dumps({k:v for k,v in config.items() if k not in ('data_dir','pg_bin')}))

fake_key='fake-ui-key-not-a-real-credential'
calls={}
def canvas_question(message):
    content = message['content']
    text = content[0]['text'] if isinstance(content, list) else content
    return text.rsplit('【素材清单结束】\n\n', 1)[-1]


async def fake_api(key,path,data=None,*,wan_allowlist=False):
    if path.startswith('/manage/'):
        if key not in ('sk-mgmt-v1-ui-main-management-key', 'sk-mgmt-v1-ui-other-management-key'):
            raise inference.ProviderError('管理 AK 无效',401)
        if path=='/manage/whoami':return {'organizationId':'org-main' if 'main' in key else 'org-other'}
        if path.startswith('/manage/cost/summary?'):return {'totalCostUsd':1.25,'unpricedCount':0,'from':'2026-09-01','to':'2026-09-17'}
        if path.startswith('/manage/cost/breakdown?'):return {'breakdown':[{'model':'video-fixture','totalCostUsd':1.25}]}
        if path.startswith('/manage/cost/by-key?'):return {'rows':[{'apiKeyId':'generator-fixture','totalCostUsd':1.25}],'approximate':True}
        raise AssertionError('Unexpected management mock route')
    if key not in (fake_key,'second-ui-key-not-real'):raise inference.ProviderError('API Key 无效',401)
    if path=='/v1/models':
        language = 'fixture-canvas-chat' if key == 'second-ui-key-not-real' else 'gpt-6-fixture-canvas'
        return {'data':[{'id': language, 'type': 'llm', 'context_length': 8192},
                        *[{'id':m['remote_model'],'type':m['type']} for m in inference.BY_ID.values() if key==fake_key or m['type']=='video']]}
    if path == '/v1/responses' and canvas_question(data['input'][-1]).startswith('用 gpt-6-fixture-canvas'):
        assert key == fake_key and data['model'] == 'gpt-6-fixture-canvas' and 'tools' not in data
        return {'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant',
                'content': [{'type': 'output_text', 'text': '已使用指定的 LLM'}]}]}
    if path == '/v1/responses' and canvas_question(data['input'][-1]).startswith('按 01–08 的顺序直接生成八张独立的'):
        assert key == fake_key
        function = data['tools'][0]
        assert function['name'] == 'generate_media' and 'prompts' in function['parameters']['required']
        arguments = {'model': 'preferred_image', 'references': [], 'prompts': [
            f'批量测试 {index:02d} · 独立 2:3 竖版角色卡' for index in range(1, 9)]}
        return {'status': 'completed', 'output': [
            {'type': 'function_call', 'name': 'generate_media', 'arguments': json.dumps(arguments)}]}
    if path == '/v1/responses' and canvas_question(data['input'][-1]).startswith('先同时生成三张流程测试图'):
        assert key == fake_key
        tool = next(tool for tool in data['tools'] if tool['name'] == 'generate_media_stages')
        assert tool['parameters']['properties']['stages']['items']['type'] == 'array'
        def task(task_id, refs):
            return {'id': task_id, 'model': 'preferred_image', 'prompt': f'流程测试 {task_id}', 'references': refs}
        arguments = {'stages': [[task(name, []) for name in ('A', 'B', 'C')],
                     [task('D', ['B:0'])], [{**task('E', ['D:0']), 'model': 'z-image-turbo'}]], 'pause_between_stages': True}
        return {'status': 'completed', 'output': [
            {'type': 'function_call', 'name': tool['name'], 'arguments': json.dumps(arguments)}]}
    if path == '/v1/responses' and canvas_question(data['input'][-1]) == '对照两张画布图片，告诉我分别是什么':
        content = data['input'][-1]['content']
        assert key == fake_key and not data.get('tools')
        assert all(name in content[0]['text'] for name in ('角色A.png', '场景B.png'))
        assert [part['type'] for part in content] == ['input_text', 'input_text', 'input_image', 'input_text', 'input_image']
        assert 'R1 · 场景B.png' in content[1]['text'] and 'R2 · 角色A.png' in content[3]['text']
        assert all(content[index]['image_url'].startswith('data:image/jpeg;base64,') for index in (2, 4))
        return {'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant',
                'content': [{'type': 'output_text', 'text': '已对照场景 B 和角色 A'}]}]}
    if path == '/v1/responses' and canvas_question(data['input'][-1]).startswith('参考场景B.png和角色A.png生成'):
        text = data['input'][-1]['content']
        rows = [json.loads(line) for line in text.splitlines() if line.startswith('["R')]
        materials = {row[2]: row[0] for row in rows}
        references = [materials['场景B.png'], materials['角色A.png']]
        tool = data['tools'][0]
        assert tool['name'] == 'generate_media' and '50 项' in tool['description']
        assert all(ref in tool['parameters']['properties']['references']['items']['enum'] for ref in references)
        arguments = {'model': 'preferred_video', 'prompts': ['用 @素材1 的场景和 @素材2 的角色'], 'references': references}
        return {'status': 'completed', 'output': [
            {'type': 'function_call', 'name': 'generate_media', 'arguments': json.dumps(arguments)}]}
    if path == '/v1/chat/completions':
        assert key == 'second-ui-key-not-real' and data['model'] == 'fixture-canvas-chat'
        messages = data['messages']
        question = canvas_question(messages[-1])
        if question.startswith(('帮我用 Seedream 5.5 EP', '生成一张兔子测试图', '生成一段兔子测试视频',
                                '帮我用 dreamina-seedance-2-0-260128-max')):
            function = data['tools'][0]['function']
            assert {tool['function']['name'] for tool in data['tools']} == {'generate_media', 'generate_media_stages'}
            options = function['parameters']['properties']['model']['enum']
            references = []
            if question.startswith('帮我用 Seedream 5.5 EP'):
                model = 'si:dola-seedream-5-5-261028-ep'
                assert options == [model]
                references = ['latest_image']
            elif question.startswith('帮我用 dreamina-'):
                model = 'si:dreamina-seedance-2-0-260128-max'
                assert options == [model]
            else:
                assert options == ['preferred_image', 'preferred_video']
                model = 'preferred_video' if '视频' in question else 'preferred_image'
            arguments = {'model': model, 'prompts': [question if not references else '不要采用模型改写的提示词'],
                         'references': references}
            return {'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [
                {'type': 'function', 'function': {'name': 'generate_media', 'arguments': json.dumps(arguments)}}]}}]}
        assert 'tools' not in data
        if messages[-1]['content'].endswith('读取项目资料'):
            assert '资料正文改版' in messages[-1]['content']
            return {'choices': [{'message': {'content': '**使用了文档**\n\n<img src="https://example.invalid/pixel">'}}]}
        assert '资料正文改版' not in json.dumps(messages, ensure_ascii=False)
        assert len(messages) == 3
        return {'choices': [{'message': {'content': '  继续生成\n保留原始换行  '}}]}
    if data is None and path.startswith('/v2/video/tasks?'):return {'tasks':[]}
    if path=='/v1/images/generations':
        if data['prompt'] in ('流程测试 A', '流程测试 B', '流程测试 C'):
            await asyncio.sleep(3)
        if data['prompt'].startswith('流程测试 D'):
            assert data['image'] == ['https://fixture.example/workflow-reference.png']
        if data.get('prompt') == '  直接生成\n原始提示词  ':
            await asyncio.sleep(2)
        if data.get('model') == 'dola-seedream-5-5-261028-ep' and data.get('prompt', '').strip().startswith('保持上一张的构图'):
            assert key == fake_key and data['prompt'] == '  保持上一张的构图，换成白兔睡衣。  '
            assert data['image'] == ['https://fixture.example/dialogue-latest-image.png']
        return {'data':[{'b64_json':base64.b64encode((Path(__file__).resolve().parent.parent/'assets/icon.png').read_bytes()).decode(),'output_format':'png'}]*data.get('sequential_image_generation_options',{}).get('max_images',1), 'usage':{'generated_images':1,'total_tokens':16}}
    if path=='/omni-video/kling-4.0-cn' and data is not None:
        if key!='second-ui-key-not-real':
            raise inference.ProviderError('Kling fixture received the wrong AK')
        if data['contents'][1]['type']!='feature_video':
            raise inference.ProviderError('Kling fixture did not receive the reference video')
        if not data.get('options',{}).get('external_task_id') or data['settings'].get('dynamic_range')!='hdr':
            raise inference.ProviderError('Kling fixture did not receive the task ID and HDR settings')
        return {'code':0,'data':{'id':'native-video','status':'submitted'}}
    if path == '/v1/images/edits' and data.get('model') == 'grok-imagine-image-2.0':
        assert data['resolution'] == '1.5k' and data['quality'] == 'medium' and data['aspect_ratio'] == '3:2'
        assert data['images'] == [{'type':'image_url','url':f'https://cdn.example/{letter}.png'} for letter in ('a','b')]
        return {'data':[{'b64_json':base64.b64encode((Path(__file__).resolve().parents[1]/'assets/icon.png').read_bytes()).decode()}]}
    if path == inference.aliyun_video.SUBMIT_PATH:
        expected = {
            'model':'happywan-prime',
            'input':{'prompt':'向后延长原镜头', 'media':[{'type':'reference_video', 'url':'https://cdn.example/source.mp4'}]},
            'parameters':dict(resolution='720P', ratio='adaptive', reference_task_type='extend', duration=12, audio=True),
        }
        if data != expected:
            raise inference.ProviderError(f'Unexpected Aliyun smoke-test payload: {data!r}')
        return {'output':{'task_id':'aliyun-video-task', 'task_status':'PENDING'}}
    if path == inference.aliyun_video.TASK_PATH + 'aliyun-video-task':
        assert data is None
        return {'output':{'task_id':'aliyun-video-task', 'task_status':'SUCCEEDED',
                          'video_url':'https://fixture.example/video.mp4'},
                'usage':{'output_video_duration':12}}
    if path=='/tasks?task_ids=native-video' and data is None:
        return {'code':0,'data':[{'id':'native-video','status':'succeeded',
                                 'outputs':[{'type':'video','url':'https://fixture.example/video.mp4'}],
                                 'usage':{'output_duration':'10'}}]}
    if data is not None and path.endswith('/video/generate'):
        if data['content'][0].get('text') == 'Wan3 开白验证':
            assert path == '/v1/video/generate' and data['model'] in ('wan3.0-video', 'wan3.0-video-prime')
            assert wan_allowlist and 'wan_allowlist' not in data
        if path == '/v2/video/generate' and data.get('draft') is True:
            assert key == fake_key and data['model'] == 'dreamina-seedance-2-5-260628-max' and data['resolution'] == '480p'
            expired = data['content'][0]['text'] == '已过期的样片'
            remote_id = 'mvt-expired-draft' if expired else 'mvt-current-draft'
            return {'task': {'id': remote_id, 'status': 'pending', 'created_at': int(time.time()) - (15 * 86400 if expired else 0)}}
        if path == '/v2/video/generate' and data['content'][0]['type'] == 'draft_task':
            assert key == fake_key and data == {'model': 'dreamina-seedance-2-5-260628-max', 'resolution': '4k',
                                               'content': [{'type': 'draft_task', 'draft_task': {'id': 'mvt-current-draft'}}]}
            return {'task': {'id': 'mvt-final-from-draft', 'status': 'pending'}}
        remote_id='mvt-'+str(len(calls)+1);calls[remote_id]=0
        return {'task':{'id':remote_id,'status':'pending'}}
    if data is None and '/video/tasks/' in path:
        remote_id=path.rsplit('/',1)[1];calls[remote_id]=calls.get(remote_id,0)+1
        if calls[remote_id]<2:return {'task':{'id':remote_id,'status':'processing'}}
        return {'task':{'id':remote_id,'status':'completed','outputs':['https://fixture.example/video.mp4'],'usage':{'total_tokens':32}}}
    raise AssertionError('Unexpected mock route')

async def fake_download(url,path):
    import av
    with av.open(str(path),'w') as container:
        stream=container.add_stream('libx264',rate=24);stream.width=64;stream.height=64;stream.pix_fmt='yuv420p'
        for _ in range(12):
            frame=av.VideoFrame(64,64,'yuv420p')
            for plane in frame.planes:plane.update(bytes([90])*plane.buffer_size)
            for packet in stream.encode(frame):container.mux(packet)
        for packet in stream.encode():container.mux(packet)

async def fake_download_memory(url, progress=None):
    import tempfile
    with tempfile.TemporaryDirectory(dir=config['data_dir']) as directory:
        path=Path(directory)/'fixture.mp4'
        await fake_download(url,path)
        raw=path.read_bytes()
        if progress: await progress(len(raw))
        return raw

# Exercise real cloud-save signing, persistence, and progress without external uploads.
from backend import sync
class FakeStorageClient:
    async def fetch(self, request, **kwargs):
        from types import SimpleNamespace
        async def write(chunk): pass
        if request.body_producer: await request.body_producer(write)
        return SimpleNamespace(code=200)
sync.AsyncHTTPClient=FakeStorageClient
inference.download_memory=fake_download_memory
inference.api=fake_api
management.api=fake_api
inference.download=fake_download
inference.InferenceManager.poll_intervals = dict.fromkeys(inference.InferenceManager.poll_intervals, .05)
inference.VIDEO_CDN_WAIT_SECONDS = .1
# Cloud-storage smoke tests exercise real signing; external object services are simulated.
from backend import cloud_storage
from types import SimpleNamespace
cloud_storage.qiniu_manager=lambda profile:SimpleNamespace(stat=lambda *args:(None,SimpleNamespace(status_code=612)),fetch=lambda *args:(None,SimpleNamespace(status_code=599)))
cloud_storage.probe=lambda profile:None
cloud_storage.verify_object=lambda *args:None
async def fake_public(*args):pass
cloud_storage.verify_public=fake_public
async def fake_read_cloud_image(body):return (Path(__file__).resolve().parent.parent/'assets/icon.png').read_bytes()
cloud_storage.read_cloud_image=fake_read_cloud_image
if os.environ.get('DIRECTOR_TEST_STAGED_COMFY') == '1':
    from urllib.parse import urlsplit
    from backend import generation
    from backend.progress import ProgressTracker

    local_results = {}
    async def fake_comfy(url, path, data=None):
        if path == '/system_stats':
            return {}
        if path == '/queue':
            return {'queue_running': [], 'queue_pending': []}
        if path == '/director/queue-capabilities':
            return {'reorder': False}
        if path == '/prompt':
            graph = data['prompt']
            assert graph['4']['inputs']['text'] == '流程测试 E'
            assert graph['11']['inputs']['image'] == 'workflow-reference.png'
            job_id = graph['10']['inputs']['filename_prefix'].split('/')[-1]
            local_results[job_id] = {'status': {'completed': True}, 'outputs': {
                '10': {'images': [{'filename': job_id + '.png', 'subfolder': 'director', 'type': 'output'}]}}}
            return {'prompt_id': job_id}
        if path.startswith('/history/'):
            prompt_id = path.rsplit('/', 1)[1]
            return {prompt_id: local_results[prompt_id]}
        raise AssertionError('Unexpected ComfyUI mock route: ' + path)

    class FakeComfyClient:
        async def fetch(self, request):
            path = urlsplit(request.url).path
            if path == '/upload/image':
                assert b'\x89PNG' in request.body
                return SimpleNamespace(body=b'{"name":"workflow-reference.png"}')
            if path == '/view':
                return SimpleNamespace(code=200, headers={'Content-Type': 'image/png'}, body=(Path(__file__).resolve().parent.parent/'assets/icon.png').read_bytes())
            raise AssertionError('Unexpected ComfyUI file route: ' + path)

    async def skip_progress(self, owner):
        pass

    generation.comfy_at = fake_comfy
    generation.AsyncHTTPClient = FakeComfyClient
    ProgressTracker.ensure = skip_progress
main()
