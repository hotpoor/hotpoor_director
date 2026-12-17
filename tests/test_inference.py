import asyncio
import base64
import copy
import json
from contextlib import asynccontextmanager
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from tornado.httpclient import HTTPClientError
from tornado.web import HTTPError

from backend import aliyun_video, vendor_images
from backend.inference import (BY_ID, InferenceManager, InferenceSettingsHandler, InferenceTestHandler,
    DRAFT_TTL_CHANGE_MS, ProviderError, api, discover_models, draft_expiration, load_key, payload_for,
    public_url, reported_draft_expiration, save_key, serve_output, submit)
from backend.generation import CancelGenerationHandler, OutputHandler
from backend.kling_native import submit_path

IMAGE='si:dola-seedream-5-0-pro-260628'
VIDEO='si:dreamina-seedance-2-0-260128-max'
SEEDANCE_DRAFT='si:dreamina-seedance-2-5-260628-max'
KEY='fake-test-key-only'
PNG=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jV3sAAAAASUVORK5CYII=')


def test_h3_voice_reference_is_forwarded_with_complete_fifteen_second_request():
    payload=payload_for(BY_ID['si:minimax-h3'],'reference',dict(
        prompt='<Audio 1> is the voice timbre reference for the woman in <Picture 1>.',
        image_urls='https://a.example/person.jpg',audio_urls='https://a.example/voice.mp3',
        duration=15,resolution='768P',ratio='16:9'))
    assert payload['duration']==15 and payload['model']=='minimax-h3'
    assert payload['content'][2]=={'type':'audio_url','audio_url':{'url':'https://a.example/voice.mp3'},'role':'reference_audio'}
    assert 'generate_audio' not in payload  # v1 provider uses native audio, no v2 toggle.


@pytest.mark.parametrize('mode,fields',[
    ('reference',{'audio_urls':'https://a.example/voice.mp3'}),
    ('reference',{'image_urls':'\n'.join(['https://a.example/i.jpg']*10)}),
    ('reference',{'image_urls':'https://a.example/i.jpg','audio_urls':'\n'.join(['https://a.example/a.wav']*4)}),
    ('reference',{'image_urls':'\n'.join(['https://a.example/i.jpg']*9),'video_urls':'\n'.join(['https://a.example/v.mp4']*3),'audio_urls':'https://a.example/a.wav'}),
    ('image',{'image_urls':'https://a.example/i.jpg','audio_urls':'https://a.example/a.wav'}),
    ('text',{'audio_urls':'https://a.example/a.wav'}),
])
def test_h3_invalid_or_silently_ignored_audio_is_rejected(mode,fields):
    with pytest.raises(ValueError):payload_for(BY_ID['si:minimax-h3'],mode,dict(prompt='presenter',**fields))


def test_h3_video_and_audio_reference_without_image_is_allowed():
    payload=payload_for(BY_ID['si:minimax-h3'],'reference',dict(prompt='presenter',
        video_urls='https://a.example/v.mp4',audio_urls='https://a.example/a.wav'))
    assert [c.get('role') for c in payload['content']]==[None,'reference_video','reference_audio']


@pytest.mark.parametrize('model',list(BY_ID.values()),ids=list(BY_ID))
def test_all_documented_models_send_remote_ids_without_local_sampler_parameters(model):
    if model.get('native_api') == 'aliyun-video':
        mode = model['modes'][0]
        media = {
            'text': {},
            'image': {'first_frame':'https://cdn.example.com/frame.png'},
            'reference': {'image_urls':'https://cdn.example.com/ref.png'},
            'edit': {'video_urls':'https://cdn.example.com/source.mp4'},
        }
        payload = payload_for(model, mode, dict(prompt='a film scene', duration=5, **media[mode]))
        assert payload['model'] == model['remote_model']
        assert payload['input']['prompt'] == 'a film scene'
        assert payload['parameters']['resolution'] == '720P'
        assert not {'seed','steps','width','height','denoise'} & payload['parameters'].keys()
        return
    if model.get('kling_motion'):
        payload = payload_for(model, 'reference', {'image_urls':'https://cdn.example.com/i.jpg',
                                                   'video_urls':'https://cdn.example.com/v.mp4'})
        assert submit_path(model, 'reference') == '/motion-control/' + model['remote_model'].replace('motion-control-', '')
        assert [part['type'] for part in payload['contents']] == ['image', 'video']
        return
    if model.get('h3_regeneration'):
        payload = payload_for(model, 'edit', {'source_task_id':'original'})
        assert payload == {'model':'MiniMax-H3', 'source_task_id':'original', 'resolution':'2K'}
        return
    payload=payload_for(model,'text',{'prompt':'a film scene','duration':5})
    if model.get('image_api') == 'gemini':
        assert vendor_images.submit_path(model, 'text') == '/v1beta/models/' + model['remote_model'] + ':generateContent'
        assert payload['contents'][0]['parts'] == [{'text':'a film scene'}]
        assert 'model' not in payload
        return
    if model.get('native_api') == 'kling':
        assert submit_path(model, 'text').rsplit('/', 1)[1] == model['remote_model']
        assert 'model' not in payload and 'seed' not in payload['settings'] and 'steps' not in payload['settings']
        assert payload.get('prompt') == 'a film scene' or payload['contents'][0] == {'type':'prompt','text':'a film scene'}
        return
    assert payload['model']==('MiniMax-H3' if model.get('native_api')=='minimax' else model['remote_model'])
    assert not {'seed','steps','width','height','denoise'} & payload.keys()
    if model['type']=='image':
        if model.get('image_api') == 'grok':
            assert payload['resolution'] == '1k' and payload['aspect_ratio'] == 'auto'
        elif model.get('image_api') == 'openai':
            assert 'response_format' not in payload
        elif model.get('image_api') == 'minimax':
            assert payload['area'] == '1K' and payload['response_format'] == 'url'
        else:
            assert payload['response_format']=='b64_json'
    else:
        assert payload['content']==[{'type':'text','text':'a film scene'}]
        if model['type']=='audio':
            assert payload['audio_config']['sample_rate']==44100 and payload['output_format']=='mp3'
        else:
            assert payload['ratio']=='16:9'


def test_grok_gateway_image_models_are_normalized_and_edit_routes_keep_reference_order(tmp_path):
    records = [{'id':'grok-imagine-image','type':'llm'}, {'id':'grok-imagine-image-2.0','type':'llm'},
               {'id':'grok-4.7','type':'llm'}]
    with patch('backend.inference.api', AsyncMock(return_value={'data':records})):
        assert [m['type'] for m in asyncio.run(discover_models(KEY))] == ['image','image','llm']
    first, second = 'https://cdn.example.com/a.jpg', 'https://cdn.example.com/b.jpg'
    legacy = payload_for(BY_ID['si:grok-imagine-image'], 'image', {'prompt':'Edit', 'image_urls':first})
    assert legacy['image'] == {'type':'image_url','url':first} and 'quality' not in legacy

    model_id = 'si:grok-imagine-image-2.0'
    params = dict(prompt='Combine', image_urls=first+'\n'+second, size='1.5k', quality='medium', ratio='3:2', n=2)
    payload = payload_for(BY_ID[model_id], 'reference', params)
    assert payload == dict(model='grok-imagine-image-2.0', prompt='Combine', resolution='1.5k',
                           aspect_ratio='3:2', n=2, quality='medium', response_format='b64_json',
                           images=[{'type':'image_url','url':url} for url in (first,second)])
    body = job(model_id, mode='reference', params=params)
    job_id = '1'*32
    config = {'data_dir':tmp_path}
    save_key(config, KEY)
    manager = InferenceManager(config, Pool({job_id:{'block_id':job_id,'body':body}}))
    mock = AsyncMock(return_value={'data':[{'b64_json':base64.b64encode(PNG).decode()}]})
    with patch('backend.inference.api', mock):
        asyncio.run(manager.run(job_id, dict(body), payload))
    mock.assert_awaited_once_with(KEY, '/v1/images/edits', payload)
    assert body['status'] == 'completed' and (tmp_path/'generated'/(job_id+'-0.png')).read_bytes() == PNG


def test_seedance_order_and_first_last_frame_roles():
    d={'prompt':'@Image1 and @Video1','image_urls':'https://a.example/1.png\nhttps://a.example/2.png',
       'video_urls':'https://a.example/1.mp4','audio_urls':'https://a.example/1.wav'}
    content=payload_for(BY_ID[VIDEO],'reference',d)['content']
    assert [c.get('role') for c in content]==[None,'reference_image','reference_image','reference_video','reference_audio']
    assert content[1]['image_url']['url'].endswith('/1.png')
    content=payload_for(BY_ID[VIDEO],'image',dict(prompt='pan',first_frame='https://a.example/a.png',last_frame='https://a.example/z.png'))['content']
    assert [c.get('role') for c in content]==[None,'first_frame','last_frame']


@pytest.mark.parametrize('model,mode,data',[
    (IMAGE,'image',{'image_urls':''}),
    (IMAGE,'text',{'size':'4K'}),
    (IMAGE,'image',{'image_urls':'\n'.join(['https://a.example/a.png']*11)}),
    (VIDEO,'image',{'last_frame':'https://a.example/a.png'}),
    (VIDEO,'text',{'duration':4.5}),
    (VIDEO,'text',{'duration':True}),
    (VIDEO,'reference',{}),
    ('si:minimax-h3','text',{'ratio':'adaptive'}),
    ('si:minimax-h3','text',{'resolution':'720p'}),
])
def test_invalid_requests_rejected_before_billing(model,mode,data):
    with pytest.raises(ValueError):payload_for(BY_ID[model],mode,{'prompt':'scene',**data})


@pytest.mark.parametrize('url',['file:///tmp/image','data:image/png;base64,a','http://localhost/a','http://127.0.0.1/a',
    'http://192.168.100.100/a','http://[::1]/a','https://user:secret@site.example/a','https://site.example/a b'])
def test_reference_urls_reject_local_and_credential_addresses(url):
    with pytest.raises(ValueError):public_url(url)


class Pool:
    def __init__(self,rows=None):self.rows=rows or {};self.patches=[]
    @asynccontextmanager
    async def connection(self):yield self
    async def scan(self, *args, **kwargs):
        return await self.execute(*args, **kwargs)

    async def execute(self,sql,args=(), **routing):
        if sql.startswith('UPDATE'):
            delta,job=args;delta=delta.obj
            self.patches.append(copy.deepcopy(delta));self.rows[job]['body'].update(delta)
            return SimpleNamespace(fetchone=AsyncMock(return_value=self.rows[job]))
        if sql.startswith('INSERT'):
            job,body=args
            existing=job in self.rows
            if not existing:self.rows[job]={'block_id':job,'body':body.obj}
            return SimpleNamespace(fetchone=AsyncMock(return_value=None if existing else {'block_id':job}))
        if sql.startswith('SELECT body FROM entities WHERE block_id='):
            return SimpleNamespace(fetchone=AsyncMock(return_value=self.rows.get(args[0])))
        active=[r for r in self.rows.values() if r['body']['status'] in ('running','queued','submitting')]
        return SimpleNamespace(fetchone=AsyncMock(return_value=active[0] if active else None),fetchall=AsyncMock(return_value=active))


def job(model=VIDEO,**fields):
    return dict(provider='service-inference',model=model,type=BY_ID[model]['type'],status='submitting',submitted_at=1,**fields)


def test_key_storage_permissions_and_no_key_in_settings_response(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY)
    assert load_key(config)==KEY
    if os.name!='nt':assert (tmp_path/'.service-inference.json').stat().st_mode & 0o777 == 0o600
    h=SimpleNamespace(settings={'config':config},finish=Mock())
    asyncio.run(InferenceSettingsHandler.get(h))
    view=h.finish.call_args.args[0]
    assert view['configured'] and view['active_key_id']=='legacy' and KEY not in str(view)


def test_key_test_uses_read_only_endpoint_without_saving(tmp_path):
    h=SimpleNamespace(settings={'config':{'data_dir':tmp_path}},data=lambda:{'api_key':KEY},finish=Mock())
    with patch('backend.inference.api',AsyncMock(return_value={'data':[]})) as request:
        asyncio.run(InferenceTestHandler.post(h));request.assert_awaited_once_with(KEY,'/v1/models')
    assert not (tmp_path/'.service-inference.json').exists()


def test_active_jobs_prevent_changing_key(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY)
    pool=Pool({'a':{'body':job()}})
    h=SimpleNamespace(settings={'config':config,'inference_manager':SimpleNamespace(lock=asyncio.Lock())},jobs=pool,
                      data=lambda:{'clear':True},finish=Mock())
    with pytest.raises(HTTPError) as error:asyncio.run(InferenceSettingsHandler.post(h))
    assert error.value.status_code==409 and load_key(config)==KEY


def test_errors_do_not_echo_provider_response_or_credentials():
    response=SimpleNamespace(body=('leaked '+KEY).encode())
    client=SimpleNamespace(fetch=AsyncMock(side_effect=HTTPClientError(401,response=response)))
    with patch('backend.inference.AsyncHTTPClient',return_value=client):
        with pytest.raises(ProviderError) as error:asyncio.run(api(KEY,'/v2/video/tasks'))
    assert KEY not in str(error.value) and error.value.code==401


def test_image_is_persisted_and_usage_reported_without_a_key(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY);body=job(IMAGE)
    pool=Pool({'a':{'body':body}});manager=InferenceManager(config,pool)
    response={'data':[{'b64_json':base64.b64encode(PNG).decode()}],'usage':{'generated_images':1,'output_tokens':4}}
    with patch('backend.inference.api',AsyncMock(return_value=response)) as request:
        asyncio.run(manager.run('a',body,{'prompt':'a'}))
    saved=pool.rows['a']['body'];assert saved['status']=='completed' and saved['usage']['tokens']==4
    assert (tmp_path/'generated'/saved['outputs'][0]['filename']).read_bytes()==PNG
    assert KEY not in str(saved);assert request.await_count==1


def test_video_tolerates_empty_status_and_read_failures_without_resubmission(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY);body=job();pool=Pool({'a':{'body':body}});manager=InferenceManager(config,pool)
    responses=[{'task':{'id':'mvt-1','status':'preparing'}},ProviderError('temporary'),{'task':{'status':''}},
               {'task':{'status':'completed','outputs':['https://cdn.example/video.mp4'],'usage':{'total_tokens':10}}}]
    async def fake_download(url,path):path.write_bytes(b'video-bytes')
    with patch('backend.inference.api',AsyncMock(side_effect=responses)) as request,patch('backend.inference.download',fake_download),patch('backend.inference.asyncio.sleep',AsyncMock()):
        asyncio.run(manager.run('a',body,{'content':[]}))
    assert sum(len(call.args)==3 for call in request.await_args_list)==1
    assert pool.rows['a']['body']['status']=='completed'
    assert pool.rows['a']['body']['remote_task_id']=='mvt-1'


def test_video_resigns_private_references_for_one_hour_after_waiting_for_slot(tmp_path):
    from backend import cloud_storage as storage
    from test_cloud_storage import profile

    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    private_profile = {**profile(), 'access_mode': 'private'}
    storage.save(config, {'profiles': {'qiniu': private_profile}})
    params = {'prompt': 'film', 'first_frame': '/api/storage/uploads/' + 'a' * 32 + '/read'}
    original = payload_for(BY_ID[VIDEO], 'image', {**params, 'first_frame': 'https://cdn.example/old.png'})
    body = job(mode='image', owner_id='owner', params=params)
    manager = InferenceManager(config, Pool({'a': {'body': body}}))
    asset = {'body': {'status': 'completed', 'access_mode': 'private', 'provider': 'qiniu', 'key': 'frame.png'}}
    signed_url = 'https://cdn.example/frame.png?e=3600&token=fake'

    async def run():
        manager.slots = asyncio.Semaphore(0)
        request = AsyncMock(side_effect=[{'task': {'id': 'video-1'}}, {'task': {'status': 'failed'}}])
        with patch.object(storage, 'owned', AsyncMock(return_value=asset)), \
             patch.object(storage, 'sign_read', return_value=signed_url) as sign, \
             patch('backend.inference.api', request):
            task = asyncio.create_task(manager.run('a', body, original))
            await asyncio.sleep(0)
            sign.assert_not_called()
            request.assert_not_awaited()
            manager.slots.release()
            await task

        sign.assert_called_once_with(private_profile, 'frame.png', expires_in=3600)
        sent_payload = request.await_args_list[0].args[2]
        assert sent_payload['content'][1]['image_url']['url'] == signed_url
        assert body['params'] == params

    asyncio.run(run())


def test_submission_timeout_is_never_retried(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY);body=job();pool=Pool({'a':{'body':body}});manager=InferenceManager(config,pool)
    with patch('backend.inference.api',AsyncMock(side_effect=ProviderError('submission unconfirmed'))) as request:
        asyncio.run(manager.run('a',body,{'content':[]}))
    assert request.await_count==1 and pool.rows['a']['body']['status']=='failed'


def test_kling_native_payloads_preserve_mode_and_region():
    reference = 'https://cdn.example.com/first.png'
    last = 'https://cdn.example.com/last.png'
    video = 'https://cdn.example.com/video.mp4'
    model = BY_ID['si:kling-4.0-cn']
    frames = payload_for(model, 'image', {'prompt':'A scene', 'first_frame':reference, 'last_frame':last,
                                         'duration':20, 'resolution':'4k', 'kling_hdr':True})
    assert submit_path(model, 'image') == '/image-to-video/kling-4.0-cn'
    assert frames['contents'][1:] == [
        {'type':'first_frame', 'id':'first_frame_1', 'url':reference},
        {'type':'last_frame', 'id':'last_frame_1', 'url':last}]
    assert frames['settings'] == {'resolution':'4k','duration':20,'dynamic_range':'hdr'}
    with pytest.raises(ValueError, match='仅支持首帧'):
        payload_for(BY_ID['si:kling-3.0-turbo'], 'image', {'prompt':'A scene', 'first_frame':reference, 'last_frame':last})
    with pytest.raises(ValueError, match='需要 1080p'):
        payload_for(BY_ID['si:kling-2.5-turbo-cn'], 'image', {'prompt':'A scene', 'first_frame':reference, 'last_frame':last})
    edit = payload_for(model, 'edit', {'prompt':'Use @video_1', 'video_urls':video, 'image_urls':reference})
    assert submit_path(model, 'edit') == '/omni-video/kling-4.0-cn'
    assert edit['contents'][-1] == {'type':'base_video', 'id':'video_1', 'url':video}
    assert 'duration' not in edit['settings'] and 'aspect_ratio' not in edit['settings']
    omni = BY_ID['si:kling-3.0-omni']
    with pytest.raises(ValueError, match='无声'):
        payload_for(omni, 'reference', {'prompt':'A scene', 'video_urls':video, 'generate_audio':True})
    ref = payload_for(omni, 'reference', {'prompt':'Use @video_1', 'video_urls':video})
    assert submit_path(omni, 'reference') == '/omni-video/kling-3.0-omni'
    assert ref['contents'][-1] == {'type':'feature_video', 'id':'video_1', 'url':video}
    still = payload_for(BY_ID['si:kling-image-4.0-cn'], 'series', {
        'prompt':'Use @image_1', 'image_urls':reference, 'size':'4k', 'ratio':'3:4', 'max_images':4})
    assert still['settings'] == {'result_type':'series','series_amount':4,'resolution':'4k','aspect_ratio':'3:4'}


@pytest.mark.parametrize('model_id,endpoint,extension', [
    ('si:kling-4.0-cn','/text-to-video/kling-4.0-cn','mp4'),
    ('si:kling-image-4.0','/image-generation/kling-image-4.0','png'),
])
@pytest.mark.parametrize('resumed', [False, True])
def test_kling_native_tasks_finish_and_resume_without_a_duplicate_submission(tmp_path, model_id, endpoint, extension, resumed):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    job_id = '1'*32
    body = job(model_id, mode='text', params={'prompt':'A scene'})
    task_id = '723456789'
    if resumed:
        body['remote_task_id'] = task_id
    pool = Pool({job_id: {'block_id': job_id, 'body': body}})
    manager = InferenceManager(config, pool)
    responses = [{'code':0, 'data':{'id':task_id, 'status':'submitted'}}] if not resumed else []
    responses.append({'code':0, 'data':[{'id':task_id,'status':'succeeded','outputs':[
        {'type':body['type'],'url':'https://cdn.example.com/output.'+extension}]}]})
    mock = AsyncMock(side_effect=responses)

    async def download_result(url, destination):
        destination.write_bytes(b'fixture')

    with patch('backend.inference.api', mock), patch('backend.inference.download', side_effect=download_result):
        asyncio.run(manager.run(job_id, dict(body), None if resumed else payload_for(BY_ID[model_id],'text',body['params'])))
    assert body['status'] == 'completed' and body['remote_task_id'] == task_id
    assert (tmp_path/'generated'/(job_id+'-0.'+extension)).read_bytes() == b'fixture'
    assert [call.args[1] for call in mock.await_args_list] == ([] if resumed else [endpoint]) + ['/tasks?task_ids='+task_id]
    if not resumed:
        assert mock.await_args_list[0].args[2]['options'] == {'external_task_id':job_id}


def test_aliyun_video_uses_model_specific_media_and_edit_settings():
    model = BY_ID['si:happywan']
    image = 'https://cdn.example.com/frame.jpg'
    video = 'https://cdn.example.com/source.mp4'
    audio = 'https://cdn.example.com/voice.wav'
    tail = payload_for(model, 'image', dict(prompt='End on the image', last_frame=image))
    assert tail['input']['media'] == [{'type':'last_frame', 'url':image}]
    assert tail['parameters']['ratio'] == 'adaptive'
    all_media = payload_for(model, 'reference', dict(prompt='Use Image 1 and Audio 1', image_urls=image,
                            video_urls=video, audio_urls=audio, duration=45, generate_audio=False))
    assert all_media['input']['media'] == [
        {'type':'reference_image', 'url':image}, {'type':'reference_video', 'url':video},
        {'type':'reference_audio', 'url':audio},
    ]
    assert all_media['parameters'] == dict(resolution='720P', ratio='16:9', duration=45,
                                           reference_task_type='reference', audio=False)
    for operation, duration in [('edit', -1), ('extend', 6)]:
        data = dict(prompt='Continue the scene', video_urls=video, aliyun_task_type=operation, duration=6)
        edit = payload_for(model, 'edit', data)
        assert edit['input']['media'] == [{'type':'reference_video', 'url':video}]
        assert edit['parameters']['reference_task_type'] == operation
        assert edit['parameters']['duration'] == duration and edit['parameters']['ratio'] == 'adaptive'
    horse = payload_for(BY_ID['si:happyhorse-1.0-video-edit'], 'edit',
                       dict(prompt='Change the coat', video_urls=video, image_urls=image))
    assert horse['input']['media'] == [{'type':'video', 'url':video}, {'type':'reference_image', 'url':image}]
    assert horse['parameters'] == {'resolution':'720P'}


@pytest.mark.parametrize('model,mode,data', [
    ('happywan', 'text', {'duration':46}),
    ('happywan', 'text', {'duration':True}),
    ('happywan', 'reference', {'image_urls':'\n'.join(['https://cdn.example.com/frame.jpg']*51)}),
    ('happyhorse-1.0-t2v', 'text', {'resolution':'480p'}),
    ('happyhorse-1.1-i2v', 'image', {'last_frame':'https://cdn.example.com/frame.jpg'}),
    ('happyhorse-1.1-r2v', 'reference', {'video_urls':'https://cdn.example.com/source.mp4'}),
    ('happyhorse-1.0-video-edit', 'edit', {}),
])
def test_aliyun_video_rejects_invalid_options(model, mode, data):
    with pytest.raises(ValueError):
        payload_for(BY_ID['si:'+model], mode, {'prompt':'Film scene', **data})


@pytest.mark.parametrize('resumed', [False, True])
def test_aliyun_native_task_archival_and_resume(tmp_path, resumed):
    config = {'data_dir':tmp_path}
    save_key(config, KEY)
    job_id = '1'*32
    task_id = 'abc-123'
    body = job('si:happywan-prime', mode='text', params={'prompt':'A scene'})
    responses = [{'output':{'task_id':task_id, 'task_status':'PENDING'}}]
    if resumed:
        body['remote_task_id'] = task_id
        responses.clear()
    responses.append({'output':{'task_id':task_id, 'task_status':'SUCCEEDED',
                     'video_url':'https://cdn.example.com/output.mp4'}, 'usage':{'output_video_duration':5}})
    mock = AsyncMock(side_effect=responses)
    pool = Pool({job_id:{'block_id':job_id, 'body':body}})
    manager = InferenceManager(config, pool)

    async def download_result(url, destination):
        assert url == 'https://cdn.example.com/output.mp4'
        destination.write_bytes(b'fixture')

    with patch('backend.inference.api', mock), patch('backend.inference.download', side_effect=download_result):
        asyncio.run(manager.run(job_id, dict(body), None if resumed else payload_for(BY_ID[body['model']], 'text', body['params'])))
    assert body['status'] == 'completed' and body['remote_task_id'] == task_id
    assert body['usage']['output_video_duration'] == 5
    assert (tmp_path/'generated'/(job_id+'-0.mp4')).read_bytes() == b'fixture'
    assert [call.args[1] for call in mock.await_args_list] == (
        ([] if resumed else [aliyun_video.SUBMIT_PATH]) + [aliyun_video.TASK_PATH+task_id]
    )


def test_aliyun_expired_task_is_terminal():
    assert aliyun_video.task_response({'output':{'task_id':'abc', 'task_status':'UNKNOWN'}}) == {
        'id':'abc', 'status':'failed',
    }


def test_start_resumes_only_known_remote_ids(tmp_path):
    pool=Pool({'a':{'block_id':'a','body':job(remote_task_id='mvt-1')},'b':{'block_id':'b','body':job()}})
    manager=InferenceManager({'data_dir':tmp_path},pool);manager.launch=Mock()
    asyncio.run(manager.start())
    assert manager.launch.call_count==1 and manager.launch.call_args.args[0]=='a'
    assert pool.rows['b']['body']['status']=='failed'


@pytest.mark.parametrize('previous_worker_healthy', [True, False])
def test_online_release_hands_off_active_tasks(tmp_path, previous_worker_healthy):
    prior = {'block_id': 'prior', 'body': job(owner_id='owner', remote_task_id='accepted-prior')}
    current = {'block_id': 'current', 'body': job(owner_id='owner', remote_task_id='accepted-current', generation_worker='new')}
    unconfirmed = {'block_id': 'unconfirmed', 'body': job(owner_id='owner')}
    manager = InferenceManager({'data_dir': tmp_path, 'cloud_owner': 'owner',
                                'generation_handoff_port': 8713, 'generation_worker': 'new'},
                               Pool({row['block_id']: row for row in (prior, current, unconfirmed)}))
    manager.run = AsyncMock()

    async def wait_for_previous_worker(_):
        if previous_worker_healthy:
            prior['body']['status'] = 'completed'
            unconfirmed['body']['status'] = 'completed'

    async def run():
        response = {'return_value': SimpleNamespace(code=200)} if previous_worker_healthy else {'side_effect': OSError}
        with patch('backend.inference.AsyncHTTPClient', return_value=SimpleNamespace(fetch=AsyncMock(**response))), \
             patch('backend.inference.asyncio.sleep', side_effect=wait_for_previous_worker):
            await manager.start()
            await asyncio.gather(*manager.tasks.values())

    asyncio.run(run())
    assert {call.args[0] for call in manager.run.await_args_list} == (
        {'current'} if previous_worker_healthy else {'current', 'prior'})
    assert unconfirmed['body']['status'] == ('completed' if previous_worker_healthy else 'failed')


def test_submit_is_idempotent_and_does_not_persist_arbitrary_secret_fields(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY);pool=Pool();manager=SimpleNamespace(lock=asyncio.Lock(),launch=Mock())
    h=SimpleNamespace(projects=None,jobs=pool,owner='owner',settings={'config':config,'inference_manager':manager},finish=Mock())
    data={'request_id':'a'*32,'card_id':'b'*32,'model':IMAGE,'mode':'text','prompt':'image','api_key':KEY}
    async def fetch(pool_arg,uid,owner,kind):
        if kind=='project':return {'body':{'canvas':{'cards':[{'id':'b'*32,'type':'image'}]}}}
        return pool.rows[uid]
    async def run():
        with patch('backend.inference.owned',fetch),patch('backend.inference.discover_models',AsyncMock(return_value=[{'id':BY_ID[IMAGE]['remote_model'],'type':'image'}])):await submit(h,'p',data);await submit(h,'p',data)
    asyncio.run(run());assert manager.launch.call_count==1
    assert KEY not in str(pool.rows)


@pytest.mark.parametrize('model_id,option,expected', [
    ('si:wan3.0-video', {}, False),
    ('si:wan3.0-video', {'wan_allowlist': False}, False),
    ('si:wan3.0-video', {'wan_allowlist': True}, True),
    ('si:wan3.0-video-prime', {'wan_allowlist': True}, True),
    (VIDEO, {'wan_allowlist': True}, False),
])
def test_wan_allowlist_is_only_sent_on_opted_in_wan_submissions(tmp_path, model_id, option, expected):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    model = BY_ID[model_id]
    pool = Pool()
    manager = InferenceManager(config, pool)
    job_id, card_id = 'a'*32, 'b'*32
    handler = SimpleNamespace(projects=None, jobs=pool, owner='owner', finish=Mock(),
                              settings={'config':config, 'inference_manager':manager})
    project = {'body':{'canvas':{'cards':[{'id':card_id, 'type':'video'}]}}}
    data = {'request_id':job_id, 'card_id':card_id, 'model':model_id, 'mode':'text', 'prompt':'A quiet scene', **option}
    client = SimpleNamespace(fetch=AsyncMock(side_effect=[
        SimpleNamespace(body=b'{"task":{"id":"test-task","status":"pending"}}', headers={}),
        SimpleNamespace(body=b'{"task":{"id":"test-task","status":"failed"}}', headers={}),
    ]))
    with patch.object(manager, 'launch') as launch, \
            patch('backend.inference.owned', AsyncMock(side_effect=[project, {'block_id':job_id,'body':{'project_id':'p'}}])), \
            patch('backend.inference.discover_models', AsyncMock(return_value=[{'id':model['remote_model'],'type':'video'}])), \
            patch('backend.inference.AsyncHTTPClient', return_value=client):
        asyncio.run(submit(handler, 'p', data))
        _, body, payload = launch.call_args.args
        asyncio.run(manager.run(job_id, body, payload))

    header = 'X-DashScope-DataInspection'
    creation, polling = [call.args[0] for call in client.fetch.await_args_list]
    assert creation.url.endswith(f"/{model['api_version']}/video/generate")
    assert creation.headers.get(header) == ('{"input":"disable","output":"disable"}' if expected else None)
    assert 'wan_allowlist' not in json.loads(creation.body)
    assert polling.method == 'GET' and header not in polling.headers
    if model.get('video_api') == 'wan' and option:
        assert body['params']['wan_allowlist'] is option['wan_allowlist']
    else:
        assert 'wan_allowlist' not in body['params']


def test_wan_allowlist_requires_a_boolean():
    with pytest.raises(ValueError, match='开白选项格式'):
        payload_for(BY_ID['si:wan3.0-video'], 'text', {'prompt':'A quiet scene', 'wan_allowlist':'true'})


def test_seedance_draft_is_480p_and_opt_in():
    data = dict(prompt='a quiet scene', resolution='4k', duration=8, ratio='9:16', generate_audio=False)
    model = BY_ID[SEEDANCE_DRAFT]
    normal = payload_for(model, 'text', data)
    assert normal['resolution'] == '4k' and 'draft' not in normal
    assert payload_for(model, 'text', {**data, 'draft': True}) == {**normal, 'resolution': '480p', 'draft': True}
    for model_id in (VIDEO, 'si:dreamina-seedance-2-5-flash-261115-max'):
        with pytest.raises(ValueError, match='样片'):
            payload_for(BY_ID[model_id], 'text', {**data, 'draft': True})


def test_seedance_draft_lifetime_uses_the_upstream_creation_time():
    day_ms = 86_400_000
    before = DRAFT_TTL_CHANGE_MS - 1
    assert reported_draft_expiration({'created_at': before}) == before + 7 * day_ms
    assert reported_draft_expiration({'created_at': '2026-10-28T10:00:00+08:00'}) == DRAFT_TTL_CHANGE_MS + 14 * day_ms
    metadata = {'created_at': DRAFT_TTL_CHANGE_MS // 1000, 'execution_expires_after': 172800}
    assert reported_draft_expiration({'metadata': metadata}) == draft_expiration(DRAFT_TTL_CHANGE_MS)


@pytest.mark.parametrize('remaining_ms,resolution,status', [(1, '4k', None), (1, '1080p', None), (0, '1080p', 410), (1, '720p', 400)])
def test_seedance_draft_final_validates_expiry_and_only_sends_task_reference(tmp_path, remaining_ms, resolution, status):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    draft_id, card_id, final_id = 'a'*32, 'b'*32, 'c'*32
    now_ms = DRAFT_TTL_CHANGE_MS + 20 * 86_400_000
    source_params = dict(draft=True, resolution='480p', duration=12, ratio='9:16', prompt='Sample')
    pool = Pool({draft_id: {'body': dict(provider='service-inference', project_id='project', card_id=card_id,
        model=SEEDANCE_DRAFT, mode='reference', status='completed', remote_task_id='mvt-sample',
        credential_owner='owner', credential_id='legacy', params=source_params, draft_expires_at=now_ms + remaining_ms)}})
    manager = SimpleNamespace(lock=asyncio.Lock(), launch=Mock())
    handler = SimpleNamespace(projects=None, jobs=pool, owner='owner', finish=Mock(),
                              settings={'config': config, 'inference_manager': manager})
    data = dict(draft_job_id=draft_id, request_id=final_id, card_id=card_id, model=SEEDANCE_DRAFT,
                resolution=resolution, credential_id='different-key', prompt='ignore this', duration=5)

    async def fetch(pool_arg, uid, owner, kind):
        if kind == 'project':
            return {'body': {'canvas': {'cards': [{'id': card_id, 'type': 'video'}]}}}
        return pool.rows[uid]

    with patch('backend.inference.owned', fetch), patch('backend.inference.time.time_ns', return_value=now_ms * 1_000_000), \
         patch('backend.inference.discover_models', AsyncMock(return_value=[{'id': BY_ID[SEEDANCE_DRAFT]['remote_model'], 'type': 'video'}])):
        if status:
            with pytest.raises(HTTPError) as error:
                asyncio.run(submit(handler, 'project', data))
            assert error.value.status_code == status
            manager.launch.assert_not_called()
            return
        asyncio.run(submit(handler, 'project', data))

    _, body, payload = manager.launch.call_args.args
    assert payload == dict(model=BY_ID[SEEDANCE_DRAFT]['remote_model'], resolution=resolution,
                           content=[{'type': 'draft_task', 'draft_task': {'id': 'mvt-sample'}}])
    assert body['draft_job_id'] == draft_id and body['credential_id'] == 'legacy'
    assert body['params'] == dict(resolution=resolution, duration=12, ratio='9:16', prompt='Sample')


@pytest.mark.parametrize('output_id', ['render456', None])
def test_kling_preview_finish_uses_output_id_only(tmp_path, output_id):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    model = 'si:kling-4.5-preview-cn'
    draft_id, card_id, final_id = 'a'*32, 'b'*32, 'c'*32
    pool = Pool({draft_id: {'body': dict(provider='service-inference', project_id='project', card_id=card_id,
        model=model, mode='text', status='completed', remote_task_id='remote123', kling_draft_id=output_id,
        credential_owner='owner', credential_id='legacy', params={'draft': True, 'resolution': '480p'},
        draft_expires_at=4_000_000_000_000)}})
    manager = SimpleNamespace(lock=asyncio.Lock(), launch=Mock())
    handler = SimpleNamespace(projects=None, jobs=pool, owner='owner', finish=Mock(),
                              settings={'config': config, 'inference_manager': manager})
    data = dict(draft_job_id=draft_id, request_id=final_id, card_id=card_id, model=model,
                resolution='1080p', draft_id='do-not-use-client-id')

    async def fetch(pool_arg, uid, owner, kind):
        if kind == 'project':
            return {'body': {'canvas': {'cards': [{'id': card_id, 'type': 'video'}]}}}
        return pool.rows[uid]

    models = [{'id': BY_ID[model]['remote_model'], 'type': 'video'}]
    with patch('backend.inference.owned', fetch), patch('backend.inference.discover_models', AsyncMock(return_value=models)):
        if not output_id:
            with pytest.raises(HTTPError) as error:
                asyncio.run(submit(handler, 'project', data))
            assert error.value.status_code == 400
            manager.launch.assert_not_called()
            return
        asyncio.run(submit(handler, 'project', data))
    _, body, payload = manager.launch.call_args.args
    assert payload == {'draft_id': output_id}
    assert body['draft_job_id'] == draft_id and body['credential_id'] == 'legacy'
    assert body['params'] == {'resolution': '1080p'}


def test_seedance_final_expired_while_waiting_to_submit_never_calls_upstream(tmp_path):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    body = job(SEEDANCE_DRAFT, draft_source_expires_at=1, params={})
    manager = InferenceManager(config, Pool({'final': {'body': body}}))
    with patch('backend.inference.api', AsyncMock()) as api_call:
        asyncio.run(manager.run('final', body, {'content': []}))
    api_call.assert_not_awaited()
    assert body['status'] == 'failed' and '样片已过期' in body['error']


def test_cloud_cancel_never_calls_comfy():
    h=SimpleNamespace(jobs=None,owner='owner',finish=Mock())
    with patch('backend.generation.owned',AsyncMock(return_value={'body':job()})),patch('backend.generation.comfy_at',AsyncMock()) as comfy:
        with pytest.raises(HTTPError) as error:asyncio.run(CancelGenerationHandler.post(h,'id'))
    assert error.value.status_code==409;comfy.assert_not_awaited()


def test_private_output_handler_checks_owner_before_reading_files():
    h=SimpleNamespace(jobs=None,owner='another-user')
    with patch('backend.generation.owned',AsyncMock(side_effect=HTTPError(404))),patch('backend.inference.serve_output',AsyncMock()) as serve:
        with pytest.raises(HTTPError):asyncio.run(OutputHandler.get(h,'a'*32,'0'))
    serve.assert_not_awaited()


@pytest.mark.parametrize('range_header,expected',[('bytes=2-5',b'2345'),('bytes=-3',b'789'),('bytes=5-',b'56789')])
def test_saved_video_supports_seek_ranges(tmp_path,range_header,expected):
    name='a'*32+'-0.mp4';(tmp_path/'generated').mkdir();(tmp_path/'generated'/name).write_bytes(b'0123456789')
    h=SimpleNamespace(settings={'config':{'data_dir':tmp_path}},request=SimpleNamespace(headers={'Range':range_header}),
                      set_header=Mock(),set_status=Mock(),write=Mock(),flush=AsyncMock(),finish=Mock())
    asyncio.run(serve_output(h,{'filename':name,'mime':'video/mp4'}))
    assert b''.join(call.args[0] for call in h.write.call_args_list)==expected
    h.set_status.assert_called_with(206)


def test_seedream_modes_and_group_parameters():
    lite=BY_ID['si:seedream-5-0-lite-260128'];pro=BY_ID[IMAGE]
    assert 'edit' in pro['modes'] and 'series' not in pro['modes']
    assert 'series' in lite['modes'] and 'edit' not in lite['modes']
    payload=payload_for(lite,'series',dict(prompt='三个关联镜头',max_images=3,watermark=False,output_format='png'))
    assert payload['sequential_image_generation']=='auto' and payload['sequential_image_generation_options']=={'max_images':3}
    assert payload['watermark'] is False and payload['output_format']=='png'
    assert 'optimize_prompt_options' not in payload and 'stream' not in payload
    payload=payload_for(pro,'edit',dict(prompt='修改 <bbox>1 2 3 4</bbox> 内的颜色',image_urls='https://cdn.example/a.png',optimize_mode='fast'))
    assert payload['optimize_prompt_options']=={'mode':'fast'} and 'sequential_image_generation' not in payload
    assert payload_for(pro,'reference',dict(prompt='融合图1图2',image_urls='https://cdn.example/a.png\nhttps://cdn.example/b.png'))['image']==['https://cdn.example/a.png','https://cdn.example/b.png']


@pytest.mark.parametrize('model,mode,extra',[
    (IMAGE,'series',{}),('si:seedream-5-0-lite-260128','edit',{}),
    (IMAGE,'reference',{'image_urls':'https://cdn.example/a.png'}),
    ('si:seedream-5-0-lite-260128','series',{'max_images':15,'image_urls':'https://cdn.example/a.png'}),
    ('si:seedream-5-0-lite-260128','series',{'max_images':True}),
    ('si:seedream-4-5-251128','text',{'output_format':'png'}),
    ('si:seedream-5-0-lite-260128','text',{'optimize_mode':'fast'}),
])
def test_seedream_rejects_unsupported_capabilities(model,mode,extra):
    with pytest.raises(ValueError):payload_for(BY_ID[model],mode,{'prompt':'scene',**extra})


@pytest.mark.parametrize('family',['doubao','dreamina'])
def test_seedance_25_thirty_second_limit(family):
    model=BY_ID[f'si:{family}-seedance-2-5-260628-max']
    for mode,data in [('text',{}),('image',{'first_frame':'https://cdn.example/a.png'}),('reference',{'image_urls':'https://cdn.example/a.png'})]:
        assert payload_for(model,mode,dict(prompt='长镜头',duration=30,**data))['duration']==30
    for duration in (31,30.5,True):
        with pytest.raises(ValueError):payload_for(model,'text',dict(prompt='scene',duration=duration))
    old=BY_ID[f'si:{family}-seedance-2-0-260128-max']
    with pytest.raises(ValueError):payload_for(old,'text',dict(prompt='scene',duration=30))


@pytest.mark.parametrize('remote,limits', [
    ('doubao-seedance-2-5-260628-max', {'image': 30, 'video': 10, 'audio': 10}),
    ('dreamina-seedance-2-5-260628-max', {'image': 30, 'video': 10, 'audio': 10}),
    ('dreamina-seedance-2-5-flash-261115-max', {'image': 10, 'video': 5, 'audio': 5}),
])
def test_seedance_25_reference_limits(remote, limits):
    model = BY_ID['si:' + remote]
    assert model['ref_limit'] == sum(limits.values())
    params = {'prompt': 'Match the supplied references'}
    extensions = {'image': 'png', 'video': 'mp4', 'audio': 'wav'}
    expected = []
    for kind, limit in limits.items():
        urls = [f'https://cdn.example/{kind}-{index}.{extensions[kind]}' for index in range(limit)]
        params[kind + '_urls'] = '\n'.join(urls)
        expected.extend((kind, url) for url in urls)
    content = payload_for(model, 'reference', params)['content'][1:]
    assert [(item['role'], item[kind + '_url']['url']) for item, (kind, _) in zip(content, expected, strict=True)] == [
        ('reference_' + kind, url) for kind, url in expected]

    for kind, limit in limits.items():
        over_limit = params[kind + '_urls'] + f'\nhttps://cdn.example/extra.{extensions[kind]}'
        with pytest.raises(ValueError, match=f'参考素材最多 {limit} 项'):
            payload_for(model, 'reference', {'prompt': params['prompt'], kind + '_urls': over_limit})


def test_multi_keys_migrate_switch_and_keep_job_key(tmp_path):
    from backend.inference import load_keys,save_keys,key_profile
    config={'data_dir':tmp_path};(tmp_path/'.service-inference.json').write_text(json.dumps({'api_key':KEY}))
    assert load_keys(config)['keys'][0]['id']=='legacy'
    save_keys(config,{'active_key_id':'other','keys':[{'id':'legacy','name':'First','api_key':KEY,'models':[]},{'id':'other','name':'Second','api_key':'another-fake-key','models':[]}]})
    pool=Pool({'job':{'body':job(IMAGE,credential_id='legacy')}})
    manager=InferenceManager(config,pool)
    with patch('backend.inference.api',AsyncMock(return_value={'data':[{'b64_json':base64.b64encode(PNG).decode(),'output_format':'png'}]})) as request:
        asyncio.run(manager.run('job',pool.rows['job']['body'],{'prompt':'test'}))
        assert request.call_args.args[0]==KEY
    assert load_key(config)=='another-fake-key'


def test_key_selection_refresh_and_failed_selection_preserve_config(tmp_path):
    from backend.inference import load_keys,save_keys
    config={'data_dir':tmp_path}
    save_keys(config,{'active_key_id':'first','keys':[{'id':'first','name':'One','api_key':KEY,'models':[]},{'id':'second','name':'Two','api_key':'second-fake-key','models':[]}]})
    h=SimpleNamespace(settings={'config':config,'inference_manager':SimpleNamespace(lock=asyncio.Lock())},jobs=Pool({'busy':{'body':job(credential_id='first')}}),data=lambda:{'action':'select','id':'second'},finish=Mock())
    with patch('backend.inference.discover_models',AsyncMock(return_value=[{'id':BY_ID[VIDEO]['remote_model'],'type':'video'}])):
        asyncio.run(InferenceSettingsHandler.post(h))
    assert load_keys(config)['active_key_id']=='second' and KEY not in str(h.finish.call_args)
    h.data=lambda:{'action':'select','id':'first'}
    with patch('backend.inference.discover_models',AsyncMock(side_effect=ProviderError('unavailable'))),pytest.raises(HTTPError):asyncio.run(InferenceSettingsHandler.post(h))
    assert load_keys(config)['active_key_id']=='second'


def test_generation_inventory_reports_registered_models_and_missing_variants():
    from backend.inference import model_inventory

    models = model_inventory([
        {'id': 'gpt-image-2.6-flare', 'type': 'llm'},
        {'id': 'gemini-nano-banana-2.1', 'type': 'llm'},
        {'id': 'gemini-nano-banana-unknown', 'type': 'llm'},
        {'id': 'unregistered-image-to-audio', 'type': 'audio'},
        {'id': 'regular-chat', 'type': 'llm'},
    ])
    assert [(item['id'], item['type'], item['integrated']) for item in models] == [
        ('gpt-image-2.6-flare', 'image', True),
        ('gemini-nano-banana-2.1', 'image', True),
        ('gemini-nano-banana-unknown', 'image', False),
        ('unregistered-image-to-audio', 'audio', False),
    ]


def test_add_key_does_not_replace_existing_and_filters_model_access(tmp_path):
    from backend.inference import load_keys,model_access
    config={'data_dir':tmp_path};save_key(config,KEY)
    manager=SimpleNamespace(lock=asyncio.Lock())
    h=SimpleNamespace(settings={'config':config,'inference_manager':manager},jobs=Pool(),data=lambda:{'id':'','name':'Video account','api_key':'new-fake-key-123'},finish=Mock())
    with patch('backend.inference.discover_models',AsyncMock(return_value=[{'id':BY_ID[VIDEO]['remote_model'],'type':'video'}])):
        asyncio.run(InferenceSettingsHandler.post(h))
    value=load_keys(config)
    assert len(value['keys'])==2 and load_key(config,'legacy')==KEY
    assert asyncio.run(model_access(config,manager))[0]=={BY_ID[VIDEO]['remote_model']}
    assert all('api_key' not in p for p in h.finish.call_args.args[0]['keys'])


def test_unlisted_model_rejected_before_paid_submission(tmp_path):
    from backend.inference import save_keys
    config={'data_dir':tmp_path};save_keys(config,{'active_key_id':'a','keys':[{'id':'a','name':'No image access','api_key':KEY,'models':[]}]})
    manager=SimpleNamespace(lock=asyncio.Lock(),launch=Mock())
    h=SimpleNamespace(settings={'config':config,'inference_manager':manager},projects=None,jobs=Pool(),owner='owner',finish=Mock())
    project={'body':{'canvas':{'cards':[{'id':'b'*32,'type':'image'}]}}}
    with patch('backend.inference.owned',AsyncMock(return_value=project)),pytest.raises(HTTPError) as error:
        asyncio.run(submit(h,'p',{'model':IMAGE,'mode':'text','prompt':'scene','card_id':'b'*32,'request_id':'a'*32}))
    assert error.value.status_code==403;manager.launch.assert_not_called()


def test_preparation_progress_is_returned_incrementally_and_sanitized(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY)
    body=job(remote_task_id='known');pool=Pool({'a':{'body':body}});manager=InferenceManager(config,pool)
    responses=[{'task':{'status':'preparing','progress':{'completed':n,'total':5,'stage':'validating','secret':KEY}}} for n in (1,3,5)]
    responses.append({'task':{'status':'completed','outputs':['https://cdn.example/out.mp4']}})
    async def downloaded(url,path):path.write_bytes(b'video')
    with patch('backend.inference.api',AsyncMock(side_effect=responses)) as request, patch('backend.inference.download',downloaded), patch('backend.inference.asyncio.sleep',AsyncMock()):
        asyncio.run(manager.run('a',body,None))
    stages=[p['progress']['value'] for p in pool.patches if p.get('progress',{}).get('phase')=='remote']
    assert stages==[1,3,5]
    assert KEY not in str(pool.patches)
    assert all(len(call.args)==2 for call in request.await_args_list)


def test_cloud_submission_pins_profile_without_credentials(tmp_path):
    from backend import cloud_storage as storage
    from test_cloud_storage import profile
    config={'data_dir':tmp_path};save_key(config,KEY)
    p=profile();storage.save(config,{'active_profile_id':'selected','profiles':{'selected':p}})
    pool=Pool();manager=SimpleNamespace(lock=asyncio.Lock(),launch=Mock())
    h=SimpleNamespace(projects=None,jobs=pool,owner='owner',settings={'config':config,'inference_manager':manager},finish=Mock())
    async def fetch(pool_arg,uid,owner,kind):
        if kind=='project':return {'body':{'canvas':{'cards':[{'id':'b'*32,'type':'video'}]}}}
        return pool.rows[uid]
    with patch('backend.inference.owned',fetch),patch('backend.inference.discover_models',AsyncMock(return_value=[{'id':BY_ID[VIDEO]['remote_model']}])):
        asyncio.run(submit(h,'c'*32,{'request_id':'a'*32,'card_id':'b'*32,'model':VIDEO,'mode':'text','prompt':'film','output_storage':'cloud'}))
    saved=pool.rows['a'*32]['body']
    assert saved['output_storage']=='cloud' and saved['storage_profile_id']=='selected'
    assert saved['storage_profile_fingerprint']==storage.fingerprint(p)
    assert p['access_key_secret'] not in str(saved)


@pytest.mark.parametrize('cloud_mode',[False,True])
def test_cloud_storage_outputs_never_fall_back_to_disk(tmp_path,cloud_mode):
    body=job(IMAGE,output_storage='cloud',storage_profile_id='p',storage_profile_fingerprint='fingerprint')
    pool=Pool({'a':{'body':body}});manager=InferenceManager({'data_dir':tmp_path,'cloud_mode':cloud_mode},pool)
    async def store(config,pool,job,raw,mime,name,phase):
        assert raw==PNG
        await phase('uploading_output',bytes=len(raw),total_bytes=len(raw))
        await phase('verifying_output')
        return {'url':'https://cdn.example/saved.png','sha256':'digest'}
    with patch('backend.cloud_storage.store_generated',store):
        asyncio.run(manager.complete('a',body,[{'b64_json':base64.b64encode(PNG).decode()}],{}))
    assert pool.rows['a']['body']['outputs'][0]['remote_url']=='https://cdn.example/saved.png'
    assert not (tmp_path/'generated').exists()
    assert [p['remote_status'] for p in pool.patches if 'remote_status' in p]==['reading_output','uploading_output','verifying_output']


@pytest.mark.parametrize('elapsed_seconds', [12, 45])
def test_video_waits_for_cdn_from_first_receipt_even_after_restart(tmp_path, elapsed_seconds):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    links = ['https://cdn.example/first.mp4', 'https://cdn.example/second.mp4']
    response = {'task': {'status': 'completed', 'outputs': links}}
    body = job(output_storage='cloud', remote_task_id='already-billed')
    pool = Pool({'a': {'body': body}})
    manager = InferenceManager(config, pool)
    with patch('backend.inference.api', AsyncMock(return_value=response)) as request, \
         patch('backend.inference.time.time_ns', return_value=1_000_000_000) as now, \
         patch('backend.inference.asyncio.sleep', AsyncMock(side_effect=asyncio.CancelledError)) as wait, \
         patch.object(InferenceManager, 'store_outputs', AsyncMock(return_value=[{'remote_url': u} for u in links])) as store:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(manager.run('a', dict(body), None))
        wait.assert_awaited_once_with(30)
        store.assert_not_awaited()
        assert body['status'] == 'running' and body['remote_status'] == 'waiting_for_cdn'
        assert body['source_outputs'] == body['pending_outputs'] == links
        assert body['source_received_at'] == 1000 and not body.get('transfer_attempts')
        assert body['progress'] == {'phase': 'saving', 'transfer_at': 31000}

        now.return_value += elapsed_seconds * 1_000_000_000
        wait.reset_mock(side_effect=True)
        asyncio.run(InferenceManager(config, pool).run('a', copy.deepcopy(body), None))
        if elapsed_seconds < 30:
            wait.assert_awaited_once_with(30 - elapsed_seconds)
        else:
            wait.assert_not_awaited()
        request.assert_awaited_once()
        store.assert_awaited_once()
        assert store.await_args.args[2] == links
        assert body['status'] == 'completed' and body['transfer_attempts'] == 1


def test_transfer_failure_retries_save_without_resubmitting_generation(tmp_path):
    config={'data_dir':tmp_path};save_key(config,KEY)
    body=job(output_storage='cloud',storage_profile_id='p',remote_task_id='known')
    pool=Pool({'a':{'body':body}});manager=InferenceManager(config,pool)
    from backend.cloud_storage import StorageError
    with patch('backend.inference.api',AsyncMock(return_value={'task':{'status':'completed','outputs':['https://cdn.example/out.mp4']}})) as request, \
         patch('backend.inference.download_memory',AsyncMock(return_value=b'video')), \
         patch('backend.cloud_storage.fetch_generated_video',AsyncMock(return_value=None)), \
         patch('backend.cloud_storage.store_generated',AsyncMock(side_effect=[StorageError('verification failed'),{'url':'https://cdn.example/saved.mp4','sha256':'digest'}])), \
         patch('backend.inference.asyncio.sleep',AsyncMock()):
        asyncio.run(manager.run('a',body,None))
    assert pool.rows['a']['body']['status']=='completed'
    assert request.await_count==1 and all(len(c.args)==2 for c in request.await_args_list)
    assert not (tmp_path/'generated').exists()


@pytest.mark.parametrize('selected,expected', [('second','second'), ('missing',None), ('first',None)])
def test_card_submission_uses_selected_ak_without_default_fallback(tmp_path,selected,expected):
    from backend.inference import save_keys
    config={'data_dir':tmp_path}
    save_keys(config,{'active_key_id':'first','enabled_key_ids':['second'],'keys':[{'id':key,'name':key,'api_key':KEY+key,'models':[{'id':BY_ID[IMAGE]['remote_model']}]} for key in ('first','second')]})
    pool=Pool();manager=SimpleNamespace(lock=asyncio.Lock(),launch=Mock())
    h=SimpleNamespace(projects=None,jobs=pool,owner='owner',settings={'config':config,'inference_manager':manager},finish=Mock())
    async def fetch(pool_arg,uid,owner,kind):
        if kind=='project':return {'body':{'canvas':{'cards':[{'id':'b'*32,'type':'image'}]}}}
        return pool.rows[uid]
    data={'request_id':'a'*32,'card_id':'b'*32,'model':IMAGE,'mode':'text','prompt':'image','credential_id':selected}
    with patch('backend.inference.owned',fetch):
        if expected:asyncio.run(submit(h,'p',data))
        else:
            with pytest.raises(HTTPError):asyncio.run(submit(h,'p',data))
    if expected:assert pool.rows['a'*32]['body']['credential_id']==expected
    else:manager.launch.assert_not_called()

GPT_MODELS = [m for m in BY_ID.values() if m.get('image_api') == 'openai']


@pytest.mark.parametrize('model', GPT_MODELS, ids=lambda m: m['remote_model'])
@pytest.mark.parametrize('mode', ['text', 'image', 'reference', 'edit'])
def test_gpt_images_protocol_and_endpoint(model, mode, tmp_path):
    data = dict(prompt='A scene', image_urls='https://cdn.example/a.png\nhttps://cdn.example/b.png',
                quality='high', background='transparent', output_format='webp', n=2)
    payload = payload_for(model, mode, data)
    assert not {'response_format', 'watermark', 'optimize_prompt_options', 'image'} & payload.keys()
    assert payload['quality'] == 'high' and payload['n'] == 2
    if mode == 'text':
        assert 'images' not in payload
    else:
        assert payload['images'] == [{'image_url': u} for u in data['image_urls'].splitlines()]
    config = {'data_dir': tmp_path}; save_key(config, KEY)
    body = job(model['id']); pool = Pool({'a': {'body': body}})
    manager = InferenceManager(config, pool)
    with patch('backend.inference.api', AsyncMock(return_value={'data': [{'b64_json': base64.b64encode(PNG).decode()}]})) as request:
        asyncio.run(manager.run('a', body, payload))
    request.assert_awaited_once_with(KEY, '/v1/images/generations' if mode == 'text' else '/v1/images/edits', payload)
    assert pool.rows['a']['body']['status'] == 'completed'


@pytest.mark.parametrize('data', [dict(n=True), dict(n=0), dict(n=11), dict(n=1.5),
    dict(quality='xhigh'), dict(quality='standard'), dict(background='invalid'),
    dict(background='transparent', output_format='jpeg'), dict(size='1K'), dict(output_format='gif')])
def test_gpt_invalid_options_rejected_before_request(data):
    with pytest.raises(ValueError):
        payload_for(BY_ID['si:gpt-image-1'], 'text', dict(prompt='scene', **data))


def test_gpt_flare_max_quality_and_reference_limits():
    model = BY_ID['si:gpt-image-2.5-flare']
    assert payload_for(model, 'text', dict(prompt='scene', quality='max'))['quality'] == 'max'
    with pytest.raises(ValueError):
        payload_for(model, 'edit', dict(prompt='scene', image_urls='\n'.join(['https://cdn.example/a.png'] * 17)))
    with pytest.raises(ValueError):
        payload_for(model, 'edit', dict(prompt='scene'))


def test_webp_output_preserves_format_locally(tmp_path):
    raw = b'RIFF\x00\x00\x00\x00WEBPtest'
    body = job('si:gpt-image-2.5-flare'); pool = Pool({'a': {'body': body}})
    result = asyncio.run(InferenceManager({'data_dir': tmp_path}, pool).store_outputs('a', body,
        [{'b64_json': base64.b64encode(raw).decode()}]))
    assert result == [{'filename': 'a-0.webp', 'mime': 'image/webp'}]
    assert (tmp_path / 'generated/a-0.webp').read_bytes() == raw


@pytest.mark.parametrize('status', [400, 403])
def test_moderation_errors_are_classified_without_echoing_private_text(status):
    response=SimpleNamespace(body=json.dumps({'error': {'upstream_code':'moderation_blocked',
        'message':'Your request was rejected by the safety system. '+KEY+' private prompt',
        'param':None}, 'request_id':'req-safe-123'}).encode(), headers={})
    client=SimpleNamespace(fetch=AsyncMock(side_effect=HTTPClientError(status,response=response)))
    with patch('backend.inference.AsyncHTTPClient',return_value=client), pytest.raises(ProviderError) as error:
        asyncio.run(api(KEY,'/v1/images/generations',{'prompt':'private prompt'}))
    text=str(error.value)
    assert '内容审核拦截' in text and 'req-safe-123' in text
    assert KEY not in text and 'private prompt' not in text and error.value.code==status


@pytest.mark.parametrize('body,expected', [
    ({'error':{'code':'content_policy_violation'}}, '内容审核拦截：提示词或参考素材未通过服务商安全审核，请检查内容'),
    ({'error':{'message':'Your request was rejected by the safety system.'}}, '内容审核拦截：提示词或参考素材未通过服务商安全审核，请检查内容'),
    ({'error':{'param':'size','message':'secret'}}, '请求参数错误：请检查图片尺寸'),
    ({'error':{'param':'unexpected-private-field'}}, '请求被服务商拒绝，请在服务控制台查看具体原因'),
    ('not-json', '请求被服务商拒绝，请在服务控制台查看具体原因'),
    ([], '请求被服务商拒绝，请在服务控制台查看具体原因'),
])
def test_provider_error_classification_fallbacks(body,expected):
    from backend.inference import provider_error_message
    assert provider_error_message(400,json.dumps(body)) == expected


@pytest.mark.parametrize('request_id', ['secret with spaces', 'sk-secret123', KEY, '<script>'])
def test_provider_error_request_ids_are_filtered(request_id):
    from backend.inference import provider_error_message
    assert '请求编号' not in provider_error_message(400,{'request_id':request_id},key=KEY)


def test_success_status_with_provider_error_is_classified():
    response=SimpleNamespace(body=json.dumps({'error':{'upstream_code':'moderation_blocked'},'request_id':'req-safe'}).encode(),headers={})
    client=SimpleNamespace(fetch=AsyncMock(return_value=response))
    with patch('backend.inference.AsyncHTTPClient',return_value=client),pytest.raises(ProviderError) as error:
        asyncio.run(api(KEY,'/v1/images/generations',{'prompt':'scene'}))
    assert '内容审核拦截' in str(error.value) and 'req-safe' in str(error.value)


def test_qiniu_fetch_timeout_keeps_source_and_restart_only_retries_cloud_fetch(tmp_path):
    from backend import cloud_storage as storage
    from test_cloud_storage import profile
    config={'data_dir':tmp_path};save_key(config,KEY)
    p=profile();storage.save(config,{'active_profile_id':'q','profiles':{'q':p}})
    url='https://provider.example/video.mp4'
    body=job(output_storage='cloud',storage_profile_id='q',storage_profile_fingerprint=storage.fingerprint(p),remote_task_id='already-billed',owner_id='owner',project_id='c'*32)
    pool=Pool({'a':{'body':body}});manager=InferenceManager(config,pool)
    metadata={'fsize':1234,'mimeType':'video/mp4'}
    qiniu=SimpleNamespace(stat=Mock(side_effect=[(None,SimpleNamespace(status_code=612)),(metadata,SimpleNamespace(status_code=200))]),fetch=Mock(side_effect=TimeoutError('private source details')))
    with patch('backend.inference.api',AsyncMock(return_value={'task':{'status':'completed','outputs':[url]}})) as request, \
         patch('backend.inference.download_memory',AsyncMock(side_effect=AssertionError('backend must not download'))) as download, \
         patch('backend.cloud_storage.store_generated',AsyncMock(side_effect=AssertionError('backend must not upload'))) as upload, \
         patch.object(storage,'qiniu_manager',return_value=qiniu), \
         patch.object(storage,'verify_object'),patch.object(storage,'verify_public',AsyncMock(return_value=None)), \
         patch('backend.inference.asyncio.sleep',AsyncMock(side_effect=[None, asyncio.CancelledError])) as wait:
        with pytest.raises(asyncio.CancelledError):asyncio.run(manager.run('a',body,None))
        assert wait.await_count == 2 and wait.await_args.args == (5,)
        saved=copy.deepcopy(pool.rows['a']['body'])
        assert saved['pending_outputs']==[url] and saved['status']=='running'
        assert saved['failure']['stage']=='fetching_output'
        assert '不经过服务器转传' in saved['error'] and 'private source details' not in saved['error']
        # Simulate application restart using the persisted task, not a fresh submission.
        restarted=InferenceManager(config,pool)
        asyncio.run(restarted.run('a',saved,None))
        download.assert_not_awaited();upload.assert_not_awaited()
    assert request.await_count==1 and all(len(call.args)==2 for call in request.await_args_list)
    assert qiniu.fetch.call_count==1  # Timed-out fetch already reached Qiniu; stat reuses it.
    result=pool.rows['a']['body']
    assert result['status']=='completed' and result['pending_outputs'] is None
    assert result['outputs'][0]['transfer']=='remote_fetch'
    assert not (tmp_path/'generated').exists()


def test_qiniu_base64_video_is_not_uploaded_through_backend(tmp_path):
    from backend import cloud_storage as storage
    from test_cloud_storage import profile
    config={'data_dir':tmp_path};p=profile()
    storage.save(config,{'active_profile_id':'q','profiles':{'q':p}})
    body=job(output_storage='cloud',storage_profile_id='q',storage_profile_fingerprint=storage.fingerprint(p),owner_id='owner',project_id='c'*32)
    manager=InferenceManager(config,Pool())
    with patch('backend.inference.download_memory',AsyncMock()) as download,patch.object(storage,'store_generated',AsyncMock()) as upload:
        with pytest.raises(ValueError):asyncio.run(manager.store_outputs('a',body,[{'b64_json':base64.b64encode(b'video').decode()}]))
        download.assert_not_awaited();upload.assert_not_awaited()


def test_provider_result_links_are_persisted_before_transfer_and_survive_failure(tmp_path):
    body=job(IMAGE,output_storage='cloud')
    pool=Pool({'a':{'body':body}});manager=InferenceManager({'data_dir':tmp_path},pool)
    url='https://provider.example/result.png?token=temporary'
    async def blocked(*args):
        assert pool.rows['a']['body']['source_outputs']==[url]
        assert pool.rows['a']['body'].get('outputs',[])==[]
        raise ValueError('transfer unavailable')
    with patch.object(manager,'store_outputs',blocked), patch('backend.inference.asyncio.sleep', AsyncMock()) as wait:
        asyncio.run(manager.complete('a',body,[{'url':url},{'b64_json':'not-a-url'},{'url':'javascript:bad'}],{}))
    assert [call.args[0] for call in wait.await_args_list] == [5, 5]
    assert body['status'] == body['transfer_status'] == 'failed'
    assert body['transfer_attempts'] == 3 and 'transfer unavailable' not in body['error']
    assert pool.rows['a']['body']['source_outputs']==[url]


def test_stage_timeline_deduplicates_progress_and_preserves_first_result_timestamp(tmp_path):
    body=job(IMAGE,outputs=[])
    body['submitted_at']=1000
    pool=Pool({'a':{'body':body}});manager=InferenceManager({'data_dir':tmp_path},pool)
    async def check():
        with patch('backend.inference.time.time_ns',side_effect=[2000000000,3000000000,4000000000]):
            await manager.mark_stage('a',body,'source_received',once=True)
            await manager.mark_stage('a',body,'reading_output',item=1)
            await manager.mark_stage('a',body,'reading_output',item=1)
            await manager.mark_stage('a',body,'source_received',once=True)
            await manager.mark_stage('a',body,'verifying_output',item=1)
    asyncio.run(check())
    events=pool.rows['a']['body']['generation_timeline']
    assert [(e['stage'],e['at']) for e in events]==[('submitted',1000),('source_received',2000),('reading_output',3000),('verifying_output',4000)]


@pytest.mark.parametrize('remote,studiosize,extra_mode,limit', [
    ('dola-seedream-5-5-261028', '1.5K', 'edit', 10),
    ('dola-seedream-5-5-261028-ep', '1.5K', 'edit', 10),
    ('dola-seedream-5-0-flash-260915', '1.5K', 'edit', 10),
    ('dola-seedream-5-0-flash-260915-ep', '1.5K', 'edit', 10),
    ('seedream-5-0-260128', '3K', 'series', 14),
])
def test_new_seedream_model_parameters(remote, studiosize, extra_mode, limit):
    model = BY_ID['si:' + remote]
    assert model['ref_limit'] == limit
    assert model['name'] == remote
    source = 'https://cdn.example/reference.png'
    params = {'prompt': '一张蓝色海报', 'size': studiosize, 'output_format': 'png'}
    payload = payload_for(model, 'text', params)
    assert payload['model'] == remote and payload['size'] == studiosize
    assert payload['output_format'] == 'png'
    assert 'image' not in payload and 'optimize_prompt_options' not in payload
    payload = payload_for(model, extra_mode, {**params, 'image_urls': source})
    assert payload['image'] == [source]
    assert ('sequential_image_generation' in payload) == (extra_mode == 'series')
    with pytest.raises(ValueError):
        payload_for(model, 'text', {**params, 'optimize_mode': 'fast'})


def test_deleted_storage_profile_fails_video_transfer_without_retry(tmp_path):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    url = 'https://provider.example/video.mp4'
    body = job(output_storage='cloud', storage_profile_id='deleted',
               storage_profile_fingerprint='original', remote_task_id='already-billed',
               owner_id='owner', project_id='c'*32)
    pool = Pool({'a': {'body': body}})
    manager = InferenceManager(config, pool)
    response = {'task': {'status': 'completed', 'outputs': [url]}}
    with patch('backend.inference.api', AsyncMock(return_value=response)) as request, \
         patch('backend.inference.download_memory', AsyncMock()) as download, \
         patch('backend.inference.VIDEO_CDN_WAIT_SECONDS', 0), \
         patch('backend.inference.asyncio.sleep', AsyncMock(side_effect=AssertionError('unexpected retry'))) as sleep:
        asyncio.run(manager.run('a', body, None))

    result = pool.rows['a']['body']
    assert result['status'] == 'failed'
    assert result['remote_status'] == 'completed'
    assert result['progress'] == {'phase': 'transfer_failed'}
    assert result['transfer_status'] == 'failed'
    assert '云存储配置已更改或删除' in result['error']
    assert result['source_outputs'] == [url]
    request.assert_awaited_once()
    download.assert_not_awaited()
    sleep.assert_not_awaited()
