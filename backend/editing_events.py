"""Project presence and revision notifications shared by desktop and cloud workers."""
import asyncio
from collections import defaultdict
from contextlib import suppress
import json
import logging
import time
import uuid

import psycopg
from tornado.web import HTTPError

from backend.editing import TTL, active_leases, presence_id
from backend.job_history import history_snapshot, update_frame


CHANNEL = 'director_editing'
logger = logging.getLogger(__name__)


class Changes:
    def __init__(self, topics):
        self.topics = set(topics)
        self.event = asyncio.Event()
        self.event.set()

    def add(self, topic):
        self.topics.add(topic)
        self.event.set()

    def take(self):
        topics = self.topics
        self.topics = set()
        self.event.clear()
        return topics


class Presentation:
    """One opt-in socket. Keep only the latest view, even for slow readers."""
    def __init__(self, rooms, project_id, login, can_present, authorize):
        self.rooms = rooms
        self.project_id = project_id
        self.id = uuid.uuid4().hex
        self.login = login
        self.can_present = can_present
        self.authorize = authorize
        self.viewport = None
        self.changes = Changes(['presentation'])
        self.previous = None
        self.auth_lock = asyncio.Lock()
        self.refresh_at = 0
        self.timer = None
        self.window = time.monotonic()
        self.count = 0
        rooms[project_id][self.id] = self

    def invalidate(self):
        self.refresh_at = time.monotonic()
        self.changes.add('presentation')

    async def check_access(self):
        # Membership changes invalidate immediately. Recheck session/link expiry
        # periodically, without a database round trip for every animation frame.
        async with self.auth_lock:
            while time.monotonic() >= self.refresh_at:
                stamp = self.refresh_at
                allowed = await self.authorize()
                if stamp != self.refresh_at:
                    continue  # Another membership change during the query.
                self.refresh_at = time.monotonic() + 5
                if allowed != self.can_present:
                    self.can_present = allowed
                    self.previous = None
                    if not allowed:
                        self.publish(None)
                    self.changes.add('presentation')

    def publish(self, viewport):
        if self.viewport == viewport:
            return
        membership_changed = self.viewport is None or viewport is None
        self.viewport = viewport
        for peer in self.rooms.get(self.project_id, {}).values():
            if membership_changed or peer is not self:
                peer.changes.add('presentation')

    async def receive(self, message):
        from backend.workspace import valid_viewport
        now = time.monotonic()
        if now - self.window >= 1:
            self.window, self.count = now, 0
        self.count += 1
        if self.count > 60 or not isinstance(message, str) or len(message) > 512:
            return False
        try:
            data = json.loads(message)
        except ValueError:
            return False
        if data == {'type': 'stop'}:
            self.publish(None)
            return True
        if (not isinstance(data, dict) or set(data) != {'type', 'viewport'}
                or data['type'] != 'present' or not valid_viewport(data['viewport'])):
            return False
        await self.check_access()
        if not self.can_present or self.id not in self.rooms.get(self.project_id, {}):
            return False
        self.publish(data['viewport'])
        return True

    async def frames(self):
        await self.check_access()
        if self.timer:
            self.timer.cancel()
        if self.viewport is not None:
            self.timer = asyncio.get_running_loop().call_later(
                max(0, self.refresh_at - time.monotonic()), self.invalidate)
        presenters = {p.id: p for p in self.rooms.get(self.project_id, {}).values() if p.viewport is not None}
        previous = self.previous
        self.previous = {key: p.viewport for key, p in presenters.items()}
        if previous is None or previous.keys() != presenters.keys():
            return [{'type': 'presentations', 'self': self.id, 'can_present': self.can_present,
                     'presenters': [{'id': p.id, 'login': p.login, 'viewport': p.viewport}
                                    for p in presenters.values()]}]
        return [{'type': 'viewport', 'id': key, 'viewport': view}
                for key, view in self.previous.items() if key != self.id and previous[key] != view]

    def close(self):
        if self.timer:
            self.timer.cancel()
        room = self.rooms[self.project_id]
        del room[self.id]
        self.publish(None)
        if not room:
            del self.rooms[self.project_id]


class EditingEvents:
    def __init__(self, index_pool, shards):
        self.index_pool = index_pool
        self.shards = shards
        self.subscribers = defaultdict(set)
        self.presentation_rooms = defaultdict(dict)
        self.ready = asyncio.Event()
        self.listener = None
        self.closed = False

    async def snapshot(self, project_id, owner_id):
        async with self.shards[int(project_id, 16) % 2].connection() as conn:
            project = await (await conn.execute(
                "SELECT body->>'revision' AS revision FROM entities WHERE block_id=%s "
                "AND body->>'owner_id'=%s AND body->>'kind'='project'", (project_id, owner_id))).fetchone()
        if not project:
            raise HTTPError(404, reason='内容不存在或无权访问')
        identifier = presence_id(project_id)
        async with self.shards[int(identifier, 16) % 2].connection() as conn:
            row = await (await conn.execute('SELECT body FROM entities WHERE block_id=%s', (identifier,))).fetchone()
        presence = row['body'] if row else {}
        return {'revision': int(project['revision'] or 1), 'leases': active_leases(presence),
                'lease_revision': presence.get('lease_revision', 0), 'ttl': TTL}

    def presentation(self, project_id, login, can_present, authorize):
        return Presentation(self.presentation_rooms, project_id, login, can_present, authorize)

    def recheck_presentations(self, project_id):
        for peer in self.presentation_rooms.get(project_id, {}).values():
            peer.invalidate()

    async def states(self, project_id, owner_id, job_version=None, *, include_editing=True, presentation=None):
        if self.closed:
            return
        if self.listener is None:
            self.listener = asyncio.create_task(self.listen())
        await asyncio.wait_for(self.ready.wait(), timeout=8)
        job_topic = 'jobs:' + project_id
        topics = ([project_id] if include_editing else []) + ([job_topic] if job_version is not None else [])
        changes = presentation.changes if presentation else Changes([])
        changes.topics.update(topics)
        for topic in topics:
            self.subscribers[topic].add(changes)
        previous = None
        previous_jobs = None
        try:
            while not self.closed:
                expiry = None
                if previous and previous['leases']:
                    expiry = min(lease['expires'] for lease in previous['leases'].values())
                    try:
                        await asyncio.wait_for(changes.event.wait(), timeout=max(0.01, expiry - time.time()))
                    except TimeoutError:
                        changes.add(project_id)
                else:
                    await changes.event.wait()
                if self.closed:
                    return
                current = changes.take()
                if presentation and 'presentation' in current:
                    for frame in await presentation.frames():
                        yield frame
                if project_id in current or (expiry is not None and expiry <= time.time()):
                    state = await self.snapshot(project_id, owner_id)
                    if state != previous:
                        previous = state
                        yield state
                if job_topic in current:
                    snapshot = await history_snapshot(self.shards, project_id, owner_id)
                    job_version, frame = update_frame(snapshot, job_version, previous_jobs)
                    previous_jobs = snapshot
                    if frame:
                        yield frame
        finally:
            for topic in topics:
                watchers = self.subscribers[topic]
                watchers.discard(changes)
                if not watchers:
                    del self.subscribers[topic]

    async def listen(self):
        while not self.closed:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self.index_pool.conninfo, **self.index_pool.kwargs, autocommit=True
                ) as conn:
                    await conn.execute('LISTEN ' + CHANNEL)
                    self.ready.set()
                    # Recheck subscribed projects after a database listener reconnects.
                    for topic, watchers in self.subscribers.items():
                        for changes in watchers:
                            changes.add(topic)
                    async for notification in conn.notifies():
                        for changes in self.subscribers.get(notification.payload, ()):
                            changes.add(notification.payload)
            except (OSError, psycopg.Error):
                logger.warning('Director editing notifications disconnected', exc_info=True)
            finally:
                self.ready.clear()
            await asyncio.sleep(1)

    async def close(self):
        self.closed = True
        for watchers in self.subscribers.values():
            for changes in watchers:
                changes.event.set()
        if self.listener is not None:
            self.listener.cancel()
            with suppress(asyncio.CancelledError):
                await self.listener
