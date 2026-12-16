"""Safe diagnostics for archiving results. Never include a signed URL or SDK response."""
import re
import socket
import time

from backend.cloud_storage import StorageError, StorageProfileChanged


_STAGES = {
    'reading_output': '读取上游原文件',
    'uploading_output': '上传到云存储',
    'fetching_output': '七牛抓取原视频',
    'verifying_output': '校验云存储文件',
    'downloading': '保存生成结果',
}


def transfer_failure(error, stage, attempt):
    stage = stage if stage in _STAGES else 'downloading'
    code = getattr(error, 'code', None) or getattr(error, 'status_code', None)
    if not isinstance(code, int) or not 100 <= code <= 599:
        code = None
    label = _STAGES[stage]
    if isinstance(error, StorageProfileChanged):
        message = '原云存储配置已更改或删除，请恢复原配置后再试'
    elif isinstance(error, TimeoutError) or code == 599:
        message = label + '超时，请稍后重试'
    elif isinstance(error, socket.gaierror):
        message = label + '失败，域名解析异常，请检查网络'
    elif stage == 'reading_output' and code in (401, 403, 404, 410):
        message = f'读取上游原文件失败（HTTP {code}），原链接可能已过期、已删除或无权访问'
    elif stage == 'reading_output' and code == 412:
        message = '原文件版本已变化（HTTP 412），未保存不完整的视频'
    elif stage == 'uploading_output' and code in (401, 403):
        message = f'上传到云存储失败（HTTP {code}），请检查原存储空间的写入权限'
    elif code:
        message = f'{label}失败（HTTP {code}）'
    elif isinstance(error, ValueError) and str(error) in {
            '生成文件超过转存上限', '生成文件地址不是公网地址', '生成文件重定向过多',
            '生成文件大小异常', '生成文件分片校验失败', '生成文件版本已变化',
            '任务没有返回有效生成文件', '生成文件读取失败'}:
        message = str(error)
    elif stage == 'verifying_output':
        message = '云存储文件校验失败，请检查对象大小、类型、读取权限和访问域名'
    elif stage == 'fetching_output':
        match = re.search(r'HTTP (\d{3})', str(error)) if isinstance(error, StorageError) else None
        code = int(match[1]) if match else None
        message = '七牛抓取未确认' + (f'（HTTP {code}）' if code else '') + '，请检查原链接和空间权限'
    elif isinstance(error, OSError):
        message = label + '失败，网络连接异常'
    else:
        message = label + '失败，请检查原链接或云存储配置'
    if stage == 'fetching_output':
        message += '，不经过服务器转传'
    return dict(stage=stage, attempt=attempt, code=code, at=time.time_ns() // 1_000_000, message=message)


def transfer_failure_detail(body):
    """Older downloads could erase the terminal error with a late progress update."""
    failure = body.get('failure') if isinstance(body.get('failure'), dict) else {}
    stage = _STAGES.get(failure.get('stage'), '转存')
    detail = failure.get('message')
    if not isinstance(detail, str) or not detail:
        code = failure.get('code')
        start, end = body.get('source_received_at'), failure.get('at')
        if isinstance(code, int):
            detail = f'{stage}失败（HTTP {code}）'
        elif isinstance(start, int) and isinstance(end, int) and end - start >= 30 * 60 * 1000:
            detail = f'{stage}时已达到 30 分钟自动转存时限'
        else:
            detail = f'{stage}失败，旧记录未保存具体原因'
    return detail
