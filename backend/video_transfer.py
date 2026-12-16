"""Read a provider video in bounded, independently retryable byte ranges."""
import asyncio
import ipaddress
import re
import socket
import time
from urllib.parse import urljoin

from tornado.httpclient import HTTPClientError, HTTPRequest
from tornado.netutil import DefaultLoopResolver
from tornado.simple_httpclient import SimpleAsyncHTTPClient


_PART_SIZE = 256 * 1024
_WORKERS = 4
_RETRIES = 2
_INVALID = '生成文件分片校验失败'


class _PublicResolver(DefaultLoopResolver):
    async def resolve(self, host, port, family=socket.AF_UNSPEC):
        # Check exactly the addresses Tornado is going to connect to.
        addresses = await asyncio.wait_for(super().resolve(host, port, family), 15)
        if not addresses or any(not ipaddress.ip_address(addr[0]).is_global for _, addr in addresses):
            raise ValueError('生成文件地址不是公网地址')
        return addresses


async def _fetch(client, url, start, end, etag=None):
    headers = {'Range': f'bytes={start}-{end}', 'Accept-Encoding': 'identity'}
    if etag:
        headers['If-Match'] = etag
    for attempt in range(_RETRIES + 1):
        # The per-response bound also stops a large 200 when Range is ignored.
        # Remember its status even if Tornado closes the stream before fetch returns.
        ignored = False

        def header(line):
            nonlocal ignored
            if line.startswith('HTTP/'):
                ignored = line.split()[1] == '200'

        request = HTTPRequest(url, headers=headers, follow_redirects=False,
                              header_callback=header, decompress_response=False,
                              connect_timeout=20, request_timeout=90)
        try:
            response = await client.fetch(request, raise_error=False)
            if response.code >= 400:
                raise HTTPClientError(response.code)
            return response
        except (HTTPClientError, OSError) as error:
            if ignored and etag is None:
                return None
            code = error.code if isinstance(error, HTTPClientError) else 599
            if attempt == _RETRIES or code not in (408, 429, 500, 502, 503, 504, 599):
                if isinstance(error, OSError):
                    raise
                raise HTTPClientError(code) from None
            await asyncio.sleep(2 ** attempt)


def _validate(response, start, end, total, etag):
    if response.headers.get('ETag') != etag:
        raise ValueError('生成文件版本已变化')
    expected = end - start + 1
    if (response.code != 206 or response.headers.get('Content-Range', '').lower() != f'bytes {start}-{end}/{total}'
            or response.headers.get('Content-Encoding', 'identity').lower() != 'identity'
            or response.headers.get('Content-Length') not in (None, str(expected))
            or len(response.body) != expected):
        raise ValueError(_INVALID)


async def download_video(url, progress=None):
    """Return complete video bytes. No provider credentials or new inference requests."""
    from backend.inference import MAX_OUTPUT, download_memory, public_url

    resolver = _PublicResolver()
    client = SimpleAsyncHTTPClient(force_instance=True, resolver=resolver,
                                   max_clients=_WORKERS, max_body_size=_PART_SIZE)
    owner = asyncio.current_task()
    reported = 0
    last = 0
    closed = False

    async def report(size, final=False):
        nonlocal last, reported
        if not progress or closed or owner.cancelling() or size <= reported:
            return
        if final or time.monotonic() - last >= .5:
            last, reported = time.monotonic(), size
            await progress(size)

    try:
        for _ in range(5):
            public_url(url)
            probe = await _fetch(client, url, 0, 0)
            if probe is None or probe.code not in (301, 302, 303, 307, 308):
                break
            url = urljoin(url, probe.headers.get('Location', ''))
        else:
            raise ValueError('生成文件重定向过多')

        total = etag = None
        if probe is not None and probe.code != 200:
            match = re.fullmatch(r'bytes 0-0/([0-9]{1,20})', probe.headers.get('Content-Range', ''), re.I)
            if not match or not (total := int(match[1])):
                raise ValueError(_INVALID)
            if total > MAX_OUTPUT:
                raise ValueError('生成文件超过转存上限')
            etag = probe.headers.get('ETag')
            _validate(probe, 0, 0, total, etag)

        # A weak/missing validator cannot establish that all parts belong together.
        if not etag or not re.fullmatch(r'"[\x21\x23-\x7e\x80-\xff]*"', etag):
            raw = await download_memory(url, progress=report if progress else None)
            if not raw or len(raw) > MAX_OUTPUT or (total and len(raw) != total):
                raise ValueError('生成文件读取失败')
            await report(len(raw), final=True)
            return raw

        data = bytearray(total)
        data[0] = probe.body[0]
        completed = 1
        offsets = iter(range(1, total, _PART_SIZE))
        lock = asyncio.Lock()

        async def worker():
            nonlocal completed
            for start in offsets:
                end = min(start + _PART_SIZE, total) - 1
                part = await _fetch(client, url, start, end, etag)
                _validate(part, start, end, total, etag)
                data[start:end + 1] = part.body
                completed += len(part.body)
                async with lock:
                    await report(completed)

        tasks = [asyncio.create_task(worker()) for _ in range(_WORKERS)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if completed != total:
            raise ValueError(_INVALID)
        await report(total, final=True)
        return bytes(data)
    finally:
        closed = True
        client.close()
        resolver.close()
