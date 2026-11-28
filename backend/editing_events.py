"""Project presence and revision notifications shared by desktop and cloud workers."""
import asyncio
from collections import defaultdict
from contextlib import suppress
import logging
import time

import psycopg
from tornado.web import HTTPError

from backend.editing import TTL, active_leases, presence_id


CHANNEL = 'director_editing'
logger = logging.getLogger(__name__)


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

    async def states(self, project_id, owner_id):
        if self.closed:
            return
        if self.listener is None:
            self.listener = asyncio.create_task(self.listen())
        await asyncio.wait_for(self.ready.wait(), timeout=8)
        event = asyncio.Event()
        self.subscribers[project_id].add(event)
        event.set()
        previous = None
        try:
            while not self.closed:
                if previous and previous['leases']:
                    expiry = min(lease['expires'] for lease in previous['leases'].values())
                    with suppress(TimeoutError):
                        await asyncio.wait_for(event.wait(), timeout=max(0.01, expiry - time.time()))
                else:
                    await event.wait()
                if self.closed:
                    return
                event.clear()
                state = await self.snapshot(project_id, owner_id)
                if state != previous:
                    previous = state
                    yield state
        finally:
            watchers = self.subscribers[project_id]
            watchers.discard(event)
            if not watchers:
                del self.subscribers[project_id]

    async def listen(self):
        while not self.closed:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self.index_pool.conninfo, **self.index_pool.kwargs, autocommit=True
                ) as conn:
                    await conn.execute('LISTEN ' + CHANNEL)
                    self.ready.set()
                    # Recheck subscribed projects after a database listener reconnects.
                    for watchers in self.subscribers.values():
                        for event in watchers:
                            event.set()
                    async for notification in conn.notifies():
                        for event in self.subscribers.get(notification.payload, ()):
                            event.set()
            except (OSError, psycopg.Error):
                logger.warning('Director editing notifications disconnected', exc_info=True)
            finally:
                self.ready.clear()
            await asyncio.sleep(1)

    async def close(self):
        self.closed = True
        for watchers in self.subscribers.values():
            for event in watchers:
                event.set()
        if self.listener is not None:
            self.listener.cancel()
            with suppress(asyncio.CancelledError):
                await self.listener
