"""Database-backed per-project editing leases, shared across workers and clients."""
import asyncio
from contextlib import aclosing
import logging
import time
import uuid
import re
import tornado.web
import tornado.websocket
from psycopg.types.json import Jsonb

TTL = 15
logger = logging.getLogger(__name__)

def presence_id(project_id):
    return uuid.uuid5(uuid.NAMESPACE_URL, 'director:editing:' + project_id).hex

async def read_presence(conn, project_id):
    identifier = presence_id(project_id)
    row = await (await conn.execute('SELECT body FROM entities WHERE block_id=%s FOR UPDATE', (identifier,), block_id=identifier)).fetchone()
    return row['body'] if row else {}


def active_leases(presence):
    now = time.time()
    return {key: lease for key, lease in presence.get('leases', {}).items() if lease['expires'] > now}

def resources(body):
    canvas = body.get('canvas', {})
    result = {'card:' + c['id']: c for c in canvas.get('cards', [])}
    result['timeline:main'] = canvas.get('timeline')
    result.update({'timeline:' + t['id']: t for t in canvas.get('timelines', [])})
    return result

async def check_locks(conn, handler, project_id, before, after):
    leases = active_leases(await read_presence(conn, project_id))
    old, new = resources(before), resources(after)
    for key in old.keys() | new.keys():
        lease = leases.get(key)
        if old.get(key) != new.get(key) and lease and (lease['user_id'] != handler.user['user_id'] or lease['client'] != handler.request.headers.get('X-Director-Client')):
            raise tornado.web.HTTPError(423, reason=lease['login'] + ' 正在编辑，请稍后再试')

# Imported after PrivateHandler is defined, from workspace_routes.
def handler_class():
    from backend.workspace import PrivateHandler, owned
    class EditingHandler(PrivateHandler):
        async def get(self, project_id):
            self.finish(await self.projects.editing.snapshot(project_id, self.owner))

        async def post(self, project_id):
            project = await owned(self.projects, project_id, self.owner, 'project')
            data = self.data()
            client = self.request.headers.get('X-Director-Client', '')
            key, action = data.get('resource'), data.get('action')
            if not re.fullmatch('[0-9a-f]{32}', client) or action not in ('claim', 'release') or not isinstance(key, str) or not re.fullmatch(r'(?:card:[0-9a-f]{32}|timeline:(?:main|[0-9a-f]{32}))', key) or (action == 'claim' and key not in resources(project['body'])):
                raise tornado.web.HTTPError(400, reason='编辑锁参数不正确')
            async with self.projects.connection() as conn:
                presence = await read_presence(conn, project_id)
                leases = active_leases(presence)
                lease_revision = presence.get('lease_revision', 0)
                lease = leases.get(key)
                mine = lease and lease['client'] == client and lease['user_id'] == self.user['user_id']
                if action == 'claim':
                    if lease and not mine:
                        self.set_status(423)
                        self.finish({'error': lease['login'] + ' 正在编辑', 'leases': leases, 'lease_revision': lease_revision})
                        return
                    leases[key] = {'client': client, 'user_id': self.user['user_id'], 'login': self.user['login'], 'expires': time.time() + TTL}
                elif mine:
                    del leases[key]
                if leases != presence.get('leases', {}):
                    identifier = presence_id(project_id)
                    lease_revision += 1
                    body = {'kind': 'edit_presence', 'owner_id': self.owner, 'project_id': project_id,
                            'leases': leases, 'lease_revision': lease_revision}
                    await conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s) ON CONFLICT (block_id) DO UPDATE SET body=EXCLUDED.body', (identifier, Jsonb(body)), block_id=identifier)
            self.finish({'leases': leases, 'lease_revision': lease_revision, 'ttl': TTL,
                         'revision': project['body'].get('revision', 1)})
    return EditingHandler


def socket_class():
    from backend.server import BaseHandler

    class EditingSocket(tornado.websocket.WebSocketHandler, BaseHandler):
        task = None
        presentation = None

        async def prepare(self):
            super().prepare()
            user = await self.session_user()
            if not user or self.settings.get('cloud_user'):
                raise tornado.web.HTTPError(401)
            self.owner = user['user_id']
            self.login = user['login']
            self.events = self.settings['entities'].editing
            await self.events.snapshot(self.path_args[0], self.owner)

        def open(self, project_id):
            if self.get_query_argument('presentation', None) == '1':
                self.presentation = self.events.presentation(project_id, self.login, True, self.check_session)
            self.task = asyncio.create_task(self.send_states(project_id))

        async def check_session(self):
            user = await self.session_user()
            if not user or user['user_id'] != self.owner:
                raise tornado.web.HTTPError(401)
            return True

        async def send_states(self, project_id):
            try:
                job_version = self.get_query_argument('jobs_version', None)
                async with aclosing(self.events.states(
                    project_id, self.owner, job_version, presentation=self.presentation
                )) as states:
                    async for state in states:
                        if state.get('type') not in ('presentations', 'viewport'):
                            await self.check_session()
                        await self.write_message(state)
                self.close(1001)
            except tornado.websocket.WebSocketClosedError:
                pass
            except tornado.web.HTTPError as error:
                self.close(4401 if error.status_code == 401 else 4404)
            except Exception:
                logger.exception('Director editing socket disconnected')
                self.close(1011)

        async def on_message(self, message):
            try:
                if self.presentation is None or not await self.presentation.receive(message):
                    self.close(1008)
            except tornado.web.HTTPError as error:
                self.close(4401 if error.status_code == 401 else 4404)
            except Exception:
                logger.exception('Director presentation receive failed')
                self.close(1011)

        def on_close(self):
            if self.task is not None:
                self.task.cancel()
            if self.presentation is not None:
                self.presentation.close()

    return EditingSocket
