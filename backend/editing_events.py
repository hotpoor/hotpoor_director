"""Project presence and revision notifications shared by desktop and cloud workers."""
import asyncio
from collections import defaultdict
from contextlib import suppress
import logging
import time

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


class EditingEvents:
    def __init__(self, index_pool, shards):
        self.index_pool = index_pool
        self.shards = shards
        self.subscribers = defaultdict(set)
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

    async def states(self, project_id, owner_id, job_version=None, *, include_editing=True):
        if self.closed:
            return
        if self.listener is None:
            self.listener = asyncio.create_task(self.listen())
        await asyncio.wait_for(self.ready.wait(), timeout=8)
        job_topic = 'jobs:' + project_id
        topics = ([project_id] if include_editing else []) + ([job_topic] if job_version is not None else [])
        changes = Changes(topics)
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
