"""Editable, private project documents with explicit per-turn references."""
from psycopg.types.json import Jsonb
from tornado.web import HTTPError

from backend.workspace import ID, PrivateHandler

DOCUMENT_LIMIT = 120000


def document_fields(data):
    title, content = data.get('title'), data.get('content')
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
        raise HTTPError(400, reason='文档标题须为 1–160 个字符')
    if not isinstance(content, str) or len(content) > DOCUMENT_LIMIT:
        raise HTTPError(400, reason=f'文档正文最多 {DOCUMENT_LIMIT} 个字符')
    return {'title': title.strip(), 'content': content}


async def document_for(conn, owner, project_id, document_id):
    row = await (await conn.execute(
        "SELECT * FROM entities WHERE block_id=%s AND body->>'kind'='canvas_document' "
        "AND body->>'owner_id'=%s AND body->>'project_id'=%s",
        (document_id, owner, project_id), block_id=document_id)).fetchone()
    if not row:
        raise HTTPError(404, reason='文档不存在或无权访问')
    return row


async def document_context(conn, owner, project_id, ids, question):
    if (not isinstance(ids, list) or not all(isinstance(value, str) and ID.fullmatch(value) for value in ids)
            or len(ids) != len(set(ids))):
        raise HTTPError(400, reason='文档引用 ID 不正确或重复')
    if not ids:
        return [], question
    references, parts = [], []
    size = len(question)
    for document_id in ids:
        body = (await document_for(conn, owner, project_id, document_id))['body']
        title, content = body['title'], body['content']
        section = f'【参考文档：{title}】\n{content}\n【文档结束】'
        size += len(section) + 2
        if size > DOCUMENT_LIMIT:
            raise HTTPError(400, reason='问题与引用文档正文合计过长，请减少文档引用')
        references.append({'id': document_id, 'title': title, 'revision': body['revision']})
        parts.append(section)
    return references, '\n\n'.join([*parts, question])


class CanvasDocumentsHandler(PrivateHandler):
    async def get(self, project_id):
        async with self.projects.connection() as conn:
            rows = await (await conn.scan(
                "SELECT block_id, body - 'content' AS body, createtime, updatetime FROM entities "
                "WHERE body->>'kind'='canvas_document' AND body->>'owner_id'=%s AND body->>'project_id'=%s",
                (self.owner, project_id), order_by='updatetime')).fetchall()
        self.finish({'documents': rows})

    async def post(self, project_id):
        data = self.data()
        document_id = data.get('request_id')
        if not isinstance(document_id, str) or not ID.fullmatch(document_id):
            raise HTTPError(400, reason='文档 ID 不正确')
        body = {'kind': 'canvas_document', 'owner_id': self.owner, 'project_id': project_id,
                'revision': 1, **document_fields(data)}
        async with self.projects.connection() as conn:
            await conn.execute('INSERT INTO entities(block_id,body) VALUES (%s,%s) ON CONFLICT DO NOTHING',
                               (document_id, Jsonb(body)), block_id=document_id)
            row = await document_for(conn, self.owner, project_id, document_id)
            if any(row['body'][field] != body[field] for field in ('title', 'content')):
                raise HTTPError(409, reason='此文档已创建，请保留当前草稿并打开已保存的版本')
        self.finish(row)


class CanvasDocumentHandler(PrivateHandler):
    async def get(self, project_id, document_id):
        async with self.projects.connection() as conn:
            row = await document_for(conn, self.owner, project_id, document_id)
        self.finish(row)

    async def post(self, project_id, document_id):
        data = self.data()
        fields = document_fields(data)
        revision = data.get('revision')
        if type(revision) is not int or revision < 1:
            raise HTTPError(400, reason='文档版本不正确')
        async with self.projects.connection() as conn:
            row = await document_for(conn, self.owner, project_id, document_id)
            body = row['body']
            if any(body[key] != value for key, value in fields.items()):
                if revision != body['revision']:
                    raise HTTPError(409, reason='文档已更新，请保留当前草稿，重新打开后合并修改')
                body.update(fields, revision=revision + 1)
                row = await (await conn.execute('UPDATE entities SET body=%s WHERE block_id=%s RETURNING *',
                                                (Jsonb(body), document_id), block_id=document_id)).fetchone()
        self.finish(row)
