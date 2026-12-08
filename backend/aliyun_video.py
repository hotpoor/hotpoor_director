"""TokenMart's Aliyun video generation and task response format."""

from urllib.parse import quote


SUBMIT_PATH = '/api/v1/services/aigc/video-generation/video-synthesis'
TASK_PATH = '/api/v1/tasks/'
STATUSES = {
    'PENDING': 'pending',
    'RUNNING': 'running',
    'SUCCEEDED': 'completed',
    'FAILED': 'failed',
    'CANCELED': 'canceled',
    'CANCELLED': 'canceled',
    'UNKNOWN': 'failed',
}


def query_path(task_id):
    return TASK_PATH + quote(task_id, safe='')


def payload(model, mode, data, urls):
    resolution = data.get('resolution', model['default_resolution'])
    if resolution not in model['resolutions']:
        raise ValueError('不支持的分辨率')
    parameters = {'resolution': resolution.upper()}
    input_data = {'prompt': data['prompt']}
    media = []
    all_in_one = model.get('aliyun_all_in_one')

    def add(field, role, limit):
        media.extend({'type': role, 'url': url} for url in urls(data, field, limit))

    if mode == 'image':
        add('first_frame', 'first_frame', 1)
        add('last_frame', 'last_frame', 1 if all_in_one else 0)
        if not media:
            raise ValueError('请填写首帧或尾帧图片 URL' if all_in_one else '请填写首帧图片 URL')
    elif mode == 'reference':
        add('image_urls', 'reference_image', model['image_ref_limit'])
        add('video_urls', 'reference_video', model['video_ref_limit'])
        add('audio_urls', 'reference_audio', model['audio_ref_limit'])
        if not media:
            raise ValueError('请填写至少一项参考素材 URL')
    elif mode == 'edit':
        add('video_urls', 'reference_video' if all_in_one else 'video', 1)
        if not media:
            raise ValueError('请填写一段原视频 URL')
        if not all_in_one:
            add('image_urls', 'reference_image', model['image_ref_limit'])
    if media:
        input_data['media'] = media

    if all_in_one:
        task_type = data.get('aliyun_task_type', 'edit') if mode == 'edit' else 'reference' if mode == 'reference' else 'auto'
        if mode == 'edit' and task_type not in ('edit', 'extend'):
            raise ValueError('请选择视频编辑或延长')
        audio = data.get('generate_audio', True)
        if not isinstance(audio, bool):
            raise ValueError('音频选项格式不正确')
        parameters.update(reference_task_type=task_type, audio=audio)
    else:
        task_type = None

    if model['ratios']:
        ratio = 'adaptive' if mode == 'edit' or (all_in_one and mode == 'image') else data.get('ratio', '16:9')
        if ratio not in model['ratios']:
            raise ValueError('不支持的画面比例')
        parameters['ratio'] = ratio
    if mode != 'edit' or all_in_one:
        duration = -1 if task_type == 'edit' else data.get('duration', model['default_duration'])
        minimum, maximum = model['min_duration'], model['max_duration']
        if type(duration) is not int or not (minimum <= duration <= maximum or all_in_one and duration == -1):
            raise ValueError(f'视频时长需为 {minimum}–{maximum} 秒整数' + ('或 -1（智能时长）' if all_in_one else ''))
        parameters['duration'] = duration
    return {'model': model['remote_model'], 'input': input_data, 'parameters': parameters}


def task_response(response):
    output = response.get('output')
    if not isinstance(output, dict) or output.get('task_status') not in STATUSES:
        raise ValueError('阿里云视频返回了无法识别的任务状态')
    status = STATUSES[output['task_status']]
    task = {'id': output.get('task_id'), 'status': status}
    if status == 'completed':
        url = output.get('video_url')
        if not isinstance(url, str) or not url:
            raise ValueError('阿里云视频任务缺少成片地址')
        task['outputs'] = [url]
        task['usage'] = response.get('usage')
    return task
