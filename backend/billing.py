"""Provider-reported charges only; missing prices never become zero charges."""
from decimal import Decimal, InvalidOperation
import json
import re


def amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and 0 <= result <= Decimal('1e12') else None
    except InvalidOperation:
        return None


def reported_cost(response):
    if not isinstance(response, dict):
        return None
    sources = [response]
    seen = {id(response)}
    for source in sources:
        for name in ('task', 'metadata', 'usage', 'billing'):
            child = source.get(name)
            if isinstance(child, dict) and id(child) not in seen:
                sources.append(child)
                seen.add(id(child))
    for source in sources:
        for field in ('cost_usd', 'costUsd', 'total_cost_usd', 'totalCostUsd'):
            value = amount(source.get(field))
            if value is not None:
                return {'amount': str(value), 'currency': 'USD', 'source': 'provider'}
        currency = source.get('currency')
        if isinstance(currency, str) and re.fullmatch(r'[A-Z]{3}', currency):
            for field in ('cost', 'total_cost'):
                value = amount(source.get(field))
                if value is not None:
                    return {'amount': str(value), 'currency': currency, 'source': 'provider'}
    return None


def job_cost(body):
    cost = body.get('cost')
    if isinstance(cost, dict) and amount(cost.get('amount')) is not None and re.fullmatch(r'[A-Z]{3}', str(cost.get('currency', ''))):
        return cost
    if body.get('provider') == 'service-inference':
        return reported_cost({'usage': body.get('usage'), 'metadata': {'usage': body.get('pending_usage')}})
    return None


def summarize(rows):
    totals = {}
    groups = {}
    known = 0
    cloud = 0
    for row in rows:
        body = row['body']
        is_cloud = body.get('provider') == 'service-inference'
        cloud += int(is_cloud)
        cost = job_cost(body)
        group = groups.setdefault((body.get('provider', 'comfyui'), body.get('model', '')), {'provider': body.get('provider', 'comfyui'), 'model': body.get('model', ''), 'count': 0, 'known_count': 0, 'totals': {}})
        group['count'] += 1
        if cost:
            known += 1
            group['known_count'] += 1
            currency = cost['currency']
            value = amount(cost['amount'])
            totals[currency] = totals.get(currency, Decimal(0)) + value
            group['totals'][currency] = group['totals'].get(currency, Decimal(0)) + value
    for group in groups.values():
        group['totals'] = {k: str(v) for k, v in group['totals'].items()}
    return {'count': len(rows), 'cloud_count': cloud, 'known_count': known,
            'unknown_count': sum(1 for r in rows if r['body'].get('provider') == 'service-inference' and not job_cost(r['body'])),
            'totals': {k: str(v) for k, v in totals.items()}, 'by_model': list(groups.values())}


def _generation_routes():
    """Only submission paths for the corresponding model can incur a job cost."""
    from backend import aliyun_video, extra_video, kling_native, seed_audio, vendor_images
    from backend.inference_models import MODELS

    routes = {}
    for model in MODELS:
        remote = model['remote_model']
        native = model.get('native_api')
        if native == 'kling':
            paths = {kling_native.submit_path(model, mode) for mode in model['modes']}
            if model.get('draft_final_resolutions'):
                paths.add(kling_native.submit_path(model, 'draft'))
        elif native == 'aliyun-video':
            paths = {aliyun_video.SUBMIT_PATH}
        elif native == 'minimax':
            path = extra_video.submit_path(model)
            paths = {path}
            # Both native operations send MiniMax-H3 but bill a distinct product.
            for alias in ('MiniMax-H3', 'minimax-h3'):
                routes[path, alias] = model
        elif native == 'seed-audio':
            paths = {seed_audio.SUBMIT_PATH}
        elif model['type'] == 'video':
            paths = {'/' + model['api_version'] + '/video/generate'}
        elif model.get('image_api') in ('gemini', 'minimax'):
            paths = {vendor_images.submit_path(model, mode) for mode in model['modes']}
        elif model['type'] == 'image':
            paths = {'/v1/images/generations'}
            if model.get('image_api') in ('openai', 'grok'):
                paths.add('/v1/images/edits')
        else:
            continue
        for path in paths:
            routes[path, remote] = model
    return routes


def _log_id(value):
    if isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,200}', value):
        return value


class _LogCharges(dict):
    """Keep one charge per submission, with separate task and request lookups."""
    def __init__(self):
        super().__init__()
        self.by_task = {}
        self.by_request = {}

    def add(self, model, task, request, cost):
        key = (task or request, model)
        if key in self and self[key] != cost:
            raise ValueError('同一任务存在不同费用记录，请核对导出文件')
        if request:
            previous = self.by_request.get((request, model))
            if previous and previous != (task, cost):
                raise ValueError('同一请求存在不同任务或费用记录，请核对导出文件')
            self.by_request[request, model] = (task, cost)
        if task:
            self.by_task[task, model] = cost
        self[key] = cost

    def match(self, model, task, request):
        cost = self.by_task.get((task, model))
        if cost:
            return cost
        logged_task, cost = self.by_request.get((request, model), (None, None))
        if not task or not logged_task:
            return cost


def log_charges(text):
    """Read the console's NDJSON export, ignoring task polling records."""
    if not isinstance(text, str) or len(text.encode('utf-8')) > 5 * 1024 * 1024:
        raise ValueError('账单文件需小于 5 MB')
    try:
        records = [json.loads(line) for line in text.lstrip('\ufeff').splitlines() if line.strip()]
    except (ValueError, TypeError):
        raise ValueError('请导入控制台「下载 → NDJSON」导出的完整日志文件') from None
    if len(records) > 10000:
        raise ValueError('单次最多导入 10000 条日志，请缩小导出日期范围')
    routes = _generation_routes()
    charges = _LogCharges()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError('日志文件含有无效记录')
        endpoint = record.get('endpoint')
        remote = record.get('model')
        if record.get('method') != 'POST' or not isinstance(endpoint, str) or not isinstance(remote, str):
            continue
        model = routes.get((endpoint, remote))
        value = amount(record.get('cost'))
        if value is None or not model:
            continue
        task = None
        if model['type'] == 'video' or model.get('native_api') == 'kling':
            metadata = record.get('metadata')
            if isinstance(metadata, dict):
                task = _log_id(metadata.get('taskId'))
            task = task or _log_id(record.get('taskId'))
        request = _log_id(record.get('requestId'))
        if not task and not request:
            continue
        cost = {'amount': str(value), 'currency': 'USD', 'source': 'provider_log'}
        if request:
            cost['request_id'] = request
        bucket = record.get('dimensions', {}).get('bucket') if isinstance(record.get('dimensions'), dict) else None
        if isinstance(bucket, str) and re.fullmatch(r'[a-zA-Z0-9_.-]{1,100}', bucket):
            cost['bucket'] = bucket
        tokens = amount(record.get('usage', {}).get('video_tokens')) if isinstance(record.get('usage'), dict) else None
        if tokens is not None and tokens > 0:
            cost['video_tokens'] = str(tokens)
            cost['effective_per_1m_tokens'] = str(value * 1000000 / tokens)
        charges.add(model['remote_model'], task, request, cost)
    return charges
