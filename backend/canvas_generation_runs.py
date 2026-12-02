"""Persist canvas generation stages and check dispatch in the job transaction."""
import uuid

from psycopg.types.json import Jsonb
from tornado.web import HTTPError

from backend.canvas_generation import valid_prompt
from backend.workspace import ID, PrivateHandler, owned

FAILED = ('failed', 'cancelled')


async def create_run(conn, owner, project_id, turn, plan):
    turn_id = turn['id']
    run_id = uuid.uuid5(uuid.NAMESPACE_URL, f'hotpoor-director/canvas-run/{owner}/{project_id}/{turn_id}').hex
    for stage in plan['stages']:
        for task in stage:
            task['request_id'] = uuid.uuid5(uuid.UUID(run_id), task['id']).hex
    body = {**plan, 'kind': 'canvas_generation_run', 'owner_id': owner, 'project_id': project_id,
            'state': 'ready', 'revision': 1, 'through_stage': 0, 'created_at': turn['created_at'],
            'question': turn['question'][:160]}
    await conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                       (run_id, Jsonb(body)), block_id=run_id)
    return {'run_id': run_id, 'stages': [[task['id'] for task in stage] for stage in plan['stages']]}


async def run_for(conn, run_id, project_id, actor):
    row = await (await conn.execute(
        "SELECT body FROM entities WHERE block_id=%s AND body->>'kind'='canvas_generation_run' "
        "AND body->>'project_id'=%s AND body->>'owner_id'=%s", (run_id, project_id, actor), block_id=run_id)).fetchone()
    if not row:
        raise HTTPError(404, reason='生成流程不存在或无权访问')
    return row['body']


async def results(conn, project_id, owner, ids):
    if not ids:
        return {}
    rows = await (await conn.scan(
        "SELECT block_id,body FROM entities WHERE block_id=ANY(%s) AND body->>'kind'='generation' "
        "AND body->>'project_id'=%s AND body->>'owner_id'=%s", (list(ids), project_id, owner))).fetchall()
    return {row['block_id']: row['body'] for row in rows}


def request_ids(run):
    return {task['request_id'] for stage in run['stages'] for task in stage}


def current_stage(stages, jobs):
    return next((index for index, stage in enumerate(stages)
                 if any(jobs.get(task['request_id'], {}).get('status') != 'completed' for task in stage)), len(stages))


def task_in(run, task_id):
    return next((task for stage in run['stages'] for task in stage if task['id'] == task_id), None)


async def authorize_submission(conn, project_id, owner, actor, data):
    """Allow a new run job only while its current revision and stage are open."""
    run_id = data.get('generation_run_id')
    if run_id is None:
        return
    if not isinstance(run_id, str) or not ID.fullmatch(run_id):
        raise HTTPError(400, reason='生成流程编号不正确')
    run = await run_for(conn, run_id, project_id, actor)
    tasks = {task['request_id']: task for stage in run['stages'] for task in stage}
    task = tasks.get(data['request_id'])
    if not task or task['model'] != data.get('model'):
        raise HTTPError(409, reason='任务已变更，请刷新生成流程')
    materials = [ref['material'].split(':') for ref in task['references'] if 'material' in ref]
    external = {parts[1] for parts in materials if parts[0] == 'output'}
    jobs = await results(conn, project_id, owner, tasks.keys() | external)
    if task['request_id'] in jobs:
        return  # The existing generation endpoint returns the same job for this UUID.
    if run['state'] != 'running' or run['revision'] != data.get('generation_run_revision'):
        raise HTTPError(409, reason='流程已暂停或变更，请刷新后继续')
    index = current_stage(run['stages'], jobs)
    stage = run['stages'][index]
    if (task not in stage or run['pause_between_stages'] and index > run['through_stage']
            or any(jobs.get(item['request_id'], {}).get('status') in FAILED for item in stage)):
        raise HTTPError(409, reason='当前阶段需等待上一阶段完成或处理失败任务')
    asset_cards = {parts[1] for parts in materials if parts[0] == 'canvas'}
    if asset_cards:
        row = await (await conn.execute(
            "SELECT body->'canvas'->'cards' AS cards FROM entities WHERE block_id=%s "
            "AND body->>'kind'='project' AND body->>'owner_id'=%s",
            (project_id, owner), block_id=project_id)).fetchone()
        available = {card['id'] for card in ((row or {}).get('cards') or []) if card['type'] == 'asset'}
        if not asset_cards <= available:
            raise HTTPError(409, reason='指定的参考素材在当前画布不可用')
    by_id = {item['id']: item for item in tasks.values()}
    for ref in task['references']:
        if 'material' in ref:
            if ref['material'].startswith('canvas:'):
                continue
            _, job_id, output = ref['material'].split(':')
            index = int(output)
        else:
            job_id, index = by_id[ref['task']]['request_id'], ref['output_index']
        result = jobs.get(job_id, {})
        if result.get('status') != 'completed' or index >= len(result.get('outputs', [])):
            raise HTTPError(409, reason='指定的参考成品在当前画布不可用')


class CanvasGenerationRunHandler(PrivateHandler):
    async def get(self, project_id, run_id=None):
        await owned(self.projects, project_id, self.owner, 'project')
        actor = self.user['user_id']
        async with self.projects.connection() as conn:
            if run_id:
                response = await run_for(conn, run_id, project_id, actor)
            else:
                rows = await (await conn.scan(
                    "SELECT block_id,body FROM entities WHERE body->>'kind'='canvas_generation_run' "
                    "AND body->>'project_id'=%s AND body->>'owner_id'=%s", (project_id, actor))).fetchall()
                ids = {task for row in rows for task in request_ids(row['body'])}
                jobs = await results(conn, project_id, self.owner, ids)
                response = {'runs': [{'id': row['block_id'], 'run': run} for row in rows
                                     if current_stage((run := row['body'])['stages'], jobs) < len(run['stages'])]}
        self.finish(response)

    async def post(self, project_id, run_id=None):
        if not run_id:
            raise HTTPError(405)
        await owned(self.projects, project_id, self.owner, 'project')
        data = self.data()
        async with self.projects.connection() as conn:
            run = await run_for(conn, run_id, project_id, self.user['user_id'])
            if type(data.get('revision')) is not int or run['revision'] != data['revision']:
                raise HTTPError(409, reason='生成流程已变更，请刷新')
            action = data.get('action')
            if action == 'pause':
                run['state'] = 'paused'
            elif action == 'resume':
                jobs = await results(conn, project_id, self.owner, request_ids(run))
                run.update(state='running', through_stage=current_stage(run['stages'], jobs))
                if 'selections' not in run and 'selections' in data:
                    selections = data['selections']
                    if (not isinstance(selections, dict) or set(selections) != {'image', 'video'} or
                            any(not isinstance(value, str) or len(value) > 240 for value in selections.values())):
                        raise HTTPError(400, reason='生成流程模型设置不正确')
                    run['selections'] = selections
            elif action in ('edit', 'retry'):
                task = task_in(run, data.get('task'))
                prompt = data.get('prompt')
                if not task or not valid_prompt(prompt):
                    raise HTTPError(400, reason='请填写 1–12000 个字符的任务提示词')
                jobs = await results(conn, project_id, self.owner, request_ids(run))
                job = jobs.get(task['request_id'])
                if action == 'retry':
                    if not job or job['status'] not in FAILED:
                        raise HTTPError(409, reason='只有已失败或已停止的任务可重试')
                    task['request_id'] = uuid.uuid4().hex
                    run['state'] = 'paused'
                elif job or (run['state'] == 'running' and not (run['pause_between_stages']
                             and current_stage(run['stages'], jobs) > run['through_stage'])):
                    raise HTTPError(409, reason='请先暂停流程，再修改未提交的任务')
                task['prompt'] = prompt
            else:
                raise HTTPError(400, reason='不支持的生成流程操作')
            run['revision'] += 1
            await conn.execute('UPDATE entities SET body=%s WHERE block_id=%s', (Jsonb(run), run_id), block_id=run_id)
        self.finish(run)
