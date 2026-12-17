import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend import inference, vendor_images
from backend.dialogue import language_models


GEMINI = 'si:gemini-nano-banana-3'
MINIMAX = 'si:MiniMax-H3-Image-Highspeed'
URL = 'https://cdn.example.org/one?signature=temporary'
SECOND = 'https://cdn.example.org/two.png'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jV3sAAAAASUVORK5CYII=')
JPEG = b'\xff\xd8\xff' + b'jpeg'


def image_part(raw, mime='image/png'):
    return {'inlineData': {'mimeType': mime, 'data': base64.b64encode(raw).decode()}}


@pytest.mark.parametrize('model', vendor_images.MODELS, ids=lambda m: m['remote_model'])
def test_image_model_discovery_and_text_generation(model):
    remote = model['remote_model']
    assert inference.BY_ID['si:' + remote] == model
    listing = [{'id': remote, 'type': 'llm'}]
    item, = inference.model_inventory(listing)
    assert item['type'] == 'image' and item['integrated']
    assert not language_models(listing)
    request = inference.payload_for(model, 'text', {'prompt': '画一只鸟', 'ratio': '3:2', 'size': '1K'})
    endpoint = vendor_images.submit_path(model, 'text')
    if remote.startswith('gemini-'):
        assert endpoint == f'/v1beta/models/{remote}:generateContent'
        assert request['contents'] == [{'role': 'user', 'parts': [{'text': '画一只鸟'}]}]
        config = request['generationConfig']
        assert config['responseModalities'] == ['IMAGE']
        assert config['imageConfig']['aspectRatio'] == '3:2'
        assert ('imageSize' in config['imageConfig']) == (len(model['sizes']) > 1)
    else:
        assert endpoint == '/v1/images/generations'
        assert request == dict(model=remote, prompt='画一只鸟', n=1, aspect_ratio='3:2',
                               area='1K', output_format='jpeg', response_format='url')
    assert asyncio.run(vendor_images.prepare(model, request)) == request


def test_minimax_edits_and_partial_results_keep_format_and_cost():
    model = inference.BY_ID[MINIMAX]
    data = dict(prompt='Combine <Picture 1> and <Picture 2>', image_urls=URL + '\n' + SECOND,
                n=10, size='4K', output_format='webp', output_compression=85)
    request = inference.payload_for(model, 'reference', data)
    assert vendor_images.submit_path(model, 'reference') == '/v1/images/edits'
    assert request['images'] == [{'image_url': URL}, {'image_url': SECOND}]
    assert request['output_format'] == 'webp' and request['output_compression'] == 85
    assert request['area'] == '4K' and request['n'] == 10 and 'size' not in request
    response = dict(data=[{'url': URL}, {'error': {'code': '1027'}}], output_format='webp',
                    usage={'generated_images': 1}, cost_usd=0.03)
    normalized = vendor_images.normalize(model, response)
    assert normalized['data'] == [{'url': URL, 'output_format': 'webp'}]
    assert normalized['cost_usd'] == 0.03 and normalized['usage'] == response['usage']
    with pytest.raises(ValueError, match='未返回有效图片'):
        vendor_images.normalize(model, {'data': [{'error': {'code': '1027'}}]})


@pytest.mark.parametrize('model_id,mode,options', [
    (GEMINI, 'text', {'n': 2}), (GEMINI, 'text', {'ratio': '99:1'}),
    (GEMINI, 'reference', {'image_urls': URL}), (GEMINI, 'image', {}),
    (GEMINI, 'image', {'image_urls': 'http://127.0.0.1/test'}),
    (GEMINI, 'reference', {'image_urls': '\n'.join([URL] * 15)}),
    ('si:gemini-2.5-flash-image', 'text', {'size': '2K'}),
    (MINIMAX, 'text', {'n': True}), (MINIMAX, 'text', {'n': 11}),
    (MINIMAX, 'image', {'image_urls': '\n'.join([URL] * 17)}),
    (MINIMAX, 'text', {'output_format': 'gif'}),
    (MINIMAX, 'text', {'output_compression': 101}),
])
def test_unsupported_requests_rejected_before_submission(model_id, mode, options):
    with pytest.raises(ValueError):
        inference.payload_for(inference.BY_ID[model_id], mode, {'prompt': 'test', **options})


def test_gemini_inline_input_preserves_order_and_excludes_private_urls():
    model = inference.BY_ID[GEMINI]
    request = inference.payload_for(model, 'reference', dict(
        prompt='将图一放入图二', image_urls=URL + '\n' + SECOND, size='4K'))
    with patch.object(vendor_images, '_read_reference', AsyncMock(side_effect=[JPEG, PNG])) as fetch:
        prepared = asyncio.run(vendor_images.prepare(model, request))
    assert [a.args[0] for a in fetch.await_args_list] == [URL, SECOND]
    assert 'signature' not in json.dumps(prepared)
    assert prepared['contents'][0]['parts'] == [image_part(JPEG, 'image/jpeg'), image_part(PNG),
                                                {'text': '将图一放入图二'}]
    assert prepared['generationConfig']['imageConfig'] == {'imageSize': '4K'}
    assert request['contents'][0]['parts'] == [{'text': '将图一放入图二'}]


def test_gemini_reference_download_rechecks_redirects_and_limits_encoded_size(monkeypatch):
    model = inference.BY_ID[GEMINI]
    request = inference.payload_for(model, 'image', {'prompt': 'test', 'image_urls': URL})
    response = SimpleNamespace(code=302, headers={'Location': 'https://localhost/secret.jpg'})
    with patch.object(vendor_images, 'SimpleAsyncHTTPClient') as client:
        client.return_value.fetch = AsyncMock(return_value=response)
        with pytest.raises(ValueError, match='参考图读取失败') as exc:
            asyncio.run(vendor_images.prepare(model, request))
        assert 'signature' not in str(exc.value)
        client.return_value.fetch.assert_awaited_once()
        client.return_value.close.assert_called_once()
    with patch.object(vendor_images, '_read_reference', AsyncMock(return_value=b'<html>no image</html>')):
        with pytest.raises(ValueError, match='PNG'):
            asyncio.run(vendor_images.prepare(model, request))
    monkeypatch.setattr(vendor_images, '_MAX_REQUEST', 500)
    with patch.object(vendor_images, '_read_reference', AsyncMock(return_value=PNG * 8)):
        with pytest.raises(ValueError, match='60 MB'):
            asyncio.run(vendor_images.prepare(model, request))


def test_gemini_only_accepts_final_image():
    model = inference.BY_ID[GEMINI]
    draft = dict(thought=True, **image_part(PNG))
    parts = [image_part(PNG), image_part(JPEG, 'image/jpeg'), draft, {'text': 'omitted'}]
    result = vendor_images.normalize(model, {'candidates': [{'content': {'parts': parts}}]})
    assert result['data'] == [{'b64_json': base64.b64encode(JPEG).decode(), 'output_format': 'jpeg'}]
    with pytest.raises(ValueError, match='未返回最终图片'):
        vendor_images.normalize(model, {'candidates': [{'content': {'parts': [draft]}}]})
    with pytest.raises(ValueError, match='图片格式无效'):
        vendor_images.normalize(model, {'candidates': [{'content': {'parts': [image_part(PNG, 'text/html')]}}]})


@pytest.mark.parametrize('identifier', [GEMINI, MINIMAX])
def test_vendor_worker_submits_only_once_and_archives_result(identifier, tmp_path):
    model = inference.BY_ID[identifier]
    params = {'prompt': 'red boat', 'image_urls': URL, 'size': '2K'}
    body = dict(model=identifier, type='image', mode='image', params=params, submitted_at=0)
    manager = inference.InferenceManager({'data_dir': tmp_path}, None)
    saved = {}
    manager.update = AsyncMock(side_effect=lambda job_id, **fields: saved.update(fields))
    job_id = 'a' * 32
    response = dict(_request_id='trace', cost_usd='0.04')
    if identifier == GEMINI:
        response.update(candidates=[{'content': {'parts': [image_part(PNG)]}}], usageMetadata={'totalTokenCount': 111})
    else:
        response.update(data=[{'b64_json': base64.b64encode(PNG).decode()}], usage={'total_tokens': 111})
    with patch.object(inference, 'load_key', return_value='test-key'), \
            patch.object(inference, 'api', AsyncMock(return_value=response)) as call, \
            patch.object(vendor_images, '_read_reference', AsyncMock(return_value=JPEG)) as fetch:
        asyncio.run(manager.run(job_id, body, inference.payload_for(model, 'image', params)))
    call.assert_awaited_once()
    key, path, sent = call.await_args.args
    assert key == 'test-key' and path == vendor_images.submit_path(model, 'image')
    if identifier == GEMINI:
        fetch.assert_awaited_once()
        assert sent['contents'][0]['parts'][0] == image_part(JPEG, 'image/jpeg')
    else:
        fetch.assert_not_awaited()
        assert sent['images'] == [{'image_url': URL}]
    assert saved['status'] == 'completed' and saved['remote_request_id'] == 'trace'
    assert saved['cost']['amount'] == '0.04' and saved['usage']['tokens'] == 111
    assert (tmp_path / 'generated' / (job_id + '-0.png')).read_bytes() == PNG
