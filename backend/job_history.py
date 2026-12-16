"""Read-only generation snapshots and versioned updates for a project."""
import asyncio
from hashlib import sha256
import json

from backend.billing import job_cost, summarize
from backend.inference_models import PROVIDER


ACTIVE = ('queued', 'running', 'stopping')


async def read_rows(shards, condition, args):
    async def read(shard):
        async with shard.connection() as conn:
            rows = await conn.execute("SELECT * FROM entities WHERE body->>'kind'='generation' AND " + condition, args)
            return await rows.fetchall()

    batches = await asyncio.gather(*(read(shard) for shard in shards))
    return sorted((row for batch in batches for row in batch),
                  key=lambda row: (row['createtime'], row['block_id']), reverse=True)


async def history_snapshot(shards, project_id, owner_id):
    rows = await read_rows(shards, "body->>'owner_id'=%s AND body->>'project_id'=%s", (owner_id, project_id))
    reorder = False
    for row in rows:
        body = row['body']
        if body.get('transfer_status') == 'failed' and not body.get('error'):
            from backend.transfer_errors import transfer_failure_detail
            body['error'] = transfer_failure_detail(body) + '。自动转存已停止。'
        cost = job_cost(body)
        if cost:
            body['cost'] = cost
        if body.get('provider') != PROVIDER:
            reorder |= bool(body.pop('queue_reorder', False) and body['status'] in ACTIVE)
    return {'history': rows, 'summary': summarize(rows), 'reorder_available': reorder}


def version(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def update_frame(snapshot, cursor, previous):
    current = version(snapshot)
    if cursor == current:
        return current, None
    frame = {'type': 'jobs', 'version': current, 'reorder_available': snapshot['reorder_available']}
    if previous is None:
        frame['history'] = snapshot['history']
    else:
        old = {row['block_id']: row for row in previous['history']}
        new = {row['block_id']: row for row in snapshot['history']}
        frame.update(previous=cursor, changed=[row for key, row in new.items() if row != old.get(key)],
                     removed=[key for key in old if key not in new])
    return current, frame
