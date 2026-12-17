"""TokenMart H3 extensions and Kling Preview/Motion Control model definitions."""
import re
from urllib.parse import quote


MODELS = []
_RATIOS = ['16:9', '4:3', '1:1', '3:4', '9:16', '21:9']
_NATIVE_PATHS = {
    'minimax-h3-context-ir': '/v2/h3_context_ir',
    'minimax-h3-regeneration': '/v2/video_regeneration',
}
_NATIVE_STATUS = {
    'queued': 'pending', 'running': 'processing', 'succeeded': 'completed',
    'failed': 'failed', 'cancelled': 'cancelled',
}


def _video(remote, name, **details):
    MODELS.append(dict(id='si:' + remote, remote_model=remote, name=name, type='video',
                       provider='service-inference', **details))


for suffix, region in (('', '国际站'), ('-cn', '国内站')):
    _video('kling-4.5-preview' + suffix, f'Kling 4.5 Preview · {region}',
           native_api='kling', api_version='kling', kling_version='4.5-preview',
           modes=['text', 'image'], mode_labels={'image': '首帧 / 首尾帧'},
           resolutions=['1080p'], default_resolution='1080p', draft_final_resolutions=['1080p'],
           ratios=[*_RATIOS, 'adaptive'], default_ratio='adaptive',
           min_duration=3, max_duration=45, default_duration=5, duration_options=[],
           kling_omni_only=False, kling_audio='always', kling_last_frame=True, kling_hdr=False,
           ref_limit=2, image_ref_limit=2, video_ref_limit=0, audio_ref_limit=0,
           note='自带音频，3–45 秒。可先生成 480p 样片，14 天内转为 1080p 成片。两次渲染分别计费。')
    for version in ('2.6', '3.0'):
        _video(f'kling-motion-control-{version}{suffix}', f'Kling {version} 动作控制 · {region}',
               native_api='kling', api_version='kling', kling_version=version, kling_motion=True,
               modes=['reference'], mode_labels={'reference': '动作控制'},
               resolutions=['720p', '1080p'], default_resolution='720p', ratios=[],
               min_duration=1, max_duration=30, default_duration=-1, duration_options=[],
               kling_omni_only=False, kling_audio='off', kling_last_frame=False, kling_hdr=False,
               ref_limit=2, image_ref_limit=1, video_ref_limit=1, audio_ref_limit=0,
               note='上传一张角色图片和一段动作视频。朝向跟随图片时最多 10 秒，跟随视频时最多 30 秒。提示词可选。')


for variant, name in (
    ('highspeed', 'Highspeed'), ('lite', 'Lite'), ('max', 'Max'), ('max-turbo', 'Max Turbo'),
    ('context-ir', 'Context IR · 提示词增强'), ('regeneration', 'Regeneration · 2K 重制'),
):
    remote = 'minimax-h3-' + variant
    maximum = variant in ('max', 'max-turbo')
    turbo = variant == 'max-turbo'
    native = remote in _NATIVE_PATHS
    regeneration = variant == 'regeneration'
    resolutions = ['2K'] if regeneration else ['768P', '2K'] if native else ['480P', '768P']
    modes = ['edit'] if regeneration else ['text', 'image'] if turbo else ['text', 'image', 'reference']
    options = {}
    if native:
        options['native_api'] = 'minimax'
    if maximum:
        options['prompt_expansion_modes'] = ['balanced', 'disabled', 'quality']
    if regeneration:
        options['h3_regeneration'] = True
        note = ('重制 MiniMax H3 的 768P 原片。首个视频为原片，提示词和参考素材应与原任务相同。'
                '也可单独使用本 AK 近 7 天的原生 MiniMax 视频任务 ID，需上游开放权限。')
    elif variant == 'context-ir':
        options['output_type'] = 'text'
        note = '生成增强后的提示词，按文本用量计费。此步骤不会生成视频。'
    elif turbo:
        note = '仅支持文字或首尾帧输入。需使用参考素材时可选 H3 Lite。'
    else:
        note = '支持首尾帧或多元素参考。混合参考最多 12 项，参考视频和音频分别合计不超过 15 秒。'
    _video(remote, 'MiniMax H3 ' + name,
           video_api='h3', api_version='v1', modes=modes,
           mode_labels={'image': '首帧 / 首尾帧', 'reference': '多元素参考', 'edit': '768P 升至 2K'},
           resolutions=resolutions, default_resolution=resolutions[0] if native else '768P',
           ratios=_RATIOS, min_duration=5 if maximum else 4, max_duration=15,
           default_duration=-1 if regeneration else 5,
           ref_limit=2 if turbo else 13 if regeneration else 12, image_ref_limit=2 if turbo else 9,
           video_ref_limit=0 if turbo else 4 if regeneration else 3, audio_ref_limit=0 if turbo else 3,
           note=note, **options)


def submit_path(model):
    """Only prompt enhancement and regeneration use the MiniMax native API."""
    return _NATIVE_PATHS[model['remote_model']]


def query_path(task_id):
    return '/v2/query/video_generation/' + quote(task_id, safe='')


def _content(model, mode, data):
    from backend.inference import urls

    prompt = data.get('prompt')
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 7000:
        raise ValueError('请填写 MiniMax H3 提示词（最多 7000 字符）')
    content = [{'type': 'text', 'text': prompt}]

    def add(kind, role, values):
        field = kind + '_url'
        content.extend({'type': field, field: {'url': url}, 'role': role} for url in values)

    first = urls(data, 'first_frame', 1)
    last = urls(data, 'last_frame', 1)
    images = urls(data, 'image_urls', model['image_ref_limit'])
    videos = urls(data, 'video_urls', model['video_ref_limit'])
    audios = urls(data, 'audio_urls', model['audio_ref_limit'])
    if mode == 'text':
        if first or last or videos or audios or images:
            raise ValueError('请选择首尾帧或多元素参考模式')
    elif mode == 'image':
        if videos or audios or (images and (first or last or len(images) > 2)):
            raise ValueError('首尾帧不能和参考素材混用')
        if images:
            first, last = images[:1], images[1:]
        if not first:
            raise ValueError('请填写首帧图片 URL')
        add('image', 'first_frame', first)
        add('image', 'last_frame', last)
    else:
        if first or last:
            raise ValueError('参考素材不能和首尾帧混用')
        if mode == 'edit':
            if not videos:
                raise ValueError('请提供 MiniMax H3 768P 原片 URL 或原生任务 ID')
            add('video', 'base_video', videos[:1])
            videos = videos[1:]
        count = len(images) + len(videos) + len(audios)
        if count > 12 or (not count and mode == 'reference'):
            raise ValueError('多元素参考需提供 1–12 项素材')
        if audios and not (images or videos) and mode == 'reference':
            raise ValueError('H3 音频参考须搭配图片或视频')
        add('image', 'reference_image', images)
        add('video', 'reference_video', videos)
        add('audio', 'reference_audio', audios)
    return content


def payload(model, mode, data):
    """Translate Director parameters to H3 v1 or MiniMax native requests."""
    if mode not in model['modes']:
        raise ValueError('此 MiniMax H3 型号不支持该模式')
    resolution = data.get('resolution', model['default_resolution'])
    if resolution not in model['resolutions']:
        raise ValueError('此 MiniMax H3 型号不支持该分辨率')
    native = model.get('native_api') == 'minimax'
    result = {'model': 'MiniMax-H3' if native else model['remote_model'], 'resolution': resolution}
    if model.get('h3_regeneration') and data.get('source_task_id'):
        task_id = data['source_task_id']
        if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', task_id):
            raise ValueError('MiniMax 原生视频任务 ID 格式错误')
        if any(data.get(k) for k in ('first_frame', 'last_frame', 'image_urls', 'video_urls', 'audio_urls')):
            raise ValueError('请在原生任务 ID 和原片素材中选择一种重制方式')
        return {**result, 'source_task_id': task_id}
    result['content'] = _content(model, mode, data)
    if model.get('h3_regeneration'):
        return result
    duration = data.get('duration', model['default_duration'])
    if type(duration) is not int or not model['min_duration'] <= duration <= model['max_duration']:
        raise ValueError(f"视频时长需为 {model['min_duration']}–{model['max_duration']} 秒整数")
    result['duration'] = duration
    # Native H3 follows the frame if no ratio is supplied. Only v1 accepts 'adaptive'.
    if mode == 'image':
        if not native:
            result['ratio'] = 'adaptive'
    else:
        ratio = data.get('ratio', '16:9')
        adaptive = mode == 'reference' and not native and model['remote_model'] != 'minimax-h3-lite'
        if ratio not in _RATIOS and not (adaptive and ratio == 'adaptive'):
            raise ValueError('此 MiniMax H3 模式不支持该画面比例')
        result['ratio'] = ratio
    if model.get('prompt_expansion_modes') and 'prompt_expansion_mode' in data:
        expansion = data['prompt_expansion_mode']
        if expansion not in model['prompt_expansion_modes']:
            raise ValueError('MiniMax H3 提示词扩展选项不正确')
        result['extra'] = {'prompt_expansion_mode': expansion}
    return result


def task_response(response, task_id=None):
    """Normalize MiniMax v2 submission and polling; IR produces text, never media."""
    from backend.inference import ProviderError

    if task_id is None:
        identifier = response.get('task_id')
        if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', identifier):
            raise ProviderError('MiniMax 提交未返回任务 ID，请到控制台确认后再操作')
        return {'id': identifier, 'status': 'pending'}
    task = response.get('task')
    if not isinstance(task, dict) or task.get('id') != task_id:
        raise ProviderError('MiniMax 返回的任务 ID 与查询不符')
    status = task.get('status')
    if not isinstance(status, str) or status not in _NATIVE_STATUS:
        raise ProviderError('MiniMax 返回了无法识别的任务状态')
    result = {**task, 'status': _NATIVE_STATUS[status]}
    if result['status'] != 'completed':
        return result
    content = task.get('content')
    if not isinstance(content, dict):
        raise ProviderError('MiniMax 任务缺少结果内容')
    if task.get('task_type') == 'h3_context_ir' or task.get('modality') == 'text':
        prompt = content.get('prompt')
        if not isinstance(prompt, str) or not prompt.strip():
            raise ProviderError('MiniMax 未返回增强后的提示词')
        result['enhanced_prompt'] = prompt
    else:
        url = content.get('url')
        if not isinstance(url, str) or not url.strip():
            raise ProviderError('MiniMax 任务缺少成片地址')
        result['outputs'] = [url]
    return result
