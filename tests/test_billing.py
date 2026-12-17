import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from tornado.web import HTTPError

from backend.billing import reported_cost, summarize, log_charges
from backend.inference import InferenceCostHandler, InferenceCostImportHandler, InferenceManager, save_key
from test_inference import Pool, job, VIDEO, KEY


@pytest.mark.parametrize('value', [None, True, -1, 'NaN', 'Infinity', {}, 'bad'])
def test_invalid_costs_do_not_become_charges(value):
    assert reported_cost({'task': {'usage': {'cost_usd': value}}}) is None


def test_currency_and_zero_are_explicit():
    assert reported_cost({'task': {'metadata': {'usage': {'cost_usd': 0}}}})['amount'] == '0'
    assert reported_cost({'usage': {'cost': 2}}) is None
    assert reported_cost({'billing': {'cost': '1.25', 'currency': 'CNY'}})['currency'] == 'CNY'


def test_summary_keeps_unknowns_and_currencies_separate():
    rows = [{'body': job(usage={'cost_usd': value})} for value in ('0.1', '0.2', 0, None)]
    rows += [{'body': job(cost={'amount': '2', 'currency': 'CNY'})}, {'body': {'provider': 'comfyui', 'model': 'local'}}]
    result = summarize(rows)
    assert result['totals'] == {'USD': '0.3', 'CNY': '2'}
    assert result['known_count'] == 4 and result['unknown_count'] == 1
    assert result['cloud_count'] == 5 and result['count'] == 6


def record(**fields):
    return dict(method='POST', endpoint='/v2/video/generate', model='dreamina-seedance-2-0-260128-max',
                metadata={'taskId': 'mvt-example'}, requestId='request-example', cost=1.008164,
                usage={'video_tokens': 96475}, dimensions={'bucket': '480p_no_ref'}, **fields)


def test_log_export_ignores_polling_and_duplicate_records():
    original = record()
    polling = dict(original, method='GET', endpoint='/v2/video/tasks/mvt-example', cost=None)
    text = '\n'.join(json.dumps(r) for r in (polling, original, original))
    charges = log_charges(text)
    assert len(charges) == 1
    cost = next(iter(charges.values()))
    assert cost['amount'] == '1.008164' and cost['bucket'] == '480p_no_ref'
    assert float(cost['effective_per_1m_tokens']) == pytest.approx(10.45)


@pytest.mark.parametrize('model,endpoint,identifier', [
    ('dola-seed-audio-1-5-261128', '/api/v3/contents/generations', 'request-example'),
    ('doubao-seed-audio-1-5-261128', '/api/v3/contents/generations', 'request-example'),
    ('gemini-3.1-flash-image', '/v1beta/models/gemini-3.1-flash-image:generateContent', 'request-example'),
    ('MiniMax-H3-Image', '/v1/images/generations', 'request-example'),
    ('MiniMax-H3-Image-Highspeed', '/v1/images/edits', 'request-example'),
    ('gpt-image-2.6-flare', '/v1/images/edits', 'request-example'),
    ('grok-imagine-image', '/v1/images/edits', 'request-example'),
    ('kling-image-4.0-cn', '/image-generation/kling-image-4.0-cn', 'mvt-example'),
    ('kling-4.0', '/omni-video/kling-4.0', 'mvt-example'),
    ('kling-4.5-preview', '/text-to-video/kling-4.5-preview', 'mvt-example'),
    ('kling-4.5-preview-cn', '/image-to-video/kling-4.5-preview-cn', 'mvt-example'),
    ('kling-4.5-preview-cn', '/draft-to-video/kling-4.5-preview-cn', 'mvt-example'),
    ('kling-motion-control-3.0-cn', '/motion-control/kling-3.0-cn', 'mvt-example'),
    ('happywan', '/api/v1/services/aigc/video-generation/video-synthesis', 'mvt-example'),
    ('minimax-h3-max-turbo', '/v1/video/generate', 'mvt-example'),
    ('minimax-h3-context-ir', '/v2/h3_context_ir', 'mvt-example'),
    ('minimax-h3-regeneration', '/v2/video_regeneration', 'mvt-example'),
    ('doubao-seedance-2-5-flash-261115-max', '/v2/video/generate', 'mvt-example'),
])
def test_only_post_on_the_model_submission_path_is_billable(model, endpoint, identifier):
    submission = dict(record(), model=model, endpoint=endpoint)
    other = [dict(submission, method='GET', cost=7), dict(submission, endpoint=endpoint + '/status', cost=8)]
    charges = log_charges('\n'.join(map(json.dumps, [submission, *other, submission])))
    assert list(charges) == [(identifier, model)]
    assert charges[identifier, model]['amount'] == '1.008164'


@pytest.mark.parametrize('model,endpoint', [
    ('gemini-3.1-flash-image', '/v1beta/models/gemini-3-pro-image:generateContent'),
    ('gemini-3-pro-image', '/v1/chat/completions'),
    ('kling-image-4.0', '/tasks'),
    ('kling-4.5-preview', '/draft-to-video/kling-4.5-preview-cn'),
    ('kling-3.0', '/motion-control/kling-3.0'),
    ('minimax-h3-regeneration', '/v2/query/video_generation/mvt-example'),
    ('minimax-h3-regeneration', '/v2/h3_context_ir'),
    ('dola-seed-audio-1-5-261128', '/v1/images/generations'),
    ('not-a-model', '/v1/images/generations'),
])
def test_other_models_and_non_generation_posts_are_ignored(model, endpoint):
    assert not log_charges(json.dumps(dict(record(), model=model, endpoint=endpoint)))


def test_native_h3_submission_model_is_resolved_by_operation():
    item = dict(record(), model='MiniMax-H3', endpoint='/v2/h3_context_ir',
                metadata=None, taskId='native-id', requestId=None)
    charges = log_charges(json.dumps(item))
    assert list(charges) == [('native-id', 'minimax-h3-context-ir')]


def test_conflicting_export_records_rejected_before_writing():
    original = record()
    with pytest.raises(ValueError):
        log_charges(json.dumps(original) + '\n' + json.dumps(dict(original, cost=3)))
    with pytest.raises(ValueError):
        log_charges('not json')
    with pytest.raises(ValueError):
        log_charges(json.dumps(original) + '\n' + json.dumps(dict(original, metadata={'taskId': 'other'})))


def test_import_matches_async_image_task_and_missing_task_by_request_only(tmp_path):
    image = 'kling-image-4.0'
    audio = 'doubao-seed-audio-1-5-261128'
    records = [
        dict(record(), model=image, endpoint='/image-generation/' + image, cost=1),
        dict(record(), model=audio, endpoint='/api/v3/contents/generations', cost=2),
        dict(record(), metadata={}, requestId='request-only', cost=3),
    ]
    bodies = [
        job('si:' + image, remote_task_id='mvt-example'),
        job('si:' + audio, remote_request_id='request-example'),
        job(remote_task_id='other', remote_request_id='request-only'),
        job('si:' + image, remote_task_id='wrong-task', remote_request_id='request-example'),
        job('si:' + audio, remote_task_id='mvt-example'),
        job(remote_task_id='request-only'),
        job(remote_request_id='request-example'),
    ]
    pool = Pool({str(i): {'body': body, 'block_id': str(i)} for i, body in enumerate(bodies)})
    manager = InferenceManager({'data_dir': tmp_path}, pool)
    h = SimpleNamespace(projects=None, jobs=pool, owner='owner', settings={'inference_manager': manager},
                        data=lambda: {'text': '\n'.join(map(json.dumps, records))}, finish=Mock())
    with patch('backend.inference.owned', AsyncMock()):
        asyncio.run(InferenceCostImportHandler.post(h, 'project'))
    assert [body['cost']['amount'] for body in bodies[:3]] == ['1', '2', '3']
    assert all('cost' not in body for body in bodies[3:])
    assert h.finish.call_args.args[0]['matched'] == h.finish.call_args.args[0]['charges'] == 3


def test_import_matches_task_and_model_and_is_idempotent(tmp_path):
    body = job(remote_task_id='mvt-example')
    other = job(remote_task_id='mvt-other')
    pool = Pool({'a': {'body': body, 'block_id': 'a'}, 'b': {'body': other, 'block_id': 'b'}})
    manager = InferenceManager({'data_dir': tmp_path}, pool)
    h = SimpleNamespace(projects=None, jobs=pool, owner='owner', settings={'inference_manager': manager},
                        data=lambda: {'text': json.dumps(record())}, finish=Mock())
    with patch('backend.inference.owned', AsyncMock()):
        asyncio.run(InferenceCostImportHandler.post(h, 'project'))
        asyncio.run(InferenceCostImportHandler.post(h, 'project'))
    assert body['cost']['amount'] == '1.008164' and 'cost' not in other
    assert h.finish.call_args.args[0]['matched'] == 1


def test_cost_query_uses_original_key_and_keeps_known_bill_when_not_returned(tmp_path):
    config = {'data_dir': tmp_path}
    save_key(config, KEY)
    body = job(remote_task_id='mvt-example', cost={'amount': '1.25', 'currency': 'USD', 'source': 'provider_log'})
    body['status'] = 'completed'
    row = {'body': body}
    manager = SimpleNamespace(update=AsyncMock())
    h = SimpleNamespace(jobs=None, owner='owner', team_resources=None,
                        settings={'config': config, 'inference_manager': manager}, finish=Mock())
    with patch('backend.inference.owned', AsyncMock(return_value=row)), patch('backend.inference.api', AsyncMock(return_value={'task': {'status': 'completed'}})) as api:
        asyncio.run(InferenceCostHandler.post(h, 'a'))
    api.assert_awaited_once_with(KEY, '/v2/video/tasks/mvt-example')
    assert h.finish.call_args.args[0]['cost']['amount'] == '1.25'
    assert not h.finish.call_args.args[0]['reported']
    assert 'cost' not in manager.update.call_args.kwargs


def test_cost_query_does_not_use_another_cloud_owners_key(tmp_path):
    body = job(remote_task_id='mvt-example', credential_owner='other'); body['status'] = 'completed'
    h = SimpleNamespace(jobs=None, owner='owner', team_resources=None,
                        settings={'config': {'data_dir': tmp_path, 'cloud_owner': 'owner'}}, finish=Mock())
    with patch('backend.inference.owned', AsyncMock(return_value={'body': body})), patch('backend.inference.api', AsyncMock()) as api, pytest.raises(HTTPError) as error:
        asyncio.run(InferenceCostHandler.post(h, 'a'))
    assert error.value.status_code == 403
    api.assert_not_awaited()


def test_charge_persisted_even_when_video_transfer_fails(tmp_path):
    config = {'data_dir': tmp_path}; save_key(config, KEY)
    body = job(remote_task_id='mvt-example')
    pool = Pool({'a': {'body': body}}); manager = InferenceManager(config, pool)
    response = {'task': {'status': 'completed', 'outputs': ['https://cdn.example/video.mp4'], 'usage': {'cost_usd': '1.25'}}}
    async def fail_then_cancel(*args):
        assert body['cost']['amount'] == '1.25'
        raise asyncio.CancelledError()
    with patch('backend.inference.api', AsyncMock(return_value=response)), patch.object(manager, 'store_outputs', fail_then_cancel), pytest.raises(asyncio.CancelledError):
        asyncio.run(manager.run('a', body, None))
