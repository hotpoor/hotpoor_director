"""Offline protocol checks for the H3 and Kling video families."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from backend import extra_video, inference, kling_native
from backend.inference import ProviderError


MODELS = {model['remote_model']: model for model in extra_video.MODELS}
IMAGE = 'https://cdn.example.com/frame.png'
VIDEO = 'https://cdn.example.com/source.mp4'
AUDIO = 'https://cdn.example.com/voice.wav'


@pytest.mark.parametrize('suffix', ['', '-cn'])
@pytest.mark.parametrize('version', ['2.6', '3.0'])
def test_motion_control_requires_character_and_motion_without_duration(version, suffix):
    model = MODELS[f'kling-motion-control-{version}{suffix}']
    assert kling_native.submit_path(model, 'reference') == f'/motion-control/kling-{version}{suffix}'
    fields = dict(image_urls=IMAGE, video_urls=VIDEO, resolution='1080p', character_orientation='video')
    result = kling_native.payload(model, 'reference', dict(fields, duration=10, ratio='3:4'))
    assert result == {
        'contents': [{'type': 'image', 'url': IMAGE}, {'type': 'video', 'url': VIDEO}],
        'settings': {'character_orientation': 'video', 'resolution': '1080p'},
    }
    described = kling_native.payload(model, 'reference', dict(fields, prompt='slow steps'))
    assert described['contents'][0] == {'type': 'prompt', 'text': 'slow steps'}
    for invalid in [dict(image_urls=''), dict(video_urls=''), dict(image_urls=IMAGE + '\n' + IMAGE),
                    dict(audio_urls=AUDIO), dict(character_orientation='none'), dict(resolution='4k')]:
        with pytest.raises(ValueError):
            kling_native.payload(model, 'reference', {**fields, **invalid})


@pytest.mark.parametrize('suffix', ['', '-cn'])
def test_preview_uses_output_id_for_draft_render(suffix):
    model = MODELS['kling-4.5-preview' + suffix]
    assert kling_native.submit_path(model, 'text') == '/text-to-video/kling-4.5-preview' + suffix
    assert kling_native.submit_path(model, 'image') == '/image-to-video/kling-4.5-preview' + suffix
    draft = kling_native.payload(model, 'text', dict(prompt='waves', duration=45, ratio='adaptive', draft=True))
    assert draft == {'prompt': 'waves', 'settings': {'duration': 45, 'resolution': '480p', 'aspect_ratio': 'adaptive'}}
    full = kling_native.payload(model, 'image', dict(prompt='waves', first_frame=IMAGE, last_frame=IMAGE,
                                                     resolution='480p', draft=False, duration=3))
    assert full['settings'] == {'duration': 3, 'resolution': '1080p'}
    assert [part['type'] for part in full['contents']] == ['prompt', 'first_frame', 'last_frame']
    for duration in (2, 46, True, 3.5):
        with pytest.raises(ValueError):
            kling_native.payload(model, 'text', dict(prompt='waves', duration=duration))
    output = {'id': 'render123', 'url': VIDEO, 'expires_at': 1800000000000}
    task = kling_native.task_response({'data': [{'id': 'job123', 'status': 'succeeded', 'outputs': [output]}]},
                                      'job123')
    fields = kling_native.draft_fields(task)
    assert fields == {'kling_draft_id': 'render123', 'draft_expires_at': 1800000000000}
    assert kling_native.submit_path(model, 'draft') == '/draft-to-video/kling-4.5-preview' + suffix
    assert kling_native.draft_payload(fields) == {'draft_id': 'render123'}
    assert kling_native.draft_fields({'status': 'completed', 'outputs': [{'url': VIDEO}]}) == {}
    with pytest.raises(ValueError):
        kling_native.draft_payload({'remote_task_id': 'job123'})


@pytest.mark.parametrize('variant', ['highspeed', 'lite', 'max', 'max-turbo'])
def test_h3_variants_accept_frames_and_validate_capabilities(variant):
    model = MODELS['minimax-h3-' + variant]
    minimum = 5 if variant.startswith('max') else 4
    fields = dict(prompt='waves', duration=minimum, resolution='480P', ratio='4:3')
    result = extra_video.payload(model, 'text', fields)
    assert result == {'model': model['remote_model'], 'duration': minimum, 'resolution': '480P',
                      'content': [{'type': 'text', 'text': 'waves'}], 'ratio': '4:3'}
    for invalid in [dict(duration=minimum-1), dict(duration=16), dict(resolution='2K'), dict(ratio='adaptive'),
                    dict(prompt='x' * 7001), dict(duration=True)]:
        with pytest.raises(ValueError):
            extra_video.payload(model, 'text', {**fields, **invalid})
    image = extra_video.payload(model, 'image', dict(fields, first_frame=IMAGE, last_frame=IMAGE))
    assert image['ratio'] == 'adaptive'
    assert [item.get('role') for item in image['content']] == [None, 'first_frame', 'last_frame']
    for bad in [dict(last_frame=IMAGE), dict(first_frame=IMAGE, video_urls=VIDEO),
                dict(first_frame=IMAGE, image_urls=IMAGE), dict(first_frame='http://127.0.0.1/i.jpg')]:
        with pytest.raises(ValueError):
            extra_video.payload(model, 'image', {**fields, **bad})
    if variant.startswith('max'):
        expanded = extra_video.payload(model, 'text', dict(fields, prompt_expansion_mode='quality'))
        assert expanded['extra'] == {'prompt_expansion_mode': 'quality'}
        with pytest.raises(ValueError):
            extra_video.payload(model, 'text', dict(fields, prompt_expansion_mode='unknown'))


def test_h3_mixed_references_limits_and_variant_exceptions():
    fields = dict(prompt='waves', image_urls=IMAGE, video_urls=VIDEO, audio_urls=AUDIO, ratio='adaptive')
    model = MODELS['minimax-h3-highspeed']
    result = extra_video.payload(model, 'reference', fields)
    assert [item.get('role') for item in result['content']] == [
        None, 'reference_image', 'reference_video', 'reference_audio']
    for invalid in [dict(image_urls='', video_urls=''), dict(image_urls='\n'.join([IMAGE] * 10)),
                    dict(image_urls='\n'.join([IMAGE] * 9), video_urls='\n'.join([VIDEO] * 3)),
                    dict(first_frame=IMAGE), dict(audio_urls='\n'.join([AUDIO] * 4))]:
        with pytest.raises(ValueError):
            extra_video.payload(model, 'reference', {**fields, **invalid})
    with pytest.raises(ValueError):
        extra_video.payload(MODELS['minimax-h3-max-turbo'], 'reference', fields)
    with pytest.raises(ValueError):
        extra_video.payload(MODELS['minimax-h3-lite'], 'reference', fields)
    assert extra_video.payload(MODELS['minimax-h3-lite'], 'reference', dict(fields, ratio='9:16'))['ratio'] == '9:16'


def test_minimax_native_regeneration_chooses_only_one_source():
    model = MODELS['minimax-h3-regeneration']
    assert extra_video.submit_path(model) == '/v2/video_regeneration'
    supplied = dict(prompt='waves', video_urls=VIDEO + '\n' + VIDEO, image_urls=IMAGE)
    result = extra_video.payload(model, 'edit', supplied)
    assert result['model'] == 'MiniMax-H3' and result['resolution'] == '2K'
    assert 'duration' not in result and 'ratio' not in result
    assert [item.get('role') for item in result['content']] == [None, 'base_video', 'reference_image', 'reference_video']
    task = extra_video.payload(model, 'edit', {'source_task_id': '1234'})
    assert task == {'model': 'MiniMax-H3', 'resolution': '2K', 'source_task_id': '1234'}
    for bad in [dict(supplied, source_task_id='1234'), dict(supplied, video_urls=''),
                dict(supplied, resolution='768P'), {'source_task_id': '../../other'}]:
        with pytest.raises(ValueError):
            extra_video.payload(model, 'edit', bad)


def test_minimax_native_text_and_video_results_use_distinct_output_fields():
    model = MODELS['minimax-h3-context-ir']
    assert extra_video.submit_path(model) == '/v2/h3_context_ir'
    assert extra_video.payload(model, 'text', {'prompt': 'waves'})['model'] == 'MiniMax-H3'
    assert extra_video.task_response({'task_id': '1234'}) == {'id': '1234', 'status': 'pending'}
    assert extra_video.query_path('1234') == '/v2/query/video_generation/1234'
    base = dict(id='1234', status='succeeded')
    text = dict(base, task_type='h3_context_ir', content={'prompt': 'enhanced'}, usage={'total_tokens': 12})
    response = extra_video.task_response({'task': text}, '1234')
    assert response['enhanced_prompt'] == 'enhanced' and response['usage']['total_tokens'] == 12
    assert response['status'] == 'completed' and 'outputs' not in response
    video = dict(base, task_type='regeneration', content={'url': VIDEO})
    assert extra_video.task_response({'task': video}, '1234')['outputs'] == [VIDEO]
    for status, normalized in [('queued', 'pending'), ('running', 'processing'),
                               ('failed', 'failed'), ('cancelled', 'cancelled')]:
        assert extra_video.task_response({'task': dict(base, status=status)}, '1234')['status'] == normalized
    with pytest.raises(ProviderError):
        extra_video.task_response({'task_id': ''})
    for invalid in [dict(text, id='5678'), dict(text, content={}), dict(video, content={}), dict(video, status='?')]:
        with pytest.raises(ProviderError):
            extra_video.task_response({'task': invalid}, '1234')


@pytest.mark.parametrize('resume', [False, True])
@pytest.mark.parametrize('name,mode,fields,submit_path', [
    ('minimax-h3-context-ir', 'text', {'prompt': 'waves'}, '/v2/h3_context_ir'),
    ('minimax-h3-regeneration', 'edit', {'source_task_id': '4321'}, '/v2/video_regeneration'),
    ('kling-motion-control-3.0-cn', 'reference', {'video_urls': VIDEO, 'image_urls': IMAGE},
     '/motion-control/kling-3.0-cn'),
    ('kling-4.5-preview', 'text', {'prompt': 'waves', 'draft': True}, '/text-to-video/kling-4.5-preview'),
])
def test_native_manager_routing_and_recovery(monkeypatch, name, mode, fields, submit_path, resume):
    model = inference.BY_ID['si:' + name]
    params = inference.payload_for(model, mode, fields)
    manager = inference.InferenceManager({}, None)
    saved = {}

    async def save(job_id, **patch):
        saved.update(patch)

    monkeypatch.setattr(manager, 'update', save)
    store = AsyncMock(return_value=['local.mp4'])
    monkeypatch.setattr(manager, 'store_outputs', store)
    monkeypatch.setattr(inference, 'load_key', lambda *args: 'fixture')
    enhanced = model.get('output_type') == 'text'
    task = dict(id='1234', status='succeeded')
    if model['native_api'] == 'minimax':
        submitted = {'task_id': '1234'}
        if enhanced:
            task.update(task_type='h3_context_ir', content={'prompt': 'enhanced'}, usage={'total_tokens': 30})
        else:
            task.update(task_type='regeneration', content={'url': VIDEO})
        queried = {'task': task}
        query_path = '/v2/query/video_generation/1234'
    else:
        submitted = {'data': {'id': '1234', 'status': 'submitted'}, 'code': 0}
        output = {'type': 'video', 'url': VIDEO, 'id': 'output1'}
        if fields.get('draft'):
            output['expires_at'] = 1800000000000
        queried = {'data': [dict(task, outputs=[output])], 'code': 0}
        query_path = '/tasks?task_ids=1234'
    api = AsyncMock(side_effect=[queried] if resume else [submitted, queried])
    monkeypatch.setattr(inference, 'api', api)
    body = dict(model=model['id'], type='video', mode=mode, params=fields, submitted_at=1)
    if resume:
        body['remote_task_id'] = '1234'
    asyncio.run(asyncio.wait_for(manager.run('a' * 32, body, None if resume else params), 2))
    assert [call.args[1] for call in api.await_args_list] == ([query_path] if resume else [submit_path, query_path])
    assert saved['status'] == 'completed'
    if enhanced:
        store.assert_not_awaited()
        assert saved['enhanced_prompt'] == 'enhanced' and saved['usage']['total_tokens'] == 30
    else:
        store.assert_awaited_once()
        assert saved['outputs'] == ['local.mp4']
    if fields.get('draft'):
        assert saved['kling_draft_id'] == 'output1' and saved['draft_expires_at'] == 1800000000000
