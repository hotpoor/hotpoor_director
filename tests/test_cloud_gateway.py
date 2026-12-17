"""Cloud gateway against disposable PostgreSQL; no production credentials or network APIs."""
import os
from concurrent.futures import ThreadPoolExecutor
import importlib
import json
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from test_integration import service

API_ROOT = Path(os.environ.get('DIRECTOR_API_CHECKOUT', str(Path(__file__).resolve().parents[3] / 'api_xialiwei_com')))


@pytest.fixture(scope='module')
def gateway(service):
    if not API_ROOT.is_dir(): pytest.skip('Companion API checkout is not available')
    pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient
    config, _ = service; pg = config['postgres']
    env = pytest.MonkeyPatch()
    for k, v in {'PGHOST': pg['host'], 'PGPORT': str(pg['port']), 'PGUSER': pg['admin_user'],
                 'PGPASSWORD': pg['admin_password'], 'AUTH_SECRET': secrets.token_hex(32),
                 'DIRECTOR_DATA_DIR': str(config['data_dir'] / 'cloud-runtime')}.items(): env.setenv(k, v)
    with psycopg.connect(host=pg['host'], port=pg['port'], user=pg['admin_user'], password=pg['admin_password'], dbname='postgres', autocommit=True) as conn:
        conn.execute('CREATE ROLE xialiwei_app')
    import os
    for migration in ('init.psql', 'auth.psql', 'maps.psql', 'director.psql', 'director-collaboration.psql'):
        subprocess.run([str(config['pg_bin'] / 'psql'), '-h', pg['host'], '-p', str(pg['port']), '-U', pg['admin_user'],
            '-d', 'postgres', '-f', str(API_ROOT / 'sql' / migration)], env={**os.environ, 'PGPASSWORD': pg['admin_password']},
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    sys.path.insert(0, str(API_ROOT))
    module = importlib.import_module('app')
    users = []
    for i in range(2):
        identifier = uuid.uuid4().hex; login = 'email:director-test-' + identifier + '@example.com'; token = secrets.token_urlsafe(32)
        with module.db() as conn:
            conn.execute('INSERT INTO auth_accounts(user_id) VALUES(%s)', (identifier,))
            conn.execute('INSERT INTO index_login(login,user_id,email_verified) VALUES(%s,%s,true)', (login, identifier))
            conn.execute('INSERT INTO auth_sessions(token_hash,login,expires_at) VALUES(%s,%s,%s)', (module.digest(token), login, module.now() + 600000))
        users.append({'user_id': identifier, 'login': login, 'token': token})
    try:
        with TestClient(module.app, base_url='https://api.xialiwei.com') as client: yield client, module, users
    finally:
        sys.path.remove(str(API_ROOT)); env.undo()


def login(client, user):
    client.headers.clear(); client.cookies.clear()
    client.cookies.set('__Host-hotpoor_session', user['token'])
    client.headers['Origin'] = 'https://api.xialiwei.com'


def test_super_admin_pins_one_user_and_reads_only_requested_configuration(gateway, service):
    client, app, users = gateway
    config, _ = service
    admin_id = uuid.uuid4().hex
    admin_login = 'device:director-admin-test-' + admin_id
    admin = {'token': secrets.token_urlsafe(32)}
    target_id = uuid.uuid4().hex
    target_email = 'lookup-' + target_id + '@example.com'
    target = {'token': secrets.token_urlsafe(32)}
    pinned_email = 'email:1020517891@qq.com'
    page = '/hotpoor/director/admin'
    lookup = page + '/api/configurations'
    issue = page + '/api/access-keys'
    keys = '/hotpoor/director/auth/keys'
    me = '/hotpoor/director/api/me'
    requested = {'email': target_email}
    temporary_request = {**requested, 'user_id': target_id, 'purpose': '协助检查桌面同步',
                         'scope': 'generation', 'minutes': 15}

    def migrate():
        subprocess.run([str(config['pg_bin'] / 'psql'), '-d', 'postgres', '-f',
                        str(API_ROOT / 'sql/director-super-admin.psql')],
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)

    login(client, users[0])
    assert client.get(me).status_code == 200
    assert client.get(page).status_code == 403
    migrate()
    with app.db() as conn:
        assert conn.execute('SELECT user_id FROM director_admin.account').fetchone() is None
        conn.execute('INSERT INTO auth_accounts(user_id) VALUES(%s)', (admin_id,))
        conn.execute('INSERT INTO index_login(login,user_id) VALUES(%s,%s),(%s,%s)',
                     (admin_login, admin_id, pinned_email, admin_id))
        conn.execute('INSERT INTO auth_sessions(token_hash,login,expires_at) VALUES(%s,%s,%s)',
                     (app.digest(admin['token']), admin_login, app.now() + 600000))
        conn.execute('INSERT INTO auth_accounts(user_id) VALUES(%s)', (target_id,))
        conn.execute('INSERT INTO index_login(login,user_id,email_verified) VALUES(%s,%s,true)',
                     ('email:' + target_email, target_id))
        conn.execute('INSERT INTO auth_sessions(token_hash,login,expires_at) VALUES(%s,%s,%s)',
                     (app.digest(target['token']), 'email:' + target_email, app.now() + 600000))
    migrate()
    login(client, admin)
    assert client.get(page).status_code == 403
    with app.db() as conn:
        conn.execute('UPDATE index_login SET email_verified=true WHERE login=%s', (pinned_email,))
    migrate()

    client.cookies.clear()
    assert client.get(page, follow_redirects=False).status_code == 303
    assert client.post(lookup, json=requested).status_code == 401
    assert client.post(issue, json=temporary_request).status_code == 401
    login(client, users[0])
    assert client.get(page).status_code == 403
    assert client.post(lookup, json=requested).status_code == 403
    assert client.post(issue, json=temporary_request).status_code == 403
    assert 'super_admin' not in client.get(me).json()

    login(client, admin)
    response = client.get(page)
    assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
    assert all(f'id="{name}"' in response.text for name in ('access-keys', 'storage', 'inference', 'management'))
    assert client.get(page + '/admin.js').status_code == 200
    assert client.get(page + '/admin.css').status_code == 200
    assert client.get(me).json()['super_admin'] is True
    assert client.post(lookup, json=requested, headers={'Origin': 'https://another.example'}).status_code == 403
    assert client.post(lookup, json=requested, headers={'X-Director-Share': 'example'}).status_code == 403
    assert client.post(issue, json=temporary_request, headers={'Origin': 'https://another.example'}).status_code == 403
    assert client.post(lookup, json={'email': 'bad-email'}).status_code == 422
    assert client.post(lookup, json={'email': 'unknown@example.com'}).status_code == 404
    key = client.post('/hotpoor/director/auth/keys', json={'name': 'Admin test', 'expires_at': None}).json()['access_key']
    assert client.post(lookup, json=requested, headers={'Authorization': 'Bearer ' + key}).status_code == 403
    assert client.post(issue, json=temporary_request, headers={'Authorization': 'Bearer ' + key}).status_code == 403
    assert 'super_admin' not in client.get(me, headers={'Authorization': 'Bearer ' + key}).json()

    root = Path(os.environ['DIRECTOR_DATA_DIR'])
    directory = root / target_id
    empty = client.post(lookup, json=requested)
    assert empty.status_code == 200 and empty.json()['storage'] == [] and empty.json()['inference'] == []
    assert empty.json()['access_keys'] == []
    assert not directory.exists()
    directory.mkdir(parents=True)
    (directory / '.cloud-storage.json').write_text(json.dumps({'active_provider': 'qiniu', 'profiles': {'qiniu': {
        'provider': 'qiniu', 'bucket_name': 'director-test', 'region': 'z0', 'endpoint': 'https://up-z0.qiniup.com',
        'domain': 'https://cdn.example.com', 'access_key_id': 'private-1', 'access_key_secret': 'private-2',
        'extra_secret': 'private-3',
    }}}))
    (directory / '.service-inference.json').write_text(json.dumps({'active_key_id': 'app', 'keys': [{
        'id': 'app', 'name': 'App AK', 'api_key': 'private-4', 'management_key_id': 'manager',
        'models': [{'id': 'fixture-model', 'type': 'llm'}], 'models_checked_at': 1733333333,
    }]}))
    (directory / '.service-inference-management.json').write_text(json.dumps({'active_key_id': None,
        'enabled_key_ids': [], 'keys': [
            {'id': 'manager', 'name': 'Management AK', 'api_key': 'private-5', 'organization_id': 'fixture-org'}
        ]}))
    response = client.post(lookup, json={'email': ' ' + requested['email'].upper() + ' '})
    assert response.status_code == 200, response.text
    assert response.headers['cache-control'] == 'no-store'
    assert 'private-' not in response.text and 'api_key' not in response.text
    data = response.json()
    assert (data['user_id'], data['email']) == (target_id, target_email)
    assert data['storage'][0]['active'] and data['storage'][0]['credentials_configured']
    assert data['storage'][0]['bucket_name'] == 'director-test'
    assert data['storage'][0]['access_domain'] == 'https://cdn.example.com'
    assert data['inference'][0]['management_key_id'] == data['management'][0]['id']
    assert data['inference'][0]['model_ids'] == ['fixture-model']
    assert data['inference'][0]['enabled'] and not data['management'][0]['enabled']
    other = client.post(lookup, json={'email': users[1]['login'][6:]}).json()
    assert other['storage'] == other['inference'] == other['management'] == []

    login(client, target)
    ordinary = client.post(keys, json={'name': '用户自建', 'expires_at': None}).json()['access_key']
    ordinary_id = client.get(keys).json()['keys'][0]['key_id']
    login(client, admin)
    assert client.post(issue, json=temporary_request).status_code == 409
    overview = client.post(lookup, json=requested)
    assert ordinary not in overview.text
    assert overview.json()['access_keys'] == [{'label': '用户自建', 'scope': 'sync', 'expires_at': None}]
    login(client, target)
    assert client.post(f'{keys}/{ordinary_id}/revoke', json={}).status_code == 200

    login(client, admin)
    assert client.post(issue, json={**temporary_request, 'purpose': '  '}).status_code == 422
    assert client.post(issue, json={**temporary_request, 'minutes': 1441}).status_code == 422
    assert client.post(issue, json={**temporary_request, 'user_id': admin_id}).status_code == 409
    response = client.post(issue, json=temporary_request)
    assert response.status_code == 201 and response.headers['cache-control'] == 'no-store', response.text
    issued = response.json()
    assert issued['label'] == '超级管理员创建 · 协助检查桌面同步'
    assert client.post(issue, json=temporary_request).status_code == 409
    overview = client.post(lookup, json=requested)
    assert issued['access_key'] not in overview.text
    assert overview.json()['access_keys'] == [{k: issued[k] for k in ('label', 'scope', 'expires_at')}]
    bearer = {'Authorization': 'Bearer ' + issued['access_key']}
    assert client.get(me, headers=bearer).json()['user_id'] == target_id
    assert client.get('/v1/auth/me', headers=bearer).status_code in (401, 404)
    assert all(row['label'] != issued['label'] for row in client.get(keys).json()['keys'])

    login(client, target)
    temporary = next(row for row in client.get(keys).json()['keys'] if row['temporary'])
    assert temporary['scope'] == 'generation' and temporary['label'] == issued['label']
    assert temporary['expires_at'] - temporary['created_at'] == 15 * 60_000
    temporary_path = f"{keys}/{temporary['key_id']}"
    assert client.post(temporary_path + '/reveal', json={}).json()['access_key'] == issued['access_key']
    assert client.post(temporary_path + '/expiration', json={'expires_at': None}).status_code == 409

    with app.db() as conn:
        row = conn.execute('SELECT created_by_admin FROM director.access_keys WHERE key_id=%s', (temporary['key_id'],)).fetchone()
        assert row['created_by_admin'] == admin_id
        conn.execute('UPDATE director.access_keys SET expires_at=%s WHERE key_id=%s', (app.now() - 1, temporary['key_id']))
    assert client.get(me, headers=bearer).status_code == 401
    assert client.post(temporary_path + '/reveal', json={}).status_code == 404
    login(client, admin)
    assert client.post(lookup, json=requested).json()['access_keys'] == []
    with ThreadPoolExecutor(max_workers=2) as executor:
        attempts = list(executor.map(lambda _: client.post(issue, json=temporary_request), range(2)))
    assert sorted(attempt.status_code for attempt in attempts) == [201, 409]
    new_key = next(attempt.json()['access_key'] for attempt in attempts if attempt.status_code == 201)
    login(client, target)
    active = next(row for row in client.get(keys).json()['keys'] if row['temporary'] and row['can_reveal'])
    assert client.post(f"{keys}/{active['key_id']}/revoke", json={}).status_code == 200
    assert client.get(me, headers={'Authorization': 'Bearer ' + new_key}).status_code == 401
    login(client, admin)

    with app.db() as conn:
        conn.execute('UPDATE index_login SET user_id=%s WHERE login=%s', (target_id, pinned_email))
        perms = conn.execute("""SELECT has_table_privilege('xialiwei_app', 'director_admin.account', 'SELECT') AS readable,
            has_table_privilege('xialiwei_app', 'director_admin.account', 'INSERT,UPDATE,DELETE') AS writable""").fetchone()
        assert perms == {'readable': True, 'writable': False}
    migrate()
    assert client.get(me).json()['super_admin'] is True
    login(client, target)
    assert client.get(page).status_code == 403
    assert client.post(lookup, json=requested).status_code == 403


def test_super_admin_finds_team_invites_by_owner_or_invited_email(gateway, monkeypatch):
    from unittest.mock import Mock

    import director
    import director_collaboration

    client, app, (admin, owner) = gateway
    monkeypatch.setattr(director, 'is_super_admin', lambda user_id: user_id == admin['user_id'])
    delivery = Mock()
    monkeypatch.setattr(director_collaboration, 'send_team_invitation', delivery)
    members = '/hotpoor/director/api/team/members'
    admin_page = '/hotpoor/director/admin'
    lookup = admin_page + '/api/configurations'
    issue_key = admin_page + '/api/access-keys'
    invited_id = uuid.uuid4().hex
    email = 'lookup-team-' + invited_id + '@example.com'
    invited_login = 'email:' + email
    request = {'email': email, 'user_id': invited_id, 'purpose': '验证团队成员归属'}

    login(client, owner)
    invite = client.post(members, json={'login': email})
    assert invite.status_code == 200 and invite.json()['pending'] and invite.json()['email_status'] == 'sent'
    member_id = invite.json()['id']
    assert delivery.call_args.args[0] == email

    login(client, admin)
    page = client.get(admin_page)
    assert page.status_code == 200 and 'id="team-invitations"' in page.text
    overview = client.post(lookup, json={'email': owner['login'][6:]}).json()
    row = next(invite for invite in overview['team_invitations'] if invite['email'] == email)
    assert row['owner_id'] == owner['user_id'] and row['owner_email'] == owner['login'][6:]
    assert row['membership_status'] == 'pending' and row['email_status'] == 'sent'
    assert row['account_status'] == 'pending' and row['user_id'] is None and row['access_key_count'] is None
    assert client.post(lookup, json={'email': admin['login'][6:]}).json()['team_invitations'] == []

    response = client.post(lookup, json={'email': ' ' + email.upper() + ' '})
    assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
    invited = response.json()
    assert invited['account_status'] == 'pending' and invited['user_id'] is None and invited['email'] == email
    assert invited['team_invitations'] == [row]
    assert set(invited).isdisjoint({'storage', 'inference', 'management', 'access_keys'})
    assert client.post(issue_key, json=request).status_code == 409

    with app.db() as conn:
        conn.execute('INSERT INTO auth_accounts(user_id) VALUES(%s)', (invited_id,))
        conn.execute('INSERT INTO index_login(login,user_id) VALUES(%s,%s)', (invited_login, invited_id))
    assert client.post(lookup, json={'email': email}).json()['user_id'] is None
    with app.db() as conn:
        conn.execute('UPDATE index_login SET email_verified=true WHERE login=%s', (invited_login,))

    member = client.post(lookup, json={'email': email}).json()
    assert member['account_status'] == 'active' and member['user_id'] == invited_id
    joined_row = {**row, 'membership_status': 'active', 'account_status': 'active', 'user_id': invited_id, 'access_key_count': 0}
    assert member['team_invitations'] == [joined_row]
    assert member['storage'] == member['inference'] == member['access_keys'] == []
    assert joined_row in client.post(lookup, json={'email': owner['login'][6:]}).json()['team_invitations']
    credential = client.post(issue_key, json=request)
    assert credential.status_code == 201
    bearer = {'Authorization': 'Bearer ' + credential.json()['access_key']}
    assert client.get('/hotpoor/director/api/me', headers=bearer).json()['user_id'] == invited_id
    overview = client.post(lookup, json={'email': owner['login'][6:]})
    assert {**joined_row, 'access_key_count': 1} in overview.json()['team_invitations']
    assert credential.json()['access_key'] not in overview.text
    with app.db() as conn:
        conn.execute('UPDATE director.access_keys SET expires_at=%s WHERE user_id=%s', (app.now() - 1, invited_id))
    assert joined_row in client.post(lookup, json={'email': owner['login'][6:]}).json()['team_invitations']

    login(client, owner)
    assert client.post(members + '/' + member_id, json={}).status_code == 200
    login(client, admin)
    assert client.post(lookup, json={'email': email}).json()['team_invitations'] == []


def test_device_authorization_scoping_revocation_and_expiry(gateway):
    c, app, users = gateway
    c.cookies.clear(); c.headers.clear()
    start = c.post('/hotpoor/director/auth/device/start', json={'name': '桌面测试'}); assert start.status_code == 200, start.text
    device = start.json()
    assert device['device_secret'] not in device['verification_url']
    poll = {'device_secret': device['device_secret']}
    assert c.post('/hotpoor/director/auth/device/poll', json=poll).json()['status'] == 'pending'
    assert c.post('/hotpoor/director/auth/device/approve', json={'code': device['user_code'], 'expires_at': None}).status_code == 401
    login(c, users[0]); c.headers['Origin'] = 'https://attacker.example'
    assert c.post('/hotpoor/director/auth/device/approve', json={'code': device['user_code'], 'expires_at': None}).status_code == 403
    c.headers['Origin'] = 'https://api.xialiwei.com'
    assert c.post('/hotpoor/director/auth/device/approve', json={'code': device['user_code'], 'expires_at': None}).status_code == 200
    assert c.post('/hotpoor/director/auth/device/approve', json={'code': device['user_code'], 'expires_at': None}).status_code == 409
    with app.db() as db: db.execute('UPDATE director.devices SET last_poll=0 WHERE device_hash=%s', (app.digest(device['device_secret']),))
    c.cookies.clear(); c.headers.clear()
    authorized = c.post('/hotpoor/director/auth/device/poll', json=poll); assert authorized.status_code == 200
    key = authorized.json()['access_key']
    c.headers['Authorization'] = 'Bearer ' + key
    assert c.get('/hotpoor/director/api/me').json()['user_id'] == users[0]['user_id']
    assert c.get('/v1/auth/me').status_code in (401, 404)  # Scoped AK is never a general API session.
    assert c.post('/hotpoor/director/auth/keys', json={'name': 'must use browser login', 'expires_at': None}).status_code == 401
    login(c, users[0]); keys = c.get('/hotpoor/director/auth/keys').json()['keys']; identifier = keys[0]['key_id']
    assert key not in json.dumps(keys) and 'token_hash' not in json.dumps(keys)
    login(c, users[1]); assert c.post('/hotpoor/director/auth/keys/' + identifier + '/revoke', json={}).status_code == 404
    login(c, users[0]); assert c.post('/hotpoor/director/auth/keys/' + identifier + '/revoke', json={}).status_code == 200
    c.cookies.clear(); c.headers.clear(); c.headers['Authorization'] = 'Bearer ' + key
    assert c.get('/hotpoor/director/api/me').status_code == 401


def test_access_key_calls_catalog_and_models_without_browser_session(gateway, monkeypatch):
    from unittest.mock import AsyncMock
    from backend import generation

    probe = AsyncMock(side_effect=AssertionError('Cloud model listing must not reach ComfyUI'))
    monkeypatch.setattr(generation, 'comfy_at', probe)
    client, app, _ = gateway
    user_id = uuid.uuid4().hex
    login_name = 'device:director-test-' + user_id
    session = secrets.token_urlsafe(32)
    with app.db() as db:
        db.execute('INSERT INTO auth_accounts(user_id) VALUES(%s)', (user_id,))
        db.execute('INSERT INTO index_login(login,user_id,email_verified) VALUES(%s,%s,false)', (login_name, user_id))
        db.execute('INSERT INTO auth_sessions(token_hash,login,expires_at) VALUES(%s,%s,%s)',
                   (app.digest(session), login_name, app.now() + 600000))
    login(client, {'token': session})
    keys_path = '/hotpoor/director/auth/keys'
    created = client.post(keys_path, json={'name': 'Server integration', 'expires_at': None})
    assert created.status_code == 200, created.text
    key = created.json()['access_key']
    key_id = client.get(keys_path).json()['keys'][0]['key_id']
    client.cookies.clear()
    client.headers.clear()
    with app.db() as db:
        db.execute('DELETE FROM auth_sessions WHERE token_hash=%s', (app.digest(session),))

    api = '/hotpoor/director/api'
    assert client.get(api + '/v1/models').status_code == 401
    client.headers['Authorization'] = 'Bearer ' + key
    catalog = client.get(api + '/sync/catalog')
    assert catalog.status_code == 200, catalog.text
    models = client.get(api + '/models')
    alias = client.get(api + '/v1/models')
    assert models.status_code == alias.status_code == 200, alias.text
    inventory = models.json()['models']
    assert inventory and all(model['provider'] == 'service-inference' for model in inventory)
    assert inventory == alias.json()['models']
    probe.assert_not_called()
    assert client.post(keys_path, json={'name': 'Another key', 'expires_at': None}).status_code == 401

    with app.db() as db:
        db.execute('UPDATE index_login SET is_closed=true WHERE login=%s', (login_name,))
    assert client.get(api + '/sync/catalog').status_code == 401
    with app.db() as db:
        db.execute('UPDATE index_login SET is_closed=false WHERE login=%s', (login_name,))
        db.execute('UPDATE auth_accounts SET is_closed=true WHERE user_id=%s', (user_id,))
    assert client.get(api + '/v1/models').status_code == 401
    with app.db() as db:
        db.execute('UPDATE auth_accounts SET is_closed=false WHERE user_id=%s', (user_id,))
        db.execute('UPDATE director.access_keys SET revoked_at=%s WHERE key_id=%s', (app.now(), key_id))
    assert client.get(api + '/v1/models').status_code == 401


def test_shared_canvas_runtime_owner_isolation_and_static_prefix(gateway):
    c, app, users = gateway
    login(c, users[0])
    page = c.get('/hotpoor/director'); assert page.status_code == 200
    assert '/hotpoor/director/static/studio.js' in page.text and '/hotpoor/director/static/sync.js' in page.text
    assert "'unsafe-inline'" in page.headers['content-security-policy']
    script = c.get('/hotpoor/director/static/studio.js'); assert script.status_code == 200
    assert "request('/hotpoor/director/api/projects'" in script.text
    created = c.post('/hotpoor/director/api/projects', json={'title': '云端真实画布', 'covers': [], 'canvas': {'viewport': {'x': 60, 'y': 60, 'zoom': 1}, 'cards': []}})
    assert created.status_code == 200, created.text
    project_id = created.json()['block_id']
    assert c.get('/hotpoor/director/api/projects/' + project_id).json()['body']['owner_id'] == users[0]['user_id']
    head = c.get('/hotpoor/director/api/sync/head/' + project_id); assert head.status_code == 200, head.text
    assert head.json()['head']['snapshot']['project_id'] == project_id
    login(c, users[1])
    assert c.get('/hotpoor/director/api/projects/' + project_id).status_code == 404
    assert c.get('/hotpoor/director/api/sync/head/' + project_id).json()['head'] is None
    assert c.post('/hotpoor/director/api/settings/comfyui', json={'host': '127.0.0.1', 'port': 8188}).status_code == 403
    # Loopback runtime is not an authentication bypass: the bridge secret is mandatory.
    import httpx
    import director
    runtime_url = director.runtime.apps[users[0]['user_id']]['url']
    assert httpx.get(runtime_url + '/api/projects', trust_env=False).status_code == 403


@pytest.mark.parametrize('scope', ['sync', 'generation'])
def test_real_desktop_push_cloud_edit_pull_new_uuid_and_receipt(gateway, service, scope):
    import os
    import socket
    import time
    import httpx
    from contextlib import closing
    from backend.sync_protocol import digest as snapshot_digest
    c, app, users = gateway; config, _ = service
    login(c, users[0])
    key = c.post('/hotpoor/director/auth/keys', json={'name': '双端集成测试', 'scope': scope, 'expires_at': None}).json()['access_key']
    with closing(socket.socket()) as sock:
        sock.bind(('127.0.0.1', 0)); cloud_port = sock.getsockname()[1]
    directory = config['data_dir'] / f'desktop-sync-{scope}'; directory.mkdir()
    saved = {k: v for k, v in config.items() if k not in ('data_dir', 'pg_bin')}; saved['postgres'] = {**saved['postgres'], 'mode': 'external'}
    (directory / 'config.json').write_text(json.dumps(saved))
    log = (directory / 'integration.log').open('w')
    cloud = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', str(cloud_port), '--no-access-log'], cwd=API_ROOT,
        env={**os.environ, 'DIRECTOR_DATA_DIR': str(directory / 'cloud')}, stdout=log, stderr=log)
    desktop = None
    try:
        for _ in range(150):
            try:
                if httpx.get(f'http://127.0.0.1:{cloud_port}/health', trust_env=False).status_code == 200: break
            except httpx.TransportError: pass
            time.sleep(.1)
        else: raise AssertionError('cloud failed: ' + (directory / 'integration.log').read_text())
        desktop = subprocess.Popen([sys.executable, 'tests/sync_backend.py', 'serve', '--port', '0', '--desktop'],
            cwd=Path(__file__).resolve().parent.parent,
            env={**os.environ, 'DIRECTOR_DATA_DIR': str(directory), 'DIRECTOR_TEST_CLOUD_URL': f'http://127.0.0.1:{cloud_port}/hotpoor/director'},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True)
        ready = json.loads(desktop.stdout.readline())
        with httpx.Client(base_url=f"http://127.0.0.1:{ready['port']}", trust_env=False, timeout=30) as local:
            local.get('/'); local.headers['X-XSRFToken'] = local.cookies['_xsrf']
            assert local.post('/api/login', json={'login': 'director', 'password': 'a-local-test-password-123'}).status_code == 200
            target = local.post('/api/sync/targets', json={'name': '集成云端', 'url': 'https://cloud.example.com/hotpoor/director', 'access_key': key})
            assert target.status_code == 200, target.text
            target_id = target.json()['targets'][0]['id']; assert key not in target.text
            new = local.post('/api/projects', json={'title': '同步原始版本'}).json(); project_id = new['block_id']
            asset = local.post('/api/assets', files={'file': ('example.png', (Path(__file__).resolve().parent.parent / 'assets/icon.png').read_bytes(), 'image/png')}).json()
            body = new['body']; body['covers'] = [asset['id']]
            card_id = uuid.uuid4().hex
            body['canvas']['cards'] = [{'id': card_id, 'type': 'asset', 'mode': 'media', 'asset_id': asset['id'], 'x': 0, 'y': 0, 'w': 500, 'h': 300}]
            assert local.post('/api/projects/' + project_id, json=body).status_code == 200
            route = '/api/sync/projects/' + project_id + '/targets/' + target_id
            preview = local.post(route, json={'action': 'preview'}); assert preview.status_code == 200, preview.text
            d = preview.json()
            push = local.post(route, json={'action': 'push', 'local_hash': d['local_hash'], 'remote_hash': d['remote_hash']})
            assert push.status_code == 200, push.text
            cloud_id = push.json()['project_id']; assert cloud_id != project_id
            # Re-reading after push must be identical despite UUID remapping and cloud media paths.
            d = local.post(route, json={'action': 'preview'}).json(); assert d['identical'], d
            cloud_base = f'http://127.0.0.1:{cloud_port}/hotpoor/director/api'
            headers = {'Authorization': 'Bearer ' + key}
            project = httpx.get(cloud_base + '/projects/' + cloud_id, headers=headers, trust_env=False).json()
            project['body']['title'] = '线上改过的版本'
            assert httpx.post(cloud_base + '/projects/' + cloud_id, headers={'Cookie': '__Host-hotpoor_session=' + users[0]['token'], 'Origin': 'https://api.xialiwei.com'}, json=project['body'], trust_env=False).status_code == 200
            local_old = local.get('/api/projects/' + project_id).json(); local_old['body']['title'] = '本地也改过的版本'
            assert local.post('/api/projects/' + project_id, json=local_old['body']).status_code == 200
            d = local.post(route, json={'action': 'preview'}).json(); assert d['conflicts']
            blocked = local.post(route, json={'action': 'push', 'local_hash': d['local_hash'], 'remote_hash': d['remote_hash']})
            assert blocked.status_code == 409
            pulled = local.post(route, json={'action': 'pull', 'remote_hash': d['remote_hash']}); assert pulled.status_code == 200, pulled.text
            result = pulled.json(); fresh_id = result['project_id']
            assert fresh_id not in (project_id, cloud_id) and result['pending_receipt'] is False
            assert local.get('/api/projects/' + project_id).json()['body']['title'] == '本地也改过的版本'
            imported = local.get('/api/projects/' + fresh_id).json()
            assert imported['body']['title'] == '线上改过的版本'
            assert imported['body']['canvas']['cards'][0]['id'] != card_id
            assert local.post(route, json={'action': 'pull', 'remote_hash': d['remote_hash']}).json()['project_id'] == fresh_id
            new_route = '/api/sync/projects/' + fresh_id + '/targets/' + target_id
            clean = local.post(new_route, json={'action': 'preview'}); assert clean.status_code == 200, clean.text
            assert clean.json()['identical']
            # The origin mapping receipt is retained online, without another project being created.
            with app.db('xialiwei_api1') as one, app.db('xialiwei_api2') as two:
                receipts = sum(conn.execute("SELECT count(*) AS n FROM director.entities WHERE body->>'kind'='sync_receipt' AND body->'acknowledgement'->>'origin_project_id'=%s", (fresh_id,)).fetchone()['n'] for conn in (one, two))
                assert receipts == 1
    finally:
        if desktop and desktop.poll() is None: desktop.communicate('shutdown\n', timeout=30)
        cloud.terminate(); cloud.wait(timeout=30); log.close()


def test_dedicated_cloud_database_migration_is_repeatable(gateway, service):
    config, _ = service; pg = config['postgres']
    with psycopg.connect(host=pg['host'], port=pg['port'], user=pg['admin_user'], password=pg['admin_password'], dbname='postgres', autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='director_app'").fetchone(): conn.execute('CREATE ROLE director_app')
    for _ in range(2):
        subprocess.run([str(config['pg_bin'] / 'psql'), '-h', pg['host'], '-p', str(pg['port']), '-U', pg['admin_user'],
            '-d', 'postgres', '-f', str(API_ROOT / 'sql/director-runtime.psql')],
            env={**os.environ, 'PGPASSWORD': pg['admin_password']}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)


def test_user_selected_key_expiration_and_management(gateway):
    c, app, users = gateway
    login(c, users[0])
    page = c.get('/hotpoor/director/authorize')
    assert page.status_code == 200
    assert '<option value="sync">同步</option><option value="generation">同步 + 生成 API</option>' in page.text
    route = '/hotpoor/director/auth/keys'
    assert c.post(route, json={'name': 'missing choice'}).status_code == 422
    for invalid in (app.now() - 1, True, 'tomorrow', 253402300800000):
        assert c.post(route, json={'name': 'invalid', 'expires_at': invalid}).status_code == 422
    expires = app.now() + 7 * 86400000
    tokens = []
    for label, expiration in [('permanent', None), ('calendar date', expires)]:
        response = c.post(route, json={'name': label, 'expires_at': expiration})
        assert response.status_code == 200, response.text
        assert response.headers['cache-control'] == 'no-store'
        assert response.json()['expires_at'] == expiration
        tokens.append(response.json()['access_key'])
    import director
    saved_id, legacy_id = uuid.uuid4().hex, uuid.uuid4().hex
    with app.db() as db:
        for identifier, label, token in [(saved_id, 'saved sync', director.saved_sync_key(saved_id)),
                                         (legacy_id, 'legacy sync', 'hpd_old-random-test-key')]:
            db.execute('INSERT INTO director.access_keys(key_id,token_hash,user_id,login,label) VALUES(%s,%s,%s,%s,%s)',
                       (identifier, app.digest(token), users[0]['user_id'], users[0]['login'], label))
    listing = c.get(route)
    listed = listing.json()['keys']
    assert all('token_hash' not in k and 'access_key' not in k for k in listed)
    assert all(token not in listing.text for token in tokens)
    permanent = next(k for k in listed if k['label'] == 'permanent')
    dated = next(k for k in listed if k['label'] == 'calendar date')
    assert permanent['expires_at'] is None and dated['expires_at'] == expires
    assert permanent['can_reveal'] and dated['can_reveal']
    assert next(k for k in listed if k['key_id'] == saved_id)['can_reveal']
    assert not next(k for k in listed if k['key_id'] == legacy_id)['can_reveal']
    reveal = route + '/' + permanent['key_id'] + '/reveal'
    found = c.post(reveal, json={})
    assert found.json()['access_key'] == tokens[0] and found.headers['cache-control'] == 'no-store'
    assert c.post(route + '/' + saved_id + '/reveal', json={}).json()['access_key'] == director.saved_sync_key(saved_id)
    assert c.post(route + '/' + legacy_id + '/reveal', json={}).status_code == 409
    for token in tokens:
        c.cookies.clear(); c.headers.clear(); c.headers['Authorization'] = 'Bearer ' + token
        assert c.get('/hotpoor/director/api/me').status_code == 200
    login(c, users[1])
    assert c.post(reveal, json={}).status_code == 404
    endpoint = route + '/' + permanent['key_id'] + '/expiration'
    assert c.post(endpoint, json={'expires_at': expires}).status_code == 404
    login(c, users[0])
    assert c.post(endpoint, json={'expires_at': expires}).status_code == 200
    assert c.post(endpoint, json={'expires_at': None}).status_code == 200
    with app.db() as db:
        db.execute('UPDATE director.access_keys SET expires_at=%s WHERE key_id=%s', (app.now()-1, dated['key_id']))
    c.cookies.clear(); c.headers.clear(); c.headers['Authorization'] = 'Bearer ' + tokens[1]
    assert c.get('/hotpoor/director/api/me').status_code == 401
    login(c, users[0])
    assert c.post(route + '/' + permanent['key_id'] + '/revoke', json={}).status_code == 200
    assert c.post(reveal, json={}).status_code == 404
    assert c.post(endpoint, json={'expires_at': None}).status_code == 404
    c.cookies.clear(); c.headers.clear(); c.headers['Authorization'] = 'Bearer ' + tokens[0]
    assert c.get('/hotpoor/director/api/me').status_code == 401


def test_cloud_upload_is_remote_only(gateway):
    c, app, users = gateway
    login(c, users[0])
    response = c.post('/hotpoor/director/api/assets', files={'file': ('test.png', b'\x89PNG\r\n\x1a\n', 'image/png')})
    assert response.status_code == 403 and '云存储' in response.text
    script = c.get('/hotpoor/director/static/app.js').text
    assert "window.directorCloud=true" in script and "option[value=local]" in script
    import director
    directory = director.runtime.apps[users[0]['user_id']]['app'].settings['config']['data_dir']
    assert not (directory / 'media').exists()
    upload_id = uuid.uuid4().hex
    from psycopg.types.json import Jsonb
    with app.db('xialiwei_api' + str(int(upload_id, 16) % 2 + 1)) as db:
        db.execute('INSERT INTO director.entities(block_id,body) VALUES(%s,%s)', (upload_id, Jsonb({'kind':'cloud_upload','owner_id':users[0]['user_id'],'status':'completed','url':'https://cdn.example.com/test.png','name':'test.png','mime':'image/png','size':20})))
    alias = c.post('/hotpoor/director/api/assets/cloud', json={'upload_id': upload_id})
    assert alias.status_code == 200, alias.text
    resource = c.get('/hotpoor/director/api/assets/' + alias.json()['id'], follow_redirects=False)
    assert resource.status_code == 302 and resource.headers['location'] == 'https://cdn.example.com/test.png'
    assert not (directory / 'media').exists()


def test_cloud_generation_result_never_writes_media(tmp_path, monkeypatch):
    import asyncio
    import base64
    from unittest.mock import AsyncMock
    from backend.inference import InferenceManager
    from backend import sync
    raw = b'\x89PNG\r\n\x1a\nfixture'
    upload = AsyncMock(return_value={'url': 'https://cdn.example.com/generated.png', 'sha256': 'a'*64})
    monkeypatch.setattr(sync, 'upload_bytes', upload)
    manager = InferenceManager({'cloud_mode': True, 'data_dir': tmp_path, 'storage_transport': AsyncMock()}, None)
    monkeypatch.setattr(manager, 'update', AsyncMock())
    outputs = asyncio.run(InferenceManager.store_outputs(manager, uuid.uuid4().hex, {'type': 'image'}, [{'b64_json': base64.b64encode(raw).decode()}]))
    assert outputs[0]['remote_url'].startswith('https://cdn.') and 'filename' not in outputs[0]
    assert list(tmp_path.iterdir()) == []
    upload.assert_awaited_once()
    upload.side_effect = ValueError('cloud storage unavailable')
    with pytest.raises(ValueError):
        asyncio.run(InferenceManager.store_outputs(manager, uuid.uuid4().hex, {'type': 'image'}, [{'b64_json': base64.b64encode(raw).decode()}]))
    assert list(tmp_path.iterdir()) == []


def test_canvas_viewport_is_personal_and_does_not_change_shared_history(gateway):
    client, _, (owner, viewer) = gateway
    root = '/hotpoor/director/api'
    initial = {'x': 27, 'y': 39, 'zoom': 0.8}
    owner_view = {'x': -128, 'y': 240, 'zoom': 1.5}
    viewer_view = {'x': 93, 'y': -42, 'zoom': 0.5}
    login(client, owner)
    project = client.post(root + '/projects', json={
        'title': 'Shared canvas', 'canvas': {'viewport': initial, 'cards': []},
    }).json()
    project_id = project['block_id']
    path = root + '/projects/' + project_id
    viewport = path + '/viewport'
    timeline = root + '/sync/projects/' + project_id + '/timeline'
    manage = root + '/collaboration/' + project_id
    assert client.post(manage + '/members', json={'login': viewer['login'], 'role': 'viewer'}).status_code == 200
    link = client.post(manage + '/links', json={'label': 'Public view', 'expires_at': None}).json()
    history = client.get(timeline).json()['events']
    assert client.post(viewport, json=owner_view).status_code == 200

    login(client, viewer)
    shared = client.get(path).json()
    assert shared['permission']['role'] == 'viewer'
    assert shared['body']['canvas']['viewport'] == initial
    assert client.post(viewport, json=viewer_view).status_code == 200
    assert client.get(path).json()['body']['canvas']['viewport'] == viewer_view
    assert client.post(path, json={**shared['body'], 'title': 'Denied'}).status_code == 403

    login(client, owner)
    body = client.get(path).json()['body']
    assert body['canvas']['viewport'] == owner_view
    assert body['revision'] == project['body']['revision']
    assert client.get(timeline).json()['events'] == history
    saved = client.post(path, json={**body, 'title': 'Renamed'})
    assert saved.status_code == 200, saved.text
    assert saved.json()['body']['revision'] == body['revision'] + 1
    events = client.get(timeline).json()['events']
    assert len(events) == len(history) + 1
    edit = next(event for event in events if event['operation'] == 'update')
    assert [change['path'] for change in edit['changes']] == ['/title']

    client.headers.clear()
    client.cookies.clear()
    headers = {'X-Director-Share': link['token']}
    public = client.get(path, headers=headers).json()['body']
    assert public['title'] == 'Renamed' and public['canvas']['viewport'] == initial
    assert client.post(viewport, headers=headers, json=viewer_view).status_code == 403

    login(client, viewer)
    assert client.get(path).json()['body']['canvas']['viewport'] == viewer_view
    login(client, owner)
    assert client.post(manage + '/members/' + viewer['user_id'], json={}).status_code == 200
    login(client, viewer)
    assert client.post(viewport, json=initial).status_code == 404


@pytest.fixture
def presentation_frame():
    # The editing and presentation streams can send their initial frames in either order.
    with ThreadPoolExecutor(max_workers=1) as reader:
        def read(socket):
            frame = reader.submit(socket.receive_json).result(timeout=5)
            if 'revision' in frame:
                frame = reader.submit(socket.receive_json).result(timeout=5)
            return frame
        yield read


def test_presentations_are_live_only_and_end_on_stop_or_disconnect(gateway, presentation_frame):
    client, _, (owner, viewer) = gateway
    root = '/hotpoor/director/api'
    login(client, owner)
    project = client.post(root + '/projects', json={'title': 'Live camera'}).json()
    other = client.post(root + '/projects', json={'title': 'Unrelated project'}).json()['block_id']
    pid = project['block_id']
    path = root + '/live-editing/' + pid + '?presentation=1'
    history = root + '/sync/projects/' + pid + '/timeline'
    events = client.get(history).json()['events']
    members = root + '/collaboration/' + pid + '/members'
    assert client.post(members, json={'login': viewer['login'], 'role': 'viewer'}).status_code == 200
    start = {'type': 'present', 'viewport': {'x': 37, 'y': 91, 'zoom': 0.9}}
    moved = {'x': 311, 'y': -120, 'zoom': 2}
    login(client, viewer)
    with client.websocket_connect(path) as audience:
        initial = presentation_frame(audience)
        assert initial['type'] == 'presentations' and initial['presenters'] == [] and not initial['can_present']
        login(client, owner)
        with client.websocket_connect(path) as speaker:
            ready = presentation_frame(speaker)
            assert ready['can_present'] and ready['self'] != initial['self']
            speaker.send_json(start)
            entry, = presentation_frame(audience)['presenters']
            assert entry['id'] == ready['self'] and entry['viewport'] == start['viewport'] and entry['login']
            speaker.send_json({'type': 'present', 'viewport': moved})
            change = presentation_frame(audience)
            assert change['type'] == 'viewport' and change['id'] == entry['id'] and change['viewport'] == moved
            with client.websocket_connect(path) as late:
                joined = presentation_frame(late)
                assert joined['presenters'] == [dict(entry, viewport=moved)]
                late.send_json(start)
                active = presentation_frame(audience)['presenters']
                assert {p['id'] for p in active} == {entry['id'], joined['self']}
            assert presentation_frame(audience)['presenters'] == joined['presenters']
            with client.websocket_connect(root + '/live-editing/' + other + '?presentation=1') as unrelated:
                assert presentation_frame(unrelated)['presenters'] == []
            speaker.send_json({'type': 'stop'})
            assert presentation_frame(audience)['presenters'] == []
            speaker.send_json(start)
            assert presentation_frame(audience)['presenters'] == [entry]
        assert presentation_frame(audience)['presenters'] == []
    assert client.get(history).json()['events'] == events
    assert client.get(root + '/projects/' + pid).json()['body'] == project['body']
    login(client, viewer)
    assert client.get(root + '/projects/' + pid).json()['body'] == project['body']


def test_presentation_access_and_viewport_validation(gateway, presentation_frame):
    from starlette.websockets import WebSocketDisconnect

    client, _, (owner, viewer) = gateway
    root = '/hotpoor/director/api'
    login(client, owner)
    pid = client.post(root + '/projects', json={'title': 'Presentation permissions'}).json()['block_id']
    path = root + '/live-editing/' + pid + '?presentation=1'
    members = root + '/collaboration/' + pid + '/members'
    assert client.post(members, json={'login': viewer['login'], 'role': 'viewer'}).status_code == 200
    link = client.post(root + '/collaboration/' + pid + '/links', json={'expires_at': None}).json()['token']
    view = {'x': 45, 'y': -50, 'zoom': 1}
    for user, invalid in ((owner, dict(view, zoom=0)), (viewer, view)):
        login(client, user)
        with client.websocket_connect(path) as socket:
            presentation_frame(socket)
            socket.send_json({'type': 'present', 'viewport': invalid})
            with pytest.raises(WebSocketDisconnect) as denied:
                presentation_frame(socket)
            assert denied.value.code == 1008

    login(client, viewer)
    with client.websocket_connect(path) as audience:
        presentation_frame(audience)
        login(client, owner)
        assert client.post(members + '/' + viewer['user_id'], json={}).status_code == 200
        with client.websocket_connect(path) as speaker:
            presentation_frame(speaker)
            speaker.send_json({'type': 'present', 'viewport': view})
            with pytest.raises(WebSocketDisconnect) as revoked:
                presentation_frame(audience)
            assert revoked.value.code == 4404
            client.cookies.clear()
            with client.websocket_connect(path + '&jobs_version=&share=' + link) as public:
                assert presentation_frame(public)['type'] == 'jobs'
                public.send_json({'type': 'present', 'viewport': view})
                with pytest.raises(WebSocketDisconnect) as denied:
                    presentation_frame(public)
                assert denied.value.code == 1008


def test_editing_socket_pushes_project_state_and_checks_member_access(gateway):
    from starlette.websockets import WebSocketDisconnect

    client, _, users = gateway
    owner, viewer = users
    login(client, owner)
    root = '/hotpoor/director/api'
    project = client.post(root + '/projects', json={'title': 'WebSocket collaboration'}).json()
    project_id = project['block_id']
    socket_path = root + '/live-editing/' + project_id
    project_path = root + '/projects/' + project_id
    member_path = root + '/collaboration/' + project_id + '/members'
    connection_id = uuid.uuid4().hex

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(socket_path, headers={'Origin': 'https://other.example'}):
            pass
    login(client, viewer)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(socket_path):
            pass
    login(client, owner)
    assert client.post(member_path, json={'login': viewer['login'], 'role': 'viewer'}).status_code == 200
    login(client, viewer)
    with client.websocket_connect(socket_path) as socket:
        initial = socket.receive_json()
        assert initial['revision'] == project['body']['revision'] and initial['leases'] == {}
        login(client, owner)
        headers = {'X-Director-Client': connection_id}
        lock = client.post(project_path + '/editing', headers=headers,
                           json={'action': 'claim', 'resource': 'timeline:main'})
        assert lock.status_code == 200, lock.text
        assert socket.receive_json()['leases']['timeline:main']['client'] == connection_id
        project['body']['title'] = 'Saved over HTTP'
        saved = client.post(project_path, json=project['body'])
        assert saved.status_code == 200, saved.text
        assert socket.receive_json()['revision'] == saved.json()['body']['revision']
        assert client.post(member_path + '/' + viewer['user_id'], json={}).status_code == 200
        updated = client.post(project_path, json={**saved.json()['body'], 'title': 'Owner only'})
        assert updated.status_code == 200, updated.text
        with pytest.raises(WebSocketDisconnect) as revoked:
            socket.receive_json()
        assert revoked.value.code == 4404


def test_job_socket_projects_deltas_and_catches_up_after_reconnect(gateway):
    from psycopg.types.json import Jsonb
    from starlette.websockets import WebSocketDisconnect
    import director

    client, _, users = gateway
    owner, member = users
    login(client, owner)
    root = '/hotpoor/director/api/'
    pid = client.post(root + 'projects', json={'title': 'Job updates'}).json()['block_id']
    private = client.post(root + 'projects', json={'title': 'Other project'}).json()['block_id']
    collaboration = root + 'collaboration/' + pid
    assert client.post(collaboration + '/members', json={'login': member['login'], 'role': 'viewer'}).status_code == 200
    link = client.post(collaboration + '/links', json={'label': 'Read only', 'expires_at': None}).json()['token']
    path = root + 'live-editing/' + pid + '?jobs_version='
    job = uuid.uuid4().hex

    async def update(status):
        async with director.runtime.entities.connection() as conn:
            await conn.execute('INSERT INTO entities(block_id, body) VALUES (%s,%s) ON CONFLICT (block_id) '
                               'DO UPDATE SET body=EXCLUDED.body', (job, Jsonb({
                                   'kind': 'generation', 'owner_id': owner['user_id'], 'project_id': pid,
                                   'provider': 'service-inference', 'type': 'video', 'status': status,
                                   'outputs': [{'url': '/api/outputs/' + job + '/0'}] if status == 'completed' else [],
                               })), block_id=job)

    login(client, member)
    with client.websocket_connect(path) as websocket:
        assert websocket.receive_json()['revision'] == 1
        initial = websocket.receive_json()
        assert initial['type'] == 'jobs' and initial['history'] == []
        client.portal.call(update, 'running')
        delta = websocket.receive_json()
        assert delta['previous'] == initial['version']
        assert delta['removed'] == []
        assert delta['changed'][0]['body']['status'] == 'running'
    client.portal.call(update, 'completed')
    with client.websocket_connect(path + delta['version']) as websocket:
        assert websocket.receive_json()['revision'] == 1
        restored = websocket.receive_json()
        assert restored['version'] != delta['version']
        item = restored['history'][0]['body']
        assert item['status'] == 'completed'
        assert item['outputs'][0]['url'] == root + 'outputs/' + job + '/0'

    client.cookies.clear()
    with client.websocket_connect(path + '&share=' + link) as websocket:
        assert websocket.receive_json()['type'] == 'jobs'
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(root + 'live-editing/' + private + '?jobs_version=&share=' + link):
            pass


def test_project_membership_roles_links_and_revocation(gateway):
    c, app, users = gateway
    login(c, users[0]); project=c.post('/hotpoor/director/api/projects',json={'title':'共享测试'}).json(); pid=project['block_id']
    route='/hotpoor/director/api/projects/'+pid; manage='/hotpoor/director/api/collaboration/'+pid
    chat_id=uuid.uuid4().hex
    assert c.post(route+'/chats',json={'chat_id':chat_id}).status_code==200
    login(c,users[1]);assert c.get(route).status_code==404
    login(c,users[0])
    def invite(role, generate=False):
        login(c,users[0]);response=c.post(manage+'/members',json={'login':users[1]['login'],'role':role,'can_generate':generate});assert response.status_code==200,response.text;login(c,users[1])
    invite('viewer')
    shared=c.get(route);assert shared.status_code==200,shared.text
    assert shared.json()['permission']['role']=='viewer'
    assert any(p['block_id']==pid for p in c.get('/hotpoor/director/api/projects').json()['projects'])
    body=shared.json()['body'];body['title']='不可写'
    assert c.post(route,json=body).status_code==403
    assert c.post('/hotpoor/director/api/chats/'+chat_id+'/messages',json={'id':uuid.uuid4().hex,'format':'text','content':'禁止','attachments':[]}).status_code==403
    assert c.post(manage+'/members',json={'login':users[0]['login'],'role':'admin'}).status_code==403
    invite('commenter')
    comment=c.post('/hotpoor/director/api/chats/'+chat_id+'/messages',json={'id':uuid.uuid4().hex,'format':'text','content':'成员评论','attachments':[]});assert comment.status_code==200,comment.text
    assert c.post(route,json=body).status_code==403
    invite('editor')
    body=c.get(route).json()['body'];body['title']='成员已编辑'
    updated=c.post(route,json=body);assert updated.status_code==200,updated.text
    assert c.post(route,json=body).status_code==409  # Existing revision conflict protection remains.
    c.headers['X-Director-Project']=pid
    events=c.get('/hotpoor/director/api/sync/projects/'+pid+'/timeline');assert events.status_code==200,events.text
    assert any(e.get('actor',{}).get('user_id')==users[1]['user_id'] for e in events.json()['events'])
    assert c.post(route+'/generate',json={'model':'si:dola-seedream-5-0-pro-260628'}).status_code==403
    login(c,users[0]);private=c.post('/hotpoor/director/api/projects',json={'title':'未分享'}).json()
    login(c,users[1]);assert c.get('/hotpoor/director/api/projects/'+private['block_id']).status_code==404
    from psycopg.types.json import Jsonb
    hidden_asset=uuid.uuid4().hex
    with app.db('xialiwei_api'+str(int(hidden_asset,16)%2+1)) as db:
        db.execute('INSERT INTO director.entities(block_id,body) VALUES(%s,%s)',(hidden_asset,Jsonb({'kind':'asset','owner_id':users[0]['user_id'],'project_id':private['block_id'],'remote_url':'https://cdn.example.com/private.png','mime':'image/png','name':'private.png','size':10})))
    c.headers['X-Director-Project']=pid
    assert c.get('/hotpoor/director/api/assets/'+hidden_asset).status_code==404
    injected=c.get(route).json()['body'];injected['covers']=[hidden_asset]
    assert c.post(route,json=injected).status_code==403
    login(c,users[0]);assert c.post(manage+'/members/'+users[1]['user_id'],json={}).status_code==200
    link=c.post(manage+'/links',json={'label':'审阅','expires_at':None}).json()
    login(c,users[1]);assert c.get(route).status_code==404
    joined=c.post('/hotpoor/director/api/collaboration/join',json={'token':link['token']});assert joined.status_code==200,joined.text
    assert c.get(route).json()['permission']['role']=='viewer'
    login(c,users[0]);assert c.post(manage+'/links/'+link['id'],json={}).status_code==200
    login(c,users[1]);assert c.get(route).status_code==404
    assert c.post('/hotpoor/director/api/collaboration/join',json={'token':link['token']}).status_code==404
    login(c,users[0]); expiring=c.post(manage+'/links',json={'label':'短期分享','expires_at':app.now()+60000}).json()
    login(c,users[1]);assert c.post('/hotpoor/director/api/collaboration/join',json={'token':expiring['token']}).status_code==200
    with app.db() as db:db.execute('UPDATE director.share_links SET expires_at=%s WHERE id=%s',(app.now()-1,expiring['id']))
    assert c.get(route).status_code==404
    assert not any(p['block_id']==pid for p in c.get('/hotpoor/director/api/projects').json()['projects'])


def test_cloud_stage_controls_require_canvas_and_actor_access(gateway):
    from psycopg.types.json import Jsonb

    client, app, (owner, editor) = gateway
    base = '/hotpoor/director/api/'
    login(client, owner)
    project = client.post(base + 'projects', json={'title': '阶段生成的成员边界'}).json()['block_id']
    other = client.post(base + 'projects', json={'title': '另一画布'}).json()['block_id']
    membership = base + 'collaboration/' + project + '/members'
    access = {'login': editor['login'], 'role': 'editor', 'can_generate': True}
    assert client.post(membership, json=access).status_code == 200
    run_id = uuid.uuid4().hex
    run = {'kind': 'canvas_generation_run', 'owner_id': editor['user_id'], 'project_id': project,
           'state': 'ready', 'revision': 1, 'through_stage': 0, 'pause_between_stages': False,
           'stages': [[{'id': 'a', 'request_id': uuid.uuid4().hex, 'model': 'si:fixture',
                        'prompt': '初始提示词', 'references': []}]]}
    with app.db('xialiwei_api' + str(int(run_id, 16) % 2 + 1)) as conn:
        conn.execute('INSERT INTO director.entities(block_id,body) VALUES(%s,%s)', (run_id, Jsonb(run)))
    path = base + 'projects/' + project + '/generation-runs'
    assert client.get(path + '/' + run_id).status_code == 404
    assert client.get(base + 'projects/' + other + '/generation-runs/' + run_id).status_code == 404
    login(client, editor)
    assert client.get(path).json()['runs'][0]['id'] == run_id
    started = client.post(path + '/' + run_id, json={'action': 'resume', 'revision': 1})
    assert started.status_code == 200 and started.json()['state'] == 'running'
    assert client.post(path + '/' + run_id, json={'action': 'pause', 'revision': 1}).status_code == 409
    login(client, owner)
    assert client.post(membership, json={**access, 'can_generate': False}).status_code == 200
    login(client, editor)
    assert client.post(path + '/' + run_id, json={'action': 'pause', 'revision': 2}).status_code == 403


@pytest.mark.parametrize('registration', ['password', 'verification_code'])
def test_pending_editor_invites_activate_only_after_verification(gateway, registration):
    from urllib.parse import parse_qs, urlsplit

    client, app, users = gateway
    prefix = '/hotpoor/director'
    login(client, users[0])
    project = client.post(prefix + '/api/projects', json={'title': '待验证的编辑成员'})
    assert project.status_code == 200, project.text
    project_id = project.json()['block_id']
    project_path = prefix + '/api/projects/' + project_id
    collaboration = prefix + '/api/collaboration/' + project_id
    members_path = collaboration + '/members'
    emails = [f'director-invite-{uuid.uuid4().hex}@example.com' for _ in range(2)]

    assert client.post(members_path, json={'login': 'malformed', 'role': 'editor'}).status_code == 400
    assert client.post(members_path, json={'login': emails[0], 'role': 'viewer', 'can_generate': True}).status_code == 400
    invite = client.post(members_path, json={'login': '  ' + emails[0].upper() + '  ', 'role': 'viewer'})
    assert invite.status_code == 200, invite.text
    assert invite.json()['pending'] is True
    invitation_id = invite.json()['invitation_id']
    edit = client.post(members_path, json={'login': emails[0], 'role': 'editor', 'can_generate': True})
    assert edit.json()['invitation_id'] == invitation_id
    revoked = client.post(members_path, json={'login': emails[1], 'role': 'editor'}).json()['invitation_id']
    assert client.post(collaboration + '/invitations/' + revoked, json={}).status_code == 200
    listing = client.get(members_path).json()
    assert listing['members'] == []
    assert [(i['id'], i['login'], i['role'], i['can_generate']) for i in listing['invitations']] == [
        (invitation_id, 'email:' + emails[0], 'editor', True),
    ]
    team_path = prefix + '/api/team'
    team_invite = client.post(team_path + '/members', json={'login': emails[0]})
    assert team_invite.status_code == 200 and team_invite.json()['pending'] is True

    login(client, users[1])
    assert client.get(project_path).status_code == 404
    client.cookies.clear()
    deep_link = prefix + '?project=' + project_id
    landing = client.get(deep_link, follow_redirects=False)
    assert landing.status_code == 303
    assert parse_qs(urlsplit(landing.headers['location']).query)['next'] == [deep_link]

    def register(address):
        challenge = uuid.uuid4().hex
        code = '123456'
        purpose = 'register' if registration == 'password' else 'login'
        with app.db() as conn:
            assert conn.execute('SELECT 1 FROM index_login WHERE login=%s', ('email:' + address,)).fetchone() is None
            conn.execute('INSERT INTO email_challenges(challenge_id,login,code_hash,expires_at,purpose) VALUES(%s,%s,%s,%s,%s)',
                         (challenge, 'email:' + address, app.digest(challenge + ':' + code), app.now() + 60000, purpose))
        response = client.post('/v1/auth/password/register', json={
            'email': address, 'password': 'verified-test-password', 'challenge_id': challenge, 'code': code,
        }) if registration == 'password' else client.post('/v1/auth/email/verify', json={'challenge_id': challenge, 'code': code})
        assert response.status_code in (200, 201), response.text
        user = response.json()
        if registration == 'verification_code':
            login(client, {'token': user['access_token']})
        return user['user_id']

    register(emails[1])
    assert client.get(project_path).status_code == 404
    assert client.get(team_path).json()['teams'] == []
    invited_user = register(emails[0])
    assert client.get(team_path).json()['teams'] == [{'owner_id': users[0]['user_id'], 'login': users[0]['login']}]
    assert client.get(deep_link, follow_redirects=False).status_code == 200
    canvas = client.get(project_path).json()
    assert canvas['permission'] == {'role': 'editor', 'can_generate': True}
    assert any(p['block_id'] == project_id for p in client.get(prefix + '/api/projects').json()['projects'])
    canvas['body']['title'] = '新注册成员已编辑'
    assert client.post(project_path, json=canvas['body']).status_code == 200

    login(client, users[0])
    listing = client.get(members_path).json()
    assert listing['invitations'] == []
    assert [m['user_id'] for m in listing['members']] == [invited_user]
    # A revoke issued from a stale list still removes the just-activated invitation.
    assert client.post(collaboration + '/invitations/' + invitation_id, json={}).status_code == 200
    assert client.get(members_path).json()['members'] == []


def test_team_resources_use_owner_credentials_without_granting_project_access(gateway, monkeypatch):
    from unittest.mock import AsyncMock, Mock
    import director
    from backend import cloud_storage, inference, management

    client, _, (owner, member) = gateway
    base = '/hotpoor/director/api/'
    model_id = 'si:dreamina-seedance-2-0-260128-max'
    remote_model = inference.BY_ID[model_id]['remote_model']
    card_id = uuid.uuid4().hex
    login(client, owner)
    private_id = client.post(base + 'projects', json={'title': '团队主账号的私有项目'}).json()['block_id']
    owner_settings = director.runtime.apps[owner['user_id']]['app'].settings
    owner_config = owner_settings['config']
    inference.save_keys(owner_config, {'active_key_id': 'team-application', 'keys': [
        {'id': 'team-application', 'name': '团队应用 AK', 'api_key': 'fixture-team-application-secret',
         'models': [{'id': remote_model, 'type': 'video'}, {'id': 'gpt-6-astra', 'type': 'llm'}]},
    ]})
    management.save_keys(owner_config, {'active_key_id': 'team-management', 'keys': [
        {'id': 'team-management', 'name': '团队管理 AK', 'api_key': 'fixture-team-management-secret', 'organization_id': 'team-org'},
    ]}, management.FILE)
    profile = cloud_storage.normalize({'provider': 'qiniu', 'bucket_name': 'team-bucket', 'region': 'z0',
        'domain': 'https://cdn.example.com', 'access_mode': 'private', 'access_key_id': 'fixture-team-storage',
        'access_key_secret': 'fixture-team-storage-secret', 'name': '团队云存储'})
    cloud_storage.save(owner_config, {'active_profile_id': 'team-storage', 'profiles': {'team-storage': profile}})

    login(client, member)
    project = client.post(base + 'projects', json={'title': '成员的私有项目', 'canvas': {'viewport': {'x': 0, 'y': 0, 'zoom': 1},
        'cards': [{'id': card_id, 'type': 'video', 'mode': 'text', 'x': 0, 'y': 0, 'w': 500, 'h': 600}]}})
    assert project.status_code == 200, project.text
    project_id = project.json()['block_id']
    route = base + 'projects/' + project_id
    headers = {'X-Director-Team': owner['user_id']}
    assert client.get(route + '/models', headers=headers).status_code == 403

    login(client, owner)
    added = client.post(base + 'team/members', json={'login': member['login']})
    assert added.status_code == 200 and added.json()['pending'] is False, added.text
    membership_id = added.json()['id']
    login(client, member)
    assert client.get(base + 'team').json()['teams'] == [{'owner_id': owner['user_id'], 'login': owner['login']}]
    assert client.get(base + 'projects/' + private_id, headers=headers).status_code == 404
    assert client.get(route + '/models', headers=headers).json()['inference_credentials']['keys'][0]['id'] == 'team-application'
    assert client.get(base + 'dialogue/models', headers=headers).json()['keys'][0]['id'] == 'team-application'
    assert 'team-application' not in client.get(base + 'settings/service-inference', headers=headers).text
    assert client.post(base + 'settings/service-inference', headers=headers,
                       json={'action': 'reveal', 'id': 'team-application'}).status_code == 404
    assert client.post(base + 'settings/service-inference/management', headers=headers,
                       json={'action': 'reveal', 'id': 'team-management'}).status_code == 404

    report_api = AsyncMock(side_effect=[{'totalCostUsd': '1.50'}, {'breakdown': []}, {'rows': []}])
    monkeypatch.setattr(management, 'api', report_api)
    report = client.get(route + '/resources/report?period=7d', headers=headers)
    assert report.status_code == 200 and report.json()['total_cost_usd'] == '1.50', report.text
    assert {call.args[0] for call in report_api.await_args_list} == {'fixture-team-management-secret'}
    assert 'secret' not in report.text

    sign = Mock(return_value={'token': 'short-lived-upload'})
    monkeypatch.setattr(cloud_storage, 'sign_upload', sign)
    grant = client.post(base + 'storage/uploads', headers=headers, json={
        'name': '素材.png', 'mime': 'image/png', 'size': 10, 'md5': '3'*32, 'project_id': project_id,
    })
    assert grant.status_code == 200 and 'secret' not in grant.text, grant.text
    assert sign.call_args.args[0]['bucket_name'] == 'team-bucket'
    assert project_id in sign.call_args.args[1]

    launch = Mock()
    monkeypatch.setattr(owner_settings['inference_manager'], 'launch', launch)
    payload = {'request_id': uuid.uuid4().hex, 'card_id': card_id, 'model': model_id, 'mode': 'text', 'prompt': '团队生成'}
    generated = client.post(route + '/generate', headers=headers, json=payload)
    assert generated.status_code == 200 and 'secret' not in generated.text, generated.text
    job = generated.json()['body']
    assert job['owner_id'] == job['created_by']['user_id'] == member['user_id']
    assert job['credential_owner'] == job['storage_owner'] == owner['user_id']
    assert job['credential_id'] == 'team-application' and job['storage_profile_id'] == 'team-storage'
    launch.assert_called_once()

    login(client, owner)
    assert client.post(base + 'team/members/' + membership_id, json={}).status_code == 200
    login(client, member)
    assert client.get(base + 'team').json()['teams'] == []
    assert client.get(route + '/models', headers=headers).status_code == 403
    assert client.post(route + '/generate', headers=headers, json={**payload, 'request_id': uuid.uuid4().hex}).status_code == 403
    assert client.get(route).status_code == 200


def test_team_invitation_email_delivery_retries_without_duplicate_mail(gateway, monkeypatch):
    from unittest.mock import Mock
    from urllib.parse import parse_qs, urlsplit

    client, app, (owner, existing_member) = gateway
    team = '/hotpoor/director/api/team'
    email = f'director-mail-{uuid.uuid4().hex}@example.com'
    delivery = Mock(side_effect=[OSError('temporary SMTP failure'), None])
    monkeypatch.setenv('SMTP_FROM', 'Director <accounts@example.com>')
    monkeypatch.setattr(app, 'send_mail', delivery)
    login(client, owner)
    invite = client.post(team + '/members', json={'login': email})
    assert invite.status_code == 200, invite.text
    assert invite.json()['pending'] is True and invite.json()['email_status'] == 'failed'
    member_id = invite.json()['id']
    assert next(member for member in client.get(team).json()['members'] if member['id'] == member_id)['email_status'] == 'failed'

    resend = client.post(team + '/members/' + member_id + '/resend', json={})
    assert resend.status_code == 200 and resend.json()['email_status'] == 'sent'
    message = delivery.call_args.args[0]
    assert str(message['To']) == email
    body = message.get_body(preferencelist=('plain',)).get_content()
    assert owner['login'][6:] in body and '验证完成后，团队共享权限会自动生效' in body
    url = 'https://api.xialiwei.com/hotpoor/director?team=' + owner['user_id']
    assert url in body and url in message.get_body(preferencelist=('html',)).get_content()
    assert client.post(team + '/members', json={'login': email}).json()['email_status'] == 'sent'
    assert client.post(team + '/members/' + member_id + '/resend', json={}).json()['email_status'] == 'sent'
    assert client.post(team + '/members', json={'login': existing_member['login']}).json()['email_status'] == 'not_required'
    assert delivery.call_count == 2
    login(client, existing_member)
    assert client.post(team + '/members/' + member_id + '/resend', json={}).status_code == 404
    client.cookies.clear()
    landing = client.get(url, follow_redirects=False)
    assert landing.status_code == 303
    assert parse_qs(urlsplit(landing.headers['location']).query)['next'] == ['/hotpoor/director?team=' + owner['user_id']]


def test_editor_generation_uses_only_own_credentials(gateway,monkeypatch):
    from unittest.mock import AsyncMock, Mock
    import director
    from backend import inference,cloud_storage
    c,app,users=gateway;model='si:dola-seedream-5-0-pro-260628';card_id=uuid.uuid4().hex
    login(c,users[0]);p=c.post('/hotpoor/director/api/projects',json={'title':'独立 AK','canvas':{'viewport':{'x':0,'y':0,'zoom':1},'cards':[{'id':card_id,'type':'image','mode':'text','x':0,'y':0,'w':500,'h':600}]}}).json();pid=p['block_id']
    route='/hotpoor/director/api/projects/'+pid
    assert c.post('/hotpoor/director/api/collaboration/'+pid+'/members',json={'login':users[1]['login'],'role':'editor','can_generate':True}).status_code==200
    login(c,users[1]);c.get(route)
    owner=director.runtime.apps[users[0]['user_id']]['app'].settings
    editor=director.runtime.apps[users[1]['user_id']]['app'].settings
    local_queue = AsyncMock()
    local_queue.__aenter__.side_effect = AssertionError('Cloud generation must not wait for the local queue')
    monkeypatch.setitem(owner, 'comfy_lock', local_queue)
    monkeypatch.setitem(editor, 'comfy_lock', local_queue)
    def keys(config,name):
        inference.save_keys(config,{'active_key_id':name,'keys':[{'id':name,'name':name,'api_key':name+'-secret','models':[{'id':inference.BY_ID[model]['remote_model'],'type':'image'}]}]})
    keys(owner['config'],'owner-key')
    monkeypatch.setattr(cloud_storage,'load',lambda config:{'active_profile_id':'storage','profiles':{'storage':{'domain':'https://cdn.example.com'}}})
    payload={'request_id':uuid.uuid4().hex,'card_id':card_id,'model':model,'mode':'text','prompt':'使用自己的凭据'}
    missing=c.post(route+'/generate',json=payload);assert missing.status_code==400 and 'API Key' in missing.text
    keys(editor['config'],'editor-key')
    settings=c.get('/hotpoor/director/api/settings/service-inference');assert 'editor-key' in settings.text and 'owner-key' not in settings.text
    launch=Mock();monkeypatch.setattr(editor['inference_manager'],'launch',launch)
    keys_path = '/hotpoor/director/auth/keys'
    sync_key = c.post(keys_path, json={'name':'Sync key','expires_at':None}).json()
    generation_key = c.post(keys_path, json={'name':'Generation key','scope':'generation','expires_at':None}).json()
    assert sync_key['scope']=='sync' and generation_key['scope']=='generation'
    listed = {key['label']:key for key in c.get(keys_path).json()['keys']}
    assert listed['Sync key']['scope']=='sync' and listed['Generation key']['scope']=='generation'
    reveal_path = keys_path + '/' + listed['Generation key']['key_id'] + '/reveal'
    assert c.post(reveal_path, json={}).json()['access_key']==generation_key['access_key']
    c.cookies.clear(); c.headers.clear(); c.headers['Authorization']='Bearer '+sync_key['access_key']
    denied = c.post(route+'/generate',json=payload)
    assert denied.status_code==403 and '同步 + 生成 API' in denied.text
    c.headers['Authorization']='Bearer '+generation_key['access_key']
    assert c.get('/hotpoor/director/api/sync/catalog').status_code==200
    assert c.post('/hotpoor/director/api/settings/service-inference',json={}).status_code==403

    members_path = '/hotpoor/director/api/collaboration/'+pid+'/members'
    for can_generate in (False, True):
        login(c,users[0])
        assert c.post(members_path,json={'login':users[1]['login'],'role':'editor','can_generate':can_generate}).status_code==200
        c.cookies.clear(); c.headers.clear(); c.headers['Authorization']='Bearer '+generation_key['access_key']
        if not can_generate:
            assert c.post(route+'/generate',json=payload).status_code==403
    launch.assert_not_called()
    generated=c.post(route+'/generate',json=payload);assert generated.status_code==200,generated.text
    body=generated.json()['body'];assert body['credential_id']=='editor-key' and body['credential_owner']==users[1]['user_id']
    assert body['owner_id']==users[0]['user_id'] and body['created_by']['user_id']==users[1]['user_id']
    launch.assert_called_once();assert 'secret' not in generated.text
    local_queue.__aenter__.assert_not_called()
    with app.db('xialiwei_api'+str(int(payload['request_id'],16)%2+1)) as db:
        db.execute("UPDATE director.entities SET body=body || %s WHERE block_id=%s",(json.dumps({'status':'failed'}),payload['request_id']))


def test_canvas_resources_are_available_to_editors_without_sharing_secrets(gateway, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from psycopg.types.json import Jsonb
    import director
    from backend import cloud_storage, inference, management

    client, app, (owner, editor) = gateway
    base = '/hotpoor/director/api/'
    model_id = 'si:dreamina-seedance-2-0-260128-max'
    card_id = uuid.uuid4().hex
    login(client, owner)
    project = client.post(base + 'projects', json={'title': '画布共享资源', 'canvas': {'viewport': {'x': 0, 'y': 0, 'zoom': 1},
        'cards': [{'id': card_id, 'type': 'video', 'mode': 'text', 'x': 0, 'y': 0, 'w': 500, 'h': 600}]}})
    assert project.status_code == 200, project.text
    pid = project.json()['block_id']
    route = base + 'projects/' + pid
    resources = route + '/resources'
    membership = base + 'collaboration/' + pid + '/members'
    login(client, editor)
    assert client.get(base + 'projects').status_code == 200
    login(client, owner)
    owner_runtime = director.runtime.apps[owner['user_id']]['app'].settings
    editor_runtime = director.runtime.apps[editor['user_id']]['app'].settings
    owner_config = owner_runtime['config']
    editor_config = editor_runtime['config']

    def generation_keys(config, ids):
        inference.save_keys(config, {'active_key_id': ids[0], 'keys': [
            {'id': key, 'name': key, 'api_key': key + '-secret', 'models': [
                {'id': inference.BY_ID[model_id]['remote_model'], 'type': 'video'}]} for key in ids]})

    generation_keys(owner_config, ['private-owner', 'canvas-generation'])
    generation_keys(editor_config, ['private-editor'])
    management.save_keys(owner_config, {'active_key_id': 'private-management', 'keys': [
        {'id': key, 'name': key, 'organization_id': 'org-' + key, 'api_key': 'sk-mgmt-v1-' + key + '-secret'}
        for key in ('private-management', 'canvas-management')]}, management.FILE)
    storage = cloud_storage.normalize({'provider': 'qiniu', 'bucket_name': 'canvas-test', 'region': 'z0',
        'domain': 'https://cdn.example.com', 'access_mode': 'private', 'access_key_id': 'canvas-access',
        'access_key_secret': 'canvas-storage-secret', 'name': '画布 Bucket'})
    cloud_storage.save(owner_config, {'active_profile_id': None, 'profiles': {'canvas-bucket': storage}})
    cloud_storage.save(editor_config, {'active_profile_id': None, 'profiles': {}})
    bindings = {'generation_key_ids': ['canvas-generation'], 'management_key_id': 'canvas-management', 'storage_profile_id': 'canvas-bucket'}
    saved = client.post(resources, json=bindings)
    assert saved.status_code == 200, saved.text
    assert saved.json()['bindings'] == bindings and '-secret' not in saved.text
    other = client.post(base + 'projects', json={'title': '另一个画布'}).json()['block_id']
    assert client.post(base + 'collaboration/' + other + '/members',
                       json={'login': editor['login'], 'role': 'editor'}).status_code == 200

    def invite(role, generate=False):
        login(client, owner)
        assert client.post(membership, json={'login': editor['login'], 'role': role, 'can_generate': generate}).status_code == 200
        login(client, editor)
        client.headers['X-Director-Project'] = pid

    invite('editor')
    assert client.get(resources).status_code == 403
    assert client.post(resources, json={}).status_code == 403
    models = client.get(route + '/models')
    assert models.status_code == 200, models.text
    assert [key['id'] for key in models.json()['inference_credentials']['keys']] == ['canvas-generation']
    assert 'secret' not in models.text
    personal = client.get(base + 'settings/service-inference')
    assert 'private-editor' in personal.text and 'canvas-generation' not in personal.text
    other_models = client.get(base + 'projects/' + other + '/models').json()
    assert [key['id'] for key in other_models['inference_credentials']['keys']] == ['private-editor']
    assert client.get(base + 'projects/' + other + '/resources/report').status_code == 400
    payload = {'request_id': uuid.uuid4().hex, 'card_id': card_id, 'model': model_id, 'mode': 'text', 'prompt': '画布任务'}
    assert client.post(route + '/generate', json=payload).status_code == 403

    report_api = AsyncMock(side_effect=[{'totalCostUsd': '1.50'}, {'breakdown': []}, {'rows': []}])
    monkeypatch.setattr(management, 'api', report_api)
    report = client.get(resources + '/report?period=7d')
    assert report.status_code == 200, report.text
    assert report.json()['total_cost_usd'] == '1.50'
    assert {call.args[0] for call in report_api.await_args_list} == {'sk-mgmt-v1-canvas-management-secret'}
    assert 'secret' not in report.text and 'private-management' not in report.text

    invite('editor', True)
    launch = Mock()
    monkeypatch.setattr(owner_runtime['inference_manager'], 'launch', launch)
    assert client.post(route + '/generate', json={**payload, 'credential_id': 'private-owner'}).status_code == 400
    result = client.post(route + '/generate', json=payload)
    assert result.status_code == 200, result.text
    job = result.json()['body']
    assert job['credential_id'] == 'canvas-generation' and job['credential_owner'] == owner['user_id']
    assert job['storage_profile_id'] == 'canvas-bucket' and job['storage_owner'] == owner['user_id']
    assert job['created_by']['user_id'] == editor['user_id']
    assert 'secret' not in result.text
    launch.assert_called_once()

    sign = Mock(return_value={'method': 'POST', 'url': 'https://upload.qiniup.com'})
    verify = Mock()
    read = Mock(return_value='https://cdn.example.com/signed.png')
    monkeypatch.setattr(cloud_storage, 'sign_upload', sign)
    monkeypatch.setattr(cloud_storage, 'verify_object', verify)
    monkeypatch.setattr(cloud_storage, 'sign_read', read)
    upload = client.post(base + 'storage/uploads', json={'name': 'canvas.png', 'size': 10, 'mime': 'image/png', 'md5': uuid.uuid4().hex})
    assert upload.status_code == 200, upload.text
    upload_route = base + 'storage/uploads/' + upload.json()['upload_id']
    confirm = client.post(upload_route + '/confirm', json={})
    assert confirm.status_code == 200, confirm.text
    private_read = client.get(upload_route + '/read', follow_redirects=False)
    assert private_read.status_code == 302, private_read.text
    assert all(mock.call_args.args[0]['access_key_secret'] == 'canvas-storage-secret' for mock in (sign, verify, read))

    job_id = payload['request_id']
    qiniu = Mock()
    qiniu.stat.return_value = ({'fsize': 10}, SimpleNamespace(status_code=200))
    qiniu_manager = Mock(return_value=qiniu)
    monkeypatch.setattr(cloud_storage, 'qiniu_manager', qiniu_manager)
    archived = client.portal.call(owner_runtime['inference_manager'].store_outputs, job_id, job, ['https://results.example.com/video.mp4'])
    assert qiniu_manager.call_args.args[0]['access_key_secret'] == 'canvas-storage-secret'
    assert client.get(base.removesuffix('api/') + archived[0]['remote_url'].lstrip('/'), follow_redirects=False).status_code == 302
    with app.db('xialiwei_api' + str(int(job_id, 16) % 2 + 1)) as db:
        db.execute('UPDATE director.entities SET body=body || %s WHERE block_id=%s',
                   (Jsonb({'status': 'completed', 'remote_task_id': 'canvas-video-task'}), job_id))
    provider = AsyncMock(return_value={})
    monkeypatch.setattr(inference, 'api', provider)
    cost_route = base + 'generations/' + job_id + '/cost'
    assert client.post(cost_route, json={}).status_code == 200
    assert provider.await_args.args[0] == 'canvas-generation-secret'
    login(client, owner)
    assert client.post(cost_route, json={}).status_code == 200

    invite('viewer')
    assert not client.get(route + '/models').json()['inference_credentials']['keys']
    assert client.get(resources + '/report', headers={'X-Director-Project-Role': 'owner'}).status_code == 403
    assert client.post(cost_route, json={}).status_code == 403
    assert client.post(base + 'storage/uploads', json={}).status_code == 403
    login(client, owner)
    assert client.post(membership + '/' + editor['user_id'], json={}).status_code == 200
    login(client, editor)
    assert client.get(route + '/models').status_code == 404
    assert client.get(resources + '/report').status_code == 404


def test_anonymous_public_share_read_only_and_resource_scope(gateway):
    c,app,users=gateway
    login(c,users[0]);project=c.post('/hotpoor/director/api/projects',json={'title':'公开观看'}).json();pid=project['block_id'];base='/hotpoor/director/api/'
    private=c.post(base+'projects',json={'title':'私有项目'}).json()
    chat=uuid.uuid4().hex;c.post(base+'projects/'+pid+'/chats',json={'chat_id':chat})
    link=c.post(base+'collaboration/'+pid+'/links',json={'label':'公开链接','expires_at':None}).json()
    from psycopg.types.json import Jsonb
    media=uuid.uuid4().hex;foreign=uuid.uuid4().hex
    for aid,project_id in [(media,pid),(foreign,private['block_id'])]:
        with app.db('xialiwei_api'+str(int(aid,16)%2+1)) as db:
            db.execute('INSERT INTO director.entities(block_id,body) VALUES(%s,%s)',(aid,Jsonb({'kind':'asset','owner_id':users[0]['user_id'],'project_id':project_id,'remote_url':'https://cdn.example.com/view.png','mime':'image/png','name':'view.png','size':10})))
    c.headers.clear();c.cookies.clear();headers={'X-Director-Share':link['token']}
    page=c.get('/hotpoor/director',params={'share':link['token']});assert page.status_code==200 and 'public-share.js' in page.text
    assert c.get(base+'me',headers=headers).json()['public']
    view=c.get(base+'projects/'+pid,headers=headers);assert view.status_code==200 and view.json()['permission']['role']=='viewer'
    assert c.get(base+'projects/'+pid+'/history',headers=headers).status_code==200
    assert c.get(base+'chats/'+chat+'/messages',headers=headers).status_code==200
    assert c.get(base+'projects/'+private['block_id'],headers=headers).status_code==404
    assert c.get(base+'assets/'+media,params={'share':link['token']},follow_redirects=False).status_code==302
    assert c.get(base+'assets/'+foreign,params={'share':link['token']},follow_redirects=False).status_code==404
    assert c.get(base+'assets/'+media).status_code==401
    for path in ['settings/service-inference','sync/projects/'+pid+'/timeline','storage/uploads']:
        assert c.get(base+path,headers=headers).status_code==403
    assert c.post(base+'chats/'+chat+'/messages',headers=headers,json={'content':'禁止'}).status_code==403
    assert c.post(base+'projects/'+pid,headers=headers,json={}).status_code==403
    login(c,users[0]);c.post(base+'collaboration/'+pid+'/links/'+link['id'],json={})
    c.headers.clear();c.cookies.clear();assert c.get(base+'projects/'+pid,headers=headers).status_code==404
