"""Synchronous Gemini generateContent and MiniMax H3 image adapters."""
import base64
import json
from urllib.parse import urljoin

from tornado.httpclient import HTTPClientError, HTTPRequest
from tornado.simple_httpclient import SimpleAsyncHTTPClient

from backend.video_transfer import _PublicResolver


_RATIOS = ['auto', '1:1', '16:9', '9:16', '4:3', '3:4', '3:2', '2:3', '4:5', '5:4', '21:9']
_WIDE = _RATIOS + ['4:1', '1:4', '8:1', '1:8']
_SIZES = ['1K', '2K', '4K']
_MAX_REQUEST = 60_000_000  # TokenMart applies this limit after JSON and Base64 encoding.
_MODES = dict(text='文生图', image='图片编辑', reference='多图融合')
MODELS = []


# https://console.service-inference.ai/docs/nano-banana-api
# https://ai.google.dev/gemini-api/docs/image-generation
for remote, sizes, ratios, limit in (
    ('gemini-2.5-flash-image', ['1K'], _RATIOS, 3),
    ('gemini-3-pro-image', _SIZES, _RATIOS, 14),
    ('gemini-3-pro-image-preview', _SIZES, _RATIOS, 14),
    ('gemini-3.1-flash-image', _SIZES + ['512'], _WIDE, 14),
    ('gemini-3.1-flash-image-preview', _SIZES + ['512'], _WIDE, 14),
    ('gemini-3.1-flash-lite-image', ['1K'], _WIDE, 14),
    ('gemini-nano-banana-2.1', ['1K', '2K'], _WIDE, 14),
    ('gemini-nano-banana-3', _SIZES, _WIDE, 14),
):
    MODELS.append(dict(
        id='si:' + remote, remote_model=remote, name=remote, provider='service-inference',
        type='image', image_api='gemini', modes=list(_MODES), mode_labels=_MODES,
        sizes=sizes, ratios=ratios, default_ratio='auto', ref_limit=limit,
        note=f'Gemini 生图 · 单次生成 1 张。可按顺序提供最多 {limit} 张参考图，编码后请求总大小不能超过 60 MB。'))


# https://platform.minimax.io/docs/api-reference/image-generation-h3-edits
for remote in ('MiniMax-H3-Image', 'MiniMax-H3-Image-Highspeed'):
    MODELS.append(dict(
        id='si:' + remote, remote_model=remote, name=remote, provider='service-inference',
        type='image', image_api='minimax', modes=list(_MODES), mode_labels=_MODES,
        sizes=_SIZES, ratios=_RATIOS + ['3:1', '1:3', '2:1', '1:2'], default_ratio='auto',
        ref_limit=16, output_formats=['jpeg', 'png', 'webp'],
        note='MiniMax H3 生图 · 可按顺序用 <Picture 1> 等引用最多 16 张参考图。单次生成 1–10 张。'))


def submit_path(model, mode):
    if model['image_api'] == 'gemini':
        return '/v1beta/models/' + model['remote_model'] + ':generateContent'
    return '/v1/images/generations' if mode == 'text' else '/v1/images/edits'


def payload(model, mode, data, urls):
    """Check card parameters synchronously. Resolve Gemini bytes only inside a worker slot."""
    size = data.get('size', model['sizes'][0])
    ratio = data.get('ratio', model['default_ratio'])
    count = data.get('n', 1)
    if size not in model['sizes']:
        raise ValueError('不支持的图片分辨率')
    if ratio not in model['ratios']:
        raise ValueError('不支持的图片画面比例')
    images = urls(data, 'image_urls', model['ref_limit']) if mode != 'text' else []
    if mode != 'text' and not images:
        raise ValueError('请填写至少一张公网参考图片 URL')
    if mode == 'reference' and len(images) < 2:
        raise ValueError('多图融合请提供至少两张参考图')
    if model['image_api'] == 'gemini':
        if type(count) is not int or count != 1:
            raise ValueError('Gemini 单次生成 1 张图片')
        # Fixed-resolution versions do not accept imageSize.
        image = {'imageSize': size} if len(model['sizes']) > 1 else {}
        if ratio != 'auto':
            image['aspectRatio'] = ratio
        config = {'responseModalities': ['IMAGE']}
        if image:
            config['imageConfig'] = image
        result = dict(contents=[dict(role='user', parts=[dict(text=data['prompt'])])],
                      generationConfig=config)
        if images:
            result['_image_urls'] = images
        return result

    if type(count) is not int or not 1 <= count <= 10:
        raise ValueError('生成张数需为 1–10 的整数')
    fmt = data.get('output_format', 'jpeg')
    if fmt not in model['output_formats']:
        raise ValueError('此模型不支持该输出格式')
    # URL results avoid the provider's combined pixel ceiling for multi-image Base64.
    result = dict(model=model['remote_model'], prompt=data['prompt'], n=count,
                  area=size, aspect_ratio=ratio, output_format=fmt, response_format='url')
    if fmt != 'png' and 'output_compression' in data:
        compression = data['output_compression']
        if type(compression) is not int or not 0 <= compression <= 100:
            raise ValueError('压缩质量需为 0–100 的整数')
        result['output_compression'] = compression
    if images:
        result['images'] = [dict(image_url=url) for url in images]
    return result


async def _read_reference(url, byte_limit):
    """User URLs must resolve to public addresses on the actual connection, including redirects."""
    from backend.inference import public_url

    resolver = _PublicResolver()
    client = SimpleAsyncHTTPClient(force_instance=True, resolver=resolver, max_body_size=byte_limit)
    try:
        for _ in range(5):
            request = HTTPRequest(public_url(url), follow_redirects=False, decompress_response=False,
                                  connect_timeout=15, request_timeout=60)
            response = await client.fetch(request, raise_error=False)
            if response.code == 200:
                return response.body
            if response.code not in (301, 302, 303, 307, 308) or not response.headers.get('Location'):
                break
            url = urljoin(url, response.headers['Location'])
        raise ValueError('参考图下载失败')
    finally:
        client.close()
        resolver.close()


def _mime(raw):
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if raw.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
        return 'image/webp'
    raise ValueError('Gemini 参考图仅支持 PNG、JPEG 和 WebP 图片')


async def prepare(model, payload):
    if model['image_api'] != 'gemini' or '_image_urls' not in payload:
        return payload
    body = payload.copy()
    images = body.pop('_image_urls')
    message = body['contents'][0]
    parts = []
    # json.dumps in inference.api uses ensure_ascii=True. Reserve overhead per part.
    remaining = _MAX_REQUEST - len(json.dumps(body)) - 64 * len(images)
    for index, url in enumerate(images, 1):
        limit = remaining // 4 * 3
        if limit <= 0:
            raise ValueError('参考图编码后请求超过 60 MB，请压缩图片或减少张数')
        try:
            raw = await _read_reference(url, limit)
        except (HTTPClientError, OSError, ValueError):
            raise ValueError(f'第 {index} 张参考图读取失败，请检查公网链接和文件大小，尚未提交生成') from None
        if len(raw) > limit:
            raise ValueError('参考图编码后请求超过 60 MB，请压缩图片或减少张数')
        mime = _mime(raw)
        encoded = base64.b64encode(raw).decode('ascii')
        remaining -= len(encoded)
        parts.append({'inlineData': {'mimeType': mime, 'data': encoded}})
    body['contents'] = [{**message, 'parts': parts + message['parts']}]
    return body


def normalize(model, response):
    """Keep accounting fields and convert the final images to Director's normal storage format."""
    if model['image_api'] == 'minimax':
        fmt = response.get('output_format')
        outputs = []
        for item in response.get('data') or []:
            if isinstance(item, dict) and not item.get('error') and (item.get('url') or item.get('b64_json')):
                outputs.append({'output_format': fmt, **item})
        if not outputs:
            raise ValueError('MiniMax 未返回有效图片，请查看服务商任务记录')
        return {**response, 'data': outputs}

    for candidate in response.get('candidates') or []:
        content = candidate.get('content') if isinstance(candidate, dict) else None
        parts = content.get('parts') if isinstance(content, dict) else None
        # Earlier image parts can be drafts. Only the last non-thought image is final.
        for part in reversed(parts if isinstance(parts, list) else []):
            if not isinstance(part, dict) or part.get('thought'):
                continue
            blob = part.get('inlineData') or part.get('inline_data')
            if not isinstance(blob, dict):
                continue
            mime = blob.get('mimeType') or blob.get('mime_type')
            data = blob.get('data')
            if mime not in ('image/jpeg', 'image/png', 'image/webp') or not isinstance(data, str) or not data:
                raise ValueError('Gemini 返回的图片格式无效')
            usage = dict(response.get('usageMetadata') or {})
            if 'totalTokenCount' in usage:
                usage['total_tokens'] = usage['totalTokenCount']
            return {**response, 'usage': usage, 'data': [dict(b64_json=data, output_format=mime[6:])]}
    raise ValueError('Gemini 未返回最终图片，请检查提示词和参考图后再试')
