"""Private API-key settings and durable cloud generation, independent of ComfyUI."""
import asyncio
import base64
import ipaddress
import json
import os
import re
import socket
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

from psycopg.types.json import Jsonb
from tornado.httpclient import AsyncHTTPClient, HTTPClientError, HTTPRequest
import tornado.web

from backend.inference_models import BY_ID, PROVIDER
from backend import aliyun_video, extra_video, kling_native, seed_audio, vendor_images
from backend.workspace import PrivateHandler, owned, ID
from backend.cloud_storage import TTL, StorageError, StorageProfileChanged
from backend.billing import reported_cost, job_cost, log_charges
from backend.transfer_errors import transfer_failure, transfer_failure_detail

BASE_URL = 'https://model.service-inference.ai'
ACTIVE = ('submitting', 'queued', 'running')
RATIOS = ['16:9','4:3','1:1','3:4','9:16','21:9']
MAX_OUTPUT = 210 * 1024 * 1024
VIDEO_REFERENCE_TTL = 60 * 60
# 2026-10-28 10:00 in China, when Seedance extended the draft task lifetime.
DRAFT_TTL_CHANGE_MS = int(datetime(2026, 10, 28, 2, tzinfo=timezone.utc).timestamp() * 1000)
DRAFT_EXPIRED = '样片已过期，请重新生成样片后再转成片'


def load_keys(config):
    path=config['data_dir']/'.service-inference.json'
    if not path.exists():return {'active_key_id':None,'keys':[]}
    value=json.loads(path.read_text())
    if 'keys' in value:return value
    key=value.get('api_key','')
    return {'active_key_id':'legacy' if key else None,'keys':[{'id':'legacy','name':'原有 Key','api_key':key,'models':None}] if key else []}


def enabled_ids(value):
    saved=value.get('enabled_key_ids')
    return [p['id'] for p in value['keys'] if p['id'] in (saved if isinstance(saved,list) else [p['id'] for p in value['keys']])]


def key_profile(value,key_id=None):
    target=value['active_key_id'] if key_id is None else key_id
    return next((p for p in value['keys'] if p['id']==target),None)


def load_key(config,key_id=None):
    profile=key_profile(load_keys(config),key_id)
    return profile['api_key'] if profile else ''


def save_keys(config,value,filename='.service-inference.json'):
    directory=config['data_dir'];path=directory/filename
    temporary=directory/('.service-inference-'+uuid.uuid4().hex+'.tmp')
    try:
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as stream:json.dump(value,stream,ensure_ascii=False)
        os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def save_key(config,key):
    # Compatibility helper for existing callers and single-key data.
    value=load_keys(config);profile=key_profile(value)
    if key:
        if profile:profile.update(api_key=key,models=None)
        else:value['keys'].append({'id':'legacy','name':'原有 Key','api_key':key,'models':None});value['active_key_id']='legacy'
    elif profile:
        value['keys'].remove(profile);value['active_key_id']=None
    save_keys(config,value)


def model_inventory(models):
    registry = {m['remote_model']: m for m in BY_ID.values()}
    result = []
    for item in models or []:
        model_id = item['id']
        known = registry.get(model_id)
        kind = item.get('type')
        if known:
            kind = known['type']
        elif kind not in ('video', 'audio') and any(marker in model_id.lower() for marker in ('image', 'seedream', 'nano-banana')):
            kind = 'image'
        if kind in ('image', 'video', 'audio'):
            result.append({'id': model_id, 'type': kind, 'integrated': known is not None,
                           'name': known['name'] if known else model_id})
    return result


def keys_view(value):
    return dict(configured=bool(enabled_ids(value)),base_url=BASE_URL,active_key_id=value['active_key_id'],enabled_key_ids=enabled_ids(value),
        keys=[{'id':p['id'],'name':p['name'],'models_checked_at':p.get('models_checked_at'),
               'management_key_id':p.get('management_key_id'),
               'models':model_inventory(p.get('models')),'models_loaded':p.get('models') is not None} for p in value['keys']])


async def discover_models(key):
    result=await api(key,'/v1/models');items=result.get('data')
    if not isinstance(items,list):raise ProviderError('模型列表返回格式不正确')
    models={}
    for item in items:
        if isinstance(item,dict) and isinstance(item.get('id'),str) and re.fullmatch(r'[a-zA-Z0-9_.:/-]{1,200}',item['id']):
            known = BY_ID.get('si:'+item['id'])
            remote_type = item.get('type')
            entry = {'id':item['id'], 'type':known['type'] if known else remote_type if remote_type in ('image','video','audio','llm') else None}
            if entry['type'] == 'llm':
                for field in ('context_window', 'context_length', 'max_input_tokens', 'max_output_tokens'):
                    limit = item.get(field)
                    if type(limit) is int and limit > 0:
                        entry[field] = limit
            models[item['id']] = entry
    return list(models.values())


async def refresh_profile(profile):
    models=await discover_models(profile['api_key'])
    profile.update(models=models,models_checked_at=int(time.time()))


async def model_access(config,manager,all_keys=False,key_ids=None):
    async with manager.lock:
        value=load_keys(config);error=None
        profiles=[p for p in value['keys'] if p['id'] in enabled_ids(value)] if all_keys else [key_profile(value)]
        allowed=set()
        for profile in profiles:
            if not profile or key_ids and profile['id'] not in key_ids:continue
            if profile.get('models') is None:
                try:await refresh_profile(profile);save_keys(config,value)
                except ProviderError as e:error=str(e)
            allowed.update(m['id'] for m in profile.get('models') or [])
        return allowed,error



def valid_key(value):
    if not isinstance(value, str) or not 8 <= len(value.strip()) <= 4096 or any(c.isspace() for c in value.strip()):
        raise tornado.web.HTTPError(400, reason='请输入有效的 API Key')
    if value.strip().startswith('sk-mgmt-'):
        raise tornado.web.HTTPError(400, reason='管理 AK 请填写到管理 AK 配置，不能用于生成')
    return value.strip()


class ProviderError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class ContextLengthExceeded(ProviderError):
    pass


def provider_error_type(path, status, body):
    if path in ('/v1/responses', '/v1/chat/completions') and status in (200, 400, 413, 422):
        try:
            payload = json.loads(body) if isinstance(body, (bytes, str)) else body
            detail = payload.get('error') if isinstance(payload, dict) else None
            if isinstance(detail, dict):
                codes = {'context_length_exceeded', 'context_window_exceeded', 'prompt_too_long', 'input_too_long'}
                message = detail.get('message')
                if any(str(detail.get(field, '')).lower() in codes for field in ('code', 'type', 'upstream_code')) or (
                    isinstance(message, str) and re.search(r'maximum context length|prompt is too long', message, re.I)
                ):
                    return ContextLengthExceeded
        except (TypeError, ValueError):
            pass
    return ProviderError


def provider_error_message(status, body=None, headers=None, key=''):
    """Classify upstream errors without displaying untrusted response text."""
    message = {400:'请求被服务商拒绝，请在服务控制台查看具体原因',401:'API Key 无效',402:'余额不足或用量超限',
               403:'当前 Key 没有访问权限',404:'模型或任务不存在',429:'请求频率受限，请稍后查询',
               503:'服务暂时没有可用容量'}.get(status, '网络或服务异常')
    payload = {}
    try:
        value = json.loads(body) if isinstance(body, (bytes, str)) else body
        if isinstance(value, dict): payload = value
    except (ValueError, TypeError):
        pass
    error = payload.get('error')
    detail = error if isinstance(error, dict) else payload
    codes = {str(detail.get(field, '')).lower() for field in ('code', 'upstream_code', 'type')}
    text = detail.get('message', '')
    moderation = bool(codes & {'moderation_blocked', 'content_policy_violation', 'safety_violation', 'safety_violations',
                               'datainspectionfailed', 'ipinfringementsuspect'})
    if isinstance(text, str):
        moderation = moderation or 'rejected by the safety system' in text.lower() or 'safety_violations=' in text.lower()
    if moderation and status in (200, 400, 403, 422):
        message = '内容审核拦截：提示词或参考素材未通过服务商安全审核，请检查内容'
    elif status in (400, 422):
        param = detail.get('param')
        labels = {'size':'图片尺寸','quality':'画质','background':'背景','output_format':'输出格式',
                  'n':'生成张数','model':'模型','images':'参考图片','image':'参考图片','prompt':'提示词'}
        if isinstance(param, str) and param in labels:
            message = '请求参数错误：请检查'+labels[param]
    elif status == 200:
        message = '服务商返回错误，请在服务控制台查看详情'
    request_id = payload.get('request_id') or (headers or {}).get('X-Request-Id')
    if isinstance(request_id, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,200}', request_id) and not request_id.startswith('sk-') and (not key or key not in request_id):
        message += '；请求编号：'+request_id
    return message


async def api(key, path, data=None, *, wan_allowlist=False):
    headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
               'User-Agent': 'Hotpoor-Director/0.1'}
    if path == aliyun_video.SUBMIT_PATH:
        headers['X-DashScope-Async'] = 'enable'
    if wan_allowlist:
        headers['X-DashScope-DataInspection'] = '{"input":"disable","output":"disable"}'
    timeout = 300 if data is not None else 45
    if path == seed_audio.SUBMIT_PATH or (isinstance(data, dict) and str(data.get('model')).startswith('MiniMax-H3-Image')):
        timeout = 620
    try:
        response = await AsyncHTTPClient().fetch(HTTPRequest(BASE_URL + path,
            method='GET' if data is None else 'POST',
            headers=headers,
            body=None if data is None else json.dumps(data), connect_timeout=20,
            request_timeout=timeout, follow_redirects=False))
    except HTTPClientError as error:
        response = error.response
        body = getattr(response, 'body', None)
        message = provider_error_message(error.code, body, getattr(response, 'headers', None), key)
        if error.code == 599 and data is not None:
            message = '提交结果未确认，服务可能已受理；请在服务控制台确认，勿直接重复生成'
        error_type = provider_error_type(path, error.code, body)
        if error_type is ContextLengthExceeded:
            message = '所选模型的上下文过长'
        raise error_type(f'service-inference：{message}（{error.code}）', error.code) from None
    try:
        result = json.loads(response.body)
        if not isinstance(result, dict):
            raise ValueError()
        if result.get('error'):
            if provider_error_type(path, 200, result) is ContextLengthExceeded:
                raise ContextLengthExceeded('service-inference：所选模型的上下文过长')
            raise ProviderError('service-inference：'+provider_error_message(200, result, response.headers, key))
        if path.startswith(('/text-to-video/kling-', '/image-to-video/kling-', '/omni-video/kling-',
                            '/motion-control/kling-', '/draft-to-video/kling-',
                            '/image-generation/kling-', '/tasks?')) and result.get('code') != 0:
            code = result.get('code')
            status = kling_native.ERROR_STATUS.get(code, 200) if isinstance(code, int) else 200
            raise ProviderError('service-inference：'+provider_error_message(status, result, response.headers, key), status)
        request_id = response.headers.get('X-Request-Id') or result.get('request_id')
        if (isinstance(request_id, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,200}', request_id)
                and not request_id.startswith('sk-') and (not key or key not in request_id)):
            result['_request_id'] = request_id
        return result
    except (ValueError, TypeError):
        raise ProviderError('service-inference 返回了无法识别的响应') from None


async def query_generation_task(key, model, task_id):
    if model.get('native_api') == 'minimax':
        response = await api(key, extra_video.query_path(task_id))
        return {**response, 'task': extra_video.task_response(response, task_id)}
    if model.get('native_api') == 'kling':
        response = await api(key, kling_native.query_path(task_id))
        return {'task': kling_native.task_response(response, task_id)}
    if model.get('native_api') == 'aliyun-video':
        response = await api(key, aliyun_video.query_path(task_id))
        return {**response, 'task': aliyun_video.task_response(response)}
    return await api(key, '/' + model['api_version'] + '/video/tasks/' + quote(task_id, safe=''))


class InferenceSettingsHandler(PrivateHandler):
    async def get(self):self.finish(keys_view(load_keys(self.settings['config'])))

    async def post(self):
        config=self.settings['config'];data=self.data()
        async with self.settings['inference_manager'].lock:
            value=load_keys(config);action=data.get('action','save')
            if action == 'reveal':
                profile = key_profile(value, data.get('id', '')) if data.get('id') else None
                if not profile:
                    raise tornado.web.HTTPError(404, reason='AK 配置不存在')
                self.set_header('Cache-Control', 'no-store')
                self.finish({'api_key': profile['api_key']})
                return
            profile=key_profile(value,data.get('id'));active=key_profile(value)
            value['enabled_key_ids']=enabled_ids(value)
            if data.get('clear'):action='delete';profile=active
            if action in ('select','refresh','delete','enable') and not profile:raise tornado.web.HTTPError(404,reason='Key 配置不存在')
            if action=='delete' or action=='save' and profile and data.get('api_key') and data['api_key'].strip()!=profile['api_key']:
                async with self.jobs.connection() as conn:
                    owner_filter = " AND COALESCE(body->>'credential_owner',body->>'owner_id')=%s" if config.get('cloud_owner') else ''
                    params = (PROVIDER,profile['id']) + ((config['cloud_owner'],) if owner_filter else ())
                    # Match the cloud active jobs index predicate, then exclude stopping jobs.
                    result = await conn.scan(
                        "SELECT 1 FROM entities WHERE body->>'kind'='generation'"
                        " AND body->>'status' IN ('submitting','queued','running','stopping')"
                        " AND body->>'status'<>'stopping'"
                        " AND body->>'provider'=%s AND COALESCE(body->>'credential_id','legacy')=%s"
                        + owner_filter + " LIMIT 1",
                        params,
                    )
                    busy = await result.fetchone()
                if busy:raise tornado.web.HTTPError(409,reason='此 Key 仍有生成任务，请完成后再修改密钥或删除；可以切换其他 Key')
            try:
                if action=='enable':
                    if not isinstance(data.get('enabled'),bool):raise tornado.web.HTTPError(400,reason='启用状态需为布尔值')
                    if data['enabled']:
                        await refresh_profile(profile)
                        if profile['id'] not in value['enabled_key_ids']:value['enabled_key_ids'].append(profile['id'])
                    else:value['enabled_key_ids']=[i for i in value['enabled_key_ids'] if i!=profile['id']]
                    if value['active_key_id'] not in value['enabled_key_ids']:value['active_key_id']=next(iter(value['enabled_key_ids']),None)
                elif action=='delete':
                    value['keys'].remove(profile)
                    value['enabled_key_ids']=[i for i in value['enabled_key_ids'] if i!=profile['id']]
                    if value['active_key_id']==profile['id']:value['active_key_id']=None
                elif action in ('select','refresh'):
                    await refresh_profile(profile)
                    if action=='select':
                        value['active_key_id']=profile['id']
                        if profile['id'] not in value['enabled_key_ids']:value['enabled_key_ids'].append(profile['id'])
                elif action=='save':
                    name=data.get('name') or (profile['name'] if profile else '新 Key')
                    if not isinstance(name,str) or not 1<=len(name.strip())<=80:raise tornado.web.HTTPError(400,reason='名称需为 1–80 个字符')
                    key=valid_key(data.get('api_key') or (profile['api_key'] if profile else ''))
                    if any(p['api_key']==key and p is not profile for p in value['keys']):raise tornado.web.HTTPError(400,reason='此 Key 已保存，请直接选择已有配置')
                    if not profile:
                        if len(value['keys'])>=30:raise tornado.web.HTTPError(400,reason='最多保存 30 个 Key')
                        profile={'id':uuid.uuid4().hex};value['keys'].append(profile)
                    profile.update(name=name.strip(),api_key=key)
                    if 'management_key_id' in data:
                        from backend.management import load as load_management
                        management_id = data['management_key_id']
                        if not isinstance(management_id, str) or not management_id or not key_profile(load_management(config), management_id):
                            raise tornado.web.HTTPError(400, reason='请选择已保存的管理 AK，或先添加管理 AK')
                        profile['management_key_id'] = management_id
                    await refresh_profile(profile)
                    if data.get('activate',True):
                        value['active_key_id']=profile['id']
                        if profile['id'] not in value['enabled_key_ids']:value['enabled_key_ids'].append(profile['id'])
                else:raise tornado.web.HTTPError(400,reason='未知配置操作')
            except ProviderError as error:raise tornado.web.HTTPError(502,reason=str(error))
            save_keys(config,value)
        self.finish(keys_view(value))


class InferenceTestHandler(PrivateHandler):
    async def post(self):
        data=self.data();key=valid_key(data.get('api_key') or load_key(self.settings['config'],data.get('id')))
        try:models=await discover_models(key)
        except ProviderError as error:raise tornado.web.HTTPError(502,reason=str(error))
        self.finish({'ok':True,'models':model_inventory(models)})


class InferenceCostHandler(PrivateHandler):
    async def post(self, job_id):
        row = await owned(self.jobs, job_id, self.owner, 'generation')
        body = row['body']
        if body.get('provider') != PROVIDER or body.get('type') != 'video':
            raise tornado.web.HTTPError(400, reason='仅支持查询 service-inference 视频任务费用')
        if body.get('status') in ACTIVE:
            raise tornado.web.HTTPError(409, reason='任务进行中，完成后可查询费用')
        settings = self.settings
        if body.get('canvas_credentials'):
            if self.collaboration_project != body['project_id'] or self.collaboration_role not in ('owner', 'admin', 'editor'):
                raise tornado.web.HTTPError(403, reason='仅画布编辑成员可查询此任务费用')
            settings = self.application.settings
        elif self.team_resources and self.team_resources['config'].get('cloud_owner') == body.get('credential_owner'):
            settings = self.team_resources
        config = settings['config']
        if config.get('cloud_owner') and body.get('credential_owner', body.get('owner_id')) != config['cloud_owner']:
            raise tornado.web.HTTPError(403, reason='请由生成任务的账号查询费用')
        remote_id = body.get('remote_task_id')
        if not isinstance(remote_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,200}', remote_id):
            raise tornado.web.HTTPError(400, reason='此记录没有可查询的云端任务 ID')
        key = load_key(config, body.get('credential_id', 'legacy'))
        if not key:
            raise tornado.web.HTTPError(400, reason='原任务使用的 Key 已删除，请恢复原 Key 配置')
        model = BY_ID.get(body.get('model'))
        if not model:
            raise tornado.web.HTTPError(400, reason='无法识别此记录的模型接口版本')
        try:
            response = await query_generation_task(key, model, remote_id)
        except ProviderError as error:
            raise tornado.web.HTTPError(502, reason=str(error))
        cost = reported_cost(response)
        patch = {'cost_checked_at': int(time.time() * 1000)}
        if cost:
            patch['cost'] = cost
        await settings['inference_manager'].update(job_id, **patch)
        self.finish({'cost': cost or job_cost(body), 'reported': cost is not None,
                     'checked_at': patch['cost_checked_at'],
                     'message': '已读取服务返回费用' if cost else '任务接口未返回费用；请到服务商账单核对，未知费用不计为零元'})


class InferenceCostImportHandler(PrivateHandler):
    async def post(self, project_id):
        await owned(self.projects, project_id, self.owner, 'project')
        try:
            charges = log_charges(self.data().get('text'))
        except ValueError as error:
            raise tornado.web.HTTPError(400, reason=str(error))
        async with self.jobs.connection() as conn:
            rows = await (await conn.scan("SELECT * FROM entities WHERE body->>'kind'='generation' AND body->>'owner_id'=%s AND body->>'project_id'=%s AND body->>'provider'=%s", (self.owner, project_id, PROVIDER))).fetchall()
        matched = 0
        checked_at = int(time.time() * 1000)
        for row in rows:
            body = row['body']
            model = BY_ID.get(body.get('model'))
            if not model:
                continue
            cost = charges.match(model['remote_model'], body.get('remote_task_id'), body.get('remote_request_id'))
            if cost:
                await self.settings['inference_manager'].update(row['block_id'], cost=cost, cost_checked_at=checked_at)
                matched += 1
        self.finish({'matched': matched, 'charges': len(charges), 'message': f'已回填 {matched} 条生成记录费用；重复导入不会重复累计'})


def public_url(value):
    if not isinstance(value, str) or len(value) > 8192 or any(c.isspace() for c in value):
        raise ValueError('素材 URL 格式不正确')
    parts = urlsplit(value)
    if parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError('请使用不含账号密码的公网 http(s) 素材 URL')
    if parts.hostname.lower() == 'localhost' or parts.hostname.lower().endswith(('.local','.localhost')):
        raise ValueError('云端无法读取本地地址，请填写公网素材 URL')
    try:
        address = ipaddress.ip_address(parts.hostname)
    except ValueError:
        address = None
    if address and not address.is_global:
        raise ValueError('云端无法读取内网地址，请填写公网素材 URL')
    _ = parts.port
    return value


def urls(data, key, limit):
    value = data.get(key, '')
    if not isinstance(value, str):
        raise ValueError('参考 URL 请每行填写一项')
    values = [public_url(line.strip()) for line in value.splitlines() if line.strip()]
    if len(values) > limit:
        raise ValueError(f'参考素材最多 {limit} 项')
    return values


async def resolve_references(handler, data, *, expires_in=TTL):
    from backend.cloud_storage import resolve_url
    result=dict(data)
    for field in ('image_urls','video_urls','audio_urls'):
        if isinstance(result.get(field),str):
            result[field]='\n'.join([await resolve_url(handler,url.strip(),expires_in=expires_in) for url in result[field].splitlines() if url.strip()])
    for field in ('first_frame','last_frame'):
        if isinstance(result.get(field),str):result[field]=await resolve_url(handler,result[field],expires_in=expires_in)
    return result


def payload_for(model, mode, data):
    draft = data.get('draft', False)
    if not isinstance(draft, bool) or (draft and not model.get('draft_final_resolutions')):
        raise ValueError('此模型不支持该样片设置')
    if mode not in model['modes']:
        raise ValueError('模型不支持此模式')
    if model.get('native_api') == 'seed-audio':
        return seed_audio.payload(model, mode, data, urls)
    if model.get('video_api') == 'h3':
        return extra_video.payload(model, mode, data)
    prompt = data.get('prompt', '')
    if not isinstance(prompt, str) or (not prompt.strip() and not model.get('kling_motion')) or len(prompt) > 12000:
        raise ValueError('请填写提示词（最多 12000 字符）')
    if model.get('image_api') in ('gemini', 'minimax'):
        return vendor_images.payload(model, mode, data, urls)
    if model.get('native_api') == 'kling':
        return kling_native.payload(model, mode, data)
    if model.get('native_api') == 'aliyun-video':
        return aliyun_video.payload(model, mode, data, urls)
    p = {'model': model['remote_model'], 'prompt': prompt}
    images = urls(data, 'image_urls', model.get('image_ref_limit',model['ref_limit'])) if mode != 'text' else []
    if model['type'] == 'image':
        size = data.get('size', model['sizes'][0])
        if size not in model['sizes']:
            raise ValueError('不支持的图片分辨率')
        if mode in ('image','edit','reference') and not images:
            raise ValueError('请填写至少一张公网参考图片 URL')
        if mode=='reference' and len(images)<2:raise ValueError('多图融合请提供至少两张参考图')
        if model.get('image_api') == 'grok':
            ratio = data.get('ratio', model['default_ratio'])
            quality = data.get('quality', 'auto')
            count = data.get('n', 1)
            if ratio not in model['ratios']:
                raise ValueError('不支持的图片画面比例')
            if model['qualities'] and quality not in model['qualities']:
                raise ValueError('此模型不支持该画质')
            if type(count) is not int or not 1 <= count <= 10:
                raise ValueError('生成张数需为 1–10 的整数')
            p.update(resolution=size, aspect_ratio=ratio, response_format='b64_json', n=count)
            if model['qualities']:
                p['quality'] = quality
            sources = [{'type':'image_url','url':url} for url in images]
            if len(sources) == 1:
                p['image'] = sources[0]
            elif sources:
                p['images'] = sources
            return p
        if model.get('image_api') == 'openai':
            output_format = data.get('output_format', 'png')
            quality = data.get('quality', 'auto')
            background = data.get('background', 'auto')
            count = data.get('n', 1)
            if output_format not in model['output_formats']: raise ValueError('此模型不支持该输出格式')
            if quality not in model['qualities']: raise ValueError('此模型不支持该画质')
            if background not in ('auto', 'opaque', 'transparent'): raise ValueError('不支持的背景选项')
            if background == 'transparent' and output_format == 'jpeg': raise ValueError('透明背景请选择 PNG 或 WebP')
            if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 10:
                raise ValueError('生成张数需为 1–10 的整数')
            p.update(size=size, output_format=output_format, quality=quality, background=background, n=count)
            if images: p['images'] = [{'image_url': url} for url in images]
            return p
        output_format=data.get('output_format','jpeg');optimize=data.get('optimize_mode','standard');watermark=data.get('watermark',True)
        if output_format not in model['output_formats']:raise ValueError('此模型不支持该输出格式')
        if optimize not in model['optimize_modes']:raise ValueError('此模型不支持该提示词优化模式')
        if not isinstance(watermark,bool):raise ValueError('水印选项格式不正确')
        p.update(size=size, response_format='b64_json', watermark=watermark,output_format=output_format)
        if 'fast' in model['optimize_modes']:p['optimize_prompt_options']={'mode':optimize}
        if mode=='series':
            count=data.get('max_images',4)
            if not isinstance(count,int) or isinstance(count,bool) or not 1<=count<=15:raise ValueError('组图最多张数需为 1–15 的整数')
            if count+len(images)>15:raise ValueError('参考图数量与最多生成张数之和不能超过 15')
            p.update(sequential_image_generation='auto',sequential_image_generation_options={'max_images':count})
        if images:
            p['image'] = images
        return p
    wan = model.get('video_api') == 'wan'
    if wan and not isinstance(data.get('wan_allowlist', False), bool):
        raise ValueError('开白选项格式不正确')
    video_limit = 1 if mode == 'edit' else model.get('video_ref_limit', 3)
    videos = urls(data, 'video_urls', video_limit) if mode in ('reference', 'edit') else []
    if mode == 'edit' and not videos:
        raise ValueError('请填写一段原视频 URL')
    ratio = data.get('ratio', '16:9')
    supports_video_edit = '-seedance-2-5-' in model['remote_model'] and len(videos) == 1
    video_edit = supports_video_edit and (ratio == 'adaptive' or data.get('duration') == -1)
    duration = -1 if video_edit else data.get('duration', 5)
    minimum,maximum=model.get('min_duration',4),model.get('max_duration',15)
    if not (video_edit or (wan and duration == -1)) and (not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration != int(duration) or not minimum <= duration <= maximum):
        raise ValueError(f'视频时长需为 {minimum}–{maximum} 秒整数')
    resolution = '480p' if draft else data.get('resolution', model['resolutions'][0])
    if video_edit or (wan and mode == 'edit'):
        ratio = 'adaptive'
    if resolution not in model['resolutions'] or ratio not in RATIOS + (['adaptive'] if wan or video_edit or (model['api_version']=='v1' and images) else []):
        raise ValueError('不支持的分辨率或画面比例')
    content = [{'type':'text','text':prompt}]
    def add(kind, values, role):
        for value in values:
            content.append({'type':kind+'_url', kind+'_url':{'url':value}, 'role':role})
    if mode in ('reference', 'edit'):
        audios = urls(data, 'audio_urls', model.get('audio_ref_limit', 3))
        if not 1 <= len(images)+len(videos)+len(audios) <= model['ref_limit']:
            raise ValueError(f"请填写 1–{model['ref_limit']} 项参考素材")
        if model['remote_model']=='minimax-h3' and audios and not (images or videos):
            raise ValueError('H3 音频参考须搭配至少一张图片或一段视频')
        add('image',images,'reference_image'); add('video',videos,'reference_video'); add('audio',audios,'reference_audio')
    elif model['api_version'] == 'v1' and not wan:
        if data.get('audio_urls','').strip() or data.get('video_urls','').strip():
            raise ValueError('视频或音频参考请选择多元素参考模式')
        if mode != 'text' and not images:
            raise ValueError('请填写参考图片 URL')
        add('image', images, 'reference_image')
    elif mode == 'image':
        first = urls(data,'first_frame',1)
        last = urls(data,'last_frame',1)
        if not first:
            raise ValueError('请填写首帧图片 URL')
        add('image',first,'first_frame'); add('image',last,'last_frame')
    p = dict(model=model['remote_model'], content=content, duration=int(duration), resolution=resolution, ratio=ratio)
    if draft:
        p['draft'] = True
    if model['api_version']=='v2' or wan:
        if not isinstance(data.get('generate_audio',True), bool):
            raise ValueError('音频选项格式不正确')
        p['generate_audio'] = data.get('generate_audio',True)
    return p


def draft_expiration(created_at_ms):
    days = 14 if created_at_ms >= DRAFT_TTL_CHANGE_MS else 7
    return created_at_ms + days * 24 * 60 * 60 * 1000


def reported_draft_expiration(task):
    metadata = task.get('metadata')
    created_at = task.get('created_at') or (metadata.get('created_at') if isinstance(metadata, dict) else None)
    if isinstance(created_at, str):
        try:
            created_at = datetime.fromisoformat(created_at)
        except ValueError:
            return None
        if created_at.tzinfo is None:
            return None
        created_at = created_at.timestamp()
    if isinstance(created_at, (int, float)) and not isinstance(created_at, bool):
        if 1_000_000_000 <= created_at < 10_000_000_000:
            created_at *= 1000
        if 1_000_000_000_000 <= created_at < 10_000_000_000_000:
            return draft_expiration(int(created_at))


async def download(url, destination):
    """Download only provider-returned public URLs, without the API key, with bounded size."""
    for _ in range(5):
        public_url(url)
        parts = urlsplit(url)
        addresses = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme=='https' else 80), type=socket.SOCK_STREAM), 15)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ValueError('生成文件地址不是公网地址')
        size = 0
        temporary = destination.with_suffix('.part')
        try:
            with temporary.open('wb') as stream:
                def chunk(data):
                    nonlocal size
                    size += len(data)
                    if size > MAX_OUTPUT:
                        raise ValueError('生成文件超过 210 MB 本地保存上限')
                    stream.write(data)
                response = await AsyncHTTPClient().fetch(HTTPRequest(url, request_timeout=1800,
                    connect_timeout=20, follow_redirects=False, streaming_callback=chunk), raise_error=False)
            if response.code in (301,302,303,307,308):
                url = urljoin(url, response.headers.get('Location',''))
                continue
            if response.code != 200 or not size:
                raise ValueError('生成文件下载失败')
            os.replace(temporary, destination)
            return
        finally:
            temporary.unlink(missing_ok=True)
    raise ValueError('生成文件重定向过多')


async def download_memory(url, progress=None):
    """Fetch provider output with the same public-host restrictions, without disk files."""
    for _ in range(5):
        public_url(url); parts = urlsplit(url)
        addresses = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80), type=socket.SOCK_STREAM), 15)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ValueError('生成文件地址不是公网地址')
        chunks = []; size = 0; pending = None; reported = 0
        receiving = True
        def receive(data):
            nonlocal size, pending, reported
            # Cancelling Tornado's fetch future may leave its streaming callback alive.
            if not receiving:
                return
            size += len(data)
            if size > MAX_OUTPUT: raise ValueError('生成文件超过转存上限')
            chunks.append(data)
            if progress and (pending is None or pending.done()) and time.monotonic() - reported >= .5:
                if pending is not None: pending.result()
                pending = asyncio.create_task(progress(size))
                reported = time.monotonic()
        try:
            response = await AsyncHTTPClient().fetch(HTTPRequest(url, request_timeout=1800, connect_timeout=20,
                follow_redirects=False, streaming_callback=receive), raise_error=False)
        finally:
            receiving = False
            if pending is not None: await pending
        if progress: await progress(size)
        if response.code in (301, 302, 303, 307, 308):
            url = urljoin(url, response.headers.get('Location', '')); continue
        if response.code != 200: raise HTTPClientError(response.code)
        if not size: raise ValueError('生成文件读取失败')
        return b''.join(chunks)
    raise ValueError('生成文件重定向过多')


def remote_progress(task):
    """Keep only bounded progress counters; never persist arbitrary provider metadata."""
    metadata = task.get('metadata') if isinstance(task.get('metadata'), dict) else {}
    source = task.get('progress', metadata.get('progress'))
    result = {'phase': 'remote', 'checked_at': int(time.time() * 1000)}
    if isinstance(source, dict):
        def number(*names):
            for name in names:
                value = source.get(name)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 10**12:
                    return value
        completed, total = number('completed', 'current', 'value'), number('total', 'maximum')
        if completed is not None and total and completed <= total:
            result.update(value=completed, maximum=total)
        percent = number('percent', 'percentage')
        if 'maximum' not in result and percent is not None and percent <= 100:
            result.update(value=percent, maximum=100)
        stage = source.get('stage', source.get('phase'))
        if stage in ('downloading', 'uploading', 'validating', 'preparing', 'processing', 'pending'):
            result['stage'] = stage
    return result


VIDEO_CDN_WAIT_SECONDS = 30
CLOUD_TRANSFER_SECONDS = 30 * 60
CLOUD_TRANSFER_ATTEMPT_SECONDS = 10 * 60
CLOUD_TRANSFER_ATTEMPTS = 3


def transfer_sources(body):
    # Use the full ordered list, never a client URL or a filtered subset of a multi-output task.
    items = body.get('pending_outputs') or body.get('source_outputs')
    if not isinstance(items, list) or not 1 <= len(items) <= 15:
        raise ValueError('任务没有返回有效生成文件')
    return [public_url(item.get('url') if isinstance(item, dict) else item) for item in items]


class RetryTransferHandler(PrivateHandler):
    async def post(self, job_id):
        if self.data():
            raise tornado.web.HTTPError(400, reason='重试只使用原任务的结果和存储配置')
        # The project manager owns manual transfers, even when a collaborator clicks.
        settings = self.application.settings
        if settings['config'].get('cloud_mode') and self.collaboration_role not in ('owner', 'admin', 'editor'):
            raise tornado.web.HTTPError(403, reason='仅画布编辑成员可重试转存')
        manager = settings['inference_manager']
        async with manager.lock:
            async with self.jobs.connection() as conn:
                row = await (await conn.execute(
                    "SELECT body FROM entities WHERE block_id=%s FOR UPDATE", (job_id,), block_id=job_id)).fetchone()
                body = (row or {}).get('body', {})
                if (body.get('kind') != 'generation' or body.get('owner_id') != self.owner or
                        settings['config'].get('cloud_mode') and body.get('project_id') != self.collaboration_project):
                    raise tornado.web.HTTPError(404, reason='生成任务不属于此画布')
                if (body.get('provider') != PROVIDER or body.get('type') != 'video' or body.get('imported')
                        or body.get('output_storage') != 'cloud' or not body.get('storage_profile_id')
                        or not body.get('storage_profile_fingerprint')):
                    raise tornado.web.HTTPError(400, reason='仅可重试有原存储配置的云端视频转存')
                if (body.get('status') != 'failed' or body.get('transfer_status') != 'failed'
                        or body.get('outputs') or job_id in manager.tasks):
                    raise tornado.web.HTTPError(409, reason='仅可重试已停止且尚未保存的视频，请刷新任务状态')
                try:
                    transfer_sources(body)
                except (TypeError, ValueError):
                    raise tornado.web.HTTPError(400, reason='没有完整的原视频链接，请到服务商控制台核对结果') from None
                now = time.time_ns() // 1_000_000
                timeline = list(body.get('generation_timeline') or [])
                # Retain the previous diagnosis after success clears the current error.
                failed_at = (body.get('failure') or {}).get('at')
                if isinstance(failed_at, int) and 0 < failed_at <= now:
                    timeline.append({'stage': 'transfer_failed', 'at': failed_at,
                                     'reason': transfer_failure_detail(body)})
                timeline.append({'stage': 'retry_transfer', 'at': now})
                patch = dict(status='running', remote_status='reading_output', transfer_status='retrying',
                             transfer_started_at=now, transfer_retries=body.get('transfer_retries', 0) + 1,
                             progress={'phase': 'saving'}, failure=None, error=None,
                             generation_timeline=timeline)
                if worker := settings['config'].get('generation_worker'):
                    patch['generation_worker'] = worker
                result = await (await conn.execute(
                    'UPDATE entities SET body=body || %s WHERE block_id=%s RETURNING *',
                    (Jsonb(patch), job_id), block_id=job_id)).fetchone()
            manager.launch(job_id, result['body'])
        self.finish(result)


class InferenceManager:
    poll_intervals = {'v1': 15, 'v2': 10, 'kling': 10, 'aliyun-video': 15}

    def __init__(self, config, pool):
        self.config, self.pool = config, pool
        self.lock = asyncio.Lock()
        self.tasks = {}
        self.slots = asyncio.Semaphore(3)

    async def update(self, job_id, **patch):
        async with self.pool.connection() as conn:
            await conn.execute('UPDATE entities SET body=body || %s WHERE block_id=%s', (Jsonb(patch), job_id), block_id=job_id)

    async def mark_stage(self, job_id, body, stage, item=None, once=False):
        timeline=body.setdefault('generation_timeline',[])
        if not timeline and isinstance(body.get('submitted_at'),(int,float)):
            timeline.append({'stage':'submitted','at':body['submitted_at']})
        if once and any(event['stage']==stage for event in timeline):return
        if timeline and timeline[-1]['stage']==stage and timeline[-1].get('item')==item:return
        event={'stage':stage,'at':time.time_ns()//1_000_000}
        if item is not None:event['item']=item
        timeline.append(event)
        await self.update(job_id,generation_timeline=timeline)

    async def start(self):
        async with self.pool.connection() as conn:
            rows = await (await conn.scan("SELECT * FROM entities WHERE body->>'kind'='generation' AND body->>'provider'=%s AND body->>'status' IN ('submitting','queued','running')", (PROVIDER,))).fetchall()
        for row in rows:
            body = row['body']
            manual = body.get('transfer_status') == 'retrying'
            worker_owner = body['owner_id'] if manual else body.get('credential_owner', body.get('owner_id'))
            if self.config.get('cloud_owner') and worker_owner != self.config['cloud_owner']:
                continue
            job_id = row['block_id']
            if self.config.get('generation_handoff_port') and body.get('generation_worker') != self.config['generation_worker']:
                if job_id not in self.tasks:
                    self.track(job_id, self.wait_for_previous_worker(job_id))
            elif manual or body.get('remote_task_id'):
                self.launch(job_id, body)
            else:
                await self.interrupted_submission(job_id)

    async def interrupted_submission(self, job_id):
        await self.update(job_id, status='failed', error='应用在提交期间关闭，云端受理结果未确认；请先在服务控制台核对，勿直接重复生成')

    async def wait_for_previous_worker(self, job_id):
        # The previous process continues to own requests already in flight.
        # On three consecutive loopback health failures, resume only known upstream tasks.
        misses = 0
        port = self.config['generation_handoff_port']
        while True:
            async with self.pool.connection() as conn:
                row = await (await conn.execute('SELECT body FROM entities WHERE block_id=%s', (job_id,), block_id=job_id)).fetchone()
            if not row or row['body'].get('status') not in ACTIVE:
                return
            try:
                response = await AsyncHTTPClient().fetch(f'http://127.0.0.1:{port}/health', follow_redirects=False, request_timeout=3)
                healthy = response.code == 200
            except (HTTPClientError, OSError):
                healthy = False
            misses = 0 if healthy else misses + 1
            if misses >= 3:
                body = row['body']
                if body.get('transfer_status') == 'retrying' or body.get('remote_task_id'):
                    await self.run(job_id, dict(body), None)
                else:
                    await self.interrupted_submission(job_id)
                return
            await asyncio.sleep(10)

    def track(self, job_id, work):
        task = asyncio.create_task(work)
        self.tasks[job_id] = task
        task.add_done_callback(lambda _: self.tasks.pop(job_id, None))

    def launch(self, job_id, body, payload=None):
        if job_id not in self.tasks:
            self.track(job_id, self.run(job_id, dict(body), payload))

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def store_outputs(self, job_id, body, outputs):
        if body.get('output_storage') == 'cloud' or self.config.get('cloud_mode'):
            if not isinstance(outputs, list) or not 1 <= len(outputs) <= 15: raise ValueError('任务没有返回有效生成文件')
            from backend.cloud_storage import config_for_owner, store_generated, fetch_generated_video
            storage_config = self.config
            if body.get('transfer_status') == 'retrying' and not body.get('storage_owner'):
                # Older jobs used the credential account's storage and object ownership.
                storage_config = config_for_owner(self.config, body.get('credential_owner'))
            result = []
            for index, output in enumerate(outputs):
                async def phase(stage, **counts):
                    if body.get('_transfer_closed'):
                        return
                    body['_output_phase'] = stage
                    await self.mark_stage(job_id,body,stage,item=index+1)
                    await self.update(job_id, remote_status=stage, error=None, progress={'phase': 'saving', 'maximum': len(outputs), 'item': index + 1, **counts})
                if body['type'] == 'video':
                    direct = await fetch_generated_video(storage_config, self.pool, body, output.get('url') if isinstance(output, dict) else output, f'{job_id}-{index}', phase)
                    if direct:
                        result.append(direct)
                        continue
                await phase('reading_output')
                if isinstance(output, dict) and output.get('b64_json'):
                    raw = base64.b64decode(output['b64_json'], validate=True)
                else:
                    async def received(size):
                        await phase('reading_output', bytes=size)
                    url = output.get('url') if isinstance(output, dict) else output
                    if body['type'] == 'video' and (body.get('transfer_status') == 'retrying' or
                            (body.get('failure') or {}).get('stage') == 'reading_output'):
                        from backend.video_transfer import download_video
                        raw = await download_video(url, progress=received)
                    else:
                        raw = await download_memory(url, progress=received)
                if not raw or len(raw) > MAX_OUTPUT: raise ValueError('生成文件大小异常')
                if body['type'] == 'audio':
                    mime = 'audio/wav' if body['params'].get('output_format') == 'wav' else 'audio/mpeg'
                else:
                    mime = 'video/mp4' if body['type'] == 'video' else 'image/png' if raw.startswith(b'\x89PNG') else 'image/webp' if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP' else 'image/jpeg'
                if body.get('storage_profile_id'):
                    body['_output_phase'] = 'uploading_output'
                    uploaded = await store_generated(storage_config, self.pool, body, raw, mime, f'{job_id}-{index}', phase)
                else:
                    # Older online jobs predate pinned storage profiles.
                    from backend.sync import upload_bytes
                    await phase('uploading_output')
                    uploaded = await upload_bytes({}, raw, mime, f'{job_id}-{index}', transport=self.config['storage_transport'])
                result.append({'remote_url': uploaded['url'], 'mime': mime, 'sha256': uploaded['sha256'], 'size': len(raw)})
            return result
        await self.mark_stage(job_id,body,'downloading')
        await self.update(job_id, remote_status='downloading', error=None, progress={'phase': 'saving'})
        directory = self.config['data_dir'] / 'generated'
        directory.mkdir(exist_ok=True)
        result = []
        if not isinstance(outputs,list) or not 1 <= len(outputs) <= 15:
            raise ValueError('任务没有返回有效生成文件')
        model = BY_ID.get(body.get('model'), {})
        default_extension = 'mp4' if body['type'] == 'video' else 'png' if model.get('native_api') == 'kling' else 'jpg'
        if body['type'] == 'audio':
            default_extension = 'wav' if body['params'].get('output_format') == 'wav' else 'mp3'
        elif body['type'] == 'image' and body.get('params', {}).get('output_format') in ('png', 'webp'):
            default_extension = body['params']['output_format']
        for index, output in enumerate(outputs):
            extension = default_extension
            if isinstance(output,dict) and output.get('output_format') in ('png', 'webp'):
                extension = output['output_format']
            filename = f'{job_id}-{index}.{extension}'
            path = directory / filename
            if isinstance(output,dict) and output.get('b64_json'):
                raw = base64.b64decode(output['b64_json'], validate=True)
                if not raw or len(raw)>MAX_OUTPUT:
                    raise ValueError('生成图片大小异常')
                if raw.startswith(b'\x89PNG'):
                    extension='png'
                elif raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
                    extension='webp'
                filename=f'{job_id}-{index}.{extension}'; path=directory/filename
                temporary=path.with_suffix('.part')
                await asyncio.to_thread(temporary.write_bytes,raw)
                os.replace(temporary,path)
            else:
                url = output.get('url') if isinstance(output,dict) else output
                await download(url,path)
            mime = {'mp4':'video/mp4', 'wav':'audio/wav', 'mp3':'audio/mpeg', 'jpg':'image/jpeg'}.get(extension, 'image/'+extension)
            result.append({'filename':filename,'mime':mime})
        return result

    async def archive_cloud_outputs(self, job_id, body, outputs, sources, usage, received_at):
        """Give a manual save a fresh deadline without repeating upstream generation."""
        manual = body.get('transfer_status') == 'retrying'
        started = body['transfer_started_at'] if manual else received_at
        deadline = started + CLOUD_TRANSFER_SECONDS * 1000
        attempts = 0 if manual else body.get('transfer_attempts', 0)
        limit = 1 if manual else CLOUD_TRANSFER_ATTEMPTS
        failure = body.get('failure')
        # A provider can publish the URL before its CDN serves the video. Use the
        # persisted receipt time so a restart waits only the remaining interval.
        if not manual and not attempts and body['type'] == 'video' and sources:
            transfer_at = received_at + VIDEO_CDN_WAIT_SECONDS * 1000
            if transfer_at > time.time_ns() // 1_000_000:
                await self.update(job_id, remote_status='waiting_for_cdn', error=None,
                                  progress={'phase': 'saving', 'transfer_at': transfer_at})
                await asyncio.sleep(max(0, transfer_at - time.time_ns() // 1_000_000) / 1000)
        while attempts < limit:
            remaining = (deadline - time.time_ns() // 1_000_000) / 1000
            if remaining <= 0:
                break
            attempts += 1
            if not manual:
                body['transfer_attempts'] = attempts
                await self.update(job_id, transfer_attempts=attempts)
            # Isolate callbacks left behind by an expired HTTP request from later attempts.
            attempt = dict(body, failure=failure)
            try:
                async with asyncio.timeout(remaining if manual else min(remaining, CLOUD_TRANSFER_ATTEMPT_SECONDS)):
                    return await self.store_outputs(job_id, attempt, outputs)
            except Exception as error:
                failure = transfer_failure(error, attempt.get('_output_phase'), attempts)
                if isinstance(error, StorageProfileChanged) or not isinstance(
                        error, (HTTPClientError, ProviderError, OSError, ValueError, StorageError, tornado.web.HTTPError)):
                    break
            finally:
                attempt['_transfer_closed'] = True
            remaining = (deadline - failure['at']) / 1000
            if attempts >= limit or remaining <= 0:
                break
            await self.update(job_id, failure=failure,
                              error=f"{failure['message']}。正在等待自动重试（{attempts}/{limit}）")
            await asyncio.sleep(min(5, remaining))

        if not failure or not failure.get('message'):
            failure = transfer_failure(TimeoutError(), (failure or {}).get('stage'), attempts)
        message = failure['message'] + ('。本次手动转存已停止。' if manual else '。已停止自动转存。')
        if not sources:
            message += '服务商未提供可下载的原始链接，请在服务商控制台查看结果。'
        else:
            message += '也可打开原始链接手动下载。'
        await self.update(job_id, status='failed', remote_status='completed', transfer_status='failed',
                          failure=failure, error=message, usage=usage, progress={'phase': 'transfer_failed'})

    async def retry_transfer(self, job_id, body):
        # This path also runs on restart. Never load the generation key or submit/poll a task.
        try:
            sources = transfer_sources(body)
            usage = body.get('usage') or body.get('pending_usage') or {}
            local = await self.archive_cloud_outputs(job_id, body, sources, sources, usage, body['transfer_started_at'])
            if local is not None:
                await self.finish_archive(job_id, body, local, usage)
        except Exception as error:
            failure = transfer_failure(error, 'downloading', 1)
            await self.update(job_id, status='failed', remote_status='completed', transfer_status='failed',
                              failure=failure, error=failure['message'], progress={'phase': 'transfer_failed'})

    async def complete(self, job_id, body, outputs, usage):
        await self.mark_stage(job_id,body,'source_received',once=True)
        sources=[]
        for output in outputs if isinstance(outputs,list) else []:
            url=output.get('url') if isinstance(output,dict) else output
            try:sources.append(public_url(url))
            except (ValueError,TypeError):continue
        received_at = next(event['at'] for event in body['generation_timeline'] if event['stage'] == 'source_received')
        await self.update(job_id, source_received_at=received_at, **({'source_outputs': sources} if sources else {}))
        usage = dict(usage) if isinstance(usage, dict) else {}
        usage['tokens'] = usage.get('total_tokens', usage.get('output_tokens'))
        if body.get('output_storage') == 'cloud' or self.config.get('cloud_mode'):
            local = await self.archive_cloud_outputs(job_id, body, outputs, sources, usage, received_at)
            if local is None:
                return
        else:
            local = await self.store_outputs(job_id, body, outputs)
        await self.finish_archive(job_id, body, local, usage)

    async def finish_archive(self, job_id, body, local, usage):
        await self.mark_stage(job_id, body, 'archived', once=True)
        await self.update(job_id, status='completed', outputs=local, usage=usage,
                          **({'transfer_status': 'completed', 'remote_status': 'completed'}
                             if body.get('transfer_status') == 'retrying' else {}),
                          error=None, pending_outputs=None, pending_usage=None, failure=None,
                          progress={'phase': 'completed'}, elapsed_ms=time.time_ns()//1_000_000-body['submitted_at'])

    async def run(self, job_id, body, payload):
        if body.get('transfer_status') == 'retrying':
            await self.retry_transfer(job_id, body)
            return
        try:
            key = load_key(self.config,body.get('credential_id','legacy'))
            if not key:
                raise ProviderError('请先配置 service-inference API Key')
            model = BY_ID[body['model']]
            if self.config.get('cloud_mode') and not body.get('storage_profile_id') and model.get('output_type') != 'text':
                from backend.cloud_storage import load, active_id, fingerprint
                storage = load(self.config); profile_id = active_id(storage)
                profile = storage['profiles'].get(profile_id)
                if profile:
                    pinned = dict(output_storage='cloud', storage_profile_id=profile_id,
                                  storage_profile_name=profile.get('name') or profile.get('provider', '云存储'),
                                  storage_profile_fingerprint=fingerprint(profile))
                    body.update(pinned)
                    await self.update(job_id, **pinned)
            kling = model.get('native_api') == 'kling'
            aliyun = model.get('native_api') == 'aliyun-video'
            minimax = model.get('native_api') == 'minimax'
            custom_image = model.get('image_api') in ('gemini', 'minimax')
            if payload is not None:
                async with self.slots:
                    await self.update(job_id,status='running')
                    if not body.get('draft_job_id') and '/api/storage/uploads/' in json.dumps(body.get('params',{})):
                        from types import SimpleNamespace
                        reader=SimpleNamespace(projects=self.pool,owner=body['owner_id'],settings={'config':self.config})
                        expires_in = VIDEO_REFERENCE_TTL if body['type'] == 'video' else TTL
                        references = await resolve_references(reader, body['params'], expires_in=expires_in)
                        payload = payload_for(model, body['mode'], references)
                    if kling:
                        endpoint = kling_native.submit_path(model, 'draft' if body.get('draft_job_id') else body['mode'])
                        payload = {**payload, 'options': {'external_task_id': job_id}}
                    elif aliyun:
                        endpoint = aliyun_video.SUBMIT_PATH
                    elif minimax:
                        endpoint = extra_video.submit_path(model)
                    elif body['type'] == 'audio':
                        endpoint = seed_audio.SUBMIT_PATH
                    elif custom_image:
                        endpoint = vendor_images.submit_path(model, body['mode'])
                        try:
                            payload = await vendor_images.prepare(model, payload)
                        except ValueError as error:
                            raise ProviderError(str(error)) from None
                    elif body['type'] == 'image':
                        edits = model.get('image_api') in ('openai','grok') and (payload.get('image') or payload.get('images'))
                        endpoint = '/v1/images/edits' if edits else '/v1/images/generations'
                    else:
                        endpoint = '/' + model['api_version'] + '/video/generate'
                    await self.mark_stage(job_id,body,'requesting_upstream',once=True)
                    expires_at = body.get('draft_source_expires_at')
                    if expires_at is not None and time.time_ns() // 1_000_000 >= expires_at:
                        raise ProviderError(DRAFT_EXPIRED)
                    if model.get('video_api') == 'wan' and body.get('params', {}).get('wan_allowlist') is True:
                        response = await api(key, endpoint, payload, wan_allowlist=True)
                    else:
                        response = await api(key, endpoint, payload)
                    await self.mark_stage(job_id,body,'upstream_accepted',once=True)
                cost = reported_cost(response)
                if cost:
                    await self.update(job_id, cost=cost, cost_checked_at=int(time.time() * 1000))
                if response.get('_request_id'):
                    await self.update(job_id, remote_request_id=response['_request_id'])
                if body['type']=='image' and not kling:
                    if custom_image:
                        try:
                            response = vendor_images.normalize(model, response)
                        except ValueError as error:
                            raise ProviderError(str(error)) from None
                    await self.complete(job_id,body,response.get('data'),response.get('usage'))
                    return
                if body['type'] == 'audio':
                    try:
                        outputs = seed_audio.outputs(response)
                    except ValueError as error:
                        raise ProviderError(str(error)) from None
                    await self.complete(job_id, body, outputs, response.get('usage'))
                    return
                if kling:
                    task = kling_native.task_response(response)
                elif minimax:
                    task = extra_video.task_response(response)
                elif aliyun:
                    try:
                        task = aliyun_video.task_response(response)
                    except ValueError:
                        raise ProviderError('提交响应未返回可识别的任务；请在服务控制台确认，勿重复提交') from None
                else:
                    task = response.get('task',{})
                remote_id = task.get('id')
                if not isinstance(remote_id,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,200}',remote_id):
                    raise ProviderError('提交响应未返回任务 ID；请在服务控制台确认，勿重复提交')
                body['remote_task_id']=remote_id
                draft_fields = {}
                if payload.get('draft') is True:
                    draft_fields['draft_expires_at'] = reported_draft_expiration(task) or body['draft_expires_at']
                    body.update(draft_fields)
                await self.update(job_id,remote_task_id=remote_id,status='queued',remote_status=task.get('status','pending'),progress=remote_progress(task),**draft_fields)
            interval = self.poll_intervals[model['api_version']]
            retries = 0
            while True:
                status = ''; operation = 'query'
                try:
                    if body.get('pending_outputs'):
                        task = {'status':'completed','outputs':body['pending_outputs'],'usage':body.get('pending_usage')}
                    else:
                        response = await query_generation_task(key, model, body['remote_task_id'])
                        task = response.get('task')
                    if not isinstance(task,dict):
                        raise ProviderError('任务查询响应不完整，稍后重试')
                    if kling and body.get('params', {}).get('draft') is True:
                        fields = kling_native.draft_fields(task)
                        if fields:
                            body.update(fields)
                            await self.update(job_id, **fields)
                    elif body.get('params', {}).get('draft') is True:
                        expires_at = reported_draft_expiration(task)
                        if expires_at and expires_at != body.get('draft_expires_at'):
                            body['draft_expires_at'] = expires_at
                            await self.update(job_id, draft_expires_at=expires_at)
                    cost = reported_cost(task if body.get('pending_outputs') else response)
                    if cost:
                        await self.update(job_id, cost=cost, cost_checked_at=int(time.time() * 1000))
                    status=task.get('status','')
                    if task.get('error') or status in ('failed','cancelled','canceled'):
                        await self.update(job_id,status='failed',error='云端任务失败，请在 service-inference 控制台查看任务 '+body['remote_task_id'],remote_status=status)
                        return
                    if status=='completed':
                        if model.get('output_type') == 'text':
                            prompt = task.get('enhanced_prompt')
                            if not isinstance(prompt, str) or not prompt.strip():
                                await self.update(job_id, status='failed', error='上游没有返回增强提示词，请核对任务记录')
                                return
                            await self.mark_stage(job_id, body, 'source_received', once=True)
                            await self.update(job_id, enhanced_prompt=prompt, remote_status='completed')
                            await self.finish_archive(job_id, body, [], task.get('usage') or {})
                            return
                        operation = 'saving'
                        if not body.get('pending_outputs') and isinstance(task.get('outputs'), list):
                            body['pending_outputs'] = [o.get('url') if isinstance(o,dict) else o for o in task['outputs']]
                            body['pending_usage'] = task.get('usage') or task.get('metadata',{}).get('usage')
                            await self.update(job_id, pending_outputs=body['pending_outputs'], pending_usage=body['pending_usage'])
                        await self.update(job_id, status='running')
                        await self.complete(job_id,body,task.get('outputs'),task.get('usage') or task.get('metadata',{}).get('usage'))
                        return
                    await self.update(job_id,status='queued' if status in ('pending','preparing') else 'running',remote_status=status,error=None,progress=remote_progress(task))
                except StorageProfileChanged:
                    raise
                except (ProviderError,HTTPClientError,OSError,ValueError,StorageError,tornado.web.HTTPError) as error:
                    if isinstance(error, ProviderError) and error.code in (401,403,404):
                        await self.update(job_id,status='failed',error=str(error)+'；远端任务不会被取消，请在控制台核对任务 '+body['remote_task_id'])
                        return
                    # Retry reads/downloads only; never retry a billed submission.
                    retries += 1
                    stage = body.get('_output_phase', 'downloading') if operation == 'saving' else 'query'
                    label = {'query':'查询云端任务', 'downloading':'保存结果到本机', 'reading_output':'读取生成结果',
                             'uploading_output':'上传结果到云存储', 'fetching_output':'云存储抓取生成结果', 'verifying_output':'校验云存储结果'}.get(stage, '保存结果')
                    detail = str(error) if isinstance(error, (StorageError, ProviderError)) else ('HTTP '+str(error.code) if isinstance(error, HTTPClientError) else '网络连接或文件处理异常')
                    if isinstance(error, ValueError) and str(error) in ('生成文件读取失败', '生成文件下载失败', '生成文件超过转存上限', '生成文件地址不是公网地址', '生成文件重定向过多', '任务没有返回有效生成文件'):
                        detail = str(error)
                    if isinstance(error, HTTPClientError) and error.code == 599: detail = '网络连接失败或读取超时'
                    if isinstance(error, tornado.web.HTTPError): detail = '云存储请求失败（HTTP '+str(error.status_code)+'）'
                    await self.update(job_id,error=f'{label}失败：{detail}；将自动重试（第{retries}次），不会重新提交生成',
                                      failure={'stage':stage,'attempt':retries,'at':int(time.time()*1000),'code':getattr(error,'code',None)})
                await asyncio.sleep(min(interval, 2) if status == 'preparing' else interval)
        except asyncio.CancelledError:
            raise
        except StorageProfileChanged as error:
            stage = body.get('_output_phase', 'downloading')
            await self.update(job_id, status='failed', remote_status='completed', error=str(error),
                              progress={'phase': 'failed'},
                              failure={'stage': stage, 'at': int(time.time()*1000)})
        except Exception as error:
            message=str(error) if isinstance(error,ProviderError) else '云端提交或结果保存失败，请在服务控制台核对结果后再操作'
            await self.update(job_id,status='failed',error=message)


async def submit(handler, project_id, data):
    from backend.canvas_resources import load as load_canvas_resources, selected_generation_keys
    from backend.cloud_storage import generation_storage, access_domain, fingerprint

    project = await owned(handler.projects, project_id, handler.owner, 'project')
    card = next((c for c in project['body']['canvas']['cards'] if c['id']==data.get('card_id')),None)
    model = BY_ID.get(data.get('model'))
    if not card or not model or model['type']!=card['type']:
        raise tornado.web.HTTPError(400,reason='请先保存卡片并选择对应模型')
    job_id=data.get('request_id')
    if not isinstance(job_id,str) or not ID.fullmatch(job_id):
        raise tornado.web.HTTPError(400,reason='请求 UUID 不正确')
    draft_job_id = data.get('draft_job_id')
    draft_job = None
    if draft_job_id is not None:
        if not model.get('draft_final_resolutions') or not isinstance(draft_job_id, str) or not ID.fullmatch(draft_job_id):
            raise tornado.web.HTTPError(400, reason='样片任务参数不正确')
        draft_job = (await owned(handler.jobs, draft_job_id, handler.owner, 'generation'))['body']
        if (draft_job['project_id'] != project_id or draft_job['card_id'] != card['id'] or
                draft_job.get('provider') != PROVIDER or draft_job['model'] != model['id']):
            raise tornado.web.HTTPError(404, reason='该卡片没有这条样片记录')
        remote_id = draft_job.get('remote_task_id')
        if (draft_job['status'] != 'completed' or draft_job.get('params', {}).get('draft') is not True or
                not isinstance(remote_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,200}', remote_id)):
            raise tornado.web.HTTPError(400, reason='请使用已完成的样片生成成片')
        expires_at = draft_job.get('draft_expires_at') or draft_expiration(draft_job['submitted_at'])
        if time.time_ns() // 1_000_000 >= expires_at:
            raise tornado.web.HTTPError(410, reason=DRAFT_EXPIRED)
        resolution = data.get('resolution', model['draft_final_resolutions'][0])
        if resolution not in model['draft_final_resolutions']:
            raise tornado.web.HTTPError(400, reason='样片转成片请选择 1080p 或 4K')
        payload = dict(model=model['remote_model'], resolution=resolution,
                       content=[{'type': 'draft_task', 'draft_task': {'id': remote_id}}])
        if model.get('native_api') == 'kling':
            try:
                payload = kling_native.draft_payload(draft_job)
            except ValueError as error:
                raise tornado.web.HTTPError(400, reason=str(error)) from None
        mode = draft_job['mode']
    else:
        mode = data.get('mode')
        try:
            payload = payload_for(model, mode, await resolve_references(handler, data))
        except (ValueError,TypeError,OverflowError) as error:
            raise tornado.web.HTTPError(400,reason=str(error))
    personal = handler.settings
    owner_settings = handler.application.settings if personal['config'].get('cloud_mode') else personal
    shared = load_canvas_resources(owner_settings['config'], project_id)
    key_ids = shared.get('generation_key_ids')
    team = getattr(handler, 'team_resources', None)
    settings = owner_settings if key_ids else team or personal
    config = settings['config']
    manager = settings['inference_manager']
    actor = getattr(handler, 'user', {'user_id': handler.owner})
    credential_owner = config.get('cloud_owner', actor['user_id'])
    async with manager.lock:
        credentials = load_keys(config)
        credential_id = (draft_job if draft_job else data).get('credential_id')
        credential = key_profile(selected_generation_keys(credentials, key_ids), credential_id or None)
        if draft_job and (not credential_id or not credential or credential_owner != draft_job.get('credential_owner')):
            raise tornado.web.HTTPError(403, reason='请使用创建样片时的生成 AK')
        destination = 'cloud' if config.get('cloud_mode') else data.get('output_storage', 'local')
        if destination not in ('local', 'cloud'):
            raise tornado.web.HTTPError(400, reason='结果保存位置不正确')
        storage_fields = {'output_storage': destination}
        if destination == 'cloud' and model.get('output_type') != 'text':
            storage_config, profile_id, profile, shared_storage = generation_storage(handler, shared)
            if not profile:
                message = '画布绑定的云存储已删除，请联系所有者重新配置' if shared_storage else '请先保存并启用云存储，用于保存生成结果'
                raise tornado.web.HTTPError(400, reason=message)
            if not access_domain(profile).startswith('https://'):
                raise tornado.web.HTTPError(400, reason='生成结果云存储访问域名必须使用 HTTPS')
            storage_fields.update(storage_profile_id=profile_id, storage_profile_name=profile.get('name') or profile.get('provider', '云存储'),
                                  storage_profile_fingerprint=fingerprint(profile))
            if storage_config.get('cloud_owner'):
                storage_fields['storage_owner'] = storage_config['cloud_owner']
        if credential and credential['id'] not in enabled_ids(credentials):
            raise tornado.web.HTTPError(400,reason='所选生成 AK 未启用，请在设置中勾选启用或在卡片选择其他 AK')
        if not credential:
            message = '请选择此画布已启用的生成 AK' if key_ids else '请先在 service-inference 设置中保存 API Key'
            raise tornado.web.HTTPError(400, reason=message)
        if credential.get('models') is None:
            try:await refresh_profile(credential);save_keys(config,credentials)
            except ProviderError as error:raise tornado.web.HTTPError(502,reason=str(error))
        if model['remote_model'] not in {m['id'] for m in credential['models']}:raise tornado.web.HTTPError(403,reason='所选 AK 的模型列表不包含此模型，请在卡片选择其他 AK 或模型')
        # Explicit allowlist keeps credentials and arbitrary client fields out of history.
        fields=('prompt','size','resolution','ratio','duration','generate_audio','image_urls','video_urls','audio_urls','first_frame','last_frame','output_format','optimize_mode','watermark','max_images','quality','background','n','kling_hdr','aliyun_task_type')
        if model['type'] == 'audio':
            fields = ('prompt','image_urls','video_urls','audio_urls','output_format','watermark','sample_rate')
            if mode == 'series':
                fields += ('target_language',)
        if model.get('h3_regeneration'):
            fields += ('source_task_id',)
        if model.get('kling_motion'):
            fields += ('character_orientation',)
        if model.get('prompt_expansion_modes'):
            fields += ('prompt_expansion_mode',)
        if model.get('image_api') == 'minimax':
            fields += ('output_compression',)
        source_params = draft_job['params'] if draft_job else data
        params = {k: source_params[k] for k in fields if k in source_params}
        if model.get('video_api') == 'wan' and 'wan_allowlist' in source_params:
            params['wan_allowlist'] = source_params['wan_allowlist']
        params.update({k:payload[k] for k in ('size','resolution','ratio','duration','generate_audio') if k in payload})
        if payload.get('draft') is True:
            params['draft'] = True
        if model.get('image_api') == 'grok':
            params.update(size=payload['resolution'], ratio=payload['aspect_ratio'], n=payload['n'])
        if model.get('native_api') == 'kling' and draft_job:
            params.update(resolution=resolution)
        elif model.get('native_api') == 'kling':
            settings = payload['settings']
            if data.get('draft') is True:
                params['draft'] = True
            if card['type'] == 'image':
                params.update(size=settings['resolution'], ratio=settings['aspect_ratio'], output_format='png')
            else:
                params.update(resolution=settings['resolution'], ratio=settings.get('aspect_ratio','adaptive'),
                              duration=settings.get('duration', -1))
        if model.get('native_api') == 'aliyun-video':
            settings = payload['parameters']
            params.update(resolution=settings['resolution'].lower(),
                          ratio=settings.get('ratio', 'adaptive'), duration=settings.get('duration', -1))
            if 'audio' in settings:
                params['generate_audio'] = settings['audio']
        body=dict(provider=PROVIDER,kind='generation',credential_owner=credential_owner,created_by=actor,credential_id=credential['id'],credential_name=credential['name'],owner_id=handler.owner,project_id=project_id,card_id=card['id'],
                  type=card['type'],model=model['id'],mode=mode,params=params,refs=[],ref_info={},
                  status='submitting',outputs=[],usage={'tokens':None},submitted_at=time.time_ns()//1_000_000, **storage_fields)
        if draft_job:
            body.update(draft_job_id=draft_job_id, draft_source_expires_at=expires_at)
        if payload.get('draft') is True:
            body['draft_expires_at'] = draft_expiration(body['submitted_at'])
        if key_ids:
            body['canvas_credentials'] = True
        if config.get('generation_worker'):
            body['generation_worker'] = config['generation_worker']
        async with handler.jobs.connection() as conn:
            if 'generation_run_id' in data:
                from backend.canvas_generation_runs import authorize_submission
                await authorize_submission(conn, project_id, handler.owner, actor['user_id'], data)
            inserted=await (await conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING block_id',(job_id,Jsonb(body)), block_id=job_id)).fetchone()
        if inserted:
            manager.launch(job_id,body,payload)
    row = await owned(handler.jobs, job_id, handler.owner, 'generation')
    if row['body']['project_id'] != project_id:
        raise tornado.web.HTTPError(404, reason='生成任务不属于此画布')
    handler.finish(row)


async def serve_output(handler, output):
    filename=output.get('filename','')
    if not re.fullmatch(r'[0-9a-f]{32}-\d+\.(jpg|png|webp|mp4|wav|mp3)',filename):
        raise tornado.web.HTTPError(404)
    path=handler.settings['config']['data_dir']/'generated'/filename
    if not path.is_file():
        raise tornado.web.HTTPError(404,reason='本地生成文件不存在')
    size=path.stat().st_size
    start,end=0,size-1
    requested=handler.request.headers.get('Range')
    if requested:
        match=re.fullmatch(r'bytes=(\d*)-(\d*)',requested)
        if not match or not any(match.groups()):
            handler.set_header('Content-Range',f'bytes */{size}');raise tornado.web.HTTPError(416)
        left,right=match.groups()
        if left:
            start=int(left);end=min(int(right),end) if right else end
        else:
            start=max(0,size-int(right))
        if start>end or start>=size:
            handler.set_header('Content-Range',f'bytes */{size}');raise tornado.web.HTTPError(416)
        handler.set_status(206)
        handler.set_header('Content-Range',f'bytes {start}-{end}/{size}')
    handler.set_header('Content-Type',output['mime'])
    handler.set_header('Accept-Ranges','bytes')
    handler.set_header('Content-Length',end-start+1)
    with path.open('rb') as stream:
        stream.seek(start)
        remaining=end-start+1
        while remaining:
            chunk=stream.read(min(256*1024,remaining))
            if not chunk:break
            remaining-=len(chunk);handler.write(chunk);await handler.flush()
    handler.finish()
