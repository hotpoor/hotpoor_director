import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import tempfile
import time

import httpx
import psycopg
import pytest

from backend.auth import create_user
from backend.config import DATABASES, connection_kwargs, load_config
from backend.database import initialize, make_pool
from backend.entities import shard_index

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope='module')
def service():
    test_root = ROOT / '.test-data'
    test_root.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix='postgres-', dir=test_root))
    previous = os.environ.get('DIRECTOR_DATA_DIR')
    os.environ['DIRECTOR_DATA_DIR'] = str(directory)
    config = load_config()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    config['postgres']['port'] = port
    saved = {k: v for k, v in config.items() if k not in ('data_dir', 'pg_bin')}
    with (directory / 'config.json').open('r+', encoding='utf-8') as stream:
        stream.write(json.dumps(saved))
        stream.truncate()
    errors = (directory / 'backend.log').open('w', encoding='utf-8')
    executable = os.environ.get('DIRECTOR_BACKEND_EXE')
    command = [executable] if executable else [sys.executable, '-m', 'backend']
    process = subprocess.Popen([*command, 'serve', '--port', '0', '--desktop'],
                               cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True,
                               env={**os.environ, 'DIRECTOR_BOOTSTRAP_TOKEN': 'test-bootstrap-only',
                                    'DIRECTOR_PG_BIN': str(config['pg_bin'])})
    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
    try:
        line = lines.get(timeout=360)
        assert line, (directory / 'backend.log').read_text()
        ready = json.loads(line)
        if os.name == 'nt':
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        url = f"http://127.0.0.1:{ready['port']}"
        with httpx.Client(base_url=url, trust_env=False) as client:
            client.get('/')
            headers = {'X-XSRFToken': client.cookies['_xsrf']}
            values = {'login': 'Director', 'password': 'a-local-test-password-123'}
            assert client.get('/api/setup').json() == {'needs_setup': True, 'can_setup': False}
            assert client.post('/api/setup', json=values, headers=headers).status_code == 403
            client.cookies.set('director_bootstrap', 'test-bootstrap-only')
            assert client.post('/api/setup', json=values, headers=headers).status_code == 200
            client.cookies.set('director_bootstrap', 'test-bootstrap-only')
            assert client.post('/api/setup', json=values, headers=headers).status_code == 400
        yield config, url
    finally:
        if process.poll() is None:
            process.communicate('shutdown\n', timeout=180)
        errors.close()
        if previous is None:
            os.environ.pop('DIRECTOR_DATA_DIR', None)
        else:
            os.environ['DIRECTOR_DATA_DIR'] = previous


def test_exact_entity_schema_and_millisecond_updates(service):
    config, _ = service
    for database in DATABASES[1:]:
        with psycopg.connect(**connection_kwargs(config, database)) as conn:
            tables = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'").fetchall()
            assert tables == [('entities',)]
            columns = conn.execute("SELECT column_name,data_type FROM information_schema.columns WHERE table_name='entities' ORDER BY ordinal_position").fetchall()
            assert columns == [('block_id', 'character varying'), ('body', 'jsonb'), ('createtime', 'bigint'), ('updatetime', 'bigint')]
            row = conn.execute("INSERT INTO entities(body) VALUES ('{\"title\":\"scene\"}') RETURNING block_id,createtime,updatetime").fetchone()
            assert len(row[0]) == 32 and 0 <= int(row[0], 16) < 2**128
            assert abs(time.time() * 1000 - row[1]) < 5000
            time.sleep(.02)
            changed = conn.execute("UPDATE entities SET body=body || '{\"shot\":2}'::jsonb WHERE block_id=%s RETURNING createtime,updatetime,body", (row[0],)).fetchone()
            assert changed[0] == row[1] and changed[1] > row[2]
            assert changed[2]['shot'] == 2


def test_invalid_uuid_rejected(service):
    config, _ = service
    with psycopg.connect(**connection_kwargs(config, DATABASES[1])) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("INSERT INTO entities(block_id) VALUES ('not-a-uuid')")


def test_auth_schema_and_password_storage(service):
    config, _ = service
    with psycopg.connect(**connection_kwargs(config, DATABASES[0])) as conn:
        columns = conn.execute("SELECT column_name FROM information_schema.columns WHERE table_name='index_login' ORDER BY ordinal_position").fetchall()
        assert columns == [('login',), ('user_id',), ('createtime',), ('updatetime',)]
        encoded = conn.execute('SELECT password_hash FROM auth_credentials').fetchone()[0]
        assert encoded.startswith('$argon2id$')
        assert 'a-local-test-password' not in encoded
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO index_login(login,user_id) VALUES ('director',replace(gen_random_uuid()::text,'-',''))")


def test_login_xsrf_logout_and_replay(service):
    config, url = service
    with httpx.Client(base_url=url, trust_env=False) as client:
        assert client.get('/api/me').status_code == 401
        assert client.get('/').status_code == 200
        payload = {'login': 'DIRECTOR', 'password': 'a-local-test-password-123'}
        assert client.post('/api/login', json=payload).status_code == 403
        headers = {'X-XSRFToken': client.cookies['_xsrf']}
        assert client.post('/api/login', json={**payload, 'password': 'wrong'}, headers=headers).status_code == 401
        response = client.post('/api/login', json=payload, headers=headers)
        assert response.status_code == 200
        assert 'HttpOnly' in response.headers['set-cookie'] and 'SameSite=Strict' in response.headers['set-cookie']
        assert client.get('/api/me').json()['login'] == 'director'
        token = client.cookies['director_session']
        with psycopg.connect(**connection_kwargs(config, DATABASES[0])) as conn:
            stored = conn.execute('SELECT token_hash FROM auth_sessions').fetchone()[0]
            assert stored != token and len(stored) == 64
        assert client.post('/api/logout', json={}, headers=headers).status_code == 200
        client.cookies.set('director_session', token)
        assert client.get('/api/me').status_code == 401


def test_rate_limit(service):
    _, url = service
    with httpx.Client(base_url=url, trust_env=False) as client:
        client.get('/')
        headers = {'X-XSRFToken': client.cookies['_xsrf']}
        for _ in range(10):
            assert client.post('/api/login', json={'login':'missing','password':'wrong'}, headers=headers).status_code == 401
        assert client.post('/api/login', json={'login':'missing','password':'wrong'}, headers=headers).status_code == 429


def test_concurrent_jsonb_writes_and_repeat_init(service):
    config, _ = service
    def insert(index):
        with psycopg.connect(**connection_kwargs(config, DATABASES[2])) as conn:
            return conn.execute('INSERT INTO entities(body) VALUES (jsonb_build_object(\'index\',%s::int)) RETURNING block_id', (index,)).fetchone()[0]
    with ThreadPoolExecutor(max_workers=8) as executor:
        ids = list(executor.map(insert, range(24)))
    assert len(set(ids)) == 24
    initialize(config)
    with psycopg.connect(**connection_kwargs(config, DATABASES[2])) as conn:
        assert conn.execute('SELECT count(*) FROM entities WHERE block_id=ANY(%s)', (ids,)).fetchone()[0] == 24


@contextmanager
def signed_in(url, login='director', password='a-local-test-password-123'):
    client = httpx.Client(base_url=url, trust_env=False)
    client.get('/')
    client.headers['X-XSRFToken'] = client.cookies['_xsrf']
    assert client.post('/api/login', json={'login': login, 'password': password}).status_code == 200
    try:
        yield client
    finally:
        client.close()


def test_private_projects_canvas_and_conflicts(service):
    config, url = service
    async def second_user():
        pool = make_pool(config)
        await pool.open(wait=True)
        try:
            await create_user(pool, 'second-director', 'second-test-password-123')
        finally:
            await pool.close()
    asyncio.run(second_user())
    with signed_in(url) as first, signed_in(url, 'second-director', 'second-test-password-123') as second:
        row = first.post('/api/projects', json={'title': '雨夜来信', 'subtitle': '短片', 'description': '电影测试'}).json()
        assert len(row['block_id']) == 32 and row['body']['revision'] == 1
        path = '/api/projects/' + row['block_id']
        assert second.get(path).status_code == 404
        assert second.get(path + '/history').status_code == 404
        assert not second.get('/api/projects').json()['projects']
        stale = json.loads(json.dumps(row['body']))
        card_id = 'a' * 32
        row['body']['canvas']['cards'] = [{'id': card_id, 'type': 'image', 'mode': 'text', 'x': -250, 'y': 100, 'w': 480, 'h': 860, 'drafts': {'text': {'prompt': 'a tree', 'refs': []}}, 'pins': [], 'pinLimit': 2}]
        updated = first.post(path, json=row['body'])
        assert updated.status_code == 200, updated.text
        assert updated.json()['body']['revision'] == 2
        assert updated.json()['createtime'] == row['createtime']
        assert first.post(path, json=stale).status_code == 409
        assert second.post(path, json=updated.json()['body']).status_code == 404
        assert first.get(path).json()['body']['canvas']['cards'][0]['x'] == -250
        bad = updated.json()['body']
        bad['canvas']['cards'][0]['w'] = -1
        assert first.post(path, json=bad).status_code == 400
        assert first.post(path + '/generate', json={'card_id': card_id, 'request_id': 'b'*32, 'mode': 'reference', 'model': 'z-image-turbo'}).status_code == 400


def test_private_asset_upload_and_owner_checks(service):
    _, url = service
    with signed_in(url) as first, signed_in(url, 'second-director', 'second-test-password-123') as second:
        source = (ROOT / 'assets/icon.png').read_bytes()
        result = first.post('/api/assets', files={'file': ('cover.png', source, 'image/png')})
        assert result.status_code == 200, result.text
        asset = result.json()['id']
        assert first.get('/api/assets/' + asset).content == source
        assert second.get('/api/assets/' + asset).status_code == 404
        assert second.post('/api/projects', json={'title':'stolen', 'covers':[asset]}).status_code == 404
        assert first.post('/api/assets', files={'file': ('bad.svg', b'<svg/>', 'image/svg+xml')}).status_code == 400
        assert first.post('/api/projects', json={'title':'multi-cover', 'covers':[asset,asset]}).status_code == 200


def test_generation_records_are_private(service):
    config, url = service
    with signed_in(url) as first, signed_in(url, 'second-director', 'second-test-password-123') as second:
        project = first.post('/api/projects', json={'title':'history'}).json()
        owner = first.get('/api/me').json()['user_id']
        with psycopg.connect(**connection_kwargs(config, DATABASES[2])) as conn:
            row = conn.execute("INSERT INTO entities(body) VALUES (%s::jsonb) RETURNING block_id", (json.dumps({'kind':'generation', 'owner_id':owner, 'project_id':project['block_id'], 'status':'failed', 'outputs':[]}),)).fetchone()
        assert first.get('/api/projects/' + project['block_id'] + '/history').json()['history'][0]['block_id'] == row[0]
        assert second.get('/api/outputs/' + row[0] + '/0').status_code == 404


def test_imported_media_cards_and_range_requests(service):
    import io
    import wave
    _, url = service
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(8000)
        audio.writeframes(bytes(16000))
    source = buffer.getvalue()
    with signed_in(url) as first, signed_in(url, 'second-director', 'second-test-password-123') as second:
        result = first.post('/api/assets', files={'file':('test.wav', source, 'audio/wav')})
        assert result.status_code == 200, result.text
        asset = result.json()
        assert asset['mime'] == 'audio/wav' and asset['size'] == len(source)
        path = asset['url']
        partial = first.get(path, headers={'Range':'bytes=10-49'})
        assert partial.status_code == 206 and partial.content == source[10:50]
        assert partial.headers['content-range'] == f'bytes 10-49/{len(source)}'
        assert first.get(path, headers={'Range':'bytes=-20'}).content == source[-20:]
        assert first.get(path, headers={'Range':'bytes=999999-'}).status_code == 416
        assert int(first.head(path).headers['content-length']) == len(source)
        assert second.get(path, headers={'Range':'bytes=0-5'}).status_code == 404
        body={'title':'素材项目','canvas':{'viewport':{'x':0,'y':0,'zoom':1},'cards':[{'id':'c'*32,'type':'asset','mode':'media','asset_id':asset['id'],'x':0,'y':0,'w':420,'h':240,'mime':'video/mp4','name':'spoof'}]}}
        saved = first.post('/api/projects', json=body)
        assert saved.status_code == 200, saved.text
        card = saved.json()['body']['canvas']['cards'][0]
        assert card['mime']=='audio/wav' and card['name']=='test.wav'
        assert second.post('/api/projects', json=body).status_code == 404
        assert first.post('/api/projects',json={'title':'invalid cover','covers':[asset['id']]}).status_code == 400


def test_connections_stay_in_their_project(service):
    _, url = service
    with signed_in(url) as client:
        a={'id':'d'*32,'type':'image','mode':'text','x':0,'y':0,'w':480,'h':600,'hiddenJobs':['a'*32]}
        b={**a,'id':'e'*32,'x':600}
        body={'title':'connected canvas','canvas':{'viewport':{'x':0,'y':0,'zoom':1},'cards':[a,b],'connections':[{'id':'f'*32,'source':a['id'],'target':b['id']}]}}
        result=client.post('/api/projects',json=body)
        assert result.status_code==200,result.text
        saved=result.json();assert client.get('/api/projects/'+saved['block_id']).json()['body']['canvas']['connections']==body['canvas']['connections']
        for target in [a['id'],'0'*32,[]]:
            invalid=json.loads(json.dumps(body));invalid['canvas']['connections'][0]['target']=target
            assert client.post('/api/projects',json=invalid).status_code==400
        duplicate=json.loads(json.dumps(body));duplicate['canvas']['connections'].append({**body['canvas']['connections'][0],'id':'1'*32})
        assert client.post('/api/projects',json=duplicate).status_code==400

        assert client.get('/api/projects/'+saved['block_id']).json()['body']['canvas']['cards'][0]['hiddenJobs']==['a'*32]
        invalid=json.loads(json.dumps(body));invalid['canvas']['cards'][0]['hiddenJobs']=[{}]
        assert client.post('/api/projects',json=invalid).status_code==400


def test_cloud_settings_project_and_private_local_outputs(service):
    config,url=service
    from psycopg.types.json import Jsonb
    with httpx.Client(base_url=url,trust_env=False) as anonymous:
        assert anonymous.get('/api/settings/service-inference').status_code==401
    with signed_in(url) as client:
        assert client.get('/api/settings/service-inference').json()['configured'] is False
        # Invalid params must fail without contacting the paid cloud API.
        model='si:dola-seedream-5-0-pro-260628'
        card={'id':'c'*32,'type':'image','mode':'text','model':model,'x':0,'y':0,'w':480,'h':600,
              'drafts':{'text':{'model':model,'prompt':'a scene','size':'1K','refs':[]}}}
        response=client.post('/api/projects',json={'title':'Cloud persistence','canvas':{'viewport':{'x':0,'y':0,'zoom':1},'cards':[card]}})
        assert response.status_code==200,response.text
        project=response.json();project_id=project['block_id']
        payload={'card_id':card['id'],'request_id':'d'*32,'model':model,'mode':'text','prompt':'a scene','size':'1K'}
        assert client.post(f'/api/projects/{project_id}/generate',json=payload).status_code==400
        from backend.inference import save_key
        save_key(config,'fake-integration-key')
        assert 'api_key' not in client.get('/api/settings/service-inference').json()
        assert client.post(f'/api/projects/{project_id}/generate',json={**payload,'size':'BAD'}).status_code==400
        saved=client.get('/api/projects/'+project_id).json()
        assert saved['body']['canvas']['cards'][0]['drafts']['text']['size']=='1K'
        job_id='e'*32;filename=job_id+'-0.mp4'
        directory=config['data_dir']/'generated';directory.mkdir(exist_ok=True);(directory/filename).write_bytes(b'0123456789')
        owner=client.get('/api/me').json()['user_id']
        body={'kind':'generation','provider':'service-inference','owner_id':owner,'project_id':project_id,'card_id':card['id'],
              'model':model,'type':'video','status':'completed','outputs':[{'filename':filename,'mime':'video/mp4'}]}
        with psycopg.connect(**connection_kwargs(config,DATABASES[1 + shard_index(job_id)])) as conn:
            conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s)',(job_id,Jsonb(body)))
        output=client.get('/api/outputs/'+job_id+'/0',headers={'Range':'bytes=2-4'})
        assert output.status_code==206 and output.content==b'234'
        assert client.get('/api/outputs/'+job_id+'/0',headers={'Range':'bytes=999-'}).status_code==416
        assert client.get(f'/api/projects/{project_id}/history').json()['history'][0]['body']['provider']=='service-inference'
        with httpx.Client(base_url=url,trust_env=False) as anonymous:
            assert anonymous.get('/api/outputs/'+job_id+'/0').status_code==401
        assert client.post('/api/settings/service-inference',json={'clear':True}).status_code==200


def test_comment_packs_retry_concurrency_and_private_media(service):
    from psycopg.types.json import Jsonb
    from concurrent.futures import ThreadPoolExecutor
    import uuid
    config, url = service
    with httpx.Client(base_url=url, trust_env=False) as client:
        client.get('/')
        headers={'X-XSRFToken':client.cookies['_xsrf']}
        assert client.post('/api/login',json={'login':'director','password':'a-local-test-password-123'},headers=headers).status_code==200
        project=client.post('/api/projects',json={'title':'Comment chain'},headers=headers).json()
        pid=project['block_id']; cid=uuid.uuid4().hex
        path='/api/chats/'+cid
        for invalid in (24,101,25.5,True):
            assert client.post('/api/projects/'+pid+'/chats',json={'chat_id':cid,'batch_size':invalid},headers=headers).status_code==400
        chat=client.post('/api/projects/'+pid+'/chats',json={'chat_id':cid,'batch_size':25},headers=headers).json()
        assert chat['body']['message_count']==0
        assert client.post('/api/projects/'+pid+'/chats',json={'chat_id':cid,'batch_size':25},headers=headers).json()['block_id']==cid
        b=project['body'];b['canvas']['cards'].append(dict(id=uuid.uuid4().hex,type='chat',mode='chat',chat_id=cid,name='Review',x=0,y=0,w=560,h=820))
        assert client.post('/api/projects/'+pid,json=b,headers=headers).status_code==200
        messages=[]
        for i in range(26):
            message=dict(id=uuid.uuid4().hex,format='markdown',content=f'**Comment {i}**',attachments=[]);messages.append(message)
            response=client.post(path+'/messages',json=message,headers=headers)
            assert response.status_code==200,response.text
        page=client.get(path+'/messages').json();tail=page['pack'];prev=tail['body']['prev_id']
        assert page['chat']['body']['message_count']==26 and len(tail['body']['messages'])==1
        first=client.get(path+'/messages?pack_id='+prev).json()['pack']
        assert len(first['body']['messages'])==25 and first['body']['next_id']==tail['block_id'] and first['body']['prev_id'] is None
        assert client.post(path+'/messages',json=messages[0],headers=headers).json()['duplicate'] is True
        assert client.post(path+'/messages',json={**messages[0],'content':'changed'},headers=headers).status_code==409
        assert client.post(path,json={'batch_size':100},headers=headers).status_code==200
        def send(i):
            with httpx.Client(base_url=url,trust_env=False,cookies=client.cookies) as other:
                r=other.post(path+'/messages',json=dict(id=uuid.uuid4().hex,format='text',content=f'Concurrent {i}'),headers=headers)
                assert r.status_code==200,r.text
                return r.json()['message']['seq']
        with ThreadPoolExecutor(max_workers=6) as pool:
            sequences=list(pool.map(send,range(25)))
        assert sorted(sequences)==list(range(27,52))
        page=client.get(path+'/messages').json()
        assert page['chat']['body']['message_count']==51 and page['chat']['body']['pack_count']==3
        assert page['pack']['body']['capacity']==100 and len(page['pack']['body']['messages'])==1
        for value in ('javascript:alert(1)','file:///tmp/a','https://user:pass@example.com/v.mp4'):
            r=client.post(path+'/messages',json=dict(id=uuid.uuid4().hex,attachments=[dict(source='url',media='video',url=value)]),headers=headers)
            assert r.status_code==400
        asset=client.post('/api/assets',files={'file':('comment.png',(ROOT/'assets/icon.png').read_bytes(),'image/png')},headers=headers).json()
        assert 'id' in asset
        r=client.post(path+'/messages',json=dict(id=uuid.uuid4().hex,format='html',content='<p>Review</p>',attachments=[dict(source='asset',id=asset['id']),dict(source='url',media='video',url='https://example.com/video.mp4')]),headers=headers)
        assert r.status_code==200,r.text
        assert r.json()['message']['attachments'][0]['url']=='/api/assets/'+asset['id']
        marked=dict(id=uuid.uuid4().hex,content='位置问题',attachments=[dict(source='asset',id=asset['id'],review={'kind':'image','shapes':[{'type':'rect','x':.1,'y':.2,'w':.3,'h':.4}]})])
        response=client.post(path+'/messages',json=marked,headers=headers)
        assert response.status_code==200,response.text
        saved=response.json()['message']['attachments'][0]
        assert saved['id']==asset['id'] and saved['review']['shapes'][0]['x']==.1
        material_page=client.get(path+'/materials').json()
        assert any(m['message_id']==marked['id'] and m['attachment']==saved for m in material_page['materials'])
        assert all('content' not in m for m in material_page['materials'])
        assert client.get(path+'/materials?pack_id='+prev).json()['sealed'] is True
        owner=client.get('/api/me').json()['user_id']
        output_id=uuid.uuid4().hex;cloud_id=uuid.uuid4().hex
        with psycopg.connect(**connection_kwargs(config,DATABASES[1 + shard_index(output_id)])) as conn:
            conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s)',(output_id,Jsonb(dict(kind='generation',owner_id=owner,project_id=pid,status='completed',type='video',model='fixture',outputs=[{'filename':'fixture.mp4'}]))))
        with psycopg.connect(**connection_kwargs(config,DATABASES[1 + shard_index(cloud_id)])) as conn:
            conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s)',(cloud_id,Jsonb(dict(kind='cloud_upload',owner_id=owner,project_id=pid,status='completed',mime='image/png',name='cloud.png',url='https://example.com/cloud.png'))))
        r=client.post(path+'/messages',json=dict(id=uuid.uuid4().hex,attachments=[dict(source='output',id=output_id,index=0),dict(source='cloud',id=cloud_id)]),headers=headers)
        assert r.status_code==200,r.text
        assert r.json()['message']['attachments'][0]['url']==f'/api/outputs/{output_id}/0'
        assert client.post(path+'/messages',json=dict(id=uuid.uuid4().hex,attachments=[dict(source='output',id=output_id,index=1)]),headers=headers).status_code==400
        foreign=uuid.uuid4().hex
        with psycopg.connect(**connection_kwargs(config,DATABASES[1 + shard_index(foreign)])) as conn:
            conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s)',(foreign,Jsonb(dict(kind='chat',owner_id='0'*32,project_id=pid))))
        assert client.get('/api/chats/'+foreign).status_code==404
        assert client.get('/api/chats/'+foreign+'/messages').status_code==404
        assert client.get('/api/chats/'+foreign+'/materials').status_code==404
        assert client.post('/api/chats/'+foreign+'/messages',json=dict(id=uuid.uuid4().hex,content='no'),headers=headers).status_code==404
        assert client.post('/api/chats/'+foreign,json={'batch_size':25},headers=headers).status_code==404
        other_id=uuid.uuid4().hex
        client.post('/api/projects/'+pid+'/chats',json={'chat_id':other_id},headers=headers)
        assert client.get('/api/chats/'+other_id+'/messages?pack_id='+prev).status_code==404
        assert client.get('/api/chats/'+other_id+'/materials?pack_id='+prev).status_code==404
        other_project=client.post('/api/projects',json={'title':'Other project'},headers=headers).json()
        other_body=other_project['body'];other_body['canvas']['cards']=b['canvas']['cards']
        assert client.post('/api/projects/'+other_project['block_id'],json=other_body,headers=headers).status_code==400
    with httpx.Client(base_url=url,trust_env=False) as anonymous:
        assert anonymous.get(path+'/messages').status_code==401


@contextmanager
def entity_store(config):
    from backend.entities import EntityStore

    async def run(callback):
        pools = [make_pool(config, name) for name in DATABASES]
        try:
            for pool in pools:
                await pool.open(wait=True)
            return await callback(EntityStore(pools[0], pools[1:]))
        finally:
            for pool in pools:
                await pool.close()
    yield lambda callback: asyncio.run(run(callback))


def test_uuid_routing_cross_shard_order_and_rollback(service):
    import uuid
    from psycopg.types.json import Jsonb
    config, _ = service
    ids = [uuid.uuid4().hex[:-1] + digit for digit in ('0', '1')]

    async def exercise(store):
        async with store.connection() as conn:
            for number, block_id in enumerate(ids):
                await conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s)',
                                   (block_id, Jsonb({'kind': 'shard_test', 'number': number})), block_id=block_id)
        async with store.connection() as conn:
            rows = await (await conn.scan('SELECT * FROM entities WHERE block_id=ANY(%s) ORDER BY createtime DESC', (ids,), order_by='createtime')).fetchall()
            assert {row['block_id'] for row in rows} == set(ids)
            assert rows == sorted(rows, key=lambda r: (r['createtime'], r['block_id']), reverse=True)
        with pytest.raises(ValueError, match='abort both shards'):
            async with store.connection() as conn:
                for block_id in ids:
                    await conn.execute("UPDATE entities SET body=body || '{\"changed\":true}'::jsonb WHERE block_id=%s", (block_id,), block_id=block_id)
                raise ValueError('abort both shards')
    with entity_store(config) as run:
        run(exercise)
    for number, name in enumerate(DATABASES[1:]):
        with psycopg.connect(**connection_kwargs(config, name)) as conn:
            rows = conn.execute('SELECT block_id,body FROM entities WHERE block_id=ANY(%s)', (ids,)).fetchall()
            assert len(rows) == 1 and rows[0][0] == ids[number]
            assert 'changed' not in rows[0][1]
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute('INSERT INTO entities(block_id) VALUES (%s)', (ids[1 - number],))


@pytest.mark.parametrize('startup', [False, True])
@pytest.mark.parametrize('commit_decided,first_committed', [(False, False), (True, False), (True, True)])
def test_prepared_entity_transaction_recovery(service, commit_decided, first_committed, startup):
    import uuid
    from backend.entities import PREFIX
    config, _ = service
    transaction = PREFIX + uuid.uuid4().hex
    ids = [uuid.uuid4().hex[:-1] + digit for digit in ('0', '1')]
    # Simulate process death after preparing both shards, before or after the
    # durable commit decision in the index database.
    for number, name in enumerate(DATABASES[1:]):
        conn = psycopg.connect(**connection_kwargs(config, name))
        try:
            conn.tpc_begin(transaction + '_' + str(number))
            conn.execute('INSERT INTO entities(block_id) VALUES (%s)', (ids[number],))
            conn.tpc_prepare()
        finally:
            conn.close()
    if commit_decided:
        with psycopg.connect(**connection_kwargs(config, DATABASES[0])) as conn:
            conn.execute('INSERT INTO index_entity_commits(transaction_id) VALUES (%s)', (transaction,))

    if first_committed:
        from psycopg import sql
        with psycopg.connect(**connection_kwargs(config, DATABASES[1]), autocommit=True) as conn:
            conn.execute(sql.SQL('COMMIT PREPARED {}').format(sql.Literal(transaction + '_0')))
    if startup:
        initialize(config)

    async def trigger_recovery(store):
        async with store.connection() as conn:
            rows = await (await conn.scan('SELECT * FROM entities WHERE block_id=ANY(%s)', (ids,))).fetchall()
            assert len(rows) == (2 if commit_decided else 0)
    with entity_store(config) as run:
        run(trigger_recovery)
    with psycopg.connect(**connection_kwargs(config, DATABASES[0])) as conn:
        assert conn.execute('SELECT 1 FROM pg_prepared_xacts WHERE gid=ANY(%s)', ([transaction + '_0', transaction + '_1'],)).fetchone() is None
        assert conn.execute('SELECT 1 FROM index_entity_commits WHERE transaction_id=%s', (transaction,)).fetchone() is None


def test_legacy_shard_migration_preserves_body_timestamps_and_is_repeatable(service):
    import uuid
    from psycopg.types.json import Jsonb
    config, _ = service
    ids = [uuid.uuid4().hex[:-1] + digit for digit in ('0', '1')]
    body = {'kind': 'legacy_migration', 'nested': {'chat_id': ids[1], 'references': ids}}
    for number, name in enumerate(DATABASES[1:]):
        with psycopg.connect(**connection_kwargs(config, name, admin=True)) as conn:
            conn.execute('ALTER TABLE entities DROP CONSTRAINT entities_uuid_shard')
            conn.execute('INSERT INTO entities(block_id,body,createtime,updatetime) VALUES (%s,%s,123,456)', (ids[1 - number], Jsonb(body)))
    initialize(config)
    initialize(config)
    for number, name in enumerate(DATABASES[1:]):
        with psycopg.connect(**connection_kwargs(config, name)) as conn:
            rows = conn.execute('SELECT block_id,body,createtime,updatetime FROM entities WHERE block_id=ANY(%s)', (ids,)).fetchall()
            assert rows == [(ids[number], body, 123, 456)]
    backups = list((config['data_dir'] / 'backups').glob('uuid-shards-*.jsonl'))
    assert backups
    saved = [json.loads(line) for p in backups for line in p.read_text().splitlines()]
    assert set(ids) <= {row['block_id'] for row in saved}


@pytest.mark.parametrize('conflicting', [False, True])
def test_legacy_duplicate_is_verified_before_source_removal(service, conflicting):
    import uuid
    from psycopg.types.json import Jsonb
    config, _ = service
    block_id = uuid.uuid4().hex[:-1] + '0'
    for number, name in enumerate(DATABASES[1:]):
        with psycopg.connect(**connection_kwargs(config, name, admin=True)) as conn:
            if number == 1:
                conn.execute('ALTER TABLE entities DROP CONSTRAINT entities_uuid_shard')
            conn.execute('INSERT INTO entities(block_id,body,createtime,updatetime) VALUES (%s,%s,123,456)',
                         (block_id, Jsonb({'kind': 'duplicate_test', 'value': number if conflicting else 0})))
    try:
        if conflicting:
            with pytest.raises(RuntimeError, match='Conflicting entity'):
                initialize(config)
        else:
            initialize(config)
        for number, name in enumerate(DATABASES[1:]):
            with psycopg.connect(**connection_kwargs(config, name)) as conn:
                row = conn.execute('SELECT body FROM entities WHERE block_id=%s', (block_id,)).fetchone()
                if conflicting or number == 0:
                    assert row[0]['value'] == (number if conflicting else 0)
                else:
                    assert row is None
    finally:
        with psycopg.connect(**connection_kwargs(config, DATABASES[2], admin=True)) as conn:
            conn.execute('DELETE FROM entities WHERE block_id=%s', (block_id,))
        initialize(config)


def test_local_job_tracker_saves_results_without_a_history_request(service, monkeypatch):
    from contextlib import aclosing
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import uuid

    from psycopg.types.json import Jsonb
    from backend import generation
    from backend.job_history import history_snapshot

    config, _ = service
    owner, project, job = (uuid.uuid4().hex for _ in range(3))
    pending = {'queue_pending': [[0, 'prompt-fixture']], 'queue_running': []}
    queue = pending
    history = {}

    async def comfy(url, path):
        if path == '/queue':
            return queue
        if path == '/director/queue-capabilities':
            return {'reorder': True}
        assert path == '/history/prompt-fixture'
        return history

    monkeypatch.setattr(generation, 'comfy_at', comfy)

    async def exercise(store):
        nonlocal queue, history
        async with store.connection() as conn:
            await conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s)', (job, Jsonb({
                'kind': 'generation', 'owner_id': owner, 'project_id': project, 'status': 'queued',
                'prompt_id': 'prompt-fixture', 'type': 'video', 'outputs': [],
            })), block_id=job)
        progress = SimpleNamespace(ensure=AsyncMock(), values={})
        tracker = generation.LocalJobTracker(store, {'progress_tracker': progress})
        try:
            async with aclosing(store.editing.states(project, owner, '', include_editing=False)) as states:
                first = await asyncio.wait_for(anext(states), 10)
                assert first['history'][0]['body']['status'] == 'queued'
                tracker.start()
                queued = await asyncio.wait_for(anext(states), 10)
                assert queued['previous'] == first['version']
                assert queued['reorder_available']
                assert queued['changed'][0]['body']['queue_position'] == 1
                queue = {'queue_pending': [], 'queue_running': [[0, 'prompt-fixture']]}
                progress.values[(owner, 'prompt-fixture')] = {'phase': 'sampling', 'value': 2, 'maximum': 4}
                tracker.wake()
                running = await asyncio.wait_for(anext(states), 10)
                assert running['changed'][0]['body']['progress']['value'] == 2
            history = {'prompt-fixture': {
                'status': {'completed': True},
                'outputs': {'save': {'videos': [{'filename': 'done.mp4', 'type': 'output'}]}},
            }}
            queue = {'queue_pending': [], 'queue_running': []}
            tracker.wake()

            async def wait_for_save():
                while True:
                    row = (await history_snapshot(store.shard_pools, project, owner))['history'][0]
                    if row['body']['status'] == 'completed':
                        return row
                    await asyncio.sleep(.05)

            completed = await asyncio.wait_for(wait_for_save(), 10)
            assert completed['body']['outputs'][0]['filename'] == 'done.mp4'
            assert 'queue_position' not in completed['body']
            async with aclosing(store.editing.states(project, owner, running['version'], include_editing=False)) as resumed:
                updated = await asyncio.wait_for(anext(resumed), 10)
                assert updated['history'] == [completed]
                assert updated['version'] != running['version']
        finally:
            await tracker.close()
            await store.editing.close()

    with entity_store(config) as run:
        run(exercise)
