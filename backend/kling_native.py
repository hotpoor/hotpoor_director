"""TokenMart's Kling API 2.0 request and task formats."""
import re
from urllib.parse import urlencode


ERROR_STATUS = {1000: 401, 1101: 402, 1103: 403, 1201: 400, 1203: 404, 1302: 429,
                5000: 503, 5001: 503, 5002: 503}
TASK_STATUS = {'submitted': 'pending', 'processing': 'processing', 'succeeded': 'completed', 'failed': 'failed'}


def submit_path(model, mode):
    if model.get('kling_motion'):
        return '/motion-control/' + model['remote_model'].replace('kling-motion-control-', 'kling-', 1)
    if mode == 'draft' and model.get('kling_version') == '4.5-preview':
        endpoint = 'draft-to-video'
    elif model['type'] == 'image':
        endpoint = 'image-generation'
    elif model['kling_omni_only'] or mode in ('reference', 'edit'):
        endpoint = 'omni-video'
    else:
        endpoint = {'text': 'text-to-video', 'image': 'image-to-video'}[mode]
    return '/' + endpoint + '/' + model['remote_model']


def query_path(task_id):
    return '/tasks?' + urlencode({'task_ids': task_id})


def draft_fields(task):
    """A 4.5 draft is identified by its output, not the submitted task."""
    outputs = task.get('outputs')
    if task.get('status') != 'completed' or not isinstance(outputs, list) or not outputs:
        return {}
    output = outputs[0]
    if not isinstance(output, dict):
        return {}
    identifier = output.get('id')
    expires = output.get('expires_at')
    if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', identifier):
        return {}
    if isinstance(expires, str) and re.fullmatch(r'[0-9]{13}', expires):
        expires = int(expires)
    if type(expires) is not int or not 10**12 <= expires < 10**13:
        return {}
    return {'kling_draft_id': identifier, 'draft_expires_at': expires}


def draft_payload(draft_job):
    identifier = draft_job.get('kling_draft_id')
    if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', identifier):
        raise ValueError('可灵未返回有效的样片输出 ID，无法转成片')
    return {'draft_id': identifier}


def task_response(response, task_id=None):
    from backend.inference import ProviderError

    data = response.get('data')
    if task_id is not None and isinstance(data, list):
        data = next((task for task in data if isinstance(task, dict) and task.get('id') == task_id), None)
        if data is None:
            raise ProviderError('可灵任务不存在、已过期或当前 AK 无权查询', 404)
    if (not isinstance(data, dict) or not isinstance(data.get('status'), str)
            or data.get('status') not in TASK_STATUS):
        raise ProviderError('可灵返回了无法识别的任务状态')
    if task_id is not None and data.get('id') != task_id:
        raise ProviderError('可灵返回的任务 ID 与查询不符')
    return {**data, 'status': TASK_STATUS[data['status']]}


def payload(model, mode, data):
    from backend.inference import urls

    prompt = data.get('prompt', '')
    contents = [{'type': 'prompt', 'text': prompt}] if prompt.strip() else []
    settings = {}

    def add(role, values, prefix):
        contents.extend({'type': role, 'url': url, 'id': f'{prefix}_{index}'}
                        for index, url in enumerate(values, 1))

    if model['type'] == 'image':
        resolution = data.get('size', model['sizes'][0])
        ratio = data.get('ratio', 'auto')
        if resolution not in model['sizes'] or ratio not in model['ratios']:
            raise ValueError('不支持的可灵图片分辨率或画面比例')
        images = urls(data, 'image_urls', model['ref_limit']) if mode != 'text' else []
        if mode in ('image','reference') and len(images) < (2 if mode == 'reference' else 1):
            raise ValueError('请填写足够的可灵参考图片')
        add('refer_image', images, 'image')
        settings.update(resolution=resolution, aspect_ratio=ratio)
        if mode == 'series':
            count = data.get('max_images', 4)
            if type(count) is not int or not 2 <= count <= 10:
                raise ValueError('可灵组图张数需为 2–10 的整数')
            settings.update(result_type='series', series_amount=count)
        else:
            count = data.get('n', 1)
            if type(count) is not int or not 1 <= count <= 9:
                raise ValueError('可灵生成张数需为 1–9 的整数')
            settings.update(result_type='single', n=count)
        return {'contents': contents, 'settings': settings}

    resolution = data.get('resolution', model['default_resolution'])
    if model.get('kling_version') == '4.5-preview':
        resolution = '480p' if data.get('draft') else '1080p'
    elif resolution not in model['resolutions']:
        raise ValueError('不支持的可灵视频分辨率')
    settings['resolution'] = resolution
    if model.get('kling_motion'):
        images, videos = urls(data, 'image_urls', 1), urls(data, 'video_urls', 1)
        if mode != 'reference' or not images or not videos or urls(data, 'audio_urls', 0):
            raise ValueError('动作控制需要一张角色图片和一段动作视频')
        orientation = data.get('character_orientation', 'image')
        if orientation not in ('image', 'video'):
            raise ValueError('角色朝向请选择跟随图片或跟随视频')
        settings['character_orientation'] = orientation
        contents.extend([{'type': 'image', 'url': images[0]}, {'type': 'video', 'url': videos[0]}])
        return {'contents': contents, 'settings': settings}
    duration = data.get('duration', model['default_duration'])
    if mode != 'edit':
        options = model['duration_options'] or ([5, 10] if model['kling_version'] == 'o1' and mode != 'reference' else [])
        if (type(duration) is not int or not model['min_duration'] <= duration <= model['max_duration']
                or options and duration not in options):
            raise ValueError('此可灵模型不支持所选时长')
        settings['duration'] = duration
    if mode in ('text','reference'):
        ratio = data.get('ratio', '16:9')
        ratios = model['ratios'] + (['adaptive'] if mode == 'reference' and model['kling_version'].startswith('4.0') else [])
        if ratio not in ratios:
            raise ValueError('不支持的可灵视频画面比例')
        settings['aspect_ratio'] = ratio
    videos = []
    if mode == 'image':
        first, last = urls(data, 'first_frame', 1), urls(data, 'last_frame', 1)
        if not first:
            raise ValueError('请填写首帧图片 URL')
        if last and not model['kling_last_frame']:
            raise ValueError('当前可灵模型仅支持首帧')
        if last and model['kling_version'] == '2.5-turbo' and resolution != '1080p':
            raise ValueError('Kling 2.5 Turbo 使用首尾帧时需要 1080p')
        add('first_frame', first, 'first_frame')
        add('last_frame', last, 'last_frame')
    elif mode in ('reference','edit'):
        images = urls(data, 'image_urls', model['image_ref_limit'])
        videos = urls(data, 'video_urls', 1 if mode == 'edit' else model['video_ref_limit'])
        if not images and not videos or mode == 'edit' and not videos:
            raise ValueError('请提供参考素材或一段待编辑视频')
        if (len(images) + len(videos) > model['ref_limit']
                or model['kling_version'] in ('o1','3.0-omni') and videos and len(images) > 4):
            raise ValueError('可灵参考素材超过当前模式支持的数量')
        add('refer_image', images, 'image')
        add('base_video' if mode == 'edit' else 'feature_video', videos, 'video')
    if model['kling_audio'] == 'optional':
        audio = data.get('generate_audio', False)
        if type(audio) is not bool:
            raise ValueError('可灵声音选项格式不正确')
        if audio and model['kling_version'] == '2.6' and resolution != '1080p':
            raise ValueError('Kling 2.6 有声视频需要 1080p')
        if audio and videos and model['kling_version'] == '3.0-omni':
            raise ValueError('Kling 3.0 Omni 使用参考视频时请选择无声')
        settings['audio'] = 'native' if audio else 'off'
    hdr = data.get('kling_hdr', False)
    if type(hdr) is not bool or hdr and (not model['kling_hdr'] or resolution == '720p'):
        raise ValueError('HDR 仅支持 Kling 4.0 的 1080p 和 4K')
    if hdr:
        settings['dynamic_range'] = 'hdr'
    if mode == 'text' and not model['kling_omni_only']:
        return {'prompt': data['prompt'], 'settings': settings}
    return {'contents': contents, 'settings': settings}
