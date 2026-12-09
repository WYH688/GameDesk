import json

import pytest
from fastapi.testclient import TestClient
from game_desktop import server
from game_desktop.server import create_app
from game_desktop.manager import SessionManager
from game_desktop.memory import MemoryStore
from game_desktop.schemas import RunBudget
from game_desktop.settings import SettingsStore
from test_manager import Runtime, Planner, Desktop, until, recovered_manager


@pytest.mark.parametrize('path', ['/api/sessions', '/api/sessions/restored'])
def test_session_read_restores_blank_page_after_app_construction(tmp_path, path):
    manager = recovered_manager(tmp_path)
    desktop = manager._entries['restored'].desktop
    app = create_app(manager=manager)
    assert desktop.navigations == []
    with TestClient(app) as client:
        assert desktop.navigations == []
        assert client.get(path).status_code == 200
        assert desktop.navigations == ['http://host.docker.internal:8777/demos/targets/']
        assert client.get(path).status_code == 200
        assert len(desktop.navigations) == 1
        session = manager.get('restored')
        assert session['state'] == 'waiting'
        assert session['calls'] == session['steps'] == 0


def test_write_token_origin_and_host(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        payload = {'url': 'https://game.test', 'goal': 'Play'}
        assert client.post('/api/sessions', json=payload).status_code == 403
        token = client.get('/api/control').json()['token']
        headers = {'X-Control-Token': token}
        assert client.post('/api/sessions', json=payload, headers={**headers, 'Origin': 'https://evil.test'}).status_code == 403
        result = client.post('/api/sessions', json=payload, headers=headers)
        assert result.status_code == 200
        assert 'token' not in result.json()
        assert client.get('/api/control', headers={'Host': 'evil.test'}).status_code == 403
        assert client.get('/api/control', headers={'Host': 'host.docker.internal:8777'}).status_code == 403
        assert client.get('/demos/2048/', headers={'Host': 'host.docker.internal:8777'}).status_code == 200


def test_user_memory_and_static_console(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        assert client.get('/').status_code == 200
        token = client.get('/api/control').json()['token']
        headers = {'X-Control-Token': token}
        session = client.post('/api/sessions', headers=headers, json={'url':'https://game.test/', 'goal':'Play'}).json()
        sid = session['id']
        assert client.post(f'/api/sessions/{sid}/memory', headers=headers, json={'kind':'note','content':'Use the keyboard'}).status_code == 200
        memories = client.get(f'/api/sessions/{sid}/memory').json()
        assert memories[0]['content'] == 'Use the keyboard'
        assert client.get('/api/health').json()['model_configured']


def test_memory_edit_delete_require_token_and_matching_session(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        token = client.get('/api/control').json()['token']
        headers = {'X-Control-Token': token}
        first = client.post('/api/sessions', headers=headers, json={'url':'https://one.test/', 'goal':'Play'}).json()
        second = client.post('/api/sessions', headers=headers, json={'url':'https://one.test/', 'goal':'Play'}).json()
        memory_id = client.post(
            f"/api/sessions/{first['id']}/memory", headers=headers,
            json={'kind':'note','content':'Original'},
        ).json()['id']
        path = f"/api/sessions/{first['id']}/memory/{memory_id}"

        assert client.patch(path, json={'content':'Unauthorized'}).status_code == 403
        assert client.patch(
            f"/api/sessions/{second['id']}/memory/{memory_id}", headers=headers,
            json={'content':'Cross-session edit'},
        ).status_code == 404
        updated = client.patch(path, headers=headers, json={'content':'Edited'} )
        assert updated.status_code == 200
        assert updated.json()['content'] == 'Edited'
        assert client.delete(
            f"/api/sessions/{second['id']}/memory/{memory_id}", headers=headers,
        ).status_code == 404
        assert client.delete(path, headers=headers).status_code == 204
        assert client.get(f"/api/sessions/{first['id']}/memory").json() == []


def test_console_exposes_memory_edit_and_delete_controls(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        script = client.get('/static/app.js').text

    assert 'data-memory-edit' in script
    assert 'data-memory-delete' in script
    assert 'method: "PATCH"' in script or '"PATCH"' in script


def test_console_exposes_conversation_workbench(tmp_path):
    from html.parser import HTMLParser

    class Elements(HTMLParser):
        def __init__(self):
            super().__init__()
            self.by_id = {}

        def handle_starttag(self, tag, attributes):
            attributes = dict(attributes)
            if 'id' in attributes:
                self.by_id[attributes['id']] = (tag, attributes)

    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        html = client.get('/').text
        script = client.get('/static/app.js').text
    elements = Elements()
    elements.feed(html)
    by_id = elements.by_id
    assert by_id['conversation-messages'][1]['role'] == 'log'
    assert by_id['conversation-form'][0] == 'form'
    assert by_id['conversation-input'][0] == 'textarea'
    assert by_id['conversation-input'][1]['maxlength'] == '6000'
    assert by_id['open-settings'][0] == 'button'
    for name in ('conversation', 'context', 'memory', 'events'):
        tab = by_id[f'tab-{name}'][1]
        panel = by_id[f'panel-{name}'][1]
        assert tab['data-panel'] == name
        assert tab['aria-controls'] == f'panel-{name}'
        assert panel['aria-labelledby'] == f'tab-{name}'
        assert tab['aria-selected'] == str(name == 'conversation').lower()
        assert ('hidden' in panel) == (name != 'conversation')
    for retained in ('desktop-viewer', 'goal-text', 'rules-list', 'memory-list', 'event-list',
                     'manual-control', 'refresh-screen', 'open-viewer'):
        assert retained in by_id
    assert 'function loadMessages(sessionId)' in script
    assert 'function sendMessage(sessionId, content)' in script
    assert 'function renderMessages(messages)' in script


def test_console_exposes_global_settings(tmp_path):
    from html.parser import HTMLParser

    class Elements(HTMLParser):
        def __init__(self):
            super().__init__()
            self.by_id = {}

        def handle_starttag(self, tag, attributes):
            attributes = dict(attributes)
            if 'id' in attributes:
                self.by_id[attributes['id']] = (tag, attributes)

    store = SettingsStore(tmp_path/'config.json', tmp_path/'key.dpapi', environ={
        'OPENAI_API_KEY': 'contract-private-value',
    })
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager, settings=store)) as client:
        html = client.get('/').text
        public = client.get('/api/settings').json()
    elements = Elements()
    elements.feed(html)
    by_id = elements.by_id
    assert by_id['settings-dialog'][1]['aria-labelledby'] == 'settings-title'
    assert by_id['settings-form'][0] == 'form'
    for field in ('base-url', 'model', 'vision', 'json-mode', 'timeout'):
        assert by_id[f'settings-{field}'][0] == 'input'
    assert by_id['settings-json-mode'][1]['type'] == 'checkbox'
    for prefix in ('settings-', 'create-', ''):
        for field, maximum in (('max-steps', '1000'), ('max-calls', '1000'), ('max-seconds', '3600')):
            control = by_id[prefix + field][1]
            assert control['type'] == 'number'
            assert control['min'] == '1' and control['max'] == maximum
    key = by_id['settings-api-key'][1]
    assert key['type'] == 'password' and not key.get('value')
    assert by_id['api-key-form'][0] == 'form'
    for identifier in ('settings-key-status', 'settings-key-source', 'settings-key-note',
                       'settings-load-status', 'settings-feedback', 'settings-key-feedback',
                       'budget-feedback', 'budget-save', 'settings-save', 'settings-key-clear'):
        assert identifier in by_id
    for field in ('base-url', 'model', 'vision', 'json-mode', 'request-timeout', 'default-budget'):
        assert f'settings-source-{field}' in by_id
    assert public['has_api_key'] is True and public['api_key_source'] == 'environment'
    assert not ({'api_key', 'secret', 'encrypted_key'} & public.keys())
    assert 'contract-private-value' not in json.dumps(public) + html


@pytest.fixture
def api(tmp_path):
    settings = SettingsStore(tmp_path/'config.json', tmp_path/'.secrets'/'api-key.dpapi',
                             protector=lambda value: 'fake-ciphertext', environ={})
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager, settings=settings)) as client:
        headers = {'X-Control-Token': client.get('/api/control').json()['token']}
        yield client, headers, manager, settings


def create_ready(client, headers, manager, **values):
    result = client.post('/api/sessions', headers=headers,
                         json={'url': 'https://game.test/', 'goal': 'Play', **values})
    assert result.status_code == 200
    sid = result.json()['id']
    until(lambda: manager.get(sid)['state'] == 'ready')
    return sid


def test_session_memory_routes_check_existence_and_isolate_same_url_rules_and_notes(api):
    client, headers, manager, _ = api
    for method, suffix, payload in (
        ('GET', '', None), ('POST', '', {'kind': 'rules', 'content': 'Rule'}),
        ('PATCH', '/1', {'content': 'Change'}), ('DELETE', '/1', None),
    ):
        assert client.request(method, '/api/sessions/missing/memory' + suffix, headers=headers,
                              **({'json': payload} if payload is not None else {})).status_code == 404
    first = create_ready(client, headers, manager, rules_text='First initial rule')
    second = create_ready(client, headers, manager, rules_text='Second initial rule')
    gid = manager.get(first)['game_id']
    manager.store.add_memory(gid, 'rules', 'Legacy hidden rule')
    path = f'/api/sessions/{first}/memory'
    for kind, content in (('rules', 'First added rule'), ('note', 'First private note')):
        result = client.post(path, headers=headers, json={'kind': kind, 'content': content})
        assert result.status_code == 200
        assert set(result.json()) == {'id'}
    rows = client.get(path).json()
    assert {row['content'] for row in rows} == {'First initial rule', 'First added rule', 'First private note'}
    assert all(row['session_id'] == first and 'game_id' not in row for row in rows)
    assert [row['content'] for row in client.get(f'/api/sessions/{second}/memory').json()] == ['Second initial rule']
    assert client.post(path, headers=headers, json={'kind': 'rules', 'content': '  '}).status_code == 409
    assert client.get(path).json() == rows


@pytest.mark.parametrize(('method', 'suffix', 'payload'), [
    ('POST', '', {'kind': 'rules', 'content': 'New rule'}),
    ('PATCH', '/1', {'content': 'Changed rule'}), ('DELETE', '/1', None),
])
def test_session_memory_writes_require_existing_token_and_origin(api, method, suffix, payload):
    client, headers, manager, _ = api
    sid = create_ready(client, headers, manager)
    path = f'/api/sessions/{sid}/memory' + suffix
    for forbidden in ({}, {**headers, 'Origin': 'https://evil.test'}, {**headers, 'Host': 'evil.test'}):
        assert client.request(method, path, headers=forbidden, json=payload).status_code == 403
    assert manager.get(sid)['memories'] == []


@pytest.mark.parametrize(('method', 'suffix'), [('GET', ''), ('POST', ''), ('PATCH', '/1'), ('DELETE', '/1')])
def test_url_memory_routes_are_retired_without_changing_legacy_archive(api, method, suffix):
    client, headers, manager, _ = api
    legacy = manager.store.add_memory('legacy-game', 'rules', 'Keep archived rule')
    path = '/api/games/legacy-game/memory' + suffix
    if method != 'GET':
        assert client.request(method, path, json={'content': 'Attempt'}).status_code == 403
    response = client.request(method, path, headers=headers, json={'kind': 'rules', 'content': 'Attempt'})
    assert response.status_code == 410
    assert '/api/sessions/' in response.json()['detail']
    assert [row['id'] for row in manager.store.recall('legacy-game')] == [legacy]


def test_session_memory_get_keeps_existing_hundred_record_limit(api):
    client, headers, manager, _ = api
    sid = create_ready(client, headers, manager)
    for index in range(105):
        manager.store.add_session_memory(sid, 'note', str(index))
    response = client.get(f'/api/sessions/{sid}/memory')
    assert response.status_code == 200
    assert len(response.json()) == 100
    assert response.json()[0]['content'] == '104'


@pytest.mark.parametrize('kind', ['rule', 'rules'])
def test_legacy_notice_clears_after_successful_rule_save_and_stays_clear_after_delete_restart(tmp_path, kind):
    from game_desktop.memory import game_key
    path = tmp_path/'legacy-notice.db'
    store = MemoryStore(path)
    gid = game_key('https://game.test/')
    store.add_memory(gid, 'rules', 'Legacy archived rule')
    store.save_session(dict(id='legacy', game_id=gid, url='https://game.test/', goal='Play',
                            state='ready', budget=RunBudget().model_dump()))
    manager = SessionManager(store, Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        headers = {'X-Control-Token': client.get('/api/control').json()['token']}
        path_api = '/api/sessions/legacy/memory'
        notice = client.get('/api/sessions/legacy').json()['memory_scope_notice']
        assert notice
        failed = client.post(path_api, headers=headers, json={'kind': kind, 'content': ' '})
        assert failed.status_code == 409
        client.post(path_api, headers=headers, json={'kind': 'note', 'content': 'Private note'})
        assert client.get('/api/sessions/legacy').json()['memory_scope_notice'] == notice
        assert store.get_session('legacy')['memory_scope_notice'] == notice

        saved = client.post(path_api, headers=headers, json={'kind': kind, 'content': 'Current rule'})

        assert saved.status_code == 200
        assert client.get('/api/sessions/legacy').json()['memory_scope_notice'] == ''
        assert store.get_session('legacy')['memory_scope_notice'] == ''
        assert store.get_session('legacy')['memory_scope_initialized'] is True
        assert client.delete(path_api + '/' + str(saved.json()['id']), headers=headers).status_code == 204
    reopened = SessionManager(MemoryStore(path), Runtime(), Planner(), desktop_factory=Desktop)
    try:
        assert reopened.get('legacy')['memory_scope_notice'] == ''
        assert not any(row['kind'] in ('rule', 'rules') for row in reopened.get('legacy')['memories'])
    finally:
        reopened.shutdown()


@pytest.mark.parametrize(('method', 'path', 'payload'), [
    ('POST', '/api/sessions/missing/messages', {'content': 'hello'}),
    ('PATCH', '/api/sessions/missing/budget', {'max_calls': 1}),
    ('PATCH', '/api/settings', {'model': 'changed'}),
    ('PUT', '/api/settings/api-key', {'api_key': 'fake-submitted-secret'}),
    ('DELETE', '/api/settings/api-key', None),
])
def test_new_writes_require_token_origin_and_host(api, method, path, payload):
    client, headers, manager, settings = api
    before = settings.public()
    planner = manager.planner
    for forbidden in ({}, {**headers, 'Origin': 'https://evil.test'},
                      {**headers, 'Host': 'evil.test'}):
        assert client.request(method, path, headers=forbidden, json=payload).status_code == 403
    assert settings.public() == before
    assert manager.planner is planner
    assert not settings._config_path.exists()
    assert not settings._secret_path.exists()


def test_message_routes_check_session_and_queue_without_actions(api):
    client, headers, manager, _ = api
    for method in ('GET', 'POST'):
        assert client.request(method, '/api/sessions/missing/messages', headers=headers,
                              **({'json': {'content': 'hello'}} if method == 'POST' else {})).status_code == 404
    first = create_ready(client, headers, manager)
    second = create_ready(client, headers, manager)
    result = client.post(f'/api/sessions/{first}/messages', headers=headers,
                         json={'content': '  Use the arrows\n'})
    assert result.status_code == 200
    message = result.json()
    assert message['content'] == 'Use the arrows'
    assert message['role'] == 'user' and message['status'] == 'queued'
    assert message['session_id'] == first
    assert client.get(f'/api/sessions/{first}/messages').json() == [message]
    assert client.get(f'/api/sessions/{second}/messages').json() == []
    assert manager.get(first)['state'] == 'ready'
    assert manager._entries[first].desktop.inputs == []


def test_waiting_message_api_accepts_saved_instruction_without_model(api):
    client, headers, manager, _ = api
    sid = create_ready(client, headers, manager)
    manager._entries[sid].data['state'] = 'waiting'
    manager.update_planner(None)
    response = client.post(f'/api/sessions/{sid}/messages', headers=headers,
                           json={'content': 'Continue the original goal'})
    assert response.status_code == 200
    assert response.json()['status'] == 'queued'
    assert client.get(f'/api/sessions/{sid}/messages').json() == [response.json()]
    session = client.get(f'/api/sessions/{sid}').json()
    assert session['state'] == 'waiting' and not session['busy']
    assert 'API key' in session['error']


def test_message_history_is_latest_bounded_and_chronological(api):
    client, headers, manager, _ = api
    sid = create_ready(client, headers, manager)
    for index in range(105):
        manager.store.add_conversation_message(sid, 'user', str(index))
    rows = client.get(f'/api/sessions/{sid}/messages').json()
    assert len(rows) == 100
    assert [row['content'] for row in rows] == [str(index) for index in range(5, 105)]
    assert [row['id'] for row in rows] == sorted(row['id'] for row in rows)


def test_model_trace_read_routes_return_summaries_details_and_png_for_owner_only(api):
    client, headers, manager, _ = api
    first = create_ready(client, headers, manager)
    second = create_ready(client, headers, manager)
    request = {'messages': [{'role': 'user', 'content': 'Inspect the board'}]}
    screenshot = b'\x89PNG\r\n\x1a\nimage-data'
    trace_id = manager.store.add_model_trace(
        first, 'vision-model', 'https://model.test/v1/chat/completions', request, screenshot
    )

    traces_path = f'/api/sessions/{first}/traces'
    rows = client.get(traces_path).json()
    assert len(rows) == 1
    assert rows[0]['id'] == trace_id
    assert rows[0]['status'] == 'pending'
    assert not {'request_json', 'response_body', 'screenshot_png'} & rows[0].keys()

    assert manager.store.finish_model_trace(
        first, trace_id, 'completed', http_status=200, response_body='response payload'
    ) is True
    detail_path = f'{traces_path}/{trace_id}'
    detail = client.get(detail_path)
    assert detail.status_code == 200
    assert detail.json()['request_json'] == request
    assert detail.json()['response_body'] == 'response payload'
    assert 'screenshot_png' not in detail.json()
    image = client.get(detail_path + '/screenshot')
    assert image.status_code == 200
    assert image.headers['content-type'] == 'image/png'
    assert image.content == screenshot

    assert client.get(f'/api/sessions/missing/traces').status_code == 404
    assert client.get(f'/api/sessions/missing/traces/{trace_id}').status_code == 404
    assert client.get(f'/api/sessions/missing/traces/{trace_id}/screenshot').status_code == 404
    assert client.get(f'/api/sessions/{second}/traces/{trace_id}').status_code == 404
    assert client.get(f'/api/sessions/{second}/traces/{trace_id}/screenshot').status_code == 404


def test_deleting_session_removes_model_traces_via_api(api):
    client, headers, manager, _ = api
    first = create_ready(client, headers, manager)
    second = create_ready(client, headers, manager)
    trace_id = manager.store.add_model_trace(first, 'model-a', '/chat', {'prompt': 'One'}, b'one')
    other_trace_id = manager.store.add_model_trace(second, 'model-b', '/chat', {'prompt': 'Two'}, b'two')

    deleted = client.delete(f'/api/sessions/{first}', headers=headers)

    assert deleted.status_code == 200
    assert client.get(f'/api/sessions/{first}/traces').status_code == 404
    assert manager.store.get_model_trace(first, trace_id) is None
    assert manager.store.get_model_trace(second, other_trace_id)['session_id'] == second


@pytest.mark.parametrize('payload', [
    {'content': '  '}, {'content': 'x' * 6001}, {'content': 5},
    {'content': 'hello', 'actions': []},
])
def test_message_api_rejects_invalid_contract_without_mutation(api, payload):
    client, headers, manager, _ = api
    sid = create_ready(client, headers, manager)
    assert client.post(f'/api/sessions/{sid}/messages', headers=headers, json=payload).status_code == 422
    assert client.get(f'/api/sessions/{sid}/messages').json() == []


def test_budget_patch_and_optional_start_preserve_saved_limits(api):
    client, headers, manager, _ = api
    assert client.patch('/api/sessions/missing/budget', headers=headers, json={}).status_code == 404
    sid = create_ready(client, headers, manager)
    path = f'/api/sessions/{sid}'
    budget = RunBudget(max_steps=2, max_calls=1, max_seconds=10).model_dump()
    response = client.patch(path+'/budget', headers=headers, json=budget)
    assert response.status_code == 200 and response.json()['budget'] == budget
    assert manager.store.get_session(sid)['budget'] == budget
    for bad in ({'max_calls': 0}, {'max_steps': True}, {'unknown': 1}):
        assert client.patch(path+'/budget', headers=headers, json=bad).status_code == 422
    assert client.post(path+'/start', headers=headers).status_code == 200
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['active_budget'] == budget
    explicit = RunBudget(max_steps=1, max_calls=1, max_seconds=10).model_dump()
    assert client.post(path+'/start', headers=headers, json=explicit).status_code == 200
    until(lambda: not manager.is_busy(sid))
    assert manager.store.get_session(sid)['budget'] == explicit


def test_settings_defaults_apply_only_when_session_budget_omitted(api):
    client, headers, manager, settings = api
    defaults = RunBudget(max_steps=7, max_calls=3, max_seconds=80).model_dump()
    settings.update({'default_budget': defaults})
    sid = create_ready(client, headers, manager)
    assert manager.get(sid)['budget'] == defaults
    explicit = RunBudget().model_dump()
    sid = create_ready(client, headers, manager, budget=explicit)
    assert manager.get(sid)['budget'] == explicit


def test_settings_public_patch_and_internal_planner_refresh(api):
    client, headers, manager, settings = api
    assert client.get('/api/settings').json() == settings.public()
    key_response = client.put('/api/settings/api-key', headers=headers,
                              json={'api_key': '  replacement-fake-secret  '})
    assert key_response.status_code == 200
    assert key_response.json()['has_api_key'] is True
    assert key_response.json()['api_key_source'] == 'dpapi'
    assert manager.planner.api_key == 'replacement-fake-secret'
    assert manager.planner.json_mode is True
    assert manager.planner.max_retries == 3
    previous = manager.planner
    response = client.patch('/api/settings', headers=headers, json={
        'base_url': 'https://model.test/v1', 'model': ' test-model ', 'vision': False,
        'json_mode': False, 'max_retries': 0,
        'request_timeout': 12, 'default_budget': {'max_calls': 2},
    })
    assert response.status_code == 200
    assert manager.planner is not previous
    assert manager.planner.base_url == 'https://model.test/v1'
    assert manager.planner.model == 'test-model' and manager.planner.vision is False
    assert manager.planner.timeout == 12
    assert manager.planner.json_mode is False
    assert manager.planner.max_retries == 0
    assert response.json()['max_retries'] == 0
    assert response.json()['sources']['max_retries'] == 'config'
    assert response.json()['read_only']['max_retries'] is False
    assert json.loads(settings._config_path.read_text())['max_retries'] == 0
    assert response.json()['json_mode'] is False
    assert response.json()['sources']['json_mode'] == 'config'
    assert response.json()['read_only']['json_mode'] is False
    assert json.loads(settings._config_path.read_text())['json_mode'] is False
    assert manager.planner.api_key == 'replacement-fake-secret'
    assert json.loads(settings._config_path.read_text())['default_budget']['max_calls'] == 2
    for text in (key_response.text, response.text, client.get('/api/settings').text):
        assert 'replacement-fake-secret' not in text and 'fake-ciphertext' not in text
    cleared = client.delete('/api/settings/api-key', headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()['has_api_key'] is False
    assert cleared.json()['api_key_source'] == 'none'
    assert manager.planner is None


@pytest.mark.parametrize(('path', 'method', 'payload'), [
    ('/api/settings', 'PATCH', {'api_key': 'submitted-fake-secret'}),
    ('/api/settings', 'PATCH', {'unknown': {'api_key': 'submitted-fake-secret'}}),
    ('/api/settings', 'PATCH', {'model': {'api_key': 'submitted-fake-secret'}}),
    ('/api/settings', 'PATCH', {'vision': 'submitted-fake-secret'}),
    ('/api/settings', 'PATCH', {'json_mode': 'submitted-fake-secret'}),
    ('/api/settings', 'PATCH', {'json_mode': 0}),
    ('/api/settings', 'PATCH', {'max_retries': 'submitted-fake-secret'}),
    ('/api/settings', 'PATCH', {'max_retries': True}),
    ('/api/settings', 'PATCH', {'max_retries': 1.5}),
    ('/api/settings', 'PATCH', {'max_retries': -1}),
    ('/api/settings', 'PATCH', {'max_retries': 11}),
    ('/api/settings', 'PATCH', {'default_budget': {'max_calls': 'submitted-fake-secret'}}),
    ('/api/settings', 'PATCH', ['submitted-fake-secret']),
    ('/api/settings/api-key', 'PUT', {'api_key': {'nested': 'submitted-fake-secret'}}),
    ('/api/settings/api-key', 'PUT', {'api_key': ['submitted-fake-secret']}),
    ('/api/settings/api-key', 'PUT', {'api_key': 123}),
    ('/api/settings/api-key', 'PUT', {'api_key': ' '}),
    ('/api/settings/api-key', 'PUT', {'api_key': 'submitted-fake-secret', 'unknown': 1}),
    ('/api/settings/api-key', 'PUT', ['submitted-fake-secret']),
])
def test_settings_validation_errors_never_echo_inputs(api, path, method, payload, caplog):
    client, headers, manager, settings = api
    before = settings.public()
    planner = manager.planner
    response = client.request(method, path, headers=headers, json=payload)
    assert response.status_code == 422
    assert 'submitted-fake-secret' not in response.text
    assert 'submitted-fake-secret' not in caplog.text
    assert settings.public() == before and manager.planner is planner
    assert not settings._config_path.exists() and not settings._secret_path.exists()


@pytest.mark.parametrize('path', ['/api/settings', '/api/settings/api-key'])
def test_malformed_settings_json_is_sanitized(api, path):
    client, headers, _, _ = api
    response = client.request('PUT' if path.endswith('api-key') else 'PATCH', path,
                              headers={**headers, 'Content-Type': 'application/json'},
                              content='{"api_key":"submitted-fake-secret",')
    assert response.status_code == 422
    assert 'submitted-fake-secret' not in response.text


def test_settings_environment_locks_preserve_planner_and_files(tmp_path):
    settings = SettingsStore(tmp_path/'config.json', tmp_path/'secret', environ={
        'OPENAI_MODEL': 'locked-model', 'OPENAI_API_KEY': 'environment-fake-secret',
    }, protector=lambda value: pytest.fail('Immutable key must not be protected'))
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager, settings=settings)) as client:
        headers = {'X-Control-Token': client.get('/api/control').json()['token']}
        planner = manager.planner
        public = client.get('/api/settings').json()
        assert public['key_read_only'] and public['read_only']['model']
        for method, path, payload in (
            ('PATCH', '/api/settings', {'model': 'different'}),
            ('PUT', '/api/settings/api-key', {'api_key': 'submitted-fake-secret'}),
            ('DELETE', '/api/settings/api-key', None),
        ):
            response = client.request(method, path, headers=headers, json=payload)
            assert response.status_code == 409
            assert 'fake-secret' not in response.text
        assert manager.planner is planner and settings.public() == public
        assert not settings._config_path.exists() and not settings._secret_path.exists()


def test_key_storage_failure_returns_generic_error_and_preserves_state(tmp_path, caplog):
    def broken_protector(value):
        raise RuntimeError('unsafe diagnostic: ' + value)

    settings = SettingsStore(tmp_path/'config.json', tmp_path/'secret',
                             protector=broken_protector, environ={})
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager, settings=settings)) as client:
        headers = {'X-Control-Token': client.get('/api/control').json()['token']}
        planner = manager.planner
        response = client.put('/api/settings/api-key', headers=headers,
                              json={'api_key': 'submitted-fake-secret'})
        assert response.status_code == 500
        assert 'submitted-fake-secret' not in response.text + caplog.text
        assert response.json() == {'detail': 'Unable to update settings'}
        assert manager.planner is planner and not settings.public()['has_api_key']


def test_load_manager_and_app_share_injected_settings(tmp_path, monkeypatch):
    settings = SettingsStore(tmp_path/'config.json', tmp_path/'secret', environ={
        'OPENAI_API_KEY': 'launcher-fake-secret', 'VGA_API_KEY_SOURCE': 'dpapi',
    })
    settings.update({'model': 'shared-model'})
    monkeypatch.setenv('VGA_DATA_DIR', str(tmp_path/'data'))
    monkeypatch.setattr(server, 'DockerRuntime', lambda *args, **kwargs: Runtime())
    manager = server.load_manager(settings=settings)
    assert manager.planner.model == 'shared-model'
    assert manager.planner.api_key == 'launcher-fake-secret'
    with TestClient(create_app(manager=manager)) as client:
        assert client.app.state.settings is settings
        assert client.get('/api/settings').json() == settings.public()


def test_saved_settings_disable_future_planner_if_initialization_fails(api, monkeypatch, caplog):
    client, headers, manager, settings = api
    original = manager.planner
    original.gate.clear()
    sid = create_ready(client, headers, manager)
    path = f'/api/sessions/{sid}'
    assert client.post(path+'/start', headers=headers,
                       json={'max_calls': 1}).status_code == 200
    assert original.entered.wait(2)

    def broken_planner(**config):
        raise RuntimeError('unsafe constructor diagnostic ' + config['api_key'])

    monkeypatch.setattr(server, 'ModelPlanner', broken_planner)
    try:
        response = client.put('/api/settings/api-key', headers=headers,
                              json={'api_key': 'submitted-fake-secret'})
        assert response.status_code == 503
        assert response.json() == {'detail':
            'Settings were saved, but the model could not initialize. New starts are disabled.'}
        assert 'submitted-fake-secret' not in response.text + caplog.text
        assert manager.planner is None
        assert settings.public()['has_api_key'] is True
    finally:
        original.gate.set()
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['calls'] == manager.get(sid)['steps'] == 1
    assert len(manager._entries[sid].desktop.inputs) == 1
    assert client.post(path+'/start', headers=headers).status_code == 409


def test_model_settings_without_key_leave_planner_unconfigured(api):
    client, headers, manager, _ = api
    response = client.patch('/api/settings', headers=headers, json={'model': 'new-model'})
    assert response.status_code == 200
    assert manager.planner is None
    assert response.json()['has_api_key'] is False


def test_injected_manager_without_settings_keeps_planner_and_reports_unavailable(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), Planner(), desktop_factory=Desktop)
    original = manager.planner
    with TestClient(create_app(manager=manager)) as client:
        headers = {'X-Control-Token': client.get('/api/control').json()['token']}
        assert client.get('/api/settings').status_code == 503
        assert client.patch('/api/settings', headers=headers, json={'model': 'test'}).status_code == 503
        assert client.put('/api/settings/api-key', headers=headers,
                          json={'api_key': 'fake-secret'}).status_code == 503
        assert client.delete('/api/settings/api-key', headers=headers).status_code == 503
        assert manager.planner is original
