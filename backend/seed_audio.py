"""Synchronous Seed-Audio 1.5 requests and audio-only responses.

https://docs.volcengine.com/docs/ark/generate-audio-api
https://docs.byteplus.com/en/docs/modelark/seed-audio-1-5
"""

SUBMIT_PATH = '/api/v3/contents/generations'
LANGUAGES = {
    'zh': '中文', 'en': '英语', 'ja': '日语', 'ko': '韩语', 'de': '德语', 'fr': '法语',
    'pt-BR': '葡萄牙语（巴西）', 'th': '泰语', 'id': '印度尼西亚语', 'vi': '越南语',
    'ms': '马来语', 'fil': '菲律宾语', 'it': '意大利语', 'ru': '俄语', 'nl': '荷兰语',
    'pl': '波兰语', 'tr': '土耳其语', 'sv': '瑞典语', 'es-ES': '西班牙语（西班牙）',
    'es-MX': '西班牙语（墨西哥）', 'ar': '阿拉伯语', 'pt-PT': '葡萄牙语（葡萄牙）',
    'fi': '芬兰语', 'da': '丹麦语', 'no': '挪威语', 'cs': '捷克语', 'hu': '匈牙利语',
    'el': '希腊语', 'ro': '罗马尼亚语', 'hi': '印地语',
}
MAX_TRACKS = 6
MODELS = [
    dict(id='si:' + remote, name=name, remote_model=remote, provider='service-inference',
         type='audio', native_api='seed-audio', modes=['text', 'reference', 'edit', 'series'],
         mode_labels={'text': '文生音频', 'reference': '多模态参考', 'edit': '音频分轨',
                      'series': '视频翻配（仅音频）'},
         output_formats=['mp3', 'wav'], sample_rates=[8000, 16000, 24000, 32000, 44100, 48000],
         default_sample_rate=44100, target_languages=list(LANGUAGES), language_labels=LANGUAGES,
         prompt_limit=10000, ref_limit=7, image_ref_limit=1, video_ref_limit=1, audio_ref_limit=6,
         max_tracks=MAX_TRACKS,
         note='参考可单用 1 张图片（≤10 MB），或用最多 6 段音频（每段 2–30 秒，≤15 MB）和 1 段视频。'
              '分轨需 1 段音频（2–360 秒，≤90 MB），最多生成 6 轨。'
              '视频需 4–360 秒（≤200 MB），翻配仅返回音频。')
    for remote, name in (
        ('dola-seed-audio-1-5-261128', 'Dola Seed-Audio 1.5'),
        ('doubao-seed-audio-1-5-261128', '豆包 Seed-Audio 1.5'),
    )
]


def payload(model, mode, data, urls):
    if mode not in model['modes']:
        raise ValueError('不支持的音频生成模式')
    prompt = data.get('prompt', '')
    if not isinstance(prompt, str) or len(prompt) > model['prompt_limit']:
        raise ValueError('音频提示词最多 10000 个字符')
    if mode == 'series':
        if prompt.strip():
            raise ValueError('视频翻配不能填写提示词')
    elif not prompt.strip():
        raise ValueError('请填写音频提示词')

    output_format = data.get('output_format', model['output_formats'][0])
    sample_rate = data.get('sample_rate', model['default_sample_rate'])
    watermark = data.get('watermark', False)
    if output_format not in model['output_formats']:
        raise ValueError('音频输出格式仅支持 MP3 或 WAV')
    if type(sample_rate) is not int or sample_rate not in model['sample_rates']:
        raise ValueError('不支持的音频采样率')
    if type(watermark) is not bool:
        raise ValueError('音频水印选项格式不正确')

    content = [] if mode == 'series' else [{'type': 'text', 'text': prompt}]
    result = {'model': model['remote_model'], 'content': content, 'output_format': output_format,
              'audio_config': {'sample_rate': sample_rate}, 'watermark': watermark}
    images = urls(data, 'image_urls', model['image_ref_limit'])
    audios = urls(data, 'audio_urls', model['audio_ref_limit'])
    videos = urls(data, 'video_urls', model['video_ref_limit'])
    if mode == 'text':
        if images or audios or videos:
            raise ValueError('文生音频只接受文字，请移除素材或选择多模态参考')
    elif mode == 'reference':
        if not (images or audios or videos):
            raise ValueError('请提供至少一项参考素材')
        if images and (audios or videos):
            raise ValueError('参考图片不能与音频或视频同时使用')
    elif mode == 'edit':
        if images or videos or len(audios) != 1:
            raise ValueError('音频分轨只能输入一段音频')
    elif mode == 'series':
        if images or audios or len(videos) != 1:
            raise ValueError('视频翻配只能输入一段视频')
        language = data.get('target_language')
        if language not in model['target_languages']:
            raise ValueError('请选择支持的翻配目标语言')
        result['dubbing_config'] = {'target_language': language}

    for kind, items, role in (
        ('image_url', images, 'reference_image'),
        ('audio_url', audios, 'separate_audio' if mode == 'edit' else 'reference_audio'),
        ('video_url', videos, 'dubbing_video' if mode == 'series' else 'reference_video'),
    ):
        content.extend({'type': kind, kind: {'url': url}, 'role': role} for url in items)
    return result


def outputs(response):
    """Keep all returned stems in order, excluding optional video or subtitle assets."""
    from backend.inference import public_url

    content = response.get('content') if isinstance(response, dict) else None
    tracks = content.get('audios') if isinstance(content, dict) else None
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= MAX_TRACKS or response.get('error'):
        raise ValueError('音频生成未返回有效音轨')
    result = []
    for track in tracks:
        try:
            url = public_url(track.get('url') if isinstance(track, dict) else None)
        except ValueError:
            raise ValueError('音频生成返回的音轨地址无效') from None
        result.append({'url': url})
    return result
