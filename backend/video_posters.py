"""Generate cached first-frame thumbnails without exposing the original video."""

import asyncio
import hashlib
import http.client
import ipaddress
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote, urlencode, urljoin, urlsplit, urlunsplit

from tornado.web import HTTPError

_poster_slots = asyncio.Semaphore(2)
_MAX_POSTER_BYTES = 2 * 1024 * 1024
_poster_locks = [asyncio.Lock() for _ in range(32)]


def _checked_jpeg(content_type, read):
    if content_type.split(';')[0].lower() != 'image/jpeg':
        raise ValueError('Storage did not return a JPEG')
    image = read(_MAX_POSTER_BYTES + 1)
    if len(image) > _MAX_POSTER_BYTES or not image.startswith(b'\xff\xd8') or not image.endswith(b'\xff\xd9'):
        raise ValueError('Invalid storage thumbnail')
    return image


def _read_image(url):
    for _ in range(4):
        parts = urlsplit(url)
        if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.port not in (None, 443):
            raise ValueError('Invalid storage URL')
        addresses = socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
            raise ValueError('Storage address must be public')
        connection = http.client.HTTPSConnection(parts.hostname, timeout=5)
        address = addresses[0][4][0]
        connection._create_connection = lambda _, timeout, source: socket.create_connection((address, 443), timeout, source)
        try:
            path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
            connection.request('GET', path, headers={'Accept': 'image/jpeg', 'Accept-Encoding': 'identity'})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(url, response.getheader('Location', ''))
                continue
            if response.status != 200:
                raise ValueError('Storage did not return a JPEG')
            return _checked_jpeg(response.getheader('Content-Type', ''), response.read)
        finally:
            connection.close()
    raise ValueError('Too many redirects')


def _snapshot_url(body, profile):
    from backend.cloud_storage import TTL, access_domain, aliyun, tencent

    provider = body['provider']
    key = body['key']
    private = body.get('access_mode') == 'private'
    if private and not profile:
        raise ValueError('Private thumbnail requires the original storage configuration')
    if provider == 'qiniu':
        base = access_domain(profile) + '/' + quote(key, safe='/') if profile else body['url']
        operation = 'vframe/jpg/offset/0/w/480/rotate/auto'
        parts = urlsplit(base)
        url = urlunsplit(parts._replace(query=operation, fragment=''))
        if private:
            import qiniu
            return qiniu.Auth(profile['access_key_id'], profile['access_key_secret']).private_download_url(url, expires=TTL)
        return url
    if provider == 'aliyun':
        params = {'x-oss-process': 'video/snapshot,t_0,f_jpg,w_480,ar_auto'}
        if profile:
            return aliyun(profile).sign_url('GET', key, TTL, params=params, slash_safe=True)
    elif provider == 'tencent':
        params = {'ci-process': 'snapshot', 'time': '0', 'format': 'jpg', 'width': '480'}
        if profile:
            return tencent(profile).get_presigned_url(Bucket=profile['bucket_name'], Key=key, Method='GET', Expired=TTL, Params=params)
    else:
        raise ValueError('Unknown cloud storage provider')
    return urlunsplit(urlsplit(body['url'])._replace(query=urlencode(params), fragment=''))


def _cloud_image(body, profile):
    if not profile or body['provider'] != 'tencent':
        return _read_image(_snapshot_url(body, profile))

    from qcloud_cos.cos_exception import CosClientError, CosServiceError
    from backend.cloud_storage import endpoint, tencent

    # Tencent resolves its official COS hostname to an internal service address
    # within its cloud. Only the official, TLS-verified SDK endpoint is used here.
    region = profile['region']
    if not re.fullmatch(r'[a-z][a-z0-9-]{1,40}', region):
        raise ValueError('Invalid COS region')
    try:
        client = tencent({**profile, 'endpoint': endpoint('tencent', region)})
        result = client.get_snapshot(Bucket=profile['bucket_name'], Key=body['key'],
                                     Time='0', Width='480', Format='jpg')
        with result['Body'].get_raw_stream() as stream:
            return _checked_jpeg(stream.headers.get('Content-Type', ''), stream.read)
    except (CosClientError, CosServiceError):
        raise ValueError('COS could not return the video thumbnail') from None


def _generate(cache, path, cloud):
    with tempfile.TemporaryDirectory(dir=cache.parent) as directory:
        temporary = Path(directory) / 'poster.jpg'
        if cloud:
            temporary.write_bytes(_cloud_image(*cloud))
            temporary.replace(cache)
            return
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ValueError('FFmpeg unavailable')
        result = subprocess.run(
            [ffmpeg, '-nostdin', '-loglevel', 'error', '-protocol_whitelist', 'file,pipe',
             '-format_whitelist', 'mov,matroska,webm', '-i', str(path),
             '-map', '0:V:0', '-frames:v', '1',
             '-vf', 'scale=480:480:force_original_aspect_ratio=decrease',
             '-c:v', 'mjpeg', '-f', 'image2pipe', 'pipe:1'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10,
        )
        if result.returncode or not result.stdout:
            raise ValueError('Could not decode video thumbnail')
        temporary.write_bytes(result.stdout)
        temporary.replace(cache)


async def _serve(handler, key, path=None, cloud=None):
    digest = hashlib.sha256(key.encode()).hexdigest()
    cache = handler.settings['config']['data_dir'] / 'posters' / (digest + '.jpg')
    async with _poster_locks[int(digest[:2], 16) % len(_poster_locks)]:
        if not cache.is_file():
            cache.parent.mkdir(exist_ok=True)
            try:
                async with _poster_slots:
                    await asyncio.to_thread(_generate, cache, path, cloud)
            except (OSError, ValueError, http.client.HTTPException, subprocess.TimeoutExpired):
                raise HTTPError(404) from None
    handler.set_header('Content-Type', 'image/jpeg')
    handler.set_header('X-Content-Type-Options', 'nosniff')
    handler.set_header('Cache-Control', 'private, max-age=3600')
    handler.finish(cache.read_bytes())


async def serve_poster(handler, directory, filename):
    root = (handler.settings['config']['data_dir'] / directory).resolve()
    path = (root / filename).resolve()
    if path.parent != root or not path.is_file():
        raise HTTPError(404)
    stat = path.stat()
    await _serve(handler, f'{path}:{stat.st_size}:{stat.st_mtime_ns}', path=path)


async def serve_upload_poster(handler, row):
    from backend.cloud_storage import fingerprint, upload_profile

    body = row['body']
    if body.get('status') != 'completed' or not body.get('mime', '').startswith('video/'):
        raise HTTPError(404)
    owner = body['owner_id']
    config = handler.settings['config'] if owner == handler.owner else (
        handler.application.settings.get('collaboration_actors', {}).get(owner, {}).get('config')
    )
    profile = upload_profile(config, body) if config else None
    if profile and (profile['provider'] != body['provider'] or fingerprint(profile) != body.get('profile_fingerprint')):
        profile = None
    if body.get('access_mode') == 'private' and not profile:
        raise HTTPError(404)
    await _serve(handler, f"native:{owner}:{row['block_id']}:{body['url']}", cloud=(body, profile))


async def read_poster_record(pool, block_id, owner, kind):
    from backend.entities import shard_index

    # Thumbnails are read-only and may arrive in batches as the canvas renders.
    shard = pool.shard_pools[shard_index(block_id)]
    async with shard.connection() as conn:
        row = await (await conn.execute(
            "SELECT block_id,body FROM entities WHERE block_id=%s AND body->>'owner_id'=%s AND body->>'kind'=%s",
            (block_id, owner, kind),
        )).fetchone()
    if not row:
        raise HTTPError(404)
    return row


async def serve_cloud_poster(handler, source, owner):
    source = source.removeprefix('/hotpoor/director')
    private = re.fullmatch(r'/api/storage/uploads/([0-9a-f]{32})/read', source)
    if private:
        row = await read_poster_record(handler.projects, private[1], owner, 'cloud_upload')
        await serve_upload_poster(handler, row)
        return
    for shard in handler.projects.shard_pools:
        async with shard.connection() as conn:
            row = await (await conn.execute(
                """SELECT block_id,body FROM entities WHERE body->>'kind'='cloud_upload'
                AND body->>'owner_id'=%s AND body->>'url'=%s AND body->>'status'='completed' LIMIT 1""",
                (owner, source),
            )).fetchone()
        if row:
            await serve_upload_poster(handler, row)
            return
    raise HTTPError(404)
