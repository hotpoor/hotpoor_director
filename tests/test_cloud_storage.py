import asyncio
import base64
import json
import os
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock, patch
from urllib.parse import urlsplit,parse_qs,unquote
import pytest
from tornado.web import HTTPError
from backend import cloud_storage as s


def profile(provider='qiniu'):
    return s.normalize(dict(provider=provider,access_key_id='fake-access-id',access_key_secret='fake-secret-value',bucket_name='fixture-1250000000',region={'qiniu':'z0','aliyun':'cn-hangzhou','tencent':'ap-guangzhou'}[provider],domain='https://cdn.example.com'))


@pytest.mark.parametrize('provider',s.PROVIDERS)
def test_scoped_real_sdk_signatures(provider):
    p=profile(provider);grant=s.sign_upload(p,'director/references/owner/file.png','image/png',16)
    assert p['access_key_secret'] not in json.dumps(grant)
    assert grant['url'].startswith('https://')
    if provider=='qiniu':
        policy=json.loads(base64.urlsafe_b64decode(grant['fields']['token'].split(':')[-1]))
        assert policy['scope']==p['bucket_name']+':director/references/owner/file.png'
        assert policy['insertOnly']==1 and policy['fsizeLimit']==16 and policy['mimeLimit']=='image/png'
    else:
        assert grant['method']=='PUT' and grant['headers']=={'Content-Type':'image/png'}
        assert urlsplit(grant['url']).hostname.startswith(p['bucket_name']+'.')
        assert unquote(urlsplit(grant['url']).path).endswith('/director/references/owner/file.png')
        query=parse_qs(urlsplit(grant['url']).query)
        assert ('x-oss-signature' if provider=='aliyun' else 'q-signature') in query


def test_separate_profiles_permissions_and_no_disclosure(tmp_path, monkeypatch):
    from backend.config import load_config
    monkeypatch.setenv('DIRECTOR_DATA_DIR', str(tmp_path))
    config=load_config();value={'active_provider':'qiniu','profiles':{p:profile(p) for p in s.PROVIDERS}}
    s.save(config,value);assert s.load(config)==value
    if os.name == 'nt':
        script = """
        $ErrorActionPreference = 'Stop'
        $file = Get-Acl -LiteralPath $env:DIRECTOR_TEST_ACL_FILE
        $parent = Get-Acl -LiteralPath (Split-Path $env:DIRECTOR_TEST_ACL_FILE)
        $allow = @($file.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | Where-Object {$_.AccessControlType -eq 'Allow'} | ForEach-Object {$_.IdentityReference.Value})
        @{protected=$parent.AreAccessRulesProtected;allow=$allow;user=[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value} | ConvertTo-Json -Compress
        """
        result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
            env={**{k:v for k,v in os.environ.items() if k.lower() != 'psmodulepath'},
                 'DIRECTOR_TEST_ACL_FILE':str(tmp_path/'.cloud-storage.json')},
            capture_output=True, text=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        acl=json.loads(result.stdout)
        # Windows may retain explicit SYSTEM, Administrators and OWNER RIGHTS
        # entries; ordinary users/groups must not gain access to the secret.
        allowed={acl['user'], 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4'}
        assert acl['protected'] and acl['user'] in acl['allow']
        assert set(acl['allow']) <= allowed
    else:
        assert (tmp_path/'.cloud-storage.json').stat().st_mode&0o777==0o600
    assert 'fake-access-id' not in json.dumps(s.public_view(value))
    assert 'fake-secret-value' not in json.dumps(s.public_view(value))
    assert s.normalize({**profile(),'access_key_id':'','access_key_secret':''},profile())==profile()
    with pytest.raises(ValueError):s.normalize({**profile(),'access_key_id':'','access_key_secret':''})


@pytest.mark.parametrize('changes',[{'domain':''},{'domain':'http://127.0.0.1'},{'endpoint':'https://evil.example.com'}, {'region':'bad'},{'bucket_name':'BAD'},{'domain':'https://user:password@cdn.example.com'}])
def test_invalid_configuration(changes):
    with pytest.raises(ValueError):s.normalize({**profile(),**changes})


def test_confirmation_checks_ownership_and_public_access(tmp_path):
    p=profile();s.save({'data_dir':tmp_path},{'active_provider':'qiniu','profiles':{'qiniu':p}})
    body=dict(provider='qiniu',profile_fingerprint=s.fingerprint(p),key='file.png',url='https://cdn.example.com/file.png',name='file.png',size=16,mime='image/png',status='pending')
    h=SimpleNamespace(settings={'config':{'data_dir':tmp_path}},owner='owner',projects=Mock(),finish=Mock())
    with patch.object(s,'owned',AsyncMock(side_effect=HTTPError(404))) as owned:
        with pytest.raises(HTTPError):asyncio.run(s.UploadConfirmHandler.post(h,'id'))
        owned.assert_awaited_once_with(h.projects,'id','owner','cloud_upload')
    with patch.object(s,'owned',AsyncMock(return_value={'body':body})),patch.object(s,'verify_object') as verify,patch.object(s,'verify_public',AsyncMock(side_effect=s.StorageError('not public'))):
        with pytest.raises(HTTPError):asyncio.run(s.UploadConfirmHandler.post(h,'id'))
        verify.assert_called_once_with(p,'file.png',16,'image/png');h.finish.assert_not_called()


def test_provider_errors_are_sanitized():
    with patch.object(s,'aliyun',side_effect=RuntimeError('fake-secret-value')):
        with pytest.raises(s.StorageError) as error:s.probe(profile('aliyun'))
        assert 'fake-secret-value' not in str(error.value)


@pytest.mark.parametrize('raw,expected',[('', ''),('/project//images/', 'project/images'),(' 图片/参考图 ', '图片/参考图')])
def test_prefix_normalization_and_object_location(raw,expected):
    p=s.normalize({**profile(),'path_prefix':raw})
    assert p['path_prefix']==expected
    assert s.object_key(p,'owner','unique-id','image/png')==(expected+'/' if expected else '')+'unique-id.png'


@pytest.mark.parametrize('raw',['../images','images/../a','./a','https://cdn.example/a','a?b','a#b','a%2fb','a\\b','a/\n/b'])
def test_invalid_prefix(raw):
    with pytest.raises(ValueError):s.normalize({**profile(),'path_prefix':raw})


def test_existing_profile_paths_remain_compatible():
    p=profile();p.pop('path_prefix')
    assert s.object_key(p,'owner','id','image/png')=='director/references/owner/id.png'


@pytest.mark.parametrize('provider', ['qiniu', 'tencent'])
def test_md5_grant_reuses_completed_project_upload(tmp_path, provider):
    from contextlib import asynccontextmanager
    from qcloud_cos.cos_exception import CosServiceError
    class Pool:
        def __init__(self):self.rows={}
        @asynccontextmanager
        async def connection(self):yield self
        async def execute(self,sql,args, **routing):
            if sql.startswith('INSERT'):self.rows.setdefault(args[0],{'body':args[1].obj})
            return SimpleNamespace(fetchone=AsyncMock(return_value=self.rows.get(args[0])))
    pool=Pool();p=s.normalize({**profile(provider),'access_mode':'private'})
    s.save({'data_dir':tmp_path},{'active_provider':provider,'profiles':{provider:p}})
    data=dict(name='one.png',mime='image/png',size=4,md5='098f6bcd4621d373cade4e832627b4f6',project_id='a'*32)
    h=SimpleNamespace(settings={'config':{'data_dir':tmp_path}},owner='owner',projects=pool,data=lambda:data,finish=Mock())
    cos = Mock()
    cos.head_object.return_value = {'Content-Length': '4', 'Content-Type': 'image/png'}
    with patch.object(s,'owned',AsyncMock()) as own,patch.object(s,'sign_upload',return_value={'method':'PUT'}) as sign,patch.object(s,'tencent',return_value=cos):
        asyncio.run(s.UploadGrantHandler.post(h))
        own.assert_awaited_once_with(pool,'a'*32,'owner','project')
        upload_id=h.finish.call_args.args[0]['upload_id'];body=pool.rows[upload_id]['body']
        assert body['key']=='director/references/'+data['project_id']+'/'+data['md5']+'.png'
        assert 'fake-secret-value' not in json.dumps(body)
        body['status']='completed';data['name']='renamed.png'
        asyncio.run(s.UploadGrantHandler.post(h))
        assert h.finish.call_args.args[0]['reused'] is True
        assert h.finish.call_args.args[0]['asset']['id']==upload_id
        assert sign.call_count==1 and len(pool.rows)==1
        if provider != 'tencent':
            cos.head_object.assert_not_called()
            return

        cos.head_object.assert_called_once_with(Bucket=p['bucket_name'], Key=body['key'])
        cos.head_object.side_effect = CosServiceError('HEAD', '<Error><Code>AccessDenied</Code></Error>', 403)
        with pytest.raises(HTTPError) as denied:
            asyncio.run(s.UploadGrantHandler.post(h))
        assert denied.value.status_code == 502 and sign.call_count == 1

        cos.head_object.side_effect = CosServiceError('HEAD', '<Error><Code>NoSuchResource</Code></Error>', 404)
        asyncio.run(s.UploadGrantHandler.post(h))
        assert h.finish.call_args.args[0]['upload_id'] == upload_id
        assert sign.call_args.args[1] == body['key']
        assert sign.call_count == 2 and len(pool.rows) == 1
        own.return_value = pool.rows[upload_id]
        with pytest.raises(HTTPError) as missing:
            asyncio.run(s.UploadConfirmHandler.post(h, upload_id))
        assert missing.value.status_code == 502

        cos.head_object.side_effect = None
        asyncio.run(s.UploadConfirmHandler.post(h, upload_id))
        assert h.finish.call_args.args[0]['url'] == f'/api/storage/uploads/{upload_id}/read'
        cos.get_presigned_url.return_value = 'https://cdn.example.com/signed'
        h.redirect = Mock()
        asyncio.run(s.CloudReadHandler.get(SimpleNamespace(**vars(h), set_header=Mock()), upload_id))
        h.redirect.assert_called_once_with('https://cdn.example.com/signed')


def test_project_directory_is_between_prefix_and_md5():
    p={**profile(),'path_prefix':'media/images'}
    assert s.object_key(p,'owner','b'*32,'image/jpeg','a'*32)=='media/images/'+'a'*32+'/'+'b'*32+'.jpg'
    p['path_prefix']=''
    assert s.object_key(p,'owner','b'*32,'image/png','a'*32)=='a'*32+'/'+'b'*32+'.png'


def test_public_confirmation_follows_https_redirect_and_rejects_private_targets():
    replies=[SimpleNamespace(code=301,headers={'Location':'https://cdn.example.com/a.png'}),SimpleNamespace(code=200,headers={'Content-Length':'4'})]
    client=SimpleNamespace(fetch=AsyncMock(side_effect=replies))
    async def run():
        with patch.object(asyncio.get_running_loop(),'getaddrinfo',AsyncMock(return_value=[(2,1,6,'',('8.8.8.8',443))])):
            return await s.verify_public('http://cdn.example.com/a.png',4)
    with patch.object(s,'AsyncHTTPClient',return_value=client):
        assert asyncio.run(run())=='https://cdn.example.com/a.png'
    assert client.fetch.await_count==2
    client.fetch=AsyncMock(return_value=SimpleNamespace(code=301,headers={'Location':'http://127.0.0.1/a'}))
    async def rejected():
        with patch.object(asyncio.get_running_loop(),'getaddrinfo',AsyncMock(side_effect=[[(2,1,6,'',('8.8.8.8',443))],[(2,1,6,'',('127.0.0.1',80))]])):
            await s.verify_public('https://cdn.example.com/a.png',4)
    with patch.object(s,'AsyncHTTPClient',return_value=client),pytest.raises(s.StorageError):asyncio.run(rejected())
    assert client.fetch.await_count==1


def test_cloud_copy_requires_ownership_and_completed_image():
    h=SimpleNamespace(projects=Mock(),owner='owner',finish=Mock(),set_header=Mock())
    with patch.object(s,'owned',AsyncMock(side_effect=HTTPError(404))) as own,patch.object(s,'read_cloud_image',AsyncMock()) as read:
        with pytest.raises(HTTPError):asyncio.run(s.CloudImageHandler.get(h,'id'))
        own.assert_awaited_once_with(h.projects,'id','owner','cloud_upload');read.assert_not_awaited()
    for body in [{'status':'pending','mime':'image/png'},{'status':'completed','mime':'video/mp4'}]:
        with patch.object(s,'owned',AsyncMock(return_value={'body':body})),pytest.raises(HTTPError):asyncio.run(s.CloudImageHandler.get(h,'id'))
    with patch.object(s,'owned',AsyncMock(return_value={'body':{'status':'completed','mime':'image/png'}})),patch.object(s,'read_cloud_image',AsyncMock(return_value=b'png')):
        asyncio.run(s.CloudImageHandler.get(h,'id'));h.finish.assert_called_once_with(b'png')


def test_cloud_image_download_validates_hash_size_and_redirects():
    import hashlib
    body={'url':'https://cdn.example/a.png','size':4,'md5':hashlib.md5(b'test').hexdigest()}
    async def fetch(request,**kwargs):
        request.streaming_callback(b'test')
        return SimpleNamespace(code=200,headers={})
    client=SimpleNamespace(fetch=AsyncMock(side_effect=fetch))
    async def run():
        with patch.object(asyncio.get_running_loop(),'getaddrinfo',AsyncMock(return_value=[(2,1,6,'',('8.8.8.8',443))])):
            return await s.read_cloud_image(body)
    with patch.object(s,'AsyncHTTPClient',return_value=client):
        assert asyncio.run(run())==b'test'
        body['md5']='0'*32
        with pytest.raises(s.StorageError):asyncio.run(run())
        body.pop('md5');body['size']=5
        with pytest.raises(s.StorageError):asyncio.run(run())


def test_multiple_same_provider_profiles_migrate_edit_and_select(tmp_path):
    config={'data_dir':tmp_path};old=profile()
    s.save(config,{'active_provider':'qiniu','profiles':{'qiniu':old}})
    view=s.public_view(s.load(config))
    assert view['active_profile_id']=='qiniu' and view['profiles']['qiniu']['name']=='七牛 Kodo'
    h=SimpleNamespace(settings={'config':config,'storage_lock':asyncio.Lock()},finish=Mock())
    def post(data):
        h.data=lambda:data
        asyncio.run(s.StorageSettingsHandler.post(h))
        return h.finish.call_args.args[0]
    result=post({**old,'id':'','name':'七牛视频','bucket_name':'video-bucket','path_prefix':'movies','activate':False})
    other=next(k for k in result['profiles'] if k!='qiniu')
    assert result['active_profile_id']=='qiniu' and len(result['profiles'])==2
    assert s.load(config)['profiles']['qiniu']==old
    result=post({'action':'select','id':other})
    assert result['active_profile_id']==other
    renamed=post({**old,'id':'qiniu','name':'原图片库','access_key_id':'','access_key_secret':'','activate':False})
    assert renamed['active_profile_id']==other
    assert s.fingerprint(s.load(config)['profiles']['qiniu'])==s.fingerprint(old)
    assert s.load(config)['profiles']['qiniu']['access_key_secret']==old['access_key_secret']
    assert all(secret not in json.dumps(renamed) for secret in (old['access_key_id'],old['access_key_secret']))
    before=s.load(config)
    with pytest.raises(HTTPError):post({'action':'select','id':'missing'})
    assert s.load(config)==before
    with pytest.raises(HTTPError):post({**old,'id':'','access_key_id':'','access_key_secret':''})
    assert s.load(config)==before
    result=post({'action':'clear','id':'qiniu'})
    assert result['active_profile_id']==other and len(result['profiles'])==1
    result=post({'action':'disable'})
    assert result['active_profile_id'] is None and len(result['profiles'])==1


def test_confirmation_uses_original_profile_after_same_provider_switch(tmp_path):
    config={'data_dir':tmp_path};first=profile();second={**profile(),'bucket_name':'another-bucket'}
    s.save(config,{'active_profile_id':'second','active_provider':'qiniu','profiles':{'first':first,'second':second}})
    body=dict(provider='qiniu',profile_id='first',profile_fingerprint=s.fingerprint(first),key='file.png',url='https://cdn.example.com/file.png',name='file.png',size=16,mime='image/png',status='pending')
    h=SimpleNamespace(settings={'config':config},owner='owner',projects=Mock(),finish=Mock())
    with patch.object(s,'owned',AsyncMock(return_value={'body':body})),patch.object(s,'verify_object') as verify,patch.object(s,'verify_public',AsyncMock(side_effect=s.StorageError('fixture stop'))):
        with pytest.raises(HTTPError):asyncio.run(s.UploadConfirmHandler.post(h,'upload'))
        verify.assert_called_once_with(first,'file.png',16,'image/png')


def test_generated_output_uses_pinned_profile_and_verifies_before_completion(tmp_path):
    from contextlib import asynccontextmanager
    class Pool:
        def __init__(self): self.rows={}
        @asynccontextmanager
        async def connection(self): yield self
        async def execute(self,sql,args,**routing):
            if sql.startswith('INSERT'): self.rows.setdefault(args[0],{'body':args[1].obj})
            if sql.startswith('UPDATE'): self.rows[args[1]]['body'].update(args[0].obj)
            return SimpleNamespace(fetchone=AsyncMock(return_value=self.rows.get(args[0] if not sql.startswith('UPDATE') else args[1])))
    config={'data_dir':tmp_path};original=profile('aliyun');other=profile('qiniu')
    s.save(config,{'active_profile_id':'other','profiles':{'chosen':original,'other':other}})
    job={'storage_profile_id':'chosen','storage_profile_fingerprint':s.fingerprint(original),'owner_id':'owner','project_id':'a'*32}
    pool=Pool();phases=[];uploaded=[]
    async def phase(stage,**counts):phases.append((stage,counts))
    async def fetch(request,**kwargs):
        async def write(chunk):uploaded.append(chunk)
        await request.body_producer(write)
        return SimpleNamespace(code=200)
    with patch('backend.sync.AsyncHTTPClient',return_value=SimpleNamespace(fetch=fetch)), \
         patch.object(s,'verify_object') as verify,patch.object(s,'verify_public',AsyncMock(return_value=None)):
        result=asyncio.run(s.store_generated(config,pool,job,b'video','video/mp4','video.mp4',phase))
        second=asyncio.run(s.store_generated(config,pool,job,b'video','video/mp4','video.mp4',phase))
    assert result['url']==second['url'] and b''.join(uploaded)==b'video'
    assert result['provider']=='aliyun' and len(pool.rows)==1
    assert next(iter(pool.rows.values()))['body']['status']=='completed'
    assert [p[0] for p in phases]==['uploading_output','uploading_output','verifying_output']
    assert phases[1][1]=={'bytes':5,'total_bytes':5}
    verify.assert_called_once()
    original['bucket_name']='changed-bucket'
    s.save(config,{'active_profile_id':'other','profiles':{'chosen':original,'other':other}})
    with pytest.raises(s.StorageError):asyncio.run(s.store_generated(config,pool,job,b'video','video/mp4','video.mp4',phase))


def test_qiniu_fetches_video_directly_and_reuses_finished_fetch_on_retry(tmp_path):
    from test_inference import Pool
    p=profile();config={'data_dir':tmp_path}
    s.save(config,{'active_profile_id':'q','profiles':{'q':p}})
    job=dict(storage_profile_id='q',storage_profile_fingerprint=s.fingerprint(p),owner_id='owner',project_id='a'*32)
    metadata={'fsize':1234,'mimeType':'video/mp4'}
    manager=SimpleNamespace(stat=Mock(side_effect=[(None,SimpleNamespace(status_code=612)),(metadata,SimpleNamespace(status_code=200))]),
                            fetch=Mock(return_value=(metadata,SimpleNamespace(status_code=200))))
    pool=Pool();phase=AsyncMock()
    with patch.object(s,'qiniu_manager',return_value=manager),patch.object(s,'verify_object'),patch.object(s,'verify_public',AsyncMock(side_effect=[s.StorageError('verification unavailable'),None])):
        with pytest.raises(s.StorageError):asyncio.run(s.fetch_generated_video(config,pool,job,'https://provider.example/out.mp4','job-0',phase))
        assert not pool.rows
        result=asyncio.run(s.fetch_generated_video(config,pool,job,'https://provider.example/out.mp4','job-0',phase))
    assert manager.fetch.call_count==1
    assert result['transfer']=='remote_fetch' and result['size']==1234
    assert 'sha256' not in result  # Never invent a checksum for server-side copies.
    assert len(pool.rows)==1 and not (tmp_path/'generated').exists()
    assert [call.args[0] for call in phase.await_args_list]==['fetching_output','verifying_output']*2


COS_URL = 'https://fixture-1250000000.cos.ap-shanghai.myqcloud.com/a.png'


def test_cos_split_dns_uses_public_ip_with_original_tls_hostname():
    dns = SimpleNamespace(fetch=AsyncMock(return_value=SimpleNamespace(body=json.dumps(
        {'Status':0,'Answer':[{'type':1,'data':'1.1.1.1'}]}).encode())))
    head = SimpleNamespace(fetch=AsyncMock(return_value=SimpleNamespace(code=200,headers={'Content-Length':'4'})),close=Mock())
    async def run():
        with patch.object(asyncio.get_running_loop(),'getaddrinfo',AsyncMock(return_value=[(2,1,6,'',('169.254.0.47',443))])):
            return await s.verify_public(COS_URL,4)
    with patch.object(s,'AsyncHTTPClient',return_value=dns),patch('tornado.simple_httpclient.SimpleAsyncHTTPClient',return_value=head) as factory:
        assert asyncio.run(run()) == COS_URL
    resolver=factory.call_args.kwargs['resolver']
    assert resolver.mapping == {('fixture-1250000000.cos.ap-shanghai.myqcloud.com',443):('1.1.1.1',443)}
    request=head.fetch.call_args.args[0]
    assert request.url == COS_URL and request.validate_cert is not False
    assert request.follow_redirects is False
    assert 'Authorization' not in request.headers
    head.close.assert_called_once()


@pytest.mark.parametrize('url',[
    'https://169.254.169.254/latest/meta-data/',
    'https://cdn.example.com/a',
    COS_URL.replace('https:', 'http:'),
    COS_URL.replace('.myqcloud.com', '.myqcloud.com.evil.example'),
    COS_URL.replace('.com/', '.com:8443/'),
])
def test_cos_fallback_does_not_allow_other_private_targets(url):
    client=SimpleNamespace(fetch=AsyncMock())
    async def run():
        with patch.object(asyncio.get_running_loop(),'getaddrinfo',AsyncMock(return_value=[(2,1,6,'',('169.254.0.47',443))])):
            await s.verify_public(url,4)
    with patch.object(s,'AsyncHTTPClient',return_value=client),pytest.raises(s.StorageError):asyncio.run(run())
    client.fetch.assert_not_called()


@pytest.mark.parametrize('answer',[[],[{'type':1,'data':'127.0.0.1'}],[{'type':1,'data':'1.1.1.1'},{'type':1,'data':'169.254.0.47'}]])
def test_cos_public_dns_fails_closed(answer):
    client=SimpleNamespace(fetch=AsyncMock(return_value=SimpleNamespace(body=json.dumps({'Status':0,'Answer':answer}).encode())))
    with patch.object(s,'AsyncHTTPClient',return_value=client),patch('tornado.simple_httpclient.SimpleAsyncHTTPClient') as factory,pytest.raises(ValueError):
        asyncio.run(s.cos_public_head(COS_URL,urlsplit(COS_URL)))
    factory.assert_not_called()


def test_cos_redirect_does_not_inherit_private_access_and_size_still_checked():
    async def run(response):
        with patch.object(asyncio.get_running_loop(),'getaddrinfo',AsyncMock(return_value=[(2,1,6,'',('169.254.0.47',443))])),patch.object(s,'cos_public_head',AsyncMock(wraps=s.cos_public_head)) as helper,patch.object(s,'AsyncHTTPClient') as client:
            # Only the COS first request is mocked; private redirect uses actual guard.
            original=s.cos_public_head.__wrapped__ if hasattr(s.cos_public_head,'__wrapped__') else helper._mock_wraps
            async def first(url,parts):
                if url==COS_URL:return response
                return await original(url,parts)
            helper.side_effect=first
            with pytest.raises(s.StorageError):await s.verify_public(COS_URL,4)
            client.assert_not_called()
    asyncio.run(run(SimpleNamespace(code=302,headers={'Location':'https://169.254.169.254/'})))
    asyncio.run(run(SimpleNamespace(code=200,headers={'Content-Length':'5'})))


@pytest.mark.parametrize('failure', ['timeout', 'rejected', 'stat_error', 'empty_metadata'])
def test_qiniu_video_fetch_failure_never_allows_backend_transfer(tmp_path, failure):
    from test_inference import Pool
    p=profile();config={'data_dir':tmp_path}
    s.save(config,{'active_profile_id':'q','profiles':{'q':p}})
    job=dict(storage_profile_id='q',storage_profile_fingerprint=s.fingerprint(p),owner_id='owner',project_id='a'*32)
    manager=SimpleNamespace(stat=Mock(return_value=(None,SimpleNamespace(status_code=612))),
                            fetch=Mock(return_value=(None,SimpleNamespace(status_code=400))))
    if failure=='timeout':manager.fetch.side_effect=TimeoutError('private signed source URL')
    if failure=='stat_error':manager.stat.return_value=(None,SimpleNamespace(status_code=503))
    if failure=='empty_metadata':manager.stat.return_value=(None,SimpleNamespace(status_code=200))
    with patch.object(s,'qiniu_manager',return_value=manager):
        with pytest.raises(s.StorageError) as error:
            asyncio.run(s.fetch_generated_video(config,Pool(),job,'https://provider.example/out.mp4','job-0',AsyncMock()))
    assert '不经过服务器转传' in str(error.value)
    assert 'private signed' not in str(error.value)
    if failure in ('stat_error','empty_metadata'):manager.fetch.assert_not_called()


def test_reveal_is_explicit_uncached_and_does_not_modify_saved_profiles(tmp_path):
    from contextlib import asynccontextmanager
    @asynccontextmanager
    async def lock():
        yield
    value={'active_provider':'qiniu','profiles':{'saved':profile()}}
    config={'data_dir':tmp_path}
    s.save(config,value)
    before=(tmp_path/'.cloud-storage.json').read_bytes()
    data={'action':'reveal','id':'saved'}
    h=SimpleNamespace(settings={'config':config,'storage_lock':lock()},data=lambda:data,
                      set_header=Mock(),finish=Mock())
    asyncio.run(s.StorageSettingsHandler.post(h))
    assert h.finish.call_args.args[0]=={'access_key_id':'fake-access-id','access_key_secret':'fake-secret-value'}
    h.set_header.assert_called_once_with('Cache-Control','no-store')
    assert (tmp_path/'.cloud-storage.json').read_bytes()==before
    assert 'fake-secret-value' not in json.dumps(s.public_view(s.load(config)))
    for invalid in ('missing',None,[],{}):
        h.settings['storage_lock']=lock()
        data['id']=invalid
        with pytest.raises(HTTPError) as error:
            asyncio.run(s.StorageSettingsHandler.post(h))
        assert error.value.status_code==404


def test_copy_profile_keeps_credentials_and_active_selection_independent(tmp_path):
    config={'data_dir':tmp_path}
    original={**profile(),'name':'七牛素材','path_prefix':'director/references'}
    value={'active_profile_id':'original','active_provider':'qiniu','profiles':{'original':original}}
    s.save(config,value)
    data={'action':'copy','id':'original'}
    h=SimpleNamespace(settings={'config':config,'storage_lock':asyncio.Lock()},data=lambda:data,finish=Mock())
    asyncio.run(s.StorageSettingsHandler.post(h))
    saved=s.load(config);copied_id=next(i for i in saved['profiles'] if i!='original')
    assert saved['active_profile_id']=='original'
    assert saved['profiles']['original']==original
    assert saved['profiles'][copied_id]=={**original,'name':'七牛素材 · 副本'}
    assert 'fake-secret-value' not in json.dumps(h.finish.call_args.args[0])
    data.update({**saved['profiles'][copied_id],'id':copied_id,'action':'save','access_key_id':'','access_key_secret':'','path_prefix':'wechat/archive','activate':False})
    asyncio.run(s.StorageSettingsHandler.post(h))
    saved=s.load(config)
    assert saved['profiles']['original']==original
    assert saved['profiles'][copied_id]['path_prefix']=='wechat/archive'
    assert saved['profiles'][copied_id]['access_key_secret']==original['access_key_secret']
    assert saved['active_profile_id']=='original'


def test_copy_rejects_missing_source_and_limit_without_writing(tmp_path):
    config={'data_dir':tmp_path};data={'action':'copy','id':'missing'}
    value={'active_profile_id':'0','profiles':{str(i):profile() for i in range(50)}}
    s.save(config,value);before=(tmp_path/'.cloud-storage.json').read_bytes()
    h=SimpleNamespace(settings={'config':config,'storage_lock':asyncio.Lock()},data=lambda:data,finish=Mock())
    for source,status in [('missing',404),('0',400),([],400)]:
        data['id']=source
        with pytest.raises(HTTPError) as error:asyncio.run(s.StorageSettingsHandler.post(h))
        assert error.value.status_code==status
        assert (tmp_path/'.cloud-storage.json').read_bytes()==before


@pytest.mark.parametrize('provider',s.PROVIDERS)
@pytest.mark.parametrize('expires_in', [None, 3600])
def test_private_read_real_sdk_signatures(provider, expires_in):
    p=s.normalize({**profile(provider),'access_mode':'private'})
    start = int(time.time())
    options = {} if expires_in is None else {'expires_in': expires_in}
    url=s.sign_read(p,'images/参考.png', **options)
    query=parse_qs(urlsplit(url).query)
    duration = 600 if expires_in is None else expires_in
    if provider == 'aliyun':
        assert int(query['x-oss-expires'][0]) == duration
    else:
        deadline = query['e'][0] if provider == 'qiniu' else query['q-sign-time'][0].split(';')[1]
        assert start + duration <= int(deadline) <= int(time.time()) + duration
    assert ('token' if provider=='qiniu' else 'x-oss-signature' if provider=='aliyun' else 'q-signature') in query
    assert p['access_key_secret'] not in url
    assert s.object_url('a'*32,{'access_mode':'private'})=='/api/storage/uploads/'+'a'*32+'/read'


def test_access_mode_validation_and_legacy_fingerprint():
    p=profile();legacy={k:v for k,v in p.items() if k!='access_mode'}
    assert s.fingerprint(p)==s.fingerprint(legacy)
    assert s.normalize({**p,'access_mode':'private'})['access_mode']=='private'
    with pytest.raises(ValueError):s.normalize({**p,'access_mode':'invalid'})
    assert s.sign_read(p,'file.png')=='https://cdn.example.com/file.png'


def test_private_confirmation_does_not_require_anonymous_read(tmp_path):
    p=s.normalize({**profile(),'access_mode':'private'})
    s.save({'data_dir':tmp_path},{'profiles':{'qiniu':p}})
    body=dict(provider='qiniu',access_mode='private',profile_fingerprint=s.fingerprint(p),key='file.png',url='https://cdn.example.com/file.png',name='file.png',size=16,mime='image/png',status='pending')
    conn=AsyncMock();conn.execute=AsyncMock()
    pool=Mock();pool.connection.return_value.__aenter__=AsyncMock(return_value=conn);pool.connection.return_value.__aexit__=AsyncMock(return_value=False)
    h=SimpleNamespace(settings={'config':{'data_dir':tmp_path}},owner='owner',projects=pool,finish=Mock())
    with patch.object(s,'owned',AsyncMock(return_value={'body':body})),patch.object(s,'verify_object'),patch.object(s,'verify_public',AsyncMock()) as public:
        asyncio.run(s.UploadConfirmHandler.post(h,'a'*32))
    public.assert_not_awaited()
    assert h.finish.call_args.args[0]['url'].endswith('/read')


def test_private_read_resolves_only_owned_completed_object(tmp_path):
    p=s.normalize({**profile(),'access_mode':'private'})
    s.save({'data_dir':tmp_path},{'profiles':{'qiniu':p}})
    h=SimpleNamespace(projects=Mock(),owner='owner',settings={'config':{'data_dir':tmp_path}})
    url='/api/storage/uploads/'+'a'*32+'/read'
    with patch.object(s,'owned',AsyncMock(side_effect=HTTPError(404))),patch.object(s,'sign_read') as sign:
        with pytest.raises(HTTPError):asyncio.run(s.resolve_url(h,url))
        sign.assert_not_called()
    body=dict(status='completed',access_mode='private',provider='qiniu',key='images/file.png')
    with patch.object(s,'owned',AsyncMock(return_value={'body':body})),patch.object(s,'sign_read',return_value='https://signed.example.com') as sign:
        assert asyncio.run(s.resolve_url(h,url))=='https://signed.example.com'
        sign.assert_called_once_with(p,'images/file.png',expires_in=600)


def test_public_read_route_uses_stored_url_without_storage_profile():
    handler = SimpleNamespace(projects=Mock(), owner='owner')
    url = 'https://cdn.example.com/video.mp4'
    route = '/api/storage/uploads/' + 'a' * 32 + '/read'
    with patch.object(s, 'owned', AsyncMock(return_value={'body': {'status': 'completed', 'url': url}})):
        assert asyncio.run(s.resolve_url(handler, route)) == url
