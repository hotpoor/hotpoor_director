from urllib.parse import parse_qs, urlsplit

import pytest

from backend.cloud_storage import access_domain, normalize
from backend.video_posters import _read_image, _snapshot_url


@pytest.mark.parametrize(
    'provider,bucket,region,domain',
    [
        ('qiniu', 'director-fixture', 'z0', 'https://static.example.com'),
        ('tencent', 'director-fixture-1234567890', 'ap-guangzhou', ''),
        ('aliyun', 'director-fixture', 'cn-hangzhou', ''),
    ],
)
def test_native_snapshot_parameters_are_covered_by_private_signature(provider, bucket, region, domain):
    pytest.importorskip({'qiniu': 'qiniu', 'tencent': 'qcloud_cos', 'aliyun': 'oss2'}[provider])
    profile = normalize({
        'provider': provider, 'access_mode': 'private', 'bucket_name': bucket,
        'region': region, 'domain': domain, 'access_key_id': 'fixture-key-id',
        'access_key_secret': 'fixture-secret-do-not-send',
    })
    body = {
        'provider': provider, 'access_mode': 'private', 'key': 'video/test.mp4',
        'url': access_domain(profile) + '/video/test.mp4',
    }
    url = _snapshot_url(body, profile)
    assert urlsplit(url).path == '/video/test.mp4'
    assert 'fixture-secret-do-not-send' not in url
    query = parse_qs(urlsplit(url).query)
    if provider == 'qiniu':
        assert urlsplit(url).query.startswith('vframe/jpg/offset/0/w/480/rotate/auto&')
        assert 'token' in query
    elif provider == 'tencent':
        assert query['ci-process'] == ['snapshot']
        assert query['time'] == ['0']
        assert {'ci-process', 'time', 'format', 'width'} <= set(query['q-url-param-list'][0].split(';'))
        assert 'q-signature' in query
    else:
        assert query['x-oss-process'] == ['video/snapshot,t_0,f_jpg,w_480,ar_auto']
        assert 'x-oss-signature' in query
    with pytest.raises(ValueError, match='original storage configuration'):
        _snapshot_url(body, None)


def test_poster_fetch_does_not_read_original_video(monkeypatch):
    class Response:
        status = 200

        def getheader(self, name, default=None):
            return 'video/mp4'

        def read(self, length):
            pytest.fail('Video body must never be read by the poster endpoint')

    class Connection:
        def __init__(self, host, timeout):
            pass

        def request(self, method, path, headers):
            pass

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr('backend.video_posters.socket.getaddrinfo',
                        lambda *args, **kwargs: [(0, 0, 0, '', ('1.1.1.1', 443))])
    monkeypatch.setattr('backend.video_posters.http.client.HTTPSConnection', Connection)
    with pytest.raises(ValueError, match='JPEG'):
        _read_image('https://storage.example.com/video.mp4')


def test_configured_cos_uses_sdk_on_official_endpoint(monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    from backend.video_posters import _cloud_image

    pytest.importorskip('qcloud_cos')
    jpeg = b'\xff\xd8fixture\xff\xd9'
    stream = BytesIO(jpeg)
    stream.headers = {'Content-Type': 'image/jpeg'}

    def get_snapshot(**options):
        assert options == {'Bucket': 'director-1234567890', 'Key': 'video/test.mp4',
                           'Time': '0', 'Width': '480', 'Format': 'jpg'}
        return {'Body': SimpleNamespace(get_raw_stream=lambda: stream)}

    def client(profile):
        assert profile['endpoint'] == 'https://cos.ap-guangzhou.myqcloud.com'
        return SimpleNamespace(get_snapshot=get_snapshot)

    monkeypatch.setattr('backend.cloud_storage.tencent', client)
    profile = {'bucket_name': 'director-1234567890', 'region': 'ap-guangzhou',
               'endpoint': 'https://example.com'}
    assert _cloud_image({'provider': 'tencent', 'key': 'video/test.mp4'}, profile) == jpeg
    assert stream.closed
