"""service-inference model capabilities from the supplied API documents."""
from backend import extra_video, seed_audio, vendor_images

PROVIDER = 'service-inference'
MODELS = []
for remote, sizes, limit, extra_mode, fast, png in [
    ('dola-seedream-5-0-pro-260628', ['1K', '1.5K', '2K'], 10, 'edit', True, True),
    ('dola-seedream-5-0-pro-260628-ep', ['1K', '1.5K', '2K'], 10, 'edit', True, True),
    ('seedream-5-0-lite-260128', ['2K', '3K', '4K'], 14, 'series', False, True),
    ('seedream-4-5-251128', ['2K', '4K'], 14, 'series', False, False),
    ('dola-seedream-5-5-261028', ['1K', '1.5K', '2K'], 10, 'edit', False, True),
    ('dola-seedream-5-5-261028-ep', ['1K', '1.5K', '2K'], 10, 'edit', False, True),
    ('dola-seedream-5-0-flash-260915', ['1K', '1.5K', '2K'], 10, 'edit', False, True),
    ('dola-seedream-5-0-flash-260915-ep', ['1K', '1.5K', '2K'], 10, 'edit', False, True),
    ('seedream-5-0-260128', ['2K', '3K', '4K'], 14, 'series', False, True),
    ('seedream-4-5-251128-ep', ['2K', '4K'], 14, 'series', False, False),
    ('seedream-5-0-260128-ep', ['2K', '3K', '4K'], 14, 'series', False, True),
    ('seedream-5-0-lite-260128-ep', ['2K', '3K', '4K'], 14, 'series', False, True),
    ('doubao-seedream-5-0-pro-260628', ['1K', '1.5K', '2K'], 10, 'edit', True, True),
    ('doubao-seedream-5-0-flash-260915', ['1K', '1.5K', '2K'], 10, 'edit', False, True),
    ('doubao-seedream-5-5-261028', ['1K', '1.5K', '2K'], 10, 'edit', False, True),
]:
    MODELS.append(dict(id='si:'+remote, remote_model=remote, name=remote, provider=PROVIDER,
        type='image', modes=['text','image','reference',extra_mode], sizes=sizes, ref_limit=limit,
        output_formats=['jpeg','png'] if png else ['jpeg'],
        optimize_modes=['standard','fast'] if fast else ['standard'],
        note='service-inference · 按张计费；参考图片使用公网 URL，支持多图编辑。'))
# OpenAI Images API aliases and documented snapshots; availability still comes from each AK.
for remote in [
    'gpt-image-1', 'gpt-image-1-mini', 'gpt-image-1.5',
    'gpt-image-2', 'gpt-image-2-2026-04-21',
    'gpt-image-2.5-sunburst', 'gpt-image-2.5-sunburst-2026-09-08',
    'gpt-image-2.5-flare', 'gpt-image-2.5-flare-2026-09-08',
    'gpt-image-2.6-flare', 'gpt-image-2.6-sunburst',
    'gpt-image-2-req', 'gpt-image-2-quality', 'gpt-image-2-4k-req',
    'gpt-image-2.5-flare-req', 'gpt-image-2.5-flare-quality',
    'gpt-image-2.5-sunburst-req', 'gpt-image-2.5-sunburst-quality',
    'gpt-image-2.6-flare-req', 'gpt-image-2.6-sunburst-req',
]:
    sizes = ['auto', '1024x1024', '1536x1024', '1024x1536']
    if remote.startswith('gpt-image-2'):
        sizes += ['1536x864', '864x1536', '2560x1440', '1440x2560']
    if remote == 'gpt-image-2-4k-req':
        sizes = ['3840x2160', '2160x3840']
    MODELS.append(dict(id='si:'+remote, remote_model=remote, name=remote+' · 云端', provider=PROVIDER,
        type='image', image_api='openai', modes=['text','image','reference','edit'], sizes=sizes,
        ref_limit=16, output_formats=['png','jpeg','webp'], optimize_modes=[],
        qualities=['auto','low','medium','high'] + (['xhigh','max'] if remote.startswith('gpt-image-2.5-') else []),
        note='service-inference · GPT 生图；支持文字生成、参考图编辑及多图融合，按实际调用计费。'))
for remote, sizes, qualities in (
    ('grok-imagine-image', ['1k','2k'], []),
    ('grok-imagine-image-2.0', ['1k','1.5k','2k'], ['auto','low','medium']),
    ('grok-imagine-image-req', ['1k','2k'], []),
    ('grok-imagine-image-quality-req', ['1k','2k'], []),
):
    MODELS.append(dict(
        id='si:'+remote, remote_model=remote, name=remote, provider=PROVIDER,
        type='image', image_api='grok', modes=['text','image','reference'],
        mode_labels={'text':'文生图', 'image':'图片编辑', 'reference':'多图融合'},
        sizes=sizes, ref_limit=5, qualities=qualities, default_ratio='auto',
        ratios=['auto','1:1','16:9','9:16','4:3','3:4','3:2','2:3','2:1','1:2','19.5:9','9:19.5','20:9','9:20','21:9','5:2'],
        note='TokenMart · Grok Imagine 生图。可按顺序提供最多 5 张参考图。'))

seedance_20_refs = dict(ref_limit=12)
seedance_25_refs = dict(ref_limit=50, image_ref_limit=30, video_ref_limit=10, audio_ref_limit=10)
seedance_flash_refs = dict(ref_limit=20, image_ref_limit=10, video_ref_limit=5, audio_ref_limit=5)
for family in ('doubao', 'dreamina'):
    variants = [
        ('2-0-260128-max', 15, True, seedance_20_refs),
        ('2-0-fast-260128-max', 15, False, seedance_20_refs),
        ('2-0-mini-260615-max', 15, False, seedance_20_refs),
        ('2-5-260628-max', 30, True, seedance_25_refs),
    ]
    variants.append(('2-5-flash-261115-max', 30, False, seedance_flash_refs))
    for suffix, max_duration, supports_4k, reference_limits in variants:
        remote=f'{family}-seedance-{suffix}'
        resolutions = ['480p', '720p']
        if supports_4k:
            resolutions += ['1080p', '4k']
        MODELS.append(dict(id='si:'+remote, remote_model=remote, name=remote,
            provider=PROVIDER, type='video', modes=['text','image','reference'], resolutions=resolutions,
            default_duration=5, min_duration=4, max_duration=max_duration, api_version='v2',
            note='service-inference · 首尾帧或多元素参考；用 @Image1 / @Video1 引用按顺序填写的公网素材。',
            draft_final_resolutions=['1080p', '4k'] if suffix == '2-5-260628-max' else [],
            **reference_limits))
MODELS.append(dict(id='si:minimax-h3', remote_model='minimax-h3', name='MiniMax H3 · 云端', provider=PROVIDER,
    type='video', modes=['text','image','reference'], resolutions=['768P','2K'], default_duration=5,
    min_duration=4, max_duration=15, ref_limit=12, image_ref_limit=9, api_version='v1',
    note='service-inference · 4–15 秒，768P / 2K。多元素参考支持图片、视频、音频；用 <Picture 1> / <Video 1> / <Audio 1> 引用。音频须搭配图片或视频。'))
for remote in ('wan3.0-video', 'wan3.0-video-prime'):
    MODELS.append(dict(id='si:'+remote, remote_model=remote, name=remote, provider=PROVIDER,
        type='video', modes=['text','image','reference','edit'], resolutions=['480p','720p','1080p'],
        mode_labels={'text': '文生视频', 'image': '首帧 / 首尾帧生视频', 'reference': '多元素参考生视频', 'edit': '视频编辑 / 延长'}, video_api='wan', api_version='v1',
        default_duration=5, min_duration=2, max_duration=30, ref_limit=20, image_ref_limit=10,
        video_ref_limit=5, audio_ref_limit=5,
        note='参考素材按类型编号：图1、视频1、音频1。带参考视频时，输入与输出总时长最多 30 秒。'))
happywan_ratios = ['16:9','4:3','1:1','3:4','9:16','21:9','adaptive']
for remote in ('happywan', 'happywan-prime'):
    MODELS.append(dict(
        id='si:'+remote, remote_model=remote, name=remote, provider=PROVIDER,
        type='video', modes=['text','image','reference','edit'], native_api='aliyun-video', api_version='aliyun-video',
        mode_labels={'text':'文生视频', 'image':'首帧 / 尾帧生视频', 'reference':'多元素参考生视频', 'edit':'视频编辑 / 延长'},
        resolutions=['480p','720p','1080p'], default_resolution='720p', ratios=happywan_ratios,
        default_duration=5, min_duration=2, max_duration=45, ref_limit=70,
        image_ref_limit=50, video_ref_limit=10, audio_ref_limit=10,
        aliyun_all_in_one=True,
        note='TokenMart · 阿里云视频。参考素材按类型分别用 Image 1、Video 1、Audio 1 编号。'))

for version, variants in (('1.0', ('t2v','i2v','r2v','video-edit')), ('1.1', ('t2v','i2v','r2v'))):
    for variant in variants:
        remote = f'happyhorse-{version}-{variant}'
        mode = {'t2v':'text', 'i2v':'image', 'r2v':'reference', 'video-edit':'edit'}[variant]
        ratios = ['16:9','4:3','1:1','3:4','9:16','21:9','4:5','5:4','9:21'] if mode in ('text','reference') else []
        images = {'text':0, 'image':1, 'reference':9, 'edit':5}[mode]
        MODELS.append(dict(
            id='si:'+remote, remote_model=remote, name=remote, provider=PROVIDER,
            type='video', modes=[mode], native_api='aliyun-video', api_version='aliyun-video',
            mode_labels={'text':'文生视频', 'image':'首帧生视频', 'reference':'参考图生视频', 'edit':'视频编辑'},
            resolutions=['720p','1080p'] if version=='1.0' else ['480p','720p','1080p'],
            default_resolution='720p', ratios=ratios,
            default_duration=5, min_duration=3, max_duration=15, ref_limit=images+(mode=='edit'),
            image_ref_limit=images, video_ref_limit=1 if mode=='edit' else 0, audio_ref_limit=0,
            note='TokenMart · 阿里云视频。多张参考图按顺序用 [Image 1]、[Image 2] 编号。'))

for suffix, region in (('', '国际站'), ('-cn', '国内站')):
    for version, resolutions, default, maximum, audio, last_frame, omni in (
        ('4.0', ['720p','1080p','4k'], '1080p', 30, 'always', True, True),
        ('4.0-flash', ['720p'], '720p', 20, 'always', False, True),
        ('3.0-omni', ['720p','1080p','4k'], '720p', 15, 'optional', True, True),
        ('3.0', ['720p','1080p','4k'], '720p', 15, 'optional', True, False),
        ('3.0-turbo', ['720p','1080p'], '720p', 15, 'always', False, False),
        ('o1', ['720p','1080p'], '720p', 10, 'off', True, True),
        ('2.6', ['720p','1080p'], '720p', 10, 'optional', True, False),
        ('2.5-turbo', ['720p','1080p'], '720p', 10, 'off', True, False),
    ):
        remote = 'kling-' + version + suffix
        four = version.startswith('4.0')
        modes = ['text', 'image'] + (['reference', 'edit'] if omni else [])
        MODELS.append(dict(
            id='si:'+remote, remote_model=remote, name=f'Kling {version.upper()} · {region}', provider=PROVIDER,
            type='video', native_api='kling', api_version='kling', modes=modes,
            mode_labels={'image': '首帧 / 首尾帧' if last_frame else '首帧生视频',
                         'reference': '全能参考', 'edit': '视频编辑'},
            resolutions=resolutions, default_resolution=default, default_duration=10 if four else 5,
            min_duration=3, max_duration=maximum, duration_options=[5,10] if version.startswith('2.') else [],
            ratios=['16:9','9:16','1:1'] + (['21:9','4:3','3:4'] if four else []),
            kling_omni_only=version in ('3.0-omni', 'o1'), kling_last_frame=last_frame, kling_hdr=version=='4.0',
            kling_audio=audio, kling_version=version, ref_limit=15 if four else 7 if omni else 2 if last_frame else 1,
            image_ref_limit=10 if four else 7, video_ref_limit=5 if four else 1,
            note='TokenMart · 可灵原生接口。参考素材使用对应区域可访问的链接。'))
    remote = 'kling-image-4.0' + suffix
    MODELS.append(dict(
        id='si:'+remote, remote_model=remote, name=f'Kling Image 4.0 · {region}', provider=PROVIDER,
        type='image', native_api='kling', api_version='kling', modes=['text','image','reference','series'],
        mode_labels={'image':'单图参考', 'reference':'多图参考', 'series':'组图生成'},
        sizes=['2k','4k','8k'], default_ratio='auto', ratios=['auto','16:9','9:16','1:1','4:3','3:4','3:2','2:3','21:9'],
        output_formats=['png'], ref_limit=10,
        note='TokenMart · 可灵原生生图。成片与参考图按平台规则计费。'))
MODELS.extend(vendor_images.MODELS)
MODELS.extend(extra_video.MODELS)
MODELS.extend(seed_audio.MODELS)
BY_ID = {model['id']: model for model in MODELS}
