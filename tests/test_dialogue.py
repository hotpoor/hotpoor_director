import pytest
from tornado.web import HTTPError
from backend.dialogue import endpoint, answer, request_body, history, validate_question, language_models, function_call
from backend.inference import ProviderError


def test_language_inventory_excludes_media_and_unknown_capabilities():
    items = [{'id': 'text', 'type': 'llm'}, {'id': 'image', 'type': 'image'}, {'id': 'unknown', 'type': None}]
    assert language_models(items) == items[:1]


@pytest.mark.parametrize('path', ['/v1/chat/completions', '/v1/responses'])
def test_canvas_media_action_has_a_fixed_schema_and_keeps_the_literal_prompt(path):
    import json
    from backend.canvas_generation import generation_plan, plan_context

    standard = 'si:dola-seedream-5-5-261028'
    ep = standard + '-ep'
    latest = 'output:' + 'a'*32 + ':0'
    selection = {'models': [standard, ep], 'selected_model': standard, 'latest_image': latest}
    assert plan_context(selection, '怎么用 Seedream 生成一张图？') is None
    question = f'帮我用{ep}生成一张基于刚才图片的变化。\n提示词：  白色兔子睡衣。  '
    context = plan_context(selection, question)
    payload = request_body('text-model', [], path, generation=context)
    tool = payload['tools'][0]
    assert tool.get('function', tool)['parameters']['properties']['model']['enum'] == [ep]
    args = {'model': ep, 'prompts': ['模型修改的内容'], 'references': []}

    def result(arguments):
        call = {'name': 'generate_media', 'arguments': json.dumps(arguments)}
        return ({'output': [{'type': 'function_call', **call}]} if path == '/v1/responses'
                else {'choices': [{'message': {'tool_calls': [{'type': 'function', 'function': call}]}}]})

    assert generation_plan(result(args), path, context) == {
        'model': ep, 'prompt': '  白色兔子睡衣。  ', 'references': [latest]}
    with pytest.raises(ProviderError):
        generation_plan(result({**args, 'model': standard}), path, context)
    with pytest.raises(ProviderError):
        generation_plan(result({**args, 'references': ['https://example.invalid/file']}), path, context)


@pytest.mark.parametrize('question', [
    '按 01–08 的顺序直接生成八张独立的 2:3 竖版角色卡，不要拼图。',
    '按 01–08 的顺序直接生成独立角色卡。',
    '按 01–08 的顺序各生成一张角色卡。',
    '生成 8 张独立图片。',
])
def test_canvas_media_action_preserves_image_order_and_rejects_partial_plans(question):
    import json
    from backend.canvas_generation import generation_plan, plan_context

    image, video = 'si:image-model', 'si:video-model'
    selection = {'models': [image, video], 'model_types': {'image': [image], 'video': [video]},
                 'preferred_models': {'image': image, 'video': video}}
    context = plan_context(selection, question)
    prompts = [f'{index:02d} · 独立 2:3 竖版角色卡' for index in range(1, 9)]

    def output(items, model='preferred_image'):
        return {'output': [{'type': 'function_call', 'name': 'generate_media', 'arguments': json.dumps({
            'model': model, 'prompts': items, 'references': []})}]}

    assert generation_plan(output(prompts), '/v1/responses', context) == {
        'model': image, 'references': [], 'images': [{'prompt': prompt} for prompt in prompts]}
    with pytest.raises(ProviderError, match='要求生成 8 张图'):
        generation_plan(output(prompts[:1]), '/v1/responses', context)
    with pytest.raises(ProviderError, match='提示词需为'):
        generation_plan(output([*prompts[:7], ' ']), '/v1/responses', context)
    with pytest.raises(ProviderError, match='视频生成'):
        generation_plan(output(prompts, 'preferred_video'), '/v1/responses', context)
    assert plan_context(selection, '帮我写用于生成八张独立角色卡的 JSON 指令') is None


def test_staged_tool_keeps_order_and_resolves_only_earlier_same_run_references():
    import json
    from backend.canvas_generation import generation_plan, plan_context

    image, video = 'si:image-model', 'si:video-model'
    last = 'output:' + 'b' * 32 + ':0'
    context = plan_context({'models': [image, video], 'model_types': {'image': [image], 'video': [video]},
                            'preferred_models': {'image': image, 'video': video}, 'latest_canvas_image': last},
                           '先并行生成两张图，再用其中一张生成视频。')
    data = {'stages': [[{'id': 'a', 'model': 'preferred_image', 'prompt': '背景', 'references': ['latest_image']},
                        {'id': 'b', 'model': 'preferred_image', 'prompt': '人物', 'references': []}],
                       [{'id': 'c', 'model': 'preferred_video', 'prompt': '基于 @素材1 行走', 'references': ['b:0']}]],
            'pause_between_stages': True}

    def plan():
        response = {'output': [{'type': 'function_call', 'name': 'generate_media_stages',
                                'arguments': json.dumps(data)}]}
        return generation_plan(response, '/v1/responses', context)

    steps = plan()['stages']
    assert [step['id'] for step in steps[0]] == ['a', 'b']
    assert steps[0][0]['references'] == [{'material': last}]
    assert steps[1][0]['model'] == video
    assert steps[1][0]['references'] == [{'task': 'b', 'output_index': 0}]
    flat = {'output': [{'type': 'function_call', 'name': 'generate_media',
                        'arguments': json.dumps({'model': 'preferred_image', 'prompts': ['甲', '乙'], 'references': []})}]}
    with pytest.raises(ProviderError, match='阶段指令'):
        generation_plan(flat, '/v1/responses', context)
    data['stages'][0][0]['references'] = ['b:0']
    with pytest.raises(ProviderError, match='更早阶段'):
        plan()
    data['stages'][0][0]['references'] = []
    data['stages'][0][1]['model'] = 'preferred_video'
    with pytest.raises(ProviderError, match='2 张图'):
        plan()


def test_canvas_image_and_video_preferences_resolve_independently():
    from backend.canvas_generation import generation_plan, plan_context

    image, alternate, video = 'si:image-default', 'si:image-alternate', 'si:video-default'
    config = {'models': [image, alternate, video], 'model_types': {'image': [image, alternate], 'video': [video]},
              'preferred_models': {'image': image, 'video': video}}

    def result(model):
        return {'output': [{'type': 'function_call', 'name': 'generate_media',
                            'arguments': f'{{"model":"{model}","prompt":"兔子","references":[]}}'}]}

    context = plan_context(config, '生成一段兔子视频')
    assert context['models'] == ['preferred_image', 'preferred_video']
    assert generation_plan(result('preferred_video'), '/v1/responses', context)['model'] == video
    assert generation_plan(result('preferred_image'), '/v1/responses', context)['model'] == image
    with pytest.raises(ProviderError):
        generation_plan(result(alternate), '/v1/responses', context)

    context = plan_context(config, '按 01–08 的顺序生成一段视频。')
    assert generation_plan(result('preferred_video'), '/v1/responses', context)['model'] == video

    context = plan_context({**config, 'requested_model': alternate}, '帮我用 Image Alternate 生成一张兔子图')
    assert context['models'] == [alternate]
    assert generation_plan(result(alternate), '/v1/responses', context)['model'] == alternate

    with pytest.raises(HTTPError):
        plan_context({**config, 'preferred_models': {'image': video, 'video': image}}, '生成一段兔子视频')


def test_canvas_materials_keep_media_types_and_resolve_only_known_reference_aliases():
    import json
    from backend.canvas_generation import generation_plan, material_context, plan_context

    image = {'id': 'canvas:' + 'a'*32, 'name': '角色.png', 'type': 'image'}
    video = {'id': 'output:' + 'b'*32 + ':0', 'name': '转场参考', 'type': 'video'}
    audio = {'id': 'canvas:' + 'c'*32, 'name': '环境声.wav', 'type': 'audio'}
    preview = 'data:image/jpeg;base64,/9j/2Q=='
    source = {'items': [video, image, audio], 'total': 3, 'images': [{'id': image['id'], 'data': preview}]}
    question = '参考转场和角色生成一段视频'
    text, aliases, previews = material_context(source, question, 4096)
    assert aliases == {'R1': image['id'], 'R2': video['id'], 'R3': audio['id']}
    assert '【当前项目画布素材】' in text and '环境声.wav' in text and text.endswith(question)
    assert preview not in text and previews == [('R1 · 角色.png', preview)]
    model = 'si:dreamina-seedance-2-5-260628-max'
    context = plan_context({'models': [model]}, question)
    context['materials'] = aliases

    def result(references):
        arguments = {'model': model, 'prompt': '从 @素材1 运镜并保持 @素材2 的外观', 'references': references}
        return {'output': [{'type': 'function_call', 'name': 'generate_media', 'arguments': json.dumps(arguments)}]}

    assert generation_plan(result(['R2', 'R1']), '/v1/responses', context)['references'] == [video['id'], image['id']]
    for invalid in (['R4'], ['R1', 'R1'], [image['id']], [{'url': 'https://example.com/image.jpg'}]):
        with pytest.raises(ProviderError, match='参考素材编号'):
            generation_plan(result(invalid), '/v1/responses', context)
    with pytest.raises(HTTPError):
        material_context({**source, 'images': [{'id': audio['id'], 'data': preview}]}, question, 4096)


def test_endpoint_and_payload_never_send_incompatible_tools():
    messages = [{'role': 'user', 'content': 'hello'}]
    assert endpoint('gpt-6-astra') == '/v1/responses'
    assert endpoint('other') == '/v1/chat/completions'
    assert endpoint('other', 'responses') == '/v1/responses'
    assert endpoint('grok-4.20-multi-agent-0309') == '/v1/responses'
    assert endpoint('grok-4.7') == '/v1/chat/completions'
    with pytest.raises(HTTPError): endpoint('grok-4.20-multi-agent-0309', 'chat')
    from backend.dialogue import language_models
    cached = [{'id':'grok-4.7','type':'llm'}, {'id':'grok-imagine-image-2.0','type':'llm'}]
    assert language_models(cached) == cached[:1]
    for path in ['/v1/responses', '/v1/chat/completions']:
        body = request_body('gpt-6-astra', messages, path)
        assert not {'tools', 'reasoning_effort', 'reasoning'} & body.keys()
    with pytest.raises(HTTPError): endpoint('gpt-6-astra', 'invalid')


def test_agent_payload_uses_responses_function_tool():
    body = request_body('gpt-6-astra', [{'role': 'user', 'content': 'run tests'}], '/v1/responses', True,
                        allowed_paths=['/Users/test/Sites', '/tmp/project'])
    assert body['tools'][0]['name'] == 'run_command'
    assert set(body['tools'][0]['parameters']['required']) == {'argv', 'cwd', 'reason'}
    assert '/Users/test/Sites' in body['tools'][0]['description']
    assert body['tool_choice'] == 'auto'
    continued = request_body('gpt-6-astra', [{'type': 'function_call_output', 'call_id': 'call_1', 'output': '{}'}],
                             '/v1/responses', True, 'resp_1')
    assert continued['previous_response_id'] == 'resp_1'
    with pytest.raises(HTTPError): request_body('gpt-6-astra', [], '/v1/chat/completions', True)


def test_agent_function_call_is_validated():
    result = {'output': [{'type': 'function_call', 'name': 'run_command', 'call_id': 'call_1',
                          'arguments': '{"argv":["python","-V"],"cwd":".","reason":"Check Python"}'}]}
    call = function_call(result)
    assert call['argv'] == ['python', '-V']
    assert call['status'] == 'approval_required'
    with pytest.raises(ProviderError): function_call({'output': [{**result['output'][0], 'arguments': '{bad'}]})


def test_responses_extracts_only_assistant_output_not_reasoning():
    result = {'status': 'completed', 'output': [
        {'type': 'reasoning', 'summary': [{'text': 'private'}]},
        {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Hello'}, {'type': 'output_text', 'text': ' world'}]},
    ]}
    assert answer(result, '/v1/responses') == 'Hello world'
    result['status'] = 'incomplete'
    with pytest.raises(ProviderError): answer(result, '/v1/responses')


def test_failed_turns_are_sent_as_context():
    turns = [{'question': 'q', 'answer': 'a', 'status': 'completed'}, {'question': 'retry', 'status': 'failed'}]
    assert history(turns) == [{'role': 'user', 'content': 'q'}, {'role': 'assistant', 'content': 'a'}, {'role': 'user', 'content': 'retry'}, {'role': 'assistant', 'content': '本轮未完成，未生成回答。'}]


@pytest.mark.parametrize('data', [{'question': ''}, {'question': 'q', 'request_id': 'bad'}, {'question': 'q'*20001, 'request_id': 'a'*32}])
def test_invalid_question_is_rejected(data):
    with pytest.raises(HTTPError): validate_question(data)


def test_dialogue_options_boundaries_and_types():
    from backend.dialogue import dialogue_options
    assert dialogue_options({}) == {'context_turns': 20, 'pack_size': 25}
    assert dialogue_options({'context_turns': 0, 'pack_size': 1}) == {'context_turns': 0, 'pack_size': 1}
    assert dialogue_options({'context_turns': 100, 'pack_size': 100}) == {'context_turns': 100, 'pack_size': 100}
    for values in [{'context_turns': -1}, {'context_turns': 101}, {'pack_size': 0}, {'pack_size': 101}, {'pack_size': True}, {'context_turns': '2'}, {'pack_size': 1.5}]:
        with pytest.raises(HTTPError): dialogue_options(values)


def test_agent_allowed_paths_are_absolute_and_bounded():
    from backend.dialogue import allowed_paths
    assert allowed_paths(['/a', '/a', '/b']) == ['/a', '/b']
    for value in ['bad', ['relative'], ['/x'] * 33, [1]]:
        with pytest.raises(HTTPError): allowed_paths(value)


def test_submission_stats_reports_exact_request_size_and_content_totals():
    import json
    from backend.dialogue import submission_stats, request_body
    raw = [{'role': 'user', 'content': '旧问题'}, {'role': 'assistant', 'content': '旧回答'},
           {'role': 'user', 'content': '新问题', 'attachments': [{'size': 123}, {'size': 456}]}]
    prepared = [{'role': item['role'], 'content': item['content']} for item in raw]
    result = submission_stats(raw, prepared, 'fixture-chat', '/v1/chat/completions')
    assert result == {'history_turns': 1, 'messages': 3, 'text_chars': 9, 'attachments': 2,
                      'attachment_bytes': 579,
                      'request_bytes': len(json.dumps(request_body('fixture-chat', prepared, '/v1/chat/completions'),
                                                      ensure_ascii=False, separators=(',', ':')).encode())}
    agent = submission_stats(raw, prepared, 'gpt-6-astra', '/v1/responses', True)
    assert agent['request_bytes'] == len(json.dumps(request_body('gpt-6-astra', prepared, '/v1/responses', True),
                                                  ensure_ascii=False, separators=(',', ':')).encode())
    assert agent['request_bytes'] > result['request_bytes']


def test_dialogue_names_and_metadata_validation():
    from backend.dialogue import category_name, conversation_metadata
    assert category_name('  研究  ') == '研究'
    assert conversation_metadata({'title': ' 标题 ', 'description': ' 说明 ', 'category_id': None,
                                  'archived': True}) == {
        'title': '标题', 'description': '说明', 'category_id': None, 'archived': True}
    for value in ['', 'x' * 61, None]:
        with pytest.raises(HTTPError): category_name(value)
    for value in [
        {'title': ''}, {'title': 'x' * 121}, {'title': 'ok', 'description': 'x' * 1001},
        {'title': 'ok', 'category_id': 'bad'}, {'title': 'ok', 'archived': 1},
    ]:
        with pytest.raises(HTTPError): conversation_metadata(value)


def test_tool_continuation_keeps_full_context_without_server_response_id():
    from backend.dialogue import tool_continuation
    context = [{'role': 'user', 'content': 'check'},
               {'type': 'reasoning', 'encrypted_content': 'opaque'},
               {'type': 'function_call', 'call_id': 'call_1', 'name': 'run_command', 'arguments': '{}'}]
    turn = {'agent_context': context, 'provider_response_id': 'expired'}
    messages, previous = tool_continuation(turn, {'call_id': 'call_1'}, 'done')
    assert previous is None
    assert messages[:-1] == context
    assert len(context) == 3
    assert messages[-1]['call_id'] == 'call_1'
    body = request_body('gpt-6-astra', messages, '/v1/responses', True, previous)
    assert 'previous_response_id' not in body
    assert body['parallel_tool_calls'] is False
    assert body['include'] == ['reasoning.encrypted_content']


def test_failed_command_results_survive_followup():
    messages = history([{'question': 'research', 'status': 'failed', 'error': 'reason 缺失',
                         'tool_calls': [{'argv': ['mkdir', '资料'], 'cwd': '/tmp', 'status': 'completed',
                                         'result': {'exit_code': 0, 'stdout': 'done'}}]}])
    assert 'mkdir' in messages[1]['content']
    assert 'done' in messages[1]['content']
    assert 'reason 缺失' in messages[1]['content']
    assert history([{'question': 'pending', 'status': 'running'}]) == []


def test_command_error_identifies_field_without_echoing_content():
    with pytest.raises(ProviderError, match=r'argv\[1\].*8193'):
        function_call({'output': [{'type': 'function_call', 'name': 'run_command',
                                  'arguments': __import__('json').dumps({'argv': ['python', 'x'*8193], 'cwd': '/tmp', 'reason': 'test'})}]})
