from concurrent.futures import ThreadPoolExecutor
import json

import pytest


def test_has_queued_user_messages(tmp_path):
    store = MemoryStore(tmp_path / 'queue.db')
    assert not store.has_queued_user_messages('s1')
    store.add_conversation_message('other', 'user', 'Other session')
    store.add_conversation_message('s1', 'assistant', 'Result')
    store.add_conversation_message('s1', 'user', 'Old instruction', status='processed')
    assert not store.has_queued_user_messages('s1')
    queued = store.add_conversation_message('s1', 'user', 'New instruction')
    assert store.has_queued_user_messages('s1')
    assert not store.has_queued_user_messages('s1', after_id=queued['id'])
    assert store.has_queued_user_messages('s1', after_id=queued['id'] - 1)
    store.claim_pending_messages('s1')
    assert not store.has_queued_user_messages('s1')
    store.finish_messages([queued['id']], 'queued')
    assert store.has_queued_user_messages('s1')

from game_desktop.memory import MemoryStore, game_key


def test_recall_session_can_exclude_model_strategies_before_candidate_limit(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    rule_id = store.add_session_memory('s1', 'rules', 'Look ahead', 'user')
    user_strategy_id = store.add_session_memory('s1', 'strategy', 'Choose the open gate', 'user')
    model_rule_id = store.add_session_memory('s1', 'rule', 'Wait for the signal', 'model:test')
    for index in range(250):
        store.add_session_memory('s1', 'strategy', f'Gate play {index}', 'model:test')
    assert all(row['source'] == 'model:test' for row in store.recall_session('s1', limit=3))
    filtered = store.recall_session('s1', 'gate', limit=3, exclude_model_strategies=True)
    assert [row['id'] for row in filtered] == [user_strategy_id, model_rule_id, rule_id]


def test_game_key_normalizes_host_port_and_fragment():
    assert game_key('https://EXAMPLE.com:443/game#help') == game_key('https://example.com/game')
    assert game_key('https://example.com/other') != game_key('https://example.com/game')


def test_rules_persist_across_store_instances_and_are_game_scoped(tmp_path):
    path = tmp_path / 'memory.sqlite'
    first = MemoryStore(path)
    game = game_key('https://example.com/game')
    first.add_memory(game, 'rules', 'Press arrows to move.', 'https://example.com/help')
    first.add_memory('other', 'rules', 'Private other game', 'user')
    recalled = MemoryStore(path).recall(game)
    assert len(recalled) == 1
    assert recalled[0]['source'] == 'https://example.com/help'
    assert recalled[0]['content'] == 'Press arrows to move.'


def test_sessions_events_and_episodes_persist(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    store.save_session({'id': 's1', 'game_id': 'g1', 'state': 'ready', 'url': 'https://example.com', 'goal': 'win'})
    store.event('s1', 'decision', {'actions': [{'type': 'press', 'key': 'up'}]})
    store.add_episode('g1', 's1', 'Up avoided obstacles.', 'won')
    assert store.get_session('s1')['state'] == 'ready'
    assert store.sessions()[0]['id'] == 's1'
    assert store.events('s1')[0]['payload']['actions'][0]['key'] == 'up'
    assert any('Up avoided' in row['content'] for row in store.recall('g1'))


def test_concurrent_writes_are_atomic_and_deduplicated(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: store.add_memory('g1', 'rules', 'same rule', 'page'), range(12)))
    assert len(store.recall('g1')) == 1


def test_update_memory_preserves_its_game_kind_and_source(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    memory_id = store.add_memory('g1', 'rules', 'Old rule', 'https://game.test/help')

    store.update_memory('g1', memory_id, 'Corrected rule')

    assert store.recall('g1') == [{
        'id': memory_id,
        'game_id': 'g1',
        'kind': 'rules',
        'content': 'Corrected rule',
        'source': 'https://game.test/help',
        'created_at': store.recall('g1')[0]['created_at'],
    }]


def test_memory_edits_cannot_cross_game_boundaries(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    memory_id = store.add_memory('g1', 'note', 'Private note')

    assert store.update_memory('g2', memory_id, 'Changed elsewhere') is None
    assert store.delete_memory('g2', memory_id) is False
    assert store.recall('g1')[0]['content'] == 'Private note'


def test_memory_edit_validates_content_and_deduplicates(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    first = store.add_memory('g1', 'note', 'First')
    second = store.add_memory('g1', 'note', 'Second')

    import pytest
    with pytest.raises(ValueError, match='empty'):
        store.update_memory('g1', first, '  ')
    with pytest.raises(ValueError, match='identical'):
        store.update_memory('g1', first, 'Second')
    assert store.recall('g1')[0]['id'] == second


def test_delete_memory_removes_only_selected_record(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    selected = store.add_memory('g1', 'note', 'Remove me')
    keep = store.add_memory('g1', 'rules', 'Keep this')

    assert store.delete_memory('g1', selected) is True
    assert store.delete_memory('g1', selected) is False
    assert [row['id'] for row in store.recall('g1')] == [keep]


def test_conversation_messages_persist_and_are_session_scoped(tmp_path):
    path = tmp_path / 'memory.sqlite'
    first = MemoryStore(path)
    first_message = first.add_conversation_message(
        's1', 'user', 'How do I move?', metadata={'source': 'typed'}
    )
    first.add_conversation_message('s2', 'user', 'Different session')

    rows = MemoryStore(path).conversation_messages('s1')

    assert len(rows) == 1
    assert rows[0]['id'] == first_message['id']
    assert rows[0]['session_id'] == 's1'
    assert rows[0]['role'] == 'user'
    assert rows[0]['content'] == 'How do I move?'
    assert rows[0]['status'] == 'queued'
    assert rows[0]['metadata'] == {'source': 'typed'}


def test_conversation_limit_returns_latest_messages_in_chronological_order(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    rows = [store.add_conversation_message('s1', 'user', f'Guidance {index}') for index in range(5)]

    recent = store.conversation_messages('s1', limit=3)

    assert [row['id'] for row in recent] == [row['id'] for row in rows[-3:]]
    assert [row['content'] for row in recent] == ['Guidance 2', 'Guidance 3', 'Guidance 4']


def test_conversation_message_rejects_invalid_roles(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')

    import pytest
    with pytest.raises(ValueError, match='role'):
        store.add_conversation_message('s1', 'system', 'Not an allowed role')


def test_conversation_message_rejects_unhashable_status_with_value_error(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')

    import pytest
    with pytest.raises(ValueError, match='status'):
        store.add_conversation_message('s1', 'user', 'Invalid status', status=[])


def test_claim_and_finish_messages_only_affect_eligible_rows_in_session(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    pending = store.add_conversation_message('s1', 'user', 'Pending')
    assistant = store.add_conversation_message('s1', 'assistant', 'Reply')
    completed = store.add_conversation_message('s1', 'user', 'Already done', status='processed')
    other_session = store.add_conversation_message('s2', 'user', 'Other session')

    claimed = store.claim_pending_messages('s1')

    assert [row['id'] for row in claimed] == [pending['id']]
    statuses = {row['id']: row['status'] for row in store.conversation_messages('s1')}
    assert statuses == {
        pending['id']: 'processing',
        assistant['id']: 'queued',
        completed['id']: 'processed',
    }
    assert store.conversation_messages('s2')[0]['status'] == 'queued'

    store.finish_messages([pending['id']], 'processed')
    store.finish_messages([completed['id']], 'queued', error='temporary failure')

    rows = {row['id']: row for row in store.conversation_messages('s1')}
    assert rows[pending['id']]['status'] == 'processed'
    assert rows[completed['id']]['status'] == 'queued'
    assert rows[completed['id']]['error'] == 'temporary failure'
    other_rows = store.conversation_messages('s2')
    assert other_rows[0]['id'] == other_session['id']
    assert other_rows[0]['status'] == 'queued'


def test_store_startup_requeues_abandoned_user_messages(tmp_path):
    path = tmp_path / 'memory.sqlite'
    first = MemoryStore(path)
    user_message = first.add_conversation_message('s1', 'user', 'Interrupted', status='processing')
    assistant_message = first.add_conversation_message('s1', 'assistant', 'Reply', status='processing')

    reopened = MemoryStore(path)
    rows = {row['id']: row for row in reopened.conversation_messages('s1')}

    assert rows[user_message['id']]['status'] == 'queued'
    assert rows[assistant_message['id']]['status'] == 'processing'


def test_delete_session_removes_messages_and_events_but_keeps_game_memories(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    store.save_session({'id': 's1', 'game_id': 'g1', 'state': 'ready'})
    store.add_conversation_message('s1', 'user', 'Delete this conversation')
    store.event('s1', 'decision', {'step': 1})
    trace_id = store.add_model_trace(
        's1', 'model-a', 'https://model.test/v1', {'prompt': 'Delete this trace'}, b'png-data'
    )
    memory_id = store.add_memory('g1', 'rules', 'Keep this game memory')

    store.delete_session('s1')

    assert store.conversation_messages('s1') == []
    assert store.events('s1') == []
    assert store.get_model_trace('s1', trace_id) is None
    assert store.get_session('s1') is None
    assert [row['id'] for row in store.recall('g1')] == [memory_id]


def test_model_traces_persist_pending_and_final_details_without_large_summary_payloads(tmp_path):
    path = tmp_path / 'memory.sqlite'
    store = MemoryStore(path)
    request = {'messages': [{'role': 'user', 'content': 'Inspect the board'}]}
    screenshot = b'\x89PNG\r\n\x1a\n' + b'large-image-bytes'
    trace_id = store.add_model_trace(
        's1', 'vision-model', 'https://model.test/v1/chat/completions', request, screenshot
    )

    pending = store.list_model_traces('s1')
    assert len(pending) == 1
    assert pending[0]['id'] == trace_id
    assert pending[0]['session_id'] == 's1'
    assert pending[0]['model'] == 'vision-model'
    assert pending[0]['endpoint'] == 'https://model.test/v1/chat/completions'
    assert pending[0]['status'] == 'pending'
    assert pending[0]['http_status'] is None
    assert pending[0]['completed_at'] is None
    assert not {'request_json', 'response_body', 'screenshot_png'} & pending[0].keys()

    assert store.finish_model_trace(
        's1', trace_id, 'completed', http_status=200, response_body='model response'
    ) is True
    reopened = MemoryStore(path)
    summary = reopened.list_model_traces('s1')[0]
    detail = reopened.get_model_trace('s1', trace_id)
    assert summary['status'] == 'completed'
    assert summary['http_status'] == 200
    assert summary['completed_at'] is not None
    assert not {'request_json', 'response_body', 'screenshot_png'} & summary.keys()
    assert detail['request_json'] == request
    assert detail['screenshot_png'] == screenshot
    assert detail['response_body'] == 'model response'
    assert detail['error'] == ''


def test_model_trace_finish_and_detail_are_scoped_to_the_owning_session(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    trace_id = store.add_model_trace('s1', 'model-a', '/chat', {'prompt': 'Private'}, b'png')

    assert store.finish_model_trace('s2', trace_id, 'failed', error='wrong session') is False
    assert store.get_model_trace('s2', trace_id) is None
    assert store.list_model_traces('s2') == []
    assert store.get_model_trace('s1', trace_id)['status'] == 'pending'
    assert store.finish_model_trace('s1', trace_id, 'failed', error='network error') is True
    assert store.get_model_trace('s1', trace_id)['error'] == 'network error'
    assert store.finish_model_trace('s1', trace_id + 100, 'failed') is False


def test_model_trace_redacts_sensitive_endpoint_query_values_and_keeps_other_parameters(tmp_path):
    from urllib.parse import parse_qsl, urlsplit

    store = MemoryStore(tmp_path / 'memory.sqlite')
    endpoint = (
        'https://model.test/chat?api_key=one&mode=fast&KEY=two&token=three&'
        'access_token=four&authorization=Bearer-five&secret=six&signature=seven'
    )
    trace_id = store.add_model_trace('s1', 'model-a', endpoint, {}, b'png')

    stored_endpoint = store.get_model_trace('s1', trace_id)['endpoint']
    parameters = parse_qsl(urlsplit(stored_endpoint).query, keep_blank_values=True)

    assert parameters == [
        ('api_key', '[REDACTED]'), ('mode', 'fast'), ('KEY', '[REDACTED]'),
        ('token', '[REDACTED]'), ('access_token', '[REDACTED]'),
        ('authorization', '[REDACTED]'), ('secret', '[REDACTED]'),
        ('signature', '[REDACTED]'),
    ]


@pytest.mark.parametrize('query_key', [
    'API_KEY', 'api-key', 'api.key', 'api%20key', 'x-api-key', 'api_token',
    'client_secret', 'access-key',
    'password', 'PASSWD', 'credential', 'credentials', 'private-key', 'shared_secret',
    'auth', 'auth_token', 'refresh_token', 'id_token', 'jwt',
])
def test_model_trace_redacts_normalized_secret_query_key_aliases(tmp_path, query_key):
    from urllib.parse import parse_qsl, urlsplit

    store = MemoryStore(tmp_path / 'memory.sqlite')
    trace_id = store.add_model_trace(
        's1', 'model-a', f'https://model.test/chat?{query_key}=private-value&region=west', {}, b'png'
    )

    parameters = parse_qsl(urlsplit(store.get_model_trace('s1', trace_id)['endpoint']).query)

    assert parameters[0][1] == '[REDACTED]'
    assert parameters[1] == ('region', 'west')


def test_model_trace_sanitizes_credentials_in_persisted_errors_and_read_results(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    trace_id = store.add_model_trace('s1', 'model-a', '/chat', {}, b'png')
    credentials = (
        'bearer-token-value', 'api-key-value', 'client-secret-value', 'sk-secret-token-12345'
    )
    error = (
        'HTTP 401 Bearer bearer-token-value. Request '
        'https://model.test/chat?API-KEY=api-key-value&client_secret=client-secret-value&region=west '
        'sk-secret-token-12345'
    )

    assert store.finish_model_trace('s1', trace_id, 'failed', error=error) is True

    detail = store.get_model_trace('s1', trace_id)
    summaries = store.list_model_traces('s1')
    with store._connection() as connection:
        persisted = connection.execute(
            'SELECT endpoint,error FROM model_traces WHERE session_id=? AND id=?',
            ('s1', trace_id),
        ).fetchone()
    visible = ' '.join((persisted['endpoint'], persisted['error'], detail['endpoint'],
                        detail['error'], json.dumps(summaries)))
    for credential in credentials:
        assert credential not in visible
    assert 'region=west' in detail['error']


def test_model_trace_replaces_image_data_urls_with_separate_blob_marker(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    png_data_url = 'data:image/png;base64,cG5nLWJhc2U2NA=='
    jpeg_data_url = 'data:image/jpeg;base64,anBlZy1iYXNlNjQ='
    request = {'messages': [{'role': 'user', 'content': [
        {'type': 'image_url', 'image_url': {'url': png_data_url}},
        {'type': 'image_url', 'image_url': {'url': jpeg_data_url}},
    ]}]}
    screenshot = b'\x89PNG complete separate blob'

    trace_id = store.add_model_trace('s1', 'vision-model', '/chat', request, screenshot)

    detail = store.get_model_trace('s1', trace_id)
    content = detail['request_json']['messages'][0]['content']
    assert content[0]['image_url']['url'] == '[image data stored separately]'
    assert content[1]['image_url']['url'] == '[image data stored separately]'
    assert png_data_url not in str(detail['request_json'])
    assert jpeg_data_url not in str(detail['request_json'])
    assert detail['screenshot_png'] == screenshot


def test_model_trace_error_is_limited_to_two_thousand_characters(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    trace_id = store.add_model_trace('s1', 'model-a', '/chat', {}, b'png')
    long_error = 'e' * 2500

    assert store.finish_model_trace('s1', trace_id, 'failed', error=long_error) is True

    assert store.get_model_trace('s1', trace_id)['error'] == 'e' * 2000


def test_session_memories_persist_and_never_recall_legacy_or_other_sessions(tmp_path):
    path = tmp_path / 'memory.sqlite'
    store = MemoryStore(path)
    store.add_memory('shared-url', 'rules', 'Archived rule')
    first = store.add_session_memory('s1', 'rules', 'Only the first conversation', 'user')
    store.add_session_memory('s2', 'rules', 'Only the second conversation', 'user')
    store.add_session_memory('s2', 'note', 'Second note quotes its rules', 'user')

    rows = MemoryStore(path).recall_session('s1')

    assert len(rows) == 1
    assert rows[0]['id'] == first
    assert rows[0]['session_id'] == 's1'
    assert rows[0]['content'] == 'Only the first conversation'
    assert 'game_id' not in rows[0]
    assert MemoryStore(path).recall_session('new-session') == []
    assert store.recall('shared-url')[0]['content'] == 'Archived rule'


def test_session_memory_deduplication_is_local_and_atomic(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: store.add_session_memory('s1', 'rules', 'Same rule', 'page'), range(12)))
    other = store.add_session_memory('s2', 'rules', 'Same rule', 'page')

    assert len(set(ids)) == 1
    assert other != ids[0]
    assert len(store.recall_session('s1')) == len(store.recall_session('s2')) == 1


def test_session_memory_crud_cannot_cross_sessions_and_preserves_metadata(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    memory_id = store.add_session_memory('s1', 'rules', 'Original', 'https://game.test/help')
    original = store.recall_session('s1')[0]

    assert store.update_session_memory('s2', memory_id, 'Foreign edit') is None
    assert store.delete_session_memory('s2', memory_id) is False
    updated = store.update_session_memory('s1', memory_id, 'Corrected')
    assert updated == {**original, 'content': 'Corrected'}
    assert store.delete_session_memory('s1', memory_id) is True
    assert store.delete_session_memory('s1', memory_id) is False
    assert store.recall_session('s1') == []


def test_session_memory_uses_existing_validation_ranking_and_context_bounds(tmp_path):
    import pytest
    store = MemoryStore(tmp_path / 'memory.sqlite')
    first = store.add_session_memory('s1', 'note', 'First')
    store.add_session_memory('s1', 'note', 'Second')
    for content in (' ', 'x' * 20001):
        with pytest.raises(ValueError):
            store.add_session_memory('s1', 'note', content)
        with pytest.raises(ValueError):
            store.update_session_memory('s1', first, content)
    with pytest.raises(ValueError, match='kind'):
        store.add_session_memory('s1', 'bad-kind', 'Text')
    with pytest.raises(ValueError, match='identical'):
        store.update_session_memory('s1', first, 'Second')
    store.add_session_memory('s1', 'rules', 'r' * 20000)
    store.add_session_memory('s1', 'strategy', 'special route ' + 's' * 19986)

    ranked = store.recall_session('s1', 'special')
    assert ranked[0]['kind'] == 'strategy'
    assert sum(len(row['content']) for row in ranked) == 24000
    assert len(store.recall_session('s1', limit=1)) == 1


def test_deleting_session_removes_scoped_memories_and_episodes_only(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    for sid in ('s1', 's2'):
        store.save_session({'id': sid, 'game_id': 'same-url'})
        store.add_session_memory(sid, 'rules', 'Own rules')
        store.add_session_episode(sid, 'same-url', sid + ' episode', 'done')
    archive = store.add_memory('same-url', 'note', 'Legacy archive')

    store.delete_session('s1')

    assert store.get_session('s1') is None
    assert store.recall_session('s1') == []
    assert {row['kind'] for row in store.recall_session('s2')} == {'rules', 'episode'}
    assert [row['id'] for row in store.recall('same-url')] == [archive]
    with store._connection() as connection:
        assert [row['session_id'] for row in connection.execute('SELECT session_id FROM episodes')] == ['s2']


def test_singular_and_plural_rule_kinds_have_equal_recall_priority(tmp_path):
    store = MemoryStore(tmp_path / 'memory.sqlite')
    plural = store.add_session_memory('s1', 'rules', 'Plural rule')
    singular = store.add_session_memory('s1', 'rule', 'Singular rule')
    store.add_session_memory('s1', 'strategy', 'Newer strategy')

    assert [row['id'] for row in store.recall_session('s1')[:2]] == [singular, plural]
