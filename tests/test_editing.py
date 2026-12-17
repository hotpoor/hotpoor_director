import copy
import uuid
from test_sync import client_for
from test_integration import service


def test_exclusive_card_and_timeline_leases_and_save_guard(service):
    with client_for(service) as a, client_for(service) as b:
        a.headers['X-Director-Client'] = uuid.uuid4().hex
        b.headers['X-Director-Client'] = uuid.uuid4().hex
        card = {'id': uuid.uuid4().hex, 'type': 'image', 'mode': 'text', 'x': 0, 'y': 0, 'w': 500, 'h': 600, 'drafts': {}}
        p = a.post('/api/projects', json={'title': 'Live editing', 'canvas': {'viewport': {'x': 0, 'y': 0, 'zoom': 1}, 'cards': [card]}}).json()
        url = '/api/projects/' + p['block_id']; lock = url + '/editing'; key = 'card:' + card['id']
        response = a.post(lock, json={'action': 'claim', 'resource': key})
        assert response.status_code == 200, response.text
        assert response.json()['leases'][key]['login'] == 'director'
        assert b.post(lock, json={'action': 'claim', 'resource': key}).status_code == 423
        assert b.get(lock).json()['leases'][key]['client'] == a.headers['X-Director-Client']
        changed = copy.deepcopy(p['body']); changed['canvas']['cards'][0]['title'] = 'Locked edit'
        assert b.post(url, json=changed).status_code == 423
        assert a.post(url, json=changed).status_code == 200
        assert b.post(lock, json={'action': 'release', 'resource': key}).status_code == 200
        assert key in b.get(lock).json()['leases']  # A different tab cannot release it.
        assert a.post(lock, json={'action': 'release', 'resource': key}).status_code == 200
        assert b.post(lock, json={'action': 'claim', 'resource': key}).status_code == 200
        assert a.post(lock, json={'action': 'claim', 'resource': 'timeline:main'}).status_code == 200
        body = b.get(url).json()['body']; body['canvas']['timeline'] = {'version': 1, 'start': 1, 'zoom': 60, 'snap': True, 'clips': [], 'subtitles': []}
        assert b.post(url, json=body).status_code == 423
        assert a.post(lock, json={'action': 'claim', 'resource': 'card:' + uuid.uuid4().hex}).status_code == 400
        assert a.get('/api/projects/' + uuid.uuid4().hex + '/editing').status_code == 404


def test_personal_viewport_overwrites_one_row_without_audit_or_sync(service):
    import psycopg
    from backend.config import DATABASES, connection_kwargs
    from backend.entities import shard_index

    with client_for(service) as client:
        card = {'id': uuid.uuid4().hex, 'type': 'image', 'mode': 'text', 'x': 0, 'y': 0, 'w': 500, 'h': 600}
        initial = {'x': 10, 'y': 30, 'zoom': 1}
        project = client.post('/api/projects', json={'title': 'Camera', 'canvas': {
            'viewport': initial, 'cards': [card]}}).json()
        pid = project['block_id']
        url = '/api/projects/' + pid
        timeline = '/api/sync/projects/' + pid + '/timeline'
        head = '/api/sync/head/' + pid
        original = client.get(head).json()['head']
        events = client.get(timeline).json()['events']
        for x in range(10):
            view = {'x': x, 'y': -21, 'zoom': 1.2}
            assert client.post(url + '/viewport', json=view).status_code == 200
        for bad in ({}, dict(view, x=True), dict(view, zoom=0), dict(view, y=1e10),
                    dict(view, owner_id=uuid.uuid4().hex), dict(view, cards=[])):
            assert client.post(url + '/viewport', json=bad).status_code == 400
        assert client.post('/api/projects/' + uuid.uuid4().hex + '/viewport', json=view).status_code == 404
        assert client.get(url).json()['body']['canvas']['viewport'] == view

        # An older client saves the whole project, even for a pan.
        final = dict(view, x=88)
        project['body']['canvas']['viewport'] = final
        assert client.post(url, json=project['body']).json() == project
        assert client.get(url).json() == project
        assert client.get(head).json()['head'] == original
        assert client.get(timeline).json()['events'] == events
        with psycopg.connect(**connection_kwargs(service[0], DATABASES[1 + shard_index(pid)])) as conn:
            views = conn.execute("SELECT body->'viewport' FROM entities WHERE body->>'kind'='project_viewport' "
                                 "AND body->>'project_id'=%s", (pid,)).fetchall()
            assert views == [(final,)]

        # New clients omit the view when saving content, even during an active gesture.
        body = project['body']
        del body['canvas']['viewport']
        body['canvas']['cards'][0]['x'] = 100
        result = client.post(url, json=body).json()['body']
        assert result['canvas']['viewport'] == final
        assert result['revision'] == body['revision'] + 1
        updated = client.get(timeline).json()['events']
        assert len(updated) == len(events) + 1
        assert [c['path'] for c in updated[0]['changes']] == ['/canvas/cards/' + card['id'] + '/x']
        assert client.get(head).json()['head']['snapshot']['records'][pid]['canvas']['viewport'] == initial
