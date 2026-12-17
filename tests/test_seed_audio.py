"""Exercise the native audio adapter without a key, network or paid generation."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from backend import inference, seed_audio

AUDIO = 'https://media.example.com/voice.mp3'
VIDEO = 'https://media.example.com/clip.mp4'
IMAGE = 'https://media.example.com/still.png'
MODEL = seed_audio.MODELS[0]


@pytest.mark.parametrize('model', seed_audio.MODELS, ids=lambda m: m['remote_model'])
def test_seed_audio_registry_and_text_request(model):
    assert inference.BY_ID['si:' + model['remote_model']] == model
    assert model['type'] == 'audio'
    assert model['modes'] == ['text', 'reference', 'edit', 'series']
    assert model['output_formats'] == ['mp3', 'wav']
    assert len(model['target_languages']) == len(model['language_labels']) == 30
    assert inference.model_inventory([{'id': model['remote_model'], 'type': 'llm'}]) == [
        dict(id=model['remote_model'], type='audio', integrated=True, name=model['name'])]
    prompt = '风' * 10000
    result = inference.payload_for(model, 'text', dict(prompt=prompt, output_format='wav',
                                                        sample_rate=48000, watermark=True))
    assert result == dict(model=model['remote_model'], content=[{'type': 'text', 'text': prompt}],
                          audio_config={'sample_rate': 48000}, output_format='wav', watermark=True)


def test_multimodal_audio_preserves_reference_order_and_image_exclusivity():
    tracks = [f'https://media.example.com/{n}.wav' for n in range(6)]
    result = inference.payload_for(MODEL, 'reference',
                                   dict(prompt='配乐', audio_urls='\n'.join(tracks), video_urls=VIDEO))
    assert result['content'][1:-1] == [
        dict(type='audio_url', audio_url={'url': url}, role='reference_audio') for url in tracks]
    assert result['content'][-1] == dict(type='video_url', video_url={'url': VIDEO}, role='reference_video')
    result = inference.payload_for(MODEL, 'reference', dict(prompt='环境声', image_urls=IMAGE))
    assert result['content'][1] == dict(type='image_url', image_url={'url': IMAGE}, role='reference_image')
    assert result['output_format'] == 'mp3' and result['audio_config'] == {'sample_rate': 44100}
    assert result['watermark'] is False


def test_separation_and_dubbing_use_different_roles_and_only_request_audio():
    result = inference.payload_for(MODEL, 'edit', dict(prompt='分离人声和背景音乐', audio_urls=AUDIO))
    assert result['content'][1] == dict(type='audio_url', audio_url={'url': AUDIO}, role='separate_audio')
    assert 'dubbing_config' not in result
    dubbed = inference.payload_for(MODEL, 'series', dict(video_urls=VIDEO, target_language='pt-BR'))
    assert dubbed['content'] == [dict(type='video_url', video_url={'url': VIDEO}, role='dubbing_video')]
    assert dubbed['dubbing_config'] == {'target_language': 'pt-BR'}
    assert 'include' not in dubbed


@pytest.mark.parametrize('mode,fields', [
    ('text', {}), ('text', dict(prompt='风' * 10001)), ('text', dict(prompt='声', image_urls=IMAGE)),
    ('text', dict(prompt='测试', output_format='ogg')), ('text', dict(prompt='声', sample_rate=22050)),
    ('text', dict(prompt='声', sample_rate='44100')), ('text', dict(prompt='声', watermark='false')),
    ('reference', dict(prompt='环境音')), ('reference', dict(audio_urls=AUDIO)),
    ('reference', dict(prompt='声', audio_urls=AUDIO, image_urls=IMAGE)),
    ('reference', dict(prompt='声', video_urls=VIDEO, image_urls=IMAGE)),
    ('reference', dict(prompt='声', video_urls=VIDEO + '\n' + VIDEO)),
    ('reference', dict(prompt='声', image_urls=IMAGE + '\n' + IMAGE)),
    ('reference', dict(prompt='声', audio_urls='\n'.join([AUDIO] * 7))),
    ('reference', dict(prompt='声', audio_urls='http://127.0.0.1/voice.mp3')),
    ('edit', dict(prompt='人声')), ('edit', dict(prompt=' ', audio_urls=AUDIO)),
    ('edit', dict(prompt='人声', audio_urls=AUDIO, video_urls=VIDEO)),
    ('edit', dict(prompt='人声', audio_urls=AUDIO + '\n' + AUDIO)),
    ('series', dict(video_urls=VIDEO)), ('series', dict(target_language='zh')),
    ('series', dict(video_urls=VIDEO, target_language='xx')),
    ('series', dict(video_urls=VIDEO, target_language='zh', prompt='翻配')),
    ('series', dict(video_urls=VIDEO, target_language='zh', audio_urls=AUDIO)),
    ('series', dict(video_urls=VIDEO, target_language='zh', image_urls=IMAGE)),
])
def test_invalid_audio_request_is_rejected_before_submission(mode, fields):
    with pytest.raises(ValueError):
        inference.payload_for(MODEL, mode, fields)


@pytest.mark.parametrize('response', [
    None, {}, {'content': {'video_url': VIDEO}}, {'content': {'audios': []}},
    {'content': {'audios': [{'url': AUDIO}, None]}},
    {'content': {'audios': [{'url': 'http://localhost/private.mp3'}]}},
    {'content': {'audios': [{'url': AUDIO}] * 7}},
    {'content': {'audios': [{'url': AUDIO}]}, 'error': {'message': 'provider failure'}},
])
def test_malformed_or_partial_response_is_not_published(response):
    with pytest.raises(ValueError):
        seed_audio.outputs(response)


@pytest.mark.parametrize('extension,mime', [('mp3', 'audio/mpeg'), ('wav', 'audio/wav')])
def test_separation_archives_all_tracks_without_video_polling(tmp_path, extension, mime):
    params = dict(audio_urls=AUDIO, prompt='分离所有音轨', output_format=extension)
    payload = inference.payload_for(MODEL, 'edit', params)
    urls = [f'https://media.example.com/{n}.{extension}' for n in range(6)]
    content = {'audios': [{'url': url, 'type': 'speaker'} for url in urls], 'video_url': VIDEO}
    manager = inference.InferenceManager({'data_dir': tmp_path}, None)
    manager.update = AsyncMock()
    job_id = 'b' * 32
    job = dict(model=MODEL['id'], type='audio', mode='edit', params=params, submitted_at=0)
    with patch.object(inference, 'load_key', return_value='mock'), \
         patch.object(inference, 'api', AsyncMock(return_value={'content': content,
                                                               'usage': {'duration_ms': 12000}})) as send, \
         patch.object(inference, 'download', AsyncMock()) as download:
        asyncio.run(manager.run(job_id, job, payload))
    send.assert_awaited_once_with('mock', '/api/v3/contents/generations', payload)
    assert [call.args[0] for call in download.await_args_list] == urls
    final = manager.update.await_args.kwargs
    assert final['status'] == 'completed'
    assert final['usage']['duration_ms'] == 12000
    assert final['outputs'] == [dict(filename=f'{job_id}-{n}.{extension}', mime=mime) for n in range(6)]


@pytest.mark.parametrize('extension,mime', [('mp3', 'audio/mpeg'), ('wav', 'audio/wav')])
def test_audio_in_web_mode_uses_the_bound_cloud_storage(extension, mime):
    manager = inference.InferenceManager({'cloud_mode': True}, None)
    manager.update = AsyncMock()
    body = dict(type='audio', storage_profile_id='test', params={'output_format': extension})
    upload = AsyncMock(return_value={'url': AUDIO, 'sha256': 'fixture'})
    with patch.object(inference, 'download_memory', AsyncMock(return_value=b'audio')), \
         patch('backend.cloud_storage.store_generated', upload):
        files = asyncio.run(manager.store_outputs('job', body, [{'url': AUDIO}]))
    assert upload.await_args.args[3:6] == (b'audio', mime, 'job-0')
    assert files == [{'remote_url': AUDIO, 'mime': mime, 'size': 5, 'sha256': 'fixture'}]
