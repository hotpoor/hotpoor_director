"""Use the original failed video job; no network, provider keys, or paid submissions."""
import asyncio
import copy
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from tornado.httpclient import HTTPClientError
from tornado.web import HTTPError

from backend import inference, job_history
from backend.cloud_storage import StorageError, StorageProfileChanged
from backend.transfer_errors import transfer_failure
from test_inference import Pool, VIDEO


ID = 'a' * 32
PROJECT = 'b' * 32
LINK = 'https://files.example.org/video.mp4?sig=private'


def failed_job(**changes):
    body = dict(kind='generation', project_id=PROJECT, owner_id='owner', credential_owner='creator',
                storage_owner='storage', provider='service-inference', type='video', model=VIDEO,
                output_storage='cloud', storage_profile_id='bucket', storage_profile_fingerprint='pinned',
                status='failed', remote_status='reading_output', transfer_status='failed', outputs=[],
                source_outputs=[LINK], pending_outputs=[LINK], transfer_attempts=3, error=None,
                submitted_at=1000, source_received_at=2000, failure={'stage': 'reading_output', 'at': 1802000},
                cost={'currency': 'USD', 'amount': '1.50'}, usage={'tokens': 1234}, remote_task_id='original',
                generation_timeline=[{'stage': 'submitted', 'at': 1000}, {'stage': 'source_received', 'at': 2000}])
    return {**body, **changes}


def handler(tmp_path, body):
    pool = Pool({ID: {'block_id': ID, 'body': body}})
    config = dict(data_dir=tmp_path, cloud_mode=True, cloud_owner='owner', generation_worker='current')
    manager = inference.InferenceManager(config, pool)
    h = SimpleNamespace(jobs=pool, owner='owner', collaboration_project=PROJECT, collaboration_role='editor',
                        application=SimpleNamespace(settings={'config': config, 'inference_manager': manager}),
                        data=lambda: {}, finish=Mock())
    return h, manager


def test_one_manual_attempt_has_a_new_deadline_and_keeps_job_identity(tmp_path):
    body = failed_job()
    h, manager = handler(tmp_path, body)
    posted = inference.RetryTransferHandler.post
    output = {'remote_url': 'https://saved.example/video.mp4', 'mime': 'video/mp4'}

    async def run():
        entered, done = asyncio.Event(), asyncio.Event()

        async def save(job_id, job, outputs):
            assert job_id == ID and outputs == [LINK]
            assert job['storage_profile_id'] == 'bucket' and job['storage_owner'] == 'storage'
            entered.set()
            await done.wait()
            return [output]

        with patch.object(manager, 'store_outputs', save), patch('backend.inference.api', AsyncMock()) as api:
            await posted(h, ID)
            await asyncio.wait_for(entered.wait(), timeout=1)
            assert body['status'] == 'running' and body['transfer_status'] == 'retrying'
            assert body['transfer_started_at'] > 1802000 and body['source_received_at'] == 2000
            assert body['generation_worker'] == 'current'
            with pytest.raises(HTTPError) as conflict:
                await posted(h, ID)
            assert conflict.value.status_code == 409
            done.set()
            await manager.tasks[ID]
            api.assert_not_called()
            assert body['outputs'] == [output]
            assert body['transfer_status'] == body['status'] == 'completed'
            assert body['source_outputs'] == [LINK] and body['pending_outputs'] is None
            assert body['failure'] is None and body['error'] is None
            assert body['transfer_retries'] == 1 and body['transfer_attempts'] == 3
            assert body['remote_task_id'] == 'original' and body['usage']['tokens'] == 1234
            assert body['cost'] == failed_job()['cost']
            assert [e['stage'] for e in body['generation_timeline']] == [
                'submitted', 'source_received', 'transfer_failed', 'retry_transfer', 'archived']
            previous = body['generation_timeline'][2]
            assert previous['at'] == 1802000 and '30 分钟' in previous['reason']
            with pytest.raises(HTTPError):
                await posted(h, ID)

    asyncio.run(run())


@pytest.mark.parametrize('changes', [
    {'status': 'running'}, {'transfer_status': None}, {'outputs': [{'remote_url': LINK}]},
    {'type': 'image'}, {'output_storage': 'local'}, {'provider': 'comfyui'}, {'imported': True},
    {'storage_profile_fingerprint': ''}, {'storage_profile_id': ''}, {'owner_id': 'other'},
    {'project_id': 'other'}, {'source_outputs': [], 'pending_outputs': None},
    {'pending_outputs': [LINK, None]}, {'pending_outputs': ['https://127.0.0.1/file']},
])
def test_manual_transfer_cannot_change_scope_or_use_unavailable_sources(tmp_path, changes):
    h, manager = handler(tmp_path, failed_job(**changes))
    with pytest.raises(HTTPError):
        asyncio.run(inference.RetryTransferHandler.post(h, ID))
    assert not manager.tasks and not h.jobs.patches


def test_restart_only_retries_original_video_storage_even_without_key(tmp_path):
    body = failed_job(status='running', transfer_status='retrying', transfer_started_at=int(time.time()*1000),
                      transfer_retries=1, remote_task_id=None)
    _, manager = handler(tmp_path, body)

    async def run():
        with patch('backend.inference.load_key', side_effect=AssertionError('no key needed')), \
             patch('backend.cloud_storage.fetch_generated_video', AsyncMock(return_value=None)), \
             patch('backend.video_transfer.download_video', AsyncMock(side_effect=HTTPClientError(403, LINK))) as read, \
             patch('backend.cloud_storage.store_generated', AsyncMock()) as save:
            await manager.start()
            await manager.tasks[ID]
            read.assert_awaited_once()
            save.assert_not_called()

    asyncio.run(run())
    assert body['status'] == body['transfer_status'] == 'failed'
    assert body['failure']['stage'] == 'reading_output' and body['failure']['code'] == 403
    assert '403' in body['error'] and '过期' in body['error'] and 'private' not in body['error']
    assert body['source_outputs'] == body['pending_outputs'] == [LINK]


def test_automatic_timeout_switches_to_range_and_late_progress_cannot_clear_error(tmp_path):
    body = failed_job(status='running', transfer_status=None, transfer_attempts=0, failure=None)
    h, manager = handler(tmp_path, body)
    calls = []

    async def read(url, progress):
        calls.append(progress)
        await progress(16384)
        raise TimeoutError(LINK)

    async def run():
        with patch('backend.cloud_storage.fetch_generated_video', AsyncMock(return_value=None)), \
             patch('backend.inference.download_memory', AsyncMock(side_effect=read)) as once, \
             patch('backend.video_transfer.download_video', AsyncMock(side_effect=read)) as ranges, \
             patch('backend.inference.asyncio.sleep', AsyncMock()):
            await manager.archive_cloud_outputs(ID, body, [LINK], [LINK], {}, int(time.time()*1000))
            once.assert_awaited_once()
            assert ranges.await_count == 2
            assert '读取上游原文件超时' in body['error'] and 'private' not in body['error']
            assert body['status'] == 'failed' and body['progress']['phase'] == 'transfer_failed'
            saved = copy.deepcopy(h.jobs.patches)
            for report in calls:
                await report(32768)
            assert h.jobs.patches == saved

    asyncio.run(run())


def test_cancelled_tornado_stream_ignores_late_chunks():
    async def run():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        callbacks = []

        async def fetch(request, **kwargs):
            callbacks.append(request.streaming_callback)
            started.set()
            await asyncio.Future()

        progress = AsyncMock()
        with patch.object(loop, 'getaddrinfo', AsyncMock(return_value=[(0, 0, 0, '', ('1.1.1.1', 443))])), \
             patch('backend.inference.AsyncHTTPClient', return_value=SimpleNamespace(fetch=fetch)):
            task = asyncio.create_task(inference.download_memory(LINK, progress))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            callbacks[0](b'late')
            await asyncio.sleep(0)
            progress.assert_not_awaited()
    asyncio.run(run())


def test_history_explains_legacy_transfer_timeout_without_db_writes():
    with patch.object(job_history, 'read_rows', AsyncMock(return_value=[{'block_id': ID, 'body': failed_job()}])):
        body = asyncio.run(job_history.history_snapshot([], PROJECT, 'owner'))['history'][0]['body']
    assert '读取上游原文件' in body['error'] and '30 分钟' in body['error']


@pytest.mark.parametrize('stage,error,expected', [
    ('reading_output', HTTPClientError(410, LINK), '原链接可能已过期'),
    ('reading_output', ValueError('生成文件超过转存上限'), '超过转存上限'),
    ('uploading_output', HTTPClientError(403, LINK), '写入权限'),
    ('uploading_output', StorageProfileChanged(LINK), '恢复原配置'),
    ('verifying_output', StorageError(LINK), '校验失败'),
    ('fetching_output', StorageError('抓取（HTTP 504）' + LINK), '七牛'),
])
def test_sanitized_transfer_diagnostics(stage, error, expected):
    failure = transfer_failure(error, stage, 1)
    assert expected in failure['message'] and 'private' not in str(failure)
