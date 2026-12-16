"""Offline checks for manual video transfers."""
import asyncio
import re
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from tornado.httpclient import HTTPClientError
from tornado.httputil import HTTPHeaders

from backend import inference, video_transfer as transfer


URL = 'https://example.com/result.mp4?signature=private'
DATA = bytes(range(171))
ETAG = '"version-1"'


def response(code, body=b'', **headers):
    return SimpleNamespace(code=code, body=body, headers=HTTPHeaders(headers))


@pytest.fixture
def origin(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(transfer, '_PART_SIZE', 16)
    monkeypatch.setattr(transfer.asyncio, 'sleep', lambda _: sleep(0))
    monkeypatch.setattr(inference, 'download_memory', AsyncMock(return_value=DATA))
    server = SimpleNamespace(active=0, peak=0, reads=Counter(), change=None, closed=False)

    async def fetch(request, raise_error):
        assert not raise_error and not request.follow_redirects and not request.decompress_response
        assert request.headers['Accept-Encoding'] == 'identity'
        assert 'Authorization' not in request.headers
        start, end = map(int, re.fullmatch(r'bytes=(\d+)-(\d+)', request.headers['Range']).groups())
        assert 0 <= start <= end < len(DATA) and end - start < 16
        if start:
            assert request.headers['If-Match'] == ETAG
        else:
            assert end == 0 and 'If-Match' not in request.headers
        server.reads[start] += 1
        server.active += 1
        server.peak = max(server.peak, server.active)
        try:
            await sleep(0)
            result = response(206, DATA[start:end + 1], ETag=ETAG,
                              **{'Content-Range': f'bytes {start}-{end}/{len(DATA)}'})
            if server.change:
                return await server.change(result, start, request)
            return result
        finally:
            server.active -= 1

    def client(**options):
        assert options['max_clients'] == 4 and options['max_body_size'] == 16
        return SimpleNamespace(fetch=fetch, close=lambda: setattr(server, 'closed', True))

    monkeypatch.setattr(transfer, 'SimpleAsyncHTTPClient', client)
    yield server
    assert server.closed and server.active == 0


def test_retry_only_failed_ranges_and_assemble_in_order(origin):
    async def change(result, start, request):
        if start == 1 and origin.reads[start] == 1:
            return response(503)
        if start == 33 and origin.reads[start] == 1:
            raise TimeoutError()
        return result

    origin.change = change
    progress = AsyncMock()
    assert asyncio.run(transfer.download_video(URL, progress)) == DATA
    assert origin.peak == 4
    assert origin.reads == Counter([0, *range(1, len(DATA), 16), 1, 33])
    sizes = [call.args[0] for call in progress.await_args_list]
    assert sizes == sorted(set(sizes)) and sizes[-1] == len(DATA) and len(sizes) <= 2
    inference.download_memory.assert_not_awaited()


@pytest.mark.parametrize('status,attempts', [(403, 1), (412, 1), (503, 3), (599, 3)])
def test_http_errors_do_not_restart_entire_video(origin, status, attempts):
    async def change(result, start, request):
        return response(status) if start == 17 else result

    origin.change = change
    with pytest.raises(HTTPClientError) as exc:
        asyncio.run(transfer.download_video(URL))
    assert exc.value.code == status and 'signature' not in str(exc.value)
    assert origin.reads[17] == attempts and origin.reads[0] == 1
    inference.download_memory.assert_not_awaited()


@pytest.mark.parametrize('defect', ['probe', 'offset', 'total', 'short', 'length', 'encoding', 'version', 'ignored'])
def test_inconsistent_or_incomplete_parts_are_never_returned(origin, defect):
    async def change(result, start, request):
        if start == 0 and defect == 'probe':
            result.headers.pop('Content-Range')
        if start == 17:
            if defect == 'offset':
                result.headers['Content-Range'] = 'bytes 0-15/171'
            if defect == 'total':
                result.headers['Content-Range'] = 'bytes 17-32/172'
            if defect == 'short':
                result.body = result.body[:-1]
            if defect == 'length':
                result.headers['Content-Length'] = '17'
            if defect == 'encoding':
                result.headers['Content-Encoding'] = 'gzip'
            if defect == 'version':
                result.headers['ETag'] = '"version-2"'
            if defect == 'ignored':
                result.code = 200
        return result

    origin.change = change
    with pytest.raises(ValueError, match='分片校验失败|版本已变化'):
        asyncio.run(transfer.download_video(URL))
    inference.download_memory.assert_not_awaited()


@pytest.mark.parametrize('mode', ['missing', 'weak', 'ignored', 'ignored_large'])
def test_no_reliable_ranges_falls_back_once(origin, mode):
    async def change(result, start, request):
        if mode == 'ignored':
            return response(200, DATA)
        if mode == 'ignored_large':
            request.header_callback('HTTP/1.1 200 OK\r\n')
            raise HTTPClientError(599)
        if mode == 'missing':
            del result.headers['ETag']
        else:
            result.headers['ETag'] = 'W/' + ETAG
        return result

    origin.change = change
    assert asyncio.run(transfer.download_video(URL)) == DATA
    assert origin.reads == {0: 1}
    inference.download_memory.assert_awaited_once_with(URL, progress=None)


def test_limit_applies_before_any_workers_or_fallback(origin, monkeypatch):
    monkeypatch.setattr(inference, 'MAX_OUTPUT', len(DATA) - 1)
    with pytest.raises(ValueError, match='超过转存上限'):
        asyncio.run(transfer.download_video(URL))
    assert origin.reads == {0: 1}
    inference.download_memory.assert_not_awaited()


def test_fallback_must_match_known_total(origin):
    async def change(result, start, request):
        del result.headers['ETag']
        return result

    origin.change = change
    inference.download_memory.return_value = DATA[:-1]
    with pytest.raises(ValueError, match='生成文件读取失败'):
        asyncio.run(transfer.download_video(URL))


@pytest.mark.parametrize('location,attempts', [('http://127.0.0.1/file', 1), ('/loop', 5)])
def test_redirects_are_checked_and_bounded(origin, location, attempts):
    async def change(result, start, request):
        return response(302, Location=location)

    origin.change = change
    with pytest.raises(ValueError, match='内网地址|重定向过多'):
        asyncio.run(transfer.download_video(URL))
    assert origin.reads == {0: attempts}


def test_resolver_rejects_private_address_in_mixed_answers(monkeypatch):
    resolve = AsyncMock(return_value=[(2, ('1.1.1.1', 443)), (2, ('10.0.0.1', 443))])
    monkeypatch.setattr(transfer.DefaultLoopResolver, 'resolve', resolve)
    with pytest.raises(ValueError, match='公网地址'):
        asyncio.run(transfer._PublicResolver().resolve('example.com', 443))


def test_cancellation_stops_workers_and_suppresses_late_fallback_progress(origin):
    async def check():
        ready = asyncio.Event()
        progress = AsyncMock()

        async def change(result, start, request):
            if start:
                ready.set()
                await asyncio.Future()
            return result

        async def fallback(url, progress):
            ready.set()
            await asyncio.Future()

        for use_fallback in (False, True):
            ready.clear()
            origin.change = AsyncMock(return_value=response(200)) if use_fallback else change
            inference.download_memory.side_effect = fallback
            task = asyncio.create_task(transfer.download_video(URL, progress))
            await asyncio.wait_for(ready.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert origin.active == 0
        await inference.download_memory.await_args.kwargs['progress'](100)
        progress.assert_not_awaited()

    asyncio.run(check())
