import base64
import json

import httpx
import pytest

from game_desktop.planner import ModelPlanner, PlannerError, fetch_rules, planning_episode_content
from game_desktop.memory import MemoryStore
from game_desktop.schemas import Decision


def responses_body(text, *, include_output_text=True):
    body = {
        'id': 'resp_test', 'object': 'response',
        'output': [{'type': 'message', 'role': 'assistant', 'content': [
            {'type': 'output_text', 'text': text},
        ]}],
    }
    if include_output_text:
        body['output_text'] = text
    return body


@pytest.mark.parametrize(('base_url', 'expected_path'), [
    ('https://model.example', '/v1/responses'),
    ('https://model.example/v1', '/v1/responses'),
    ('https://model.example/v1/models', '/v1/responses'),
    ('https://proxy.example/openai/custom', '/openai/custom/responses'),
])
def test_responses_endpoint_adds_standard_version_only_for_origin_urls(base_url, expected_path):
    paths = []

    def handle(request):
        paths.append(request.url.path)
        return httpx.Response(200, json=responses_body('{"outcome":"done"}'))

    result = ModelPlanner(
        base_url, 'model', 'secret', client=httpx.Client(transport=httpx.MockTransport(handle)),
    ).decide({'text': ''}, 'win', [], [])

    assert result.outcome == 'done'
    assert paths == [expected_path]


def test_model_receives_visual_observation_and_previous_memories():
    requests = []
    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=responses_body(json.dumps({'thought': 'Read help', 'actions': [{'type': 'press', 'key': 'left'}]})))
    client = httpx.Client(transport=httpx.MockTransport(handle))
    planner = ModelPlanner('https://model.example/v1', 'vision-model', 'secret', client=client)
    result = planner.decide({'png_base64': 'YWJj', 'text': 'Game help', 'width': 1280, 'height': 800}, 'win', [{'kind': 'rules', 'content': 'arrows move', 'source': 'page'}], [])
    assert result.actions[0].key == 'left'
    assert requests[0]['input'][1]['content'][1]['image_url'].startswith('data:image/png;base64,')
    assert 'arrows move' in requests[0]['input'][1]['content'][0]['text']
    assert requests[0]['input'][0]['content'][0]['text']
    assert requests[0]['text']['format']['type'] == 'json_object'
    assert requests[0]['max_output_tokens'] == 2048
    assert 'messages' not in requests[0] and 'response_format' not in requests[0]


def test_json_mode_can_be_disabled_for_responses_provider_compatibility():
    requests = []

    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if 'text' in payload:
            return httpx.Response(400, json={'error': {'type': 'upstream_error'}})
        return httpx.Response(200, json=responses_body('{"outcome":"done","actions":[]}'))

    planner = ModelPlanner('https://model.example/v1', 'model', 'secret', json_mode=False,
                           client=httpx.Client(transport=httpx.MockTransport(handle)))
    result = planner.decide({'text': 'visible board', 'png_base64': 'YWJj'}, 'win', [], [])

    assert result.outcome == 'done'
    assert len(requests) == 1
    assert 'text' not in requests[0]
    assert requests[0]['input'][0]['content'][0]['text']
    assert requests[0]['input'][1]['content'][1]['type'] == 'input_image'


@pytest.mark.parametrize('json_mode', [True, False])
def test_decision_contract_reaches_providers_that_ignore_top_level_instructions(json_mode):
    requests = []

    def handle(request):
        payload = json.loads(request.content)
        requests.append(payload)
        contract = next((item for item in payload['input'] if item['role'] == 'developer'), None)
        text = 'I cannot operate the page without tools.'
        if contract and 'Return exactly one JSON object' in contract['content'][0]['text']:
            text = '{"outcome":"continue","actions":[{"type":"click","x":642,"y":354}]}'
        return httpx.Response(200, json=responses_body(text))

    planner = ModelPlanner('https://model.example/v1', 'model', 'secret', json_mode=json_mode,
                           client=httpx.Client(transport=httpx.MockTransport(handle)))
    decision = planner.decide({'text': 'Start game'}, 'Play', [], [])

    assert decision.actions[0].type == 'click'
    assert len(requests) == 1
    assert [item['role'] for item in requests[0]['input']] == ['developer', 'user']
    assert 'instructions' not in requests[0]


@pytest.mark.parametrize('content', ['not JSON', '{"actions":[{"type":"shell"}]}',
                                  '{"actions":[{"type":"hold","key":"up","duration_ms":9000}]}'])
def test_disabling_json_mode_still_rejects_invalid_or_unsafe_decisions(content):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=responses_body(content))

    planner = ModelPlanner('https://model.example/v1', 'model', 'secret', json_mode=False,
                           client=httpx.Client(transport=httpx.MockTransport(handle)))
    with pytest.raises(PlannerError, match='invalid game decision'):
        planner.decide({'text': ''}, 'win', [], [])
    assert len(requests) == 1


@pytest.mark.parametrize('content', ['not JSON', '{"actions":[{"type":"shell"}]}', '{"actions":[{"type":"hold","key":"up","duration_ms":9000}]}'])
def test_invalid_model_output_fails_explicitly(content):
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=responses_body(content))))
    with pytest.raises(PlannerError):
        ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide({'text': ''}, 'win', [], [])


@pytest.mark.parametrize('action', [
    {'click': [333, 209]},
    {'action': 'click', 'x': 333, 'y': 209},
])
def test_model_normalizes_observed_click_action_shapes(action):
    content = json.dumps({'thought': 'Click target 1', 'actions': [action]})
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=responses_body(content)),
    ))

    result = ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide(
        {'text': ''}, 'click target 1', [], [],
    )

    assert len(result.actions) == 1
    assert result.actions[0].type == 'click'
    assert (result.actions[0].x, result.actions[0].y) == (333, 209)


@pytest.mark.parametrize('action', [
    {'click': [333]},
    {'action': 'press', 'key': 'enter'},
    {'type': 'click', 'action': 'click', 'x': 333, 'y': 209},
])
def test_model_does_not_normalize_ambiguous_or_malformed_action_shapes(action):
    content = json.dumps({'thought': 'Click target 1', 'actions': [action]})
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=responses_body(content)),
    ))

    with pytest.raises(PlannerError, match='invalid game decision'):
        ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide(
            {'text': ''}, 'click target 1', [], [],
        )


def test_model_prompt_shows_the_required_action_json_shape():
    from game_desktop.planner import SYSTEM_PROMPT

    assert '{"type":"click","x":333,"y":209}' in SYSTEM_PROMPT


def test_model_extracts_output_text_from_output_items_when_convenience_field_is_missing():
    decision_text = '{"thought":"Read the board","outcome":"done"}'
    client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=responses_body(decision_text, include_output_text=False)),
    ))

    result = ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide(
        {'text': ''}, 'win', [], [],
    )

    assert result.outcome == 'done'


@pytest.mark.parametrize('convenience', [None, 'aggregate', 'commentary'])
def test_model_uses_final_answer_without_executing_commentary_decisions(convenience):
    commentary = '{"outcome":"continue","actions":[{"type":"click","x":999,"y":999}]}'
    final = '{"outcome":"continue","actions":[{"type":"click","x":640,"y":354}]}'
    body = responses_body(commentary, include_output_text=False)
    body['output'][0]['phase'] = 'commentary'
    body['output'].append({
        'type': 'message', 'role': 'assistant', 'phase': 'final_answer',
        'content': [{'type': 'output_text', 'text': final[:40]},
                    {'type': 'output_text', 'text': final[40:]}],
    })
    if convenience is not None:
        body['output_text'] = commentary + final if convenience == 'aggregate' else commentary
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))

    result = ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide(
        {'text': ''}, 'win', [], [],
    )

    assert len(result.actions) == 1
    assert (result.actions[0].x, result.actions[0].y) == (640, 354)


@pytest.mark.parametrize('final', [None, 'not JSON', 'prefix {"outcome":"done"}',
                                   '{"actions":[{"type":"shell"}]}'])
def test_model_never_falls_back_to_commentary_when_final_is_missing_or_invalid(final):
    body = responses_body('{"outcome":"done","actions":[]}')
    body['output'][0]['phase'] = 'commentary'
    if final is not None:
        body['output'].append({
            'type': 'message', 'role': 'assistant', 'phase': 'final_answer',
            'content': [{'type': 'output_text', 'text': final}],
        })
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))

    with pytest.raises(PlannerError):
        ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide(
            {'text': ''}, 'win', [], [],
        )


@pytest.mark.parametrize('body', [
    {'output_text': '{"outcome":"done"}'},
    responses_body('{"outcome":"done"}', include_output_text=False),
    {'output': [{'type': 'message',
                 'content': [{'type': 'output_text', 'text': '{"outcome":"done"}'}]}]},
    {'output': [{'type': 'message', 'role': 'assistant', 'phase': None,
                 'content': [{'type': 'output_text', 'text': '{"outcome":"done"}'}]}]},
])
def test_model_keeps_legacy_unphased_responses_compatible(body):
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))

    result = ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide(
        {'text': ''}, 'win', [], [],
    )

    assert result.outcome == 'done'


@pytest.mark.parametrize('role', ['user', 'developer', None])
def test_model_rejects_final_answer_from_non_assistant_messages(role):
    body = responses_body('{"outcome":"done"}')
    body['output'][0].update(phase='final_answer', role=role)
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)))

    with pytest.raises(PlannerError):
        ModelPlanner('https://model.example/v1', 'model', 'secret', client=client).decide(
            {'text': ''}, 'win', [], [],
        )


def test_rules_reader_extracts_text_and_caps_response():
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, headers={'content-type': 'text/html'}, text='<html><script>ignore()</script><h1>Rules</h1><p>Click blue targets.</p></html>')))
    text = fetch_rules('https://example.com/help', client=client)
    assert 'Click blue targets.' in text
    assert 'ignore()' not in text
    assert 'https://example.com/help' in text


def test_model_receives_bounded_session_conversation_as_task_data():
    requests = []
    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=responses_body('{"thought":"Use the safer route","actions":[]}'))
    planner = ModelPlanner('https://model.example/v1', 'model', 'secret', client=httpx.Client(transport=httpx.MockTransport(handle)))
    messages = [dict(id=index, role='assistant', content='Old update ' + str(index), status='processed') for index in range(30)]
    guidance = dict(id=30, role='user', content='Use the left route ' + 'x' * 5981, status='processing')
    messages.append(guidance)

    planner.decide({'text': ''}, 'win', [], [], messages=messages)

    context = json.loads(requests[0]['input'][1]['content'][0]['text'])
    assert len(context['conversation']) == 20
    assert sum(len(row['content']) for row in context['conversation']) <= 24000
    assert context['conversation'][-1] == guidance
    assert context['conversation'][0]['content'] == 'Old update 11'
    assert len(requests[0]['input']) == 2
    assert 'conversation' in requests[0]['input'][0]['content'][0]['text'].lower()


def test_model_history_omits_past_stored_knowledge_and_keeps_activity_context():
    requests = []
    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=responses_body('{"outcome":"done"}'))
    planner = ModelPlanner('https://model.example/v1', 'model', 'secret',
                           client=httpx.Client(transport=httpx.MockTransport(handle)))
    decision = {'id': 1, 'kind': 'decision', 'payload': {
        'rules': 'Deleted rule', 'memory': 'Edited strategy', 'thought': 'Target visible',
        'actions': [{'type': 'press', 'key': 'left'}], 'outcome': 'continue',
    }}
    completed = {'id': 2, 'kind': 'completed', 'payload': {'summary': 'Historical strategy text', 'outcome': 'done'}}
    progress = {'id': 3, 'role': 'assistant', 'content': 'Historical thought text', 'status': 'processed',
                'metadata': {'kind': 'progress'}}
    result = {'id': 4, 'role': 'assistant', 'content': 'Run finished.', 'status': 'processed',
              'metadata': {'kind': 'result'}}
    user = {'id': 5, 'role': 'user', 'content': 'Use the arrows', 'status': 'processed', 'metadata': {}}
    original = json.loads(json.dumps([decision, completed, progress, result, user]))

    planner.decide({'text': ''}, 'win', [{'kind': 'rules', 'content': 'Current rule'}], [decision, completed],
                   messages=[progress, result, user])

    system = requests[0]['input'][0]['content'][0]['text'].lower()
    context = json.loads(requests[0]['input'][1]['content'][0]['text'])
    assert context['recent_history'][0] == {
        **decision, 'payload': {key: value for key, value in decision['payload'].items()
                                if key not in ('rules', 'memory', 'thought')},
    }
    assert context['recent_history'][1] == {'id': 2, 'kind': 'completed', 'payload': {'outcome': 'done'}}
    assert [row['content'] for row in context['conversation']] == ['Run finished.', 'Use the arrows']
    assert [decision, completed, progress, result, user] == original
    assert context['memories'][0]['content'] == 'Current rule'
    assert 'authoritative' in system and 'obsolete' in system and 'edited or deleted' in system


def test_legacy_episode_projection_drops_only_manager_copied_final_knowledge():
    assert planning_episode_content(
        'Goal: Play. Result: done; steps=2; calls=3. Old strategy text',
    ) == 'Goal: Play. Result: done; steps=2; calls=3.'
    ordinary = 'Level one ended after opening the bridge.'
    assert planning_episode_content(ordinary) == ordinary


def test_model_trace_success_persists_request_screenshot_and_exact_response(tmp_path, monkeypatch):
    screenshot = b'\x89PNG\r\ntrace-image-bytes'
    response_body = json.dumps(responses_body('{"thought":"seen","outcome":"done"}'), separators=(',', ':')) + '\n'
    requests = []

    def handle(request):
        requests.append(request)
        assert trace_ids
        pending = store.get_model_trace('session-a', trace_ids[0])
        assert pending['status'] == 'pending'
        return httpx.Response(200, text=response_body)

    store = MemoryStore(tmp_path/'trace.db')
    trace_ids = []

    def started(model, endpoint, payload, screenshot_png):
        trace_id = store.add_model_trace('session-a', model, endpoint, payload, screenshot_png)
        trace_ids.append(trace_id)
        return trace_id

    def finished(trace_id, status, http_status, response_body, error):
        assert store.finish_model_trace('session-a', trace_id, status, http_status, response_body, error)

    original_json = httpx.Response.json
    def response_json(response, *args, **kwargs):
        assert trace_ids
        saved = store.get_model_trace('session-a', trace_ids[0])
        assert saved['status'] == 'response_received'
        assert saved['http_status'] == 200 and saved['response_body'] == response_body
        return original_json(response, *args, **kwargs)
    monkeypatch.setattr(httpx.Response, 'json', response_json)
    original_validate = Decision.model_validate
    def model_validate(cls, value, *args, **kwargs):
        saved = store.get_model_trace('session-a', trace_ids[0])
        assert saved['status'] == 'response_received' and saved['response_body'] == response_body
        return original_validate(value, *args, **kwargs)
    monkeypatch.setattr(Decision, 'model_validate', classmethod(model_validate))

    planner = ModelPlanner(
        'https://model.example/v1', 'vision-model', 'api-key-secret',
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )

    result = planner.decide_with_trace(
        {'png_base64': base64.b64encode(screenshot).decode('ascii'), 'text': 'Game help', 'width': 640, 'height': 480},
        'win', [{'kind': 'rules', 'content': 'arrows move'}], [], trace_started=started, trace_finished=finished,
    )

    assert result.outcome == 'done'
    trace = store.get_model_trace('session-a', trace_ids[0])
    assert trace['status'] == 'success' and trace['http_status'] == 200
    assert trace['response_body'] == response_body
    assert trace['screenshot_png'] == screenshot
    assert requests[0].url.path == '/v1/responses'
    assert requests[0].read() and json.loads(requests[0].content)['input'][1]['content'][1]['image_url'].endswith(
        base64.b64encode(screenshot).decode('ascii')
    )
    assert trace['request_json']['model'] == 'vision-model'
    assert trace['request_json']['input'][1]['content'][1]['image_url'] == '[image data stored separately]'
    posted_payload = json.loads(requests[0].content)
    saved_request = trace['request_json']
    expected_request = json.loads(json.dumps(posted_payload))
    expected_request['input'][1]['content'][1]['image_url'] = '[image data stored separately]'
    assert saved_request == expected_request
    assert trace['endpoint'] == 'https://model.example/v1/responses'
    assert saved_request['input'][0]['content'][0]['text']
    assert saved_request['text']['format']['type'] == 'json_object'
    assert saved_request['max_output_tokens'] == 2048
    assert saved_request['input'][1]['content'][0]['type'] == 'input_text'
    assert saved_request['input'][1]['content'][1]['type'] == 'input_image'
    assert 'messages' not in saved_request and 'response_format' not in saved_request
    assert 'api-key-secret' not in repr(trace)
    assert 'Authorization' not in repr(trace)
    assert requests[0].headers['Authorization'] == 'Bearer api-key-secret'


@pytest.mark.parametrize(('body', 'expected_status', 'expected_error'), [
    ('not-json', 'invalid_json', 'Invalid JSON response'),
    (json.dumps(responses_body('{"actions":[{"type":"shell"}]}')),
     'invalid_decision', 'Invalid game decision'),
])
def test_model_trace_retains_raw_invalid_reply_and_parse_category(tmp_path, body, expected_status, expected_error):
    store = MemoryStore(tmp_path/'invalid.db')
    trace_ids = []
    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'secret',
        client=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body))),
    )
    started = lambda model, endpoint, payload, screenshot: (
        trace_ids.append(store.add_model_trace('s', model, endpoint, payload, screenshot)) or trace_ids[-1]
    )
    finished = lambda trace_id, status, http_status, response_body, error: store.finish_model_trace(
        's', trace_id, status, http_status, response_body, error,
    )

    with pytest.raises(PlannerError):
        planner.decide_with_trace({'text': ''}, 'win', [], [], trace_started=started, trace_finished=finished)

    trace = store.get_model_trace('s', trace_ids[0])
    assert trace['status'] == expected_status
    assert trace['http_status'] == 200
    assert trace['response_body'] == body
    assert expected_error.lower() in trace['error'].lower()


def test_model_trace_redacts_configured_key_and_authorization_headers_from_each_response_callback(tmp_path):
    secret = 'audit-synthetic-api-key'
    basic_value = 'YXVkaXQtc3ludGhldGljLWFwaS1rZXk6c2VjcmV0'
    response_body = (
        f'upstream diagnostic: Authorization: Bearer {secret}; detail=keep-this. '
        f'Authorization: Basic {basic_value}; status=denied'
    )
    store = MemoryStore(tmp_path/'echoed-key.db')
    trace_ids = []
    callback_bodies = []
    planner = ModelPlanner(
        'https://model.example/v1', 'model', secret,
        client=httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(401, text=response_body),
        )),
    )
    started = lambda model, endpoint, payload, screenshot: (
        trace_ids.append(store.add_model_trace('session-a', model, endpoint, payload, screenshot))
        or trace_ids[-1]
    )

    def finished(trace_id, status, http_status, response_body, error):
        callback_bodies.append(response_body)
        store.finish_model_trace('session-a', trace_id, status, http_status, response_body, error)

    with pytest.raises(PlannerError):
        planner.decide_with_trace({}, 'win', [], [], trace_started=started, trace_finished=finished)

    trace = store.get_model_trace('session-a', trace_ids[0])
    assert trace['status'] == 'http_error'
    assert callback_bodies and all(body == trace['response_body'] for body in callback_bodies)
    assert secret not in trace['response_body']
    assert basic_value not in trace['response_body']
    assert 'Authorization: Bearer [REDACTED]' in trace['response_body']
    assert 'Authorization: Basic [REDACTED]' in trace['response_body']
    assert 'detail=keep-this' in trace['response_body']
    assert 'status=denied' in trace['response_body']


@pytest.mark.parametrize('headers', [
    {'x-request-id': 'gateway-request-400', 'request-id': 'less-specific-request'},
    {'request-id': 'gateway-request-400'},
])
def test_http_error_diagnostic_reports_provider_error_and_request_id_without_retry(monkeypatch, headers):
    requests = []
    sleeps = []
    finished = []
    body = json.dumps({'error': {'message': 'Upstream request failed', 'type': 'upstream_error'}})
    monkeypatch.setattr('time.sleep', sleeps.append)

    def handle(request):
        requests.append(request)
        return httpx.Response(400, text=body, headers=headers)

    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide_with_trace(
            {}, 'win', [], [], trace_started=lambda *args: 'trace-400',
            trace_finished=lambda *args: finished.append(args),
        )

    expected = (
        'Model API returned HTTP 400 (upstream_error): Upstream request failed '
        '[request_id=gateway-request-400]'
    )
    assert str(raised.value) == expected
    assert finished[-1] == ('trace-400', 'http_error', 400, body, expected)
    assert len(requests) == 1 and sleeps == []


def test_http_error_diagnostic_redacts_credentials_and_url_secrets_before_bounding():
    secret = 'diagnostic  synthetic key'
    bearer = 'synthetic-bearer-value'
    basic = 'c3ludGhldGljLWJhc2lj'
    detail = (
        f'Upstream request failed; configured={secret}; Authorization: Bearer {bearer}; '
        f'Basic {basic}; https://user:password@model.example/route?token=private#fragment; '
        + 'x' * 1000
    )
    finished = []
    response = httpx.Response(400, json={'error': {'type': 'upstream_error', 'message': detail}}, headers={
        'x-request-id': f'req-{secret} https://user:password@model.example/id?token=private#fragment ' + 'r' * 1000,
    })
    planner = ModelPlanner(
        'https://model.example/v1', 'model', secret,
        client=httpx.Client(transport=httpx.MockTransport(lambda request: response)),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide_with_trace(
            {}, 'win', [], [], trace_started=lambda *args: 'trace-400',
            trace_finished=lambda *args: finished.append(args),
        )

    diagnostic = str(raised.value)
    assert 'upstream_error' in diagnostic and 'Upstream request failed' in diagnostic
    assert 'https://model.example/route' in diagnostic
    assert '[request_id=' in diagnostic and len(diagnostic) <= 500
    assert finished[-1][4] == diagnostic
    for private_value in (secret, ' '.join(secret.split()), bearer, basic, 'Bearer', 'Basic',
                          'user:', 'password', 'token=', 'private', 'fragment', '?', '#'):
        assert private_value not in diagnostic


@pytest.mark.parametrize('body', [
    '<html>proxy error and internal details</html>', 'not-json', 'null', '[]',
    '{}', '{"error":"proxy error"}', '{"error":[]}',
    '{"error":{"type":[],"message":{}}}',
    '{"error":{"type":"' + 'x' * 100 + '","message":"<html>internal details</html>"}}',
    pytest.param('[' * 10000 + '0' + ']' * 10000, id='deeply-nested-json'),
    pytest.param(json.dumps({'error': {'message': '<a' * 16000}}), id='unclosed-html-message'),
])
def test_http_error_diagnostic_ignores_unstructured_or_html_provider_details(body):
    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(400, text=body))),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide({}, 'win', [], [])
    assert str(raised.value) == 'Model API returned HTTP 400'


def test_http_error_diagnostic_uses_provider_code_when_type_is_missing():
    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            400, json={'error': {'code': 'invalid_parameter', 'message': 'Unsupported parameter'}},
        ))),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide({}, 'win', [], [])
    assert str(raised.value) == 'Model API returned HTTP 400 (invalid_parameter): Unsupported parameter'


def test_http_error_diagnostic_replaces_unpaired_surrogates_before_saving_trace(tmp_path):
    body = json.dumps({'error': {'type': 'upstream_error', 'message': 'Upstream failed: ' + chr(0xD800)}})
    store = MemoryStore(tmp_path / 'surrogate-http-error.db')
    trace_ids = []
    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(400, text=body))),
    )
    started = lambda model, endpoint, payload, screenshot: (
        trace_ids.append(store.add_model_trace('s', model, endpoint, payload, screenshot)) or trace_ids[-1]
    )
    finished = lambda trace_id, status, http_status, response_body, error: store.finish_model_trace(
        's', trace_id, status, http_status, response_body, error,
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide_with_trace({}, 'win', [], [], trace_started=started, trace_finished=finished)
    assert str(raised.value) == 'Model API returned HTTP 400 (upstream_error): Upstream failed: ?'
    trace = store.get_model_trace('s', trace_ids[0])
    assert trace['status'] == 'http_error' and trace['http_status'] == 400
    assert trace['error'] == str(raised.value) and trace['response_body'] == body


def test_http_error_diagnostic_redacts_url_credentials_before_replacing_surrogates():
    message = ('Failed https://private-user:private-pass' + chr(0xD800)
               + 'word@model.example/route?token=private-query#private-fragment')
    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            400, text=json.dumps({'error': {'message': message}}),
        ))),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide({}, 'win', [], [])
    assert str(raised.value) == 'Model API returned HTTP 400: Failed https://model.example/route'


def test_model_trace_http_and_transport_errors_keep_safe_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setattr('time.sleep', lambda delay: None)
    store = MemoryStore(tmp_path/'errors.db')
    cases = [
        ('http_error', httpx.Response(429, text='rate limit payload'), 'HTTP 429'),
        ('http_error', httpx.Response(302, text='redirect payload'), 'HTTP 302'),
        ('network_error', httpx.ConnectError('Bearer api-key-secret https://model.example/?token=secret'), 'Network request failed'),
    ]
    for index, (expected_status, failure, expected_error) in enumerate(cases):
        trace_ids = []

        def handle(request):
            if isinstance(failure, Exception):
                raise failure
            return failure

        planner = ModelPlanner(
            'https://model.example/v1', 'model', 'api-key-secret',
            client=httpx.Client(transport=httpx.MockTransport(handle)),
        )
        started = lambda model, endpoint, payload, screenshot: (
            trace_ids.append(store.add_model_trace(f's{index}', model, endpoint, payload, screenshot)) or trace_ids[-1]
        )
        finished = lambda trace_id, status, http_status, response_body, error: store.finish_model_trace(
            f's{index}', trace_id, status, http_status, response_body, error,
        )
        with pytest.raises(PlannerError):
            planner.decide_with_trace({'text': ''}, 'win', [], [], trace_started=started, trace_finished=finished)
        trace = store.get_model_trace(f's{index}', trace_ids[0])
        assert trace['status'] == expected_status
        assert expected_error.lower() in trace['error'].lower()
        if expected_status == 'http_error':
            assert trace['http_status'] == failure.status_code and trace['response_body'] == failure.text
        else:
            assert trace['http_status'] is None and trace['response_body'] == ''
            assert 'api-key-secret' not in trace['error'] and 'Bearer' not in trace['error']


def test_planner_error_preserves_message_and_defaults_to_non_retryable():
    error = PlannerError('Missing configuration')
    assert str(error) == 'Missing configuration' and error.retryable is False
    error = PlannerError('Try again', retryable=True)
    assert str(error) == 'Try again' and error.retryable is True


@pytest.mark.parametrize('max_retries', [None, 0, 3, 5])
def test_model_planner_exposes_manager_retry_limit(max_retries):
    kwargs = {} if max_retries is None else {'max_retries': max_retries}
    planner = ModelPlanner('https://model.example/v1', 'model', 'synthetic-key', **kwargs)
    assert planner.max_retries == (3 if max_retries is None else max_retries)


@pytest.mark.parametrize(('failure_type', 'retryable'), [
    (httpx.ConnectError, True), (httpx.ReadError, True), (httpx.WriteError, True),
    (httpx.RemoteProtocolError, True), (httpx.ConnectTimeout, True),
    (httpx.ReadTimeout, True), (httpx.WriteTimeout, True), (httpx.PoolTimeout, True),
    (httpx.ProxyError, True), (httpx.UnsupportedProtocol, False),
    (httpx.LocalProtocolError, False), (httpx.TooManyRedirects, False),
])
def test_model_transport_failure_is_classified_after_one_request(monkeypatch, failure_type, retryable):
    requests = []
    sleeps = []
    started = []
    finished = []
    monkeypatch.setattr('time.sleep', sleeps.append)

    def handle(request):
        requests.append(request)
        raise failure_type('Transport failed', request=request)

    def trace_started(*args):
        started.append(args)
        return 'single-decision'

    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide_with_trace(
            {'text': ''}, 'win', [], [], trace_started=trace_started,
            trace_finished=lambda *args: finished.append(args),
        )

    assert str(raised.value) == 'Model API request failed (' + failure_type.__name__ + ')'
    assert raised.value.retryable is retryable
    assert len(requests) == 1 and sleeps == []
    assert len(started) == len(finished) == 1
    assert finished[0][0:4] == ('single-decision', 'network_error', None, '')


@pytest.mark.parametrize(('status', 'body', 'retryable'), [
    (400, {'error': {'type': 'upstream_error', 'message': 'Upstream request failed'}}, True),
    (400, {'error': {'type': 'invalid_request_error'}}, False),
    (400, {'error': {'code': 'upstream_error'}}, False),
    (400, {'error': {'type': 'upstream_error ' }}, False),
    (400, {'error': 'upstream_error'}, False),
    (400, ['upstream_error'], False),
    (400, 'not JSON', False),
    (400, '[' * 10000 + '0' + ']' * 10000, False),
    (401, {'error': {'type': 'upstream_error'}}, False),
    (403, {}, False), (404, {}, False), (302, {}, False), (422, {}, False),
    (408, {}, True), (409, {}, True), (429, {}, True),
    (500, {}, True), (502, {}, True), (503, {}, True), (504, {}, True), (599, {}, True),
], ids=['upstream-400', 'invalid-request-400', 'code-only-400', 'wrong-type-400',
        'error-string-400', 'array-400', 'not-json-400', 'deep-json-400',
        'unauthorized', 'forbidden', 'not-found', 'redirect', 'unprocessable',
        'request-timeout', 'conflict', 'rate-limit', 'server-error', 'bad-gateway',
        'unavailable', 'gateway-timeout', 'other-server-error'])
def test_model_http_failure_classification_preserves_trace_without_retry(status, body, retryable):
    requests = []
    finished = []
    raw = body if isinstance(body, str) else json.dumps(body)

    def handle(request):
        requests.append(request)
        return httpx.Response(status, text=raw)

    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide_with_trace(
            {}, 'win', [], [], trace_started=lambda *args: 'trace',
            trace_finished=lambda *args: finished.append(args),
        )
    assert raised.value.retryable is retryable
    assert len(requests) == 1
    assert finished[-1][0:4] == ('trace', 'http_error', status, raw)
    assert finished[-1][4] == str(raised.value)


@pytest.mark.parametrize('body', [
    'not JSON', '[' * 10000 + '0' + ']' * 10000, '{}',
    json.dumps(responses_body('not a JSON decision')),
    json.dumps(responses_body('```')),
    json.dumps(responses_body('[' * 10000 + '0' + ']' * 10000)),
    json.dumps(responses_body('{"actions":[{"type":"shell"}]}')),
    json.dumps(responses_body('x' * 60001)),
], ids=['not-json', 'deep-response-json', 'missing-output', 'not-decision-json',
        'malformed-fence', 'deep-decision-json', 'invalid-action', 'oversized-output'])
def test_invalid_model_reply_is_retryable_without_executing_or_retrying(body):
    requests = []
    finished = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, text=body)

    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide_with_trace(
            {}, 'win', [], [], trace_started=lambda *args: 'trace',
            trace_finished=lambda *args: finished.append(args),
        )
    assert str(raised.value) == 'Model returned an invalid game decision'
    assert raised.value.retryable is True and len(requests) == 1
    assert finished[-1][1] in ('invalid_json', 'invalid_decision')
    assert finished[-1][2:4] == (200, body)


def test_missing_api_key_is_non_retryable_and_sends_no_request():
    requests = []
    planner = ModelPlanner(
        'https://model.example/v1', 'model', '',
        client=httpx.Client(transport=httpx.MockTransport(lambda request: requests.append(request))),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide({}, 'win', [], [])
    assert str(raised.value) == 'Model API key is not configured'
    assert raised.value.retryable is False and requests == []


@pytest.mark.parametrize('failure', [
    httpx.ReadError('read failed'),
    httpx.WriteError('write failed'),
    httpx.RemoteProtocolError('connection closed after send'),
    httpx.ConnectTimeout('connect timed out'),
    httpx.ReadTimeout('read timed out'),
    httpx.WriteTimeout('write timed out'),
    httpx.PoolTimeout('pool timed out'),
    httpx.Response(302, text='redirect'),
    httpx.Response(401, text='denied'),
    httpx.Response(429, text='rate limit'),
    httpx.Response(500, text='server error'),
    httpx.Response(200, text='not JSON'),
    httpx.Response(200, json={}),
    httpx.Response(200, json=responses_body('not a JSON decision')),
    httpx.Response(200, json=responses_body('{"actions":[{"type":"shell"}]}')),
], ids=[
    'read-error', 'write-error', 'protocol-error', 'connect-timeout', 'read-timeout',
    'write-timeout', 'pool-timeout', 'redirect', 'unauthorized', 'rate-limit', 'server-error',
    'invalid-json', 'missing-decision', 'invalid-decision-json', 'invalid-decision',
])
def test_model_does_not_retry_failures_after_connection_establishment(monkeypatch, failure):
    requests = []
    sleeps = []
    monkeypatch.setattr('time.sleep', sleeps.append)

    def handle(request):
        requests.append(request)
        if isinstance(failure, Exception):
            raise failure
        return failure

    planner = ModelPlanner(
        'https://model.example/v1', 'model', 'synthetic-key',
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    with pytest.raises(PlannerError):
        planner.decide({'text': ''}, 'win', [], [])

    assert len(requests) == 1
    assert sleeps == []


@pytest.mark.parametrize('failure_type', [httpx.ConnectError, httpx.ReadError])
@pytest.mark.parametrize('secret', ['transport-synthetic-api-key', 'transport  synthetic key'])
def test_model_trace_transport_error_keeps_detail_without_secrets(monkeypatch, failure_type, secret):
    bearer = 'transport-synthetic-bearer'
    basic = 'dHJhbnNwb3J0LXN5bnRoZXRpYy1jcmVkZW50aWFs'
    message = (
        '[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol; '
        f'configured={secret}; Authorization: Bearer {bearer}; basic {basic}; '
        'https://synthetic-user:synthetic-password@model.example/v1/responses'
        '?token=synthetic-query&trace=synthetic-query-two#synthetic-fragment '
        'https://other.example/path#second-fragment; ' + 'x' * 500
    )
    finished = []
    monkeypatch.setattr('time.sleep', lambda delay: None)

    def handle(request):
        raise failure_type(message, request=request)

    planner = ModelPlanner(
        'https://model.example/v1', 'model', secret,
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    with pytest.raises(PlannerError) as raised:
        planner.decide_with_trace(
            {'text': ''}, 'win', [], [], trace_started=lambda *args: 'single-decision',
            trace_finished=lambda *args: finished.append(args),
        )

    assert str(raised.value) == f'Model API request failed ({failure_type.__name__})'
    assert len(finished) == 1
    assert finished[0][0:4] == ('single-decision', 'network_error', None, '')
    diagnostic = finished[0][4]
    assert 'Network request failed' in diagnostic
    assert failure_type.__name__ in diagnostic
    assert '[SSL: UNEXPECTED_EOF_WHILE_READING]' in diagnostic
    assert 'EOF occurred in violation of protocol' in diagnostic
    assert 'https://model.example/v1/responses' in diagnostic
    assert 'https://other.example/path' in diagnostic
    assert len(diagnostic) <= 300
    for private_value in (
        secret, ' '.join(secret.split()), bearer, basic, 'Bearer', 'basic',
        'synthetic-user', 'synthetic-password',
        'token=', 'synthetic-query', 'trace=', 'synthetic-query-two', 'synthetic-fragment',
        'second-fragment', '?', '#',
    ):
        assert private_value not in diagnostic


@pytest.mark.parametrize('url', [
    "https://synthetic-user:synthetic-pa'ssword@model.example/v1/responses"
    '?token=synthetic-query#synthetic-fragment',
    "https://model.example/v1/responses?token=synthetic-query'private-tail#synthetic-fragment",
])
@pytest.mark.parametrize(('opening', 'closing'), [('', ''), ("'", "':")])
def test_model_trace_transport_error_redacts_apostrophes_inside_urls(tmp_path, url, opening, closing):
    store = MemoryStore(tmp_path / 'apostrophe-errors.db')
    message = f'Connection to {opening}{url}{closing} failed: [SSL: UNEXPECTED_EOF_WHILE_READING]'

    def handle(request):
        raise httpx.ReadError(message, request=request)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        planner = ModelPlanner('https://model.example/v1', 'model', 'synthetic-key', client=client)
        with pytest.raises(PlannerError, match=r'^Model API request failed \(ReadError\)$'):
            planner.decide_with_trace(
                {'text': ''}, 'win', [], [],
                trace_started=lambda *args: store.add_model_trace('s', *args),
                trace_finished=lambda *args: store.finish_model_trace('s', *args),
            )

    trace = store.list_model_traces('s')[0]
    assert trace['status'] == 'network_error'
    assert (f'Connection to {opening}https://model.example/v1/responses{closing} '
            'failed: [SSL: UNEXPECTED_EOF_WHILE_READING]') in trace['error']
    for private_value in ('synthetic-user', "synthetic-pa'ssword", 'synthetic-query',
                          'private-tail', 'synthetic-fragment', '?token=', '#'):
        assert private_value not in trace['error']
