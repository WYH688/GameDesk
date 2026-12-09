import threading
import time

import pytest

from game_desktop.manager import SessionManager
from game_desktop.memory import MemoryStore
from game_desktop.schemas import Action, Decision, RunBudget, SessionCreate


class Desktop:
    def __init__(self, handle):
        self.inputs = []
        self.releases = 0

    def navigate(self, url):
        self.url = url

    def observe(self):
        return {'url': self.url, 'text': 'Rules: click a target', 'png_base64': '', 'width': 1280, 'height': 800}

    def actions(self, actions):
        self.inputs.extend(actions)

    def release_all(self):
        self.releases += 1

    def screenshot(self):
        return b'png'


class Runtime:
    def create(self, session_id):
        return {'container_id': session_id, 'api_url': 'http://127.0.0.1:1', 'viewer_url': 'http://127.0.0.1:2', 'token': 'private'}

    def destroy(self, handle):
        pass


class RecoveredDesktop(Desktop):
    def __init__(self, handle):
        super().__init__(handle)
        self.url = 'about:blank'
        self.navigations = []
        self.observations = 0
        self.navigation_error = None

    def navigate(self, url):
        self.navigations.append(url)
        if self.navigation_error:
            raise self.navigation_error
        super().navigate(url)

    def observe(self):
        self.observations += 1
        return super().observe()


def recovered_manager(tmp_path, *, state='waiting', planner=None):
    store = MemoryStore(tmp_path/'recovered.db')
    store.save_session(dict(
        id='restored', game_id='saved-game', url='http://127.0.0.1:8777/demos/targets/',
        goal='Play', state=state, steps=0, calls=0, budget=RunBudget(max_calls=1).model_dump(),
    ))
    runtime = Runtime()
    runtime.recover = lambda sid: {**runtime.create(sid), 'running': True}
    return SessionManager(store, runtime, planner, desktop_factory=RecoveredDesktop)


class Planner:
    def __init__(self):
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.gate.set()
        self.memories = []

    def decide(self, observation, goal, memories, history, messages=()):
        self.memories = memories
        self.entered.set()
        self.gate.wait(3)
        return Decision(actions=[Action(type='click', x=100, y=100)], memory='The target accepts mouse clicks')


def until(predicate):
    deadline = time.monotonic() + 4
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError('worker did not reach expected state')
        time.sleep(0.01)


@pytest.fixture
def setup(tmp_path):
    planner = Planner()
    manager = SessionManager(MemoryStore(tmp_path/'memory.db'), Runtime(), planner, desktop_factory=Desktop)
    session = manager.create(SessionCreate(url='https://game.test/', goal='Play', rules_text='Click targets'))
    until(lambda: manager.get(session['id'])['state'] == 'ready')
    yield manager, planner, session['id']
    manager.shutdown()


def test_budget_stops_calls_and_memory_reused(setup):
    manager, planner, sid = setup
    manager.start(sid, RunBudget(max_steps=2, max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))
    session = manager.get(sid)
    assert session['state'] == 'waiting'
    assert any(event['kind'] == 'completed' for event in session['events'])
    assert session['calls'] == session['steps'] == 1
    assert session['outcome'] == 'budget'
    assert planner.memories[0]['kind'] == 'rules'
    assert session['memories']
    assert 'token' not in session and 'handle' not in session
    assert session['budget'] == RunBudget(max_steps=2, max_calls=1, max_seconds=10).model_dump()


def test_create_persists_request_budget(tmp_path):
    budget = RunBudget(max_steps=12, max_calls=7, max_seconds=45)
    manager = SessionManager(MemoryStore(tmp_path/'budget.db'), Runtime(), None, desktop_factory=Desktop)
    session = manager.create(SessionCreate(url='https://game.test/', goal='Play', budget=budget))
    until(lambda: manager.get(session['id'])['state'] == 'ready')

    assert manager.get(session['id'])['budget'] == budget.model_dump()
    assert manager.store.get_session(session['id'])['budget'] == budget.model_dump()
    manager.shutdown()


def test_set_budget_updates_saved_budget_and_next_start_uses_it(setup):
    manager, planner, sid = setup
    budget = RunBudget(max_calls=1, max_seconds=10)
    manager.set_budget(sid, budget)

    assert manager.get(sid)['budget'] == budget.model_dump()
    assert manager.store.get_session(sid)['budget'] == budget.model_dump()
    manager.start(sid)
    until(lambda: manager.get(sid)['state'] == 'waiting')

    session = manager.get(sid)
    assert session['budget'] == budget.model_dump()
    assert session['calls'] == session['steps'] == 1
    assert session['outcome'] == 'budget'


def test_running_worker_keeps_budget_captured_at_start(setup, monkeypatch):
    manager, planner, sid = setup
    original_run = manager._run
    worker_entered = threading.Event()
    worker_gate = threading.Event()

    def wait_before_run(*args):
        worker_entered.set()
        worker_gate.wait(3)
        original_run(*args)

    monkeypatch.setattr(manager, '_run', wait_before_run)
    started_budget = RunBudget(max_calls=2, max_seconds=10)
    manager.set_budget(sid, started_budget)
    manager.start(sid)
    assert worker_entered.wait(2)

    manager.set_budget(sid, RunBudget(max_calls=1, max_seconds=10))
    worker_gate.set()
    until(lambda: manager.get(sid)['state'] == 'waiting')

    session = manager.get(sid)
    assert session['calls'] == 2
    assert session['budget'] == RunBudget(max_calls=1, max_seconds=10).model_dump()


def test_first_resume_from_manual_preserves_active_budget_on_later_resume(setup):
    manager, planner, sid = setup
    original_budget = RunBudget(max_steps=3, max_calls=2, max_seconds=10)
    next_budget = RunBudget(max_steps=3, max_calls=1, max_seconds=1)
    manager.set_budget(sid, original_budget)
    manager.manual(sid)
    planner.gate.clear()
    manager.resume(sid)
    assert planner.entered.wait(2)

    manager.set_budget(sid, next_budget)
    manager.pause(sid)
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))

    planner.entered.clear()
    planner.gate.clear()
    manager.resume(sid)
    assert planner.entered.wait(2)
    session = manager.get(sid)
    assert session['active_budget'] == original_budget.model_dump()
    assert session['budget'] == next_budget.model_dump()
    assert session['calls'] == 2
    assert manager.store.get_session(sid)['active_budget'] == original_budget.model_dump()

    planner.gate.set()
    until(lambda: manager.get(sid)['state'] == 'waiting')
    assert manager.get(sid)['calls'] == 2
    assert manager.get(sid)['steps'] == 1


@pytest.mark.parametrize('recover', [False, True])
def test_resume_keeps_active_budget_after_saved_budget_changes(setup, recover):
    manager, planner, sid = setup
    budget = RunBudget(max_steps=3, max_calls=2, max_seconds=10)
    next_budget = RunBudget(max_steps=3, max_calls=1, max_seconds=1)
    planner.gate.clear()
    manager.start(sid, budget)
    assert planner.entered.wait(2)
    manager.pause(sid)
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))
    # Model two seconds already consumed, so the next-start time limit is exhausted.
    manager._entries[sid].elapsed = 2
    manager.set_budget(sid, next_budget)

    if recover:
        runtime = Runtime()
        runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
        manager = SessionManager(manager.store, runtime, planner, desktop_factory=Desktop)
        manager._entries[sid].desktop.url = 'https://game.test/'

    planner.entered.clear()
    planner.gate.clear()
    manager.resume(sid)
    assert planner.entered.wait(2)
    resumed = manager.get(sid)
    assert resumed['budget'] == next_budget.model_dump()
    assert resumed['active_budget'] == budget.model_dump()
    assert resumed['calls'] == 2
    assert resumed['steps'] == 0
    assert resumed['elapsed_seconds'] >= 2

    planner.gate.set()
    until(lambda: manager.get(sid)['state'] == 'waiting')
    assert manager.get(sid)['calls'] == 2
    assert manager.get(sid)['steps'] == 1

    until(lambda: not manager.is_busy(sid))
    manager.start(sid)
    until(lambda: manager.get(sid)['state'] == 'waiting')
    assert manager.get(sid)['active_budget'] == next_budget.model_dump()
    assert manager.get(sid)['calls'] == 1
    manager.shutdown()


@pytest.mark.parametrize('saved_state', ['paused', 'running', 'manual'])
def test_legacy_recovery_preserves_run_budget_before_next_budget_edit(setup, saved_state):
    manager, planner, sid = setup
    original_budget = RunBudget(max_steps=3, max_calls=2, max_seconds=10)
    next_budget = RunBudget(max_steps=3, max_calls=1, max_seconds=1)
    legacy = manager._entries[sid]
    legacy.data.update(state=saved_state, budget=original_budget.model_dump(), calls=1)
    legacy.data.pop('active_budget', None)
    legacy.elapsed = 2
    manager._save(legacy)

    runtime = Runtime()
    runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
    restored = SessionManager(manager.store, runtime, planner, desktop_factory=Desktop)
    restored._entries[sid].desktop.url = 'https://game.test/'
    restored.set_budget(sid, next_budget)

    planner.gate.clear()
    restored.resume(sid)
    assert planner.entered.wait(2)
    session = restored.get(sid)
    assert session['active_budget'] == original_budget.model_dump()
    assert session['budget'] == next_budget.model_dump()
    assert session['calls'] == 2
    assert session['elapsed_seconds'] >= 2
    assert restored.store.get_session(sid)['active_budget'] == original_budget.model_dump()

    planner.gate.set()
    until(lambda: restored.get(sid)['state'] == 'waiting')
    assert restored.get(sid)['calls'] == 2
    assert restored.get(sid)['steps'] == 1
    restored.shutdown()


def test_pause_discards_pending_model_result(setup):
    manager, planner, sid = setup
    planner.gate.clear()
    manager.start(sid, RunBudget(max_seconds=10))
    assert planner.entered.wait(2)
    manager.pause(sid)
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['state'] == 'paused'
    assert manager._entries[sid].desktop.inputs == []
    assert manager._entries[sid].desktop.releases > 0


def test_duplicate_run_manual_and_stop(setup):
    manager, planner, sid = setup
    planner.gate.clear()
    manager.start(sid, RunBudget())
    assert planner.entered.wait(2)
    with pytest.raises(ValueError):
        manager.start(sid, RunBudget())
    manager.manual(sid)
    with pytest.raises(ValueError):
        manager.manual_actions(sid, [Action(type='press', key='space')])
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))
    manager.manual_actions(sid, [Action(type='press', key='space')])
    assert len(manager._entries[sid].desktop.inputs) == 1
    manager.stop(sid)
    assert manager.get(sid)['state'] == 'stopped'


def test_failed_planner_releases_keys(setup):
    manager, planner, sid = setup
    def fail(*args, **kwargs):
        raise RuntimeError('model unavailable')
    planner.decide = fail
    manager.start(sid, RunBudget())
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['state'] == 'error'
    assert manager._entries[sid].desktop.releases > 0


def test_restart_persists_memory_but_not_live_desktop(setup):
    manager, planner, sid = setup
    second = SessionManager(manager.store, Runtime(), planner, desktop_factory=Desktop)
    assert second.get(sid)['state'] == 'stopped'
    assert second.get(sid)['memories'][0]['content'] == 'Click targets'
    assert second.get(sid)['viewer_url'] == ''


def test_recovered_blank_page_check_is_deferred_and_does_not_run_model(tmp_path):
    manager = recovered_manager(tmp_path)
    entry = manager._entries['restored']
    try:
        assert entry.desktop.navigations == []
        assert entry.desktop.observations == 0
        before = manager.get('restored')

        manager.check_restored_desktops()
        manager.check_restored_desktops('restored')

        assert entry.desktop.navigations == ['http://host.docker.internal:8777/demos/targets/']
        assert entry.desktop.observations == 2
        after = manager.get('restored')
        for field in ('state', 'calls', 'steps', 'budget', 'elapsed_seconds', 'viewer_url'):
            assert after[field] == before[field]
        assert not after['busy']
        assert any(row['kind'] == 'desktop_page_restored' for row in after['events'])
    finally:
        manager.shutdown()


@pytest.mark.parametrize('url', [
    'https://game.test/finished', 'https://other.test/', 'data:text/html,hello', 'chrome-error://chromewebdata/',
])
def test_recovered_valid_page_is_never_reloaded(tmp_path, url):
    manager = recovered_manager(tmp_path)
    desktop = manager._entries['restored'].desktop
    desktop.url = url
    try:
        manager.check_restored_desktops()
        manager.check_restored_desktops()
        assert desktop.url == url
        assert desktop.navigations == []
        assert desktop.observations == 1
    finally:
        manager.shutdown()


def test_recovered_page_failure_is_visible_and_polling_does_not_retry(tmp_path):
    manager = recovered_manager(tmp_path)
    desktop = manager._entries['restored'].desktop
    desktop.navigation_error = RuntimeError('demo is unavailable')
    try:
        viewer = manager.get('restored')['viewer_url']
        manager.check_restored_desktops()
        manager.check_restored_desktops()
        session = manager.get('restored')
        assert len(desktop.navigations) == 1
        assert session['viewer_url'] == viewer
        assert session['state'] == 'waiting'
        assert 'demo is unavailable' in session['error']
        assert sum(row['kind'] == 'desktop_page_restore_error' for row in session['events']) == 1
    finally:
        manager.shutdown()


@pytest.mark.parametrize('busy', [False, True])
def test_page_check_skips_ineligible_desktops_without_waiting_for_input_lock(tmp_path, busy):
    manager = recovered_manager(tmp_path)
    entry = manager._entries['restored']
    worker_gate = threading.Event()
    check_finished = threading.Event()
    if busy:
        entry.worker = threading.Thread(target=lambda: worker_gate.wait(3))
        entry.worker.start()
    else:
        manager.check_restored_desktops()

    def check():
        try:
            manager.check_restored_desktops()
        finally:
            check_finished.set()

    checker = threading.Thread(target=check)
    entry.actions_lock.acquire()
    try:
        checker.start()
        assert check_finished.wait(0.5), 'Polling waited for an ineligible desktop input lock'
    finally:
        entry.actions_lock.release()
        checker.join(3)
        worker_gate.set()
        if busy:
            entry.worker.join(3)
        manager.shutdown()


@pytest.mark.parametrize('entrypoint', ['start', 'resume', 'message'])
def test_blank_page_recovers_before_first_model_call(tmp_path, entrypoint):
    seen_urls = []

    class PagePlanner:
        def decide(self, observation, goal, memories, history, messages=()):
            seen_urls.append(observation['url'])
            return Decision(outcome='done')

    manager = recovered_manager(tmp_path, state='paused' if entrypoint == 'resume' else 'waiting', planner=PagePlanner())
    try:
        if entrypoint == 'message':
            manager.add_message('restored', 'Continue')
        else:
            getattr(manager, entrypoint)('restored')
        until(lambda: not manager.is_busy('restored'))
        assert seen_urls == ['http://host.docker.internal:8777/demos/targets/']
        assert manager.get('restored')['calls'] == 1
    finally:
        manager.shutdown()


def test_blank_page_navigation_failure_prevents_model_call(tmp_path):
    planner = Planner()
    manager = recovered_manager(tmp_path, planner=planner)
    manager._entries['restored'].desktop.navigation_error = RuntimeError('navigation failed')
    try:
        manager.start('restored')
        until(lambda: not manager.is_busy('restored'))
        session = manager.get('restored')
        assert session['state'] == 'error'
        assert session['calls'] == 0
        assert 'navigation failed' in session['error']
        assert session['viewer_url']
        assert not planner.entered.is_set()
    finally:
        manager.shutdown()


@pytest.mark.parametrize('after_failure', ['chrome-error://chromewebdata/', 'https://user-selected.test/'])
def test_explicit_start_retries_failed_restore_but_preserves_user_navigation(tmp_path, after_failure):
    seen_urls = []

    class PagePlanner:
        def decide(self, observation, goal, memories, history, messages=()):
            seen_urls.append(observation['url'])
            return Decision(outcome='done')

    manager = recovered_manager(tmp_path, planner=PagePlanner())
    desktop = manager._entries['restored'].desktop
    navigate = desktop.navigate

    def failing_navigation(url):
        desktop.url = 'chrome-error://chromewebdata/'
        raise RuntimeError('net::ERR_CONNECTION_REFUSED')

    desktop.navigate = failing_navigation
    try:
        manager.check_restored_desktops()
        assert 'ERR_CONNECTION_REFUSED' in manager.get('restored')['error']
        desktop.url = after_failure
        desktop.navigate = navigate
        manager.check_restored_desktops()
        assert desktop.navigations == []
        manager.start('restored')
        until(lambda: not manager.is_busy('restored'))
        expected = 'http://host.docker.internal:8777/demos/targets/'
        if after_failure.startswith('https://'):
            expected = after_failure
            assert desktop.navigations == []
        else:
            assert desktop.navigations == [expected]
        assert seen_urls == [expected]
    finally:
        manager.shutdown()


@pytest.mark.parametrize('operation', ['check', 'start', 'manual', 'pause', 'stop'])
def test_deleting_desktop_blocks_recovery_and_new_workers(tmp_path, operation):
    manager = recovered_manager(tmp_path, planner=Planner())
    entry = manager._entries['restored']
    destroying = threading.Event()
    finish_destroy = threading.Event()
    operation_finished = threading.Event()
    errors = []

    def destroy(handle):
        destroying.set()
        assert finish_destroy.wait(3)

    def attempt_operation():
        try:
            if operation == 'check':
                manager.check_restored_desktops()
            else:
                getattr(manager, operation)('restored')
        except Exception as exc:
            errors.append(exc)
        finally:
            operation_finished.set()

    manager.runtime.destroy = destroy
    deleting = threading.Thread(target=lambda: manager.delete('restored'))
    attempting = threading.Thread(target=attempt_operation)
    deleting.start()
    try:
        assert destroying.wait(2)
        attempting.start()
        assert operation_finished.wait(0.5)
        assert entry.desktop.navigations == []
        if operation != 'check':
            assert len(errors) == 1 and isinstance(errors[0], ValueError)
        else:
            assert errors == []
    finally:
        finish_destroy.set()
        deleting.join(3)
        if attempting.ident is not None:
            attempting.join(3)
        if entry.worker:
            entry.worker.join(3)
    assert 'restored' not in manager._entries
    assert manager.store.get_session('restored') is None


@pytest.mark.parametrize('change', ['deleting', 'removed', 'replaced'])
def test_queued_manual_actions_recheck_desktop_membership_and_deletion(tmp_path, change):
    manager = recovered_manager(tmp_path)
    entry = manager._entries['restored']
    entry.data['state'] = 'manual'
    attempting_lock = threading.Event()
    allow_lock = threading.Event()
    errors = []
    original_lock = entry.actions_lock

    class GatedLock:
        def __enter__(self):
            attempting_lock.set()
            assert allow_lock.wait(3)
            original_lock.acquire()

        def __exit__(self, *args):
            original_lock.release()

    def send_actions():
        try:
            manager.manual_actions('restored', [Action(type='click', x=10, y=10)])
        except Exception as exc:
            errors.append(exc)

    entry.actions_lock = GatedLock()
    sending = threading.Thread(target=send_actions)
    sending.start()
    try:
        assert attempting_lock.wait(2)
        with manager.lock:
            if change == 'deleting':
                entry.deleting = True
            else:
                manager.store.delete_session('restored')
                del manager._entries['restored']
                if change == 'replaced':
                    manager._entries['restored'] = object()
        events_before = manager.store.events('restored')
        allow_lock.set()
        sending.join(3)
        assert not sending.is_alive()
        assert entry.desktop.inputs == []
        assert len(errors) == 1 and isinstance(errors[0], ValueError)
        assert manager.store.events('restored') == events_before
    finally:
        allow_lock.set()
        sending.join(3)
        entry.actions_lock = original_lock
        entry.deleting = False
        manager._entries.pop('restored', None)


def test_restart_recovers_running_desktop_paused_and_releases_input(setup):
    manager, planner, sid = setup
    manager._entries[sid].data['state'] = 'running'
    manager._entries[sid].data['elapsed_seconds'] = 12.5
    manager.store.save_session(manager._entries[sid].data)
    runtime = Runtime()
    runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
    second = SessionManager(manager.store, runtime, planner, desktop_factory=Desktop)
    session = second.get(sid)
    assert session['state'] == 'paused'
    assert session['viewer_url']
    assert session['elapsed_seconds'] == 12.5
    assert 'token' not in session and 'handle' not in session
    assert second._entries[sid].desktop.releases == 1
    assert session['events'][-1]['kind'] == 'restored'


def test_restart_keeps_stopped_container_handle_for_delete(setup):
    manager, planner, sid = setup
    runtime = Runtime()
    runtime.recover = lambda session_id: {'container_id': 'stopped', 'running': False}
    removed = []
    runtime.destroy = lambda handle: removed.append(handle)
    second = SessionManager(manager.store, runtime, planner, desktop_factory=Desktop)
    assert second.get(sid)['state'] == 'error'
    assert second.get(sid)['viewer_url'] == ''
    second.delete(sid)
    assert removed == [{'container_id': 'stopped', 'running': False}]
    assert second.store.get_session(sid) is None


def test_elapsed_is_live_and_freezes_during_pause(setup):
    manager, planner, sid = setup
    planner.gate.clear()
    manager.start(sid, RunBudget())
    assert planner.entered.wait(2)
    time.sleep(0.12)
    assert manager.get(sid)['elapsed_seconds'] >= 0.1
    manager.pause(sid)
    elapsed = manager.get(sid)['elapsed_seconds']
    time.sleep(0.12)
    assert manager.get(sid)['elapsed_seconds'] == elapsed
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['elapsed_seconds'] == elapsed


def test_long_fetched_rules_fit_memory_limit(tmp_path, monkeypatch):
    import game_desktop.manager as module
    monkeypatch.setattr(module, 'fetch_rules', lambda url: '[Source: help]\n' + 'r' * 20000)
    manager = SessionManager(MemoryStore(tmp_path/'rules.db'), Runtime(), None, desktop_factory=Desktop)
    session = manager.create(SessionCreate(url='https://game.test', goal='Play', rules_urls=['https://game.test/help']))
    until(lambda: not manager.is_busy(session['id']))
    result = manager.get(session['id'])
    assert result['state'] == 'ready'
    assert len(result['memories'][0]['content']) == 20000
    assert any(event['kind'] == 'rules_read' for event in result['events'])


def test_same_url_conversations_isolate_supplied_fetched_and_model_memories(tmp_path, monkeypatch):
    import game_desktop.manager as module
    monkeypatch.setattr(module, 'fetch_rules', lambda url: 'Fetched from ' + url)
    planner = RecordingPlanner()
    planner.result = Decision(rules='First model rule', memory='First model strategy', outcome='done')
    manager = SessionManager(MemoryStore(tmp_path/'scope.db'), Runtime(), planner, desktop_factory=Desktop)
    first = manager.create(SessionCreate(url='https://game.test/', goal='First', rules_text='First supplied',
                                        rules_urls=['https://game.test/first-help']))['id']
    second = manager.create(SessionCreate(url='https://game.test/', goal='Second', rules_text='Second supplied',
                                         rules_urls=['https://game.test/second-help']))['id']
    until(lambda: not manager.is_busy(first) and not manager.is_busy(second))
    try:
        assert manager.get(first)['game_id'] == manager.get(second)['game_id']
        assert {row['content'] for row in manager.get(first)['memories']} == {
            'First supplied', 'Fetched from https://game.test/first-help',
        }
        assert {row['content'] for row in manager.get(second)['memories']} == {
            'Second supplied', 'Fetched from https://game.test/second-help',
        }
        manager.store.add_session_memory(first, 'note', 'First private note with rules')
        snapshots = []
        original_decide = planner.decide
        def capture(observation, goal, memories, history, messages=()):
            snapshots.append([dict(row) for row in memories])
            return original_decide(observation, goal, memories, history, messages)
        planner.decide = capture
        manager.start(first, RunBudget(max_calls=1, max_seconds=10))
        join_session_worker(manager, first)
        assert {'First model rule', 'First model strategy'} <= {
            row['content'] for row in manager.get(first)['memories']
        }
        assert any(row['kind'] == 'episode' for row in manager.get(first)['memories'])
        assert manager.store.recall(manager.get(first)['game_id']) == []

        planner.result = Decision(outcome='done')
        manager.start(second, RunBudget(max_calls=1, max_seconds=10))
        join_session_worker(manager, second)
        assert {row['content'] for row in snapshots[-1]} == {
            'Second supplied', 'Fetched from https://game.test/second-help',
        }
        assert all(row['session_id'] == second for row in snapshots[-1])
        manager.start(first, RunBudget(max_calls=1, max_seconds=10))
        join_session_worker(manager, first)
        assert any(row['content'] == 'First model rule' for row in snapshots[-1])
        assert all(row['session_id'] == first for row in snapshots[-1])
    finally:
        manager.shutdown()


def test_memory_changes_apply_at_next_planning_boundary(setup):
    manager, planner, sid = setup
    planner.gate.clear()
    snapshots = []
    original_decide = planner.decide
    def capture(observation, goal, memories, history, messages=()):
        snapshots.append([dict(row) for row in memories])
        return original_decide(observation, goal, memories, history, messages)
    planner.decide = capture
    rule = manager.get(sid)['memories'][0]
    manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
    assert planner.entered.wait(2)
    manager.store.update_session_memory(sid, rule['id'], 'Updated current rule')
    manager.store.add_session_memory(sid, 'note', 'Current private note')
    assert snapshots[0][0]['content'] == 'Click targets'
    planner.gate.set()
    join_session_worker(manager, sid)
    assert 'Updated current rule' in {row['content'] for row in snapshots[1]}
    assert 'Click targets' not in {row['content'] for row in snapshots[1]}


@pytest.mark.parametrize('change', ['edit', 'delete'])
def test_past_decision_fields_cannot_restore_changed_memories_at_next_boundary(setup, change):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.result = Decision(rules='Old discovered rule', memory='Old discovered strategy', outcome='done')
    manager.update_planner(planner)
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)
    raw_decision = next(event for event in manager.store.events(sid) if event['kind'] == 'decision')
    for row in manager.get(sid)['memories']:
        if row['content'] not in ('Old discovered rule', 'Old discovered strategy'):
            continue
        if change == 'edit':
            manager.store.update_session_memory(sid, row['id'], 'Updated ' + row['kind'])
        else:
            manager.store.delete_session_memory(sid, row['id'])
    histories = []
    def replay_structured_history(observation, goal, memories, history, messages=()):
        histories.append(history)
        prior = next((event['payload'] for event in reversed(history) if event['kind'] == 'decision'), {})
        return Decision(rules=prior.get('rules', ''), memory=prior.get('memory', ''), outcome='done')
    planner.decide = replay_structured_history

    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)

    projected = next(event for event in histories[0] if event['id'] == raw_decision['id'])
    assert 'rules' not in projected['payload']
    assert 'memory' not in projected['payload']
    assert 'thought' not in projected['payload']
    assert projected['payload']['outcome'] == 'done'
    assert next(event for event in manager.store.events(sid) if event['id'] == raw_decision['id']) == raw_decision
    assert all('summary' not in event['payload']
               for event in histories[0] if event['kind'] == 'completed')
    completed = next(event for event in manager.store.events(sid) if event['kind'] == 'completed')
    assert completed['payload']['summary'] == 'Goal: Play. Result: done; steps=1; calls=1.'
    current = manager.get(sid)['memories']
    assert all(row['content'] not in ('Old discovered rule', 'Old discovered strategy') for row in current)
    if change == 'edit':
        assert {'Updated rules', 'Updated strategy'} <= {row['content'] for row in current}


@pytest.mark.parametrize('change', ['edit', 'delete'])
def test_next_planner_context_cannot_recover_old_knowledge_from_episode_or_thought(setup, change):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.result = Decision(
        rules='Old rule text', memory='Old strategy text', thought='Old thought text', outcome='done',
    )
    manager.update_planner(planner)
    manager.store.add_conversation_message(sid, 'user', 'Use current controls')
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)
    raw_events = manager.store.events(sid)
    raw_decision = next(event for event in raw_events if event['kind'] == 'decision')
    raw_completed = next(event for event in raw_events if event['kind'] == 'completed')
    raw_progress = next(message for message in manager.store.conversation_messages(sid)
                        if message['metadata'].get('kind') == 'progress')
    old_memories = manager.get(sid)['memories']
    for row in old_memories:
        if row['content'] not in ('Old rule text', 'Old strategy text'):
            continue
        if change == 'edit':
            manager.store.update_session_memory(sid, row['id'], 'Current ' + row['kind'])
        else:
            manager.store.delete_session_memory(sid, row['id'])
    manager.store.add_session_episode(sid, manager.get(sid)['game_id'], 'Ordinary episode context', 'won')
    snapshots = []

    def capture(observation, goal, memories, history, messages=()):
        snapshots.append({
            'memories': [dict(row) for row in memories],
            'history': [dict(row) for row in history],
            'messages': [dict(row) for row in messages],
        })
        return Decision(outcome='done')

    planner.decide = capture
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)

    context = snapshots[0]
    projection = repr(context)
    assert 'Old rule text' not in projection
    assert 'Old strategy text' not in projection
    assert 'Old thought text' not in projection
    assert any(row['kind'] == 'episode' and row['content'] == 'Ordinary episode context'
               for row in context['memories'])
    if change == 'edit':
        assert {'Current rules', 'Current strategy'} <= {row['content'] for row in context['memories']}
    assert any(row['role'] == 'user' and row['content'] == 'Use current controls'
               for row in context['messages'])
    assert next(event for event in manager.store.events(sid) if event['id'] == raw_decision['id']) == raw_decision
    assert next(event for event in manager.store.events(sid) if event['id'] == raw_completed['id']) == raw_completed
    assert next(message for message in manager.store.conversation_messages(sid)
                if message['id'] == raw_progress['id']) == raw_progress


@pytest.mark.parametrize('stale_text', ['Old strategy text', 'Old thought text'])
def test_persisted_legacy_episode_is_sanitized_in_manager_and_next_planner_context(setup, stale_text):
    manager, _, sid = setup
    game_id = manager.get(sid, details=False)['game_id']
    old_summary = f'Goal: Play. Result: done; steps=2; calls=3. {stale_text}'
    manager.store.add_session_episode(sid, game_id, old_summary, 'done')
    raw_episode = next(row for row in manager.store.recall_session(sid) if row['kind'] == 'episode')
    assert raw_episode['content'] == old_summary
    projected = next(row for row in manager._session_memories(sid) if row['kind'] == 'episode')
    assert projected['content'] == 'Goal: Play. Result: done; steps=2; calls=3.'

    captured = []
    def capture(observation, goal, memories, history, messages=()):
        captured.extend(dict(row) for row in memories)
        return Decision(outcome='done')
    manager.update_planner(type('CapturePlanner', (), {'decide': staticmethod(capture)})())
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)

    episode = next(row for row in captured if row['kind'] == 'episode')
    assert episode['content'] == 'Goal: Play. Result: done; steps=2; calls=3.'


def test_manager_routes_trace_callbacks_to_session_store_and_keeps_legacy_planner_fallback(setup):
    manager, _, sid = setup

    observed_context = []
    calls = []
    class TracePlanner:
        def decide_with_trace(self, observation, goal, memories, history, messages=(), *, trace_started, trace_finished):
            observed_context.append(repr((memories, history, messages)))
            calls.append(observation['url'])
            if len(calls) > 1:
                return Decision(outcome='done')
            trace_id = trace_started(
                'fake-model', 'https://model.example/chat/completions',
                {'model': 'fake-model', 'messages': [{'content': 'request-private-marker'}]}, b'\x89PNGtrace',
            )
            trace_finished(trace_id, 'success', 200, '{"reply":"trace-private-marker"}', '')
            return Decision(outcome='done')

    manager.update_planner(TracePlanner())
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)

    traces = manager.store.list_model_traces(sid)
    assert len(traces) == 1
    assert traces[0]['status'] == 'success' and traces[0]['http_status'] == 200
    detail = manager.store.get_model_trace(sid, traces[0]['id'])
    assert detail['session_id'] == sid
    assert detail['screenshot_png'] == b'\x89PNGtrace'
    assert detail['response_body'] == '{"reply":"trace-private-marker"}'
    assert 'trace-private-marker' not in observed_context[0]
    assert 'request-private-marker' not in observed_context[0]

    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)
    assert 'trace-private-marker' not in observed_context[1]
    assert 'request-private-marker' not in observed_context[1]

    other = manager.create(SessionCreate(url='https://game.test/', goal='Other'))['id']
    until(lambda: manager.get(other)['state'] == 'ready')
    manager.start(other, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, other)
    assert manager.store.list_model_traces(other) == []
    assert len(manager.store.list_model_traces(sid)) == 1

    legacy = RecordingPlanner()
    manager.update_planner(legacy)
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)
    assert len(manager.store.list_model_traces(sid)) == 1
    assert len(legacy.messages) == 1


@pytest.mark.parametrize('other_session_survives', [False, True])
def test_legacy_migration_never_guesses_ownership_or_reconstructs_deleted_rules(tmp_path, other_session_survives):
    path = tmp_path/'legacy.db'
    store = MemoryStore(path)
    from game_desktop.memory import game_key
    gid = game_key('https://game.test/')
    legacy = store.add_memory(gid, 'rules', 'Legacy rule with unknown owner')
    data = dict(id='old', game_id=gid, url='https://game.test/', goal='Play', state='ready', budget=RunBudget().model_dump())
    store.save_session(data)
    if other_session_survives:
        store.save_session({**data, 'id': 'other-old'})
    store.event('old', 'decision', {'rules': 'Deleted rule in historical event'})
    manager = SessionManager(MemoryStore(path), Runtime(), None, desktop_factory=Desktop)
    try:
        old = manager.get('old')
        assert old['memories'] == []
        assert old['memory_scope_initialized'] is True
        assert old['memory_scope_notice']
        assert manager.store.get_session('old')['memory_scope_notice'] == old['memory_scope_notice']
        assert [row['id'] for row in manager.store.recall(gid)] == [legacy]
        fresh = manager.create(SessionCreate(url='https://game.test/', goal='New'))['id']
        until(lambda: not manager.is_busy(fresh))
        assert manager.get(fresh)['memories'] == []
        assert manager.get(fresh)['memory_scope_initialized'] is True
        assert not manager.get(fresh).get('memory_scope_notice')
        scoped = manager.store.add_session_memory(fresh, 'rules', 'Delete this scoped rule')
        manager.store.delete_session_memory(fresh, scoped)
        manager.store.event(fresh, 'decision', {'rules': 'Delete this scoped rule'})
    finally:
        manager.shutdown()
    reopened = SessionManager(MemoryStore(path), Runtime(), None, desktop_factory=Desktop)
    try:
        assert reopened.get('old')['memories'] == []
        assert reopened.get(fresh)['memories'] == []
        assert not reopened.get(fresh).get('memory_scope_notice')
    finally:
        reopened.shutdown()


def test_recovery_and_deletion_preserve_only_own_conversation_memories(setup):
    manager, planner, sid = setup
    second = manager.create(SessionCreate(url='https://game.test/', goal='Other', rules_text='Other rule'))['id']
    until(lambda: not manager.is_busy(second))
    runtime = Runtime()
    runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
    restored = SessionManager(manager.store, runtime, planner, desktop_factory=Desktop)
    try:
        assert [row['content'] for row in restored.get(sid)['memories']] == ['Click targets']
        assert [row['content'] for row in restored.get(second)['memories']] == ['Other rule']
        restored.delete(sid)
        assert restored.store.recall_session(sid) == []
        assert [row['content'] for row in restored.get(second)['memories']] == ['Other rule']
    finally:
        restored.shutdown()
        # This instance predates the deletion; avoid restoring its stale entry on teardown.
        del manager._entries[sid]


def test_discovered_rules_clear_legacy_notice_persistently(tmp_path):
    from game_desktop.memory import game_key
    path = tmp_path/'notice.db'
    store = MemoryStore(path)
    gid = game_key('https://game.test/')
    store.add_memory(gid, 'rules', 'Archived rules')
    store.save_session(dict(id='legacy', game_id=gid, url='https://game.test/', goal='Play',
                            state='ready', budget=RunBudget().model_dump()))
    runtime = Runtime()
    runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
    planner = RecordingPlanner()
    planner.result = Decision(rules='Newly observed rule', outcome='done')
    manager = SessionManager(store, runtime, planner, desktop_factory=Desktop)
    manager._entries['legacy'].desktop.url = 'https://game.test/'
    try:
        assert manager.get('legacy')['memory_scope_notice']
        manager.start('legacy', RunBudget(max_calls=1, max_seconds=10))
        join_session_worker(manager, 'legacy')
        assert manager.get('legacy')['memory_scope_notice'] == ''
        assert store.get_session('legacy')['memory_scope_notice'] == ''
        rule = next(row for row in manager.get('legacy')['memories'] if row['kind'] == 'rules')
        store.delete_session_memory('legacy', rule['id'])
    finally:
        manager.shutdown()
    reopened = SessionManager(MemoryStore(path), Runtime(), planner, desktop_factory=Desktop)
    try:
        assert reopened.get('legacy')['memory_scope_notice'] == ''
        assert not any(row['kind'] == 'rules' for row in reopened.get('legacy')['memories'])
    finally:
        reopened.shutdown()


def test_failed_provision_clears_removed_handle(tmp_path):
    class FailingDesktop(Desktop):
        def navigate(self, url):
            raise RuntimeError('navigation failed')

    removed = []
    runtime = Runtime()
    runtime.destroy = lambda handle: removed.append(handle)
    manager = SessionManager(MemoryStore(tmp_path/'failed.db'), runtime, None, desktop_factory=FailingDesktop)
    session = manager.create(SessionCreate(url='https://game.test', goal='Play'))
    until(lambda: not manager.is_busy(session['id']))
    assert manager.get(session['id'])['state'] == 'error'
    assert manager._entries[session['id']].handle is None
    manager.delete(session['id'])
    assert len(removed) == 1


class RecordingPlanner:
    def __init__(self):
        self.messages = []
        self.entered = threading.Event()
        self.gate = threading.Event()
        self.gate.set()
        self.result = Decision(thought='The target is visible.', actions=[Action(type='click', x=100, y=100)])
        self.failure = None

    def decide(self, observation, goal, memories, history, messages=()):
        self.messages.append([dict(message) for message in messages])
        self.entered.set()
        self.gate.wait(3)
        if self.failure:
            raise self.failure
        return self.result


def user_messages(manager, sid):
    return [message for message in manager.store.conversation_messages(sid, limit=1000) if message['role'] == 'user']


@pytest.mark.parametrize('outcome', ['won', 'lost', 'done'])
def test_terminal_outcomes_wait_idle_with_result_preserved(setup, outcome):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.result = Decision(outcome=outcome)
    manager.update_planner(planner)
    manager.start(sid)
    until(lambda: not manager.is_busy(sid))

    session = manager.get(sid)
    assert session['state'] == 'waiting'
    assert session['outcome'] == outcome
    assert session['steps'] == session['calls'] == 1
    assert len(planner.messages) == 1
    assert manager.store.get_session(sid)['state'] == 'waiting'
    assert any(event['kind'] == 'completed' and event['payload']['outcome'] == outcome
               for event in session['events'])
    assert any(row['kind'] == 'episode' for row in session['memories'])
    assert manager.messages(sid)[-1]['metadata']['kind'] == 'result'
    assert manager._entries[sid].running_since is None


def test_waiting_message_starts_fresh_run_with_original_goal(setup):
    manager, _, sid = setup
    first = RecordingPlanner()
    manager.update_planner(first)
    manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['calls'] == 2
    manager._entries[sid].elapsed = 5
    second = RecordingPlanner()
    second.result = Decision(outcome='done')
    second.gate.clear()
    goals = []
    decide = second.decide
    def record_goal(observation, goal, memories, history, messages=()):
        goals.append(goal)
        return decide(observation, goal, memories, history, messages=messages)
    second.decide = record_goal
    manager.update_planner(second)
    budget = RunBudget(max_calls=1, max_seconds=10)
    manager.set_budget(sid, budget)
    message = manager.add_message(sid, 'Look for another level')
    try:
        assert second.entered.wait(2)
        assert manager.get(sid)['elapsed_seconds'] < 5
        assert manager.get(sid)['active_budget'] == budget.model_dump()
        assert goals == ['Play']
        assert any(row['id'] == message['id'] for row in second.messages[0])
    finally:
        second.gate.set()
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['state'] == 'waiting'
    assert manager.get(sid)['steps'] == manager.get(sid)['calls'] == 1
    assert user_messages(manager, sid)[0]['status'] == 'processed'
    assert len(first.messages) == 2 and len(second.messages) == 1


@pytest.mark.parametrize('arrival', ['model', 'release'])
@pytest.mark.parametrize('stop', [False, True])
def test_waiting_message_during_finalizer_dispatches_after_release(setup, monkeypatch, arrival, stop):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.result = Decision(outcome='done')
    planner.gate.clear()
    manager.update_planner(planner)
    released = threading.Event()
    cleanup_gate = threading.Event()
    original_release = manager._release
    def blocked_release(entry):
        original_release(entry)
        if threading.current_thread() is entry.worker and not released.is_set():
            released.set()
            assert cleanup_gate.wait(3)
    monkeypatch.setattr(manager, '_release', blocked_release)
    manager.start(sid)
    assert planner.entered.wait(2)
    old_worker = manager._entries[sid].worker
    try:
        if arrival == 'model':
            message = manager.add_message(sid, 'Start the next round')
        planner.gate.set()
        assert released.wait(2)
        assert manager.get(sid)['state'] == 'waiting'
        if arrival == 'release':
            message = manager.add_message(sid, 'Start the next round')
        assert len(planner.messages) == 1
        assert user_messages(manager, sid)[0]['status'] == 'queued'
        if stop:
            manager.stop(sid)
    finally:
        cleanup_gate.set()
        planner.gate.set()
    old_worker.join(3)
    until(lambda: not manager.is_busy(sid))
    assert len(planner.messages) == (1 if stop else 2)
    assert manager.get(sid)['state'] == ('stopped' if stop else 'waiting')
    assert user_messages(manager, sid)[0]['status'] == ('queued' if stop else 'processed')
    if not stop:
        assert message['id'] in [row['id'] for row in planner.messages[1]]
    assert manager._entries[sid].worker is None


@pytest.mark.parametrize('state', ['ready', 'paused', 'manual', 'stopped', 'error'])
def test_messages_do_not_auto_start_outside_waiting(setup, state):
    manager, _, sid = setup
    planner = RecordingPlanner()
    manager.update_planner(planner)
    manager._entries[sid].data['state'] = state
    message = manager.add_message(sid, 'Use the left path')
    assert manager.get(sid)['state'] == state
    assert not manager.is_busy(sid)
    assert planner.messages == []
    assert message['status'] == 'queued'


def test_waiting_state_recovers_idle_until_new_message(setup):
    manager, _, sid = setup
    entry = manager._entries[sid]
    entry.data['state'] = 'waiting'
    manager._save(entry)
    manager.store.add_conversation_message(sid, 'user', 'Queued before restart')
    runtime = Runtime()
    runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
    planner = RecordingPlanner()
    planner.result = Decision(outcome='done')
    restored = SessionManager(manager.store, runtime, planner, desktop_factory=Desktop)
    restored._entries[sid].desktop.url = 'https://game.test/'
    try:
        assert restored.get(sid)['state'] == 'waiting'
        assert planner.messages == [] and not restored.is_busy(sid)
        restored.add_message(sid, 'Continue the original goal')
        until(lambda: not restored.is_busy(sid))
        assert len(planner.messages) == 1
        assert all(row['status'] == 'processed' for row in user_messages(restored, sid))
    finally:
        restored.shutdown()


def test_shutdown_preserves_completed_waiting_session_for_idle_recovery(setup):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.result = Decision(outcome='done')
    manager.update_planner(planner)
    manager.start(sid)
    until(lambda: not manager.is_busy(sid))
    entry = manager._entries[sid]
    generation, releases = entry.generation, entry.desktop.releases
    manager.store.add_conversation_message(sid, 'user', 'Queued before shutdown')

    manager.shutdown()

    assert manager.get(sid)['state'] == 'waiting'
    assert manager.store.get_session(sid)['state'] == 'waiting'
    assert manager.get(sid)['outcome'] == 'done'
    assert entry.generation == generation + 1
    assert entry.running_since is None
    assert entry.desktop.releases == releases + 1
    runtime = Runtime()
    runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
    restored_planner = RecordingPlanner()
    restored = SessionManager(manager.store, runtime, restored_planner, desktop_factory=Desktop)
    try:
        assert restored.get(sid)['state'] == 'waiting'
        assert not restored.is_busy(sid)
        assert restored_planner.messages == []
        assert user_messages(restored, sid)[0]['status'] == 'queued'
    finally:
        restored.shutdown()


def test_shutdown_invalidates_waiting_finalizer_without_dispatching_queued_guidance(setup, monkeypatch):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.result = Decision(outcome='done')
    manager.update_planner(planner)
    released, cleanup_gate = threading.Event(), threading.Event()
    original_release = manager._release
    def blocked_worker_release(entry):
        original_release(entry)
        if threading.current_thread() is entry.worker:
            released.set()
            assert cleanup_gate.wait(3)
    monkeypatch.setattr(manager, '_release', blocked_worker_release)
    manager.start(sid)
    assert released.wait(2)
    entry = manager._entries[sid]
    worker, generation = entry.worker, entry.generation
    try:
        manager.add_message(sid, 'Continue after restarting the server')
        manager.shutdown()
        assert manager.get(sid)['state'] == 'waiting'
        assert entry.generation == generation + 1
    finally:
        cleanup_gate.set()
    worker.join(3)
    assert not worker.is_alive()
    assert entry.worker is None
    assert entry.generation == generation + 1
    assert len(planner.messages) == 1
    assert user_messages(manager, sid)[0]['status'] == 'queued'
    assert manager.store.get_session(sid)['state'] == 'waiting'


@pytest.mark.parametrize('state', ['ready', 'running', 'paused', 'manual', 'stopped', 'error', 'completed'])
def test_shutdown_stops_non_waiting_sessions(setup, state):
    manager, _, sid = setup
    entry = manager._entries[sid]
    entry.data['state'] = state
    generation, releases = entry.generation, entry.desktop.releases

    manager.shutdown()

    assert manager.get(sid)['state'] == 'stopped'
    assert manager.store.get_session(sid)['state'] == 'stopped'
    assert entry.generation == generation + 1
    assert entry.desktop.releases == releases + 1


def test_waiting_message_without_planner_is_accepted_and_preserved(setup):
    manager, _, sid = setup
    manager._entries[sid].data['state'] = 'waiting'
    manager.update_planner(None)
    message = manager.add_message(sid, 'Continue when configured')
    assert message['status'] == 'queued'
    assert user_messages(manager, sid)[0]['id'] == message['id']
    assert manager.get(sid)['state'] == 'waiting'
    assert 'API key' in manager.get(sid)['error']
    assert not manager.is_busy(sid)


def test_guidance_during_expired_first_observation_starts_one_fresh_run(setup, monkeypatch):
    import game_desktop.manager as module
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.result = Decision(outcome='done')
    manager.update_planner(planner)
    observed, gate = threading.Event(), threading.Event()
    desktop = manager._entries[sid].desktop
    original_observe = desktop.observe
    offset = [0]
    real_clock = time.monotonic
    monkeypatch.setattr(module.time, 'monotonic', lambda: real_clock() + offset[0])
    def blocked_first_observation():
        if not observed.is_set():
            observed.set()
            assert gate.wait(3)
        return original_observe()
    monkeypatch.setattr(desktop, 'observe', blocked_first_observation)
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    assert observed.wait(2)
    try:
        message = manager.add_message(sid, 'Continue after observing')
        offset[0] = 11
    finally:
        gate.set()
    until(lambda: not manager.is_busy(sid))
    assert len(planner.messages) == 1
    assert planner.messages[0][0]['id'] == message['id']
    assert user_messages(manager, sid)[0]['status'] == 'processed'
    assert manager.get(sid)['state'] == 'waiting'
    assert manager._entries[sid].generation == 2
    assert sorted(event['payload']['outcome'] for event in manager.get(sid)['events']
                  if event['kind'] == 'completed') == ['budget', 'done']


def test_connect_retries_count_each_run_call_and_trace(setup, monkeypatch):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    attempts = []
    def handle(request):
        attempts.append(request.url.path)
        if len(attempts) < 3:
            raise httpx.ConnectError('[SSL: UNEXPECTED_EOF_WHILE_READING]')
        return httpx.Response(200, json={'output_text': '{"outcome":"done","actions":[]}'})
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (0,), raising=False)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        manager.update_planner(ModelPlanner('https://model.test/v1', 'model', 'fake-key', vision=False, client=client))
        manager.start(sid, RunBudget(max_calls=3, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
    assert attempts == ['/v1/responses'] * 3
    assert manager.get(sid)['state'] == 'waiting'
    assert manager.get(sid)['calls'] == 3
    assert manager.get(sid)['steps'] == 1
    traces = manager.store.list_model_traces(sid)
    assert len(traces) == 3
    assert sorted(row['status'] for row in traces) == ['network_error', 'network_error', 'success']


@pytest.mark.parametrize('failure', ['upstream400', 'timeout', 'invalid_json', 'invalid_action'])
def test_model_retry_recovers_without_replaying_actions_or_consuming_guidance_early(setup, monkeypatch, failure):
    import json
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    message = manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        assert user_messages(manager, sid)[0]['status'] == 'processing'
        assert manager._entries[sid].desktop.inputs == []
        if len(requests) == 1:
            if failure == 'upstream400':
                return httpx.Response(400, json={'error': {'type': 'upstream_error', 'message': 'Unavailable'}})
            if failure == 'timeout':
                raise httpx.ReadTimeout('Timed out')
            if failure == 'invalid_json':
                return httpx.Response(200, text='broken JSON')
            return httpx.Response(200, json={'output_text': '{"actions":[{"type":"shell"}]}'})
        return httpx.Response(200, json={'output_text': '{"outcome":"done","actions":[{"type":"click","x":10,"y":20}]}'})

    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (0,), raising=False)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        planner = ModelPlanner('https://model.test/v1', 'model', 'fake-key', vision=False, client=client)
        planner.max_retries = 1
        manager.update_planner(planner)
        manager.start(sid, RunBudget(max_calls=5, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
    session = manager.get(sid)
    assert session['state'] == 'waiting' and session['outcome'] == 'done'
    assert session['error'] == ''
    assert session['calls'] == 2 and session['steps'] == 1
    assert requests[0] == requests[1]
    assert len(manager._entries[sid].desktop.inputs) == 1
    accepted = user_messages(manager, sid)[0]
    assert accepted['id'] == message['id'] and accepted['status'] == 'processed'
    assert len(manager.store.list_model_traces(sid)) == 2
    retries = [row['payload'] for row in session['events'] if row['kind'] == 'model_retry']
    assert len(retries) == 1 and retries[0]['retry'] == retries[0]['max_retries'] == 1
    assert any('1/1' in row['content'] for row in manager.messages(sid) if row['role'] == 'assistant')


@pytest.mark.parametrize('max_retries', [0, 1, 3])
def test_retry_limit_is_additional_attempts_and_exhaustion_requeues_guidance(setup, monkeypatch, max_retries):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    attempts = []
    def handle(request):
        attempts.append(request)
        return httpx.Response(503, json={'error': {'type': 'upstream_error'}})
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (0,), raising=False)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        planner = ModelPlanner('https://model.test/v1', 'model', 'fake-key', client=client)
        planner.max_retries = max_retries
        manager.update_planner(planner)
        manager.start(sid, RunBudget(max_calls=20, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
    session = manager.get(sid)
    assert len(attempts) == session['calls'] == max_retries + 1
    assert session['state'] == 'error' and '503' in session['error']
    assert session['steps'] == 0 and manager._entries[sid].desktop.inputs == []
    assert user_messages(manager, sid)[0]['status'] == 'queued'
    assert len(manager.store.list_model_traces(sid)) == max_retries + 1


def test_call_budget_takes_precedence_over_remaining_retries_without_restarting_old_guidance(setup, monkeypatch):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (0,), raising=False)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(429))) as client:
        manager.update_planner(ModelPlanner('https://model.test/v1', 'model', 'fake-key', client=client))
        manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
    session = manager.get(sid)
    assert session['state'] == 'waiting' and session['outcome'] == 'budget'
    assert session['calls'] == 2 and session['steps'] == 0
    assert len(manager.store.list_model_traces(sid)) == 2
    assert user_messages(manager, sid)[0]['status'] == 'queued'
    assert sum(row['kind'] == 'model_retry' for row in session['events']) == 1


@pytest.mark.parametrize('interrupt,state', [('pause', 'paused'), ('stop', 'stopped'), ('manual', 'manual'), ('shutdown', 'stopped')])
def test_interrupt_wakes_retry_wait_and_prevents_another_request(setup, monkeypatch, interrupt, state):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (30,), raising=False)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
        manager.update_planner(ModelPlanner('https://model.test/v1', 'model', 'fake-key', client=client))
        manager.start(sid, RunBudget(max_calls=10, max_seconds=60))
        until(lambda: any(row['kind'] == 'model_retry' for row in manager.get(sid)['events'])
              or not manager.is_busy(sid))
        assert manager.get(sid)['state'] == 'running'
        before = time.monotonic()
        if interrupt == 'shutdown':
            manager.shutdown()
        else:
            getattr(manager, interrupt)(sid)
        until(lambda: not manager.is_busy(sid))
        assert time.monotonic() - before < 1
    session = manager.get(sid)
    assert session['state'] == state and session['calls'] == 1
    assert user_messages(manager, sid)[0]['status'] == 'queued'
    assert manager._entries[sid].desktop.inputs == []


def test_time_budget_expires_during_retry_wait_without_another_request(setup, monkeypatch):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (30,), raising=False)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client:
        manager.update_planner(ModelPlanner('https://model.test/v1', 'model', 'fake-key', client=client))
        manager.start(sid, RunBudget(max_calls=10, max_seconds=1))
        until(lambda: not manager.is_busy(sid))
    session = manager.get(sid)
    assert session['state'] == 'waiting' and session['outcome'] == 'budget'
    assert session['calls'] == 1 and session['steps'] == 0


@pytest.mark.parametrize('status', [400, 401, 403, 404])
def test_non_retryable_model_errors_fail_without_waiting(setup, monkeypatch, status):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (30,), raising=False)
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(status, json={'error': {'type': 'invalid_request_error'}}))) as client:
        manager.update_planner(ModelPlanner('https://model.test/v1', 'model', 'fake-key', client=client))
        manager.start(sid, RunBudget(max_calls=10, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
    session = manager.get(sid)
    assert session['state'] == 'error' and session['calls'] == 1
    assert not any(row['kind'] == 'model_retry' for row in session['events'])


def test_retry_allowance_resets_per_decision_and_running_round_keeps_settings_snapshot(setup, monkeypatch):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    requests = []
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (0,), raising=False)
    def handle(request):
        requests.append(request)
        if len(requests) % 2:
            manager.update_planner(replacement)
            return httpx.Response(503)
        outcome = 'done' if len(requests) == 4 else 'continue'
        return httpx.Response(200, json={'output_text': '{"outcome":"' + outcome + '","actions":[{"type":"click","x":10,"y":20}]}'})
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        original = ModelPlanner('https://model.test/v1', 'model', 'fake-key', client=client)
        original.max_retries = 1
        replacement = ModelPlanner('https://model.test/v1', 'replacement', 'fake-key', client=client)
        replacement.max_retries = 0
        manager.update_planner(original)
        manager.start(sid, RunBudget(max_calls=10, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
        session = manager.get(sid)
        assert session['state'] == 'waiting' and session['outcome'] == 'done'
        assert session['calls'] == 4 and session['steps'] == 2
        assert len(manager._entries[sid].desktop.inputs) == 2
        manager.start(sid, RunBudget(max_calls=10, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['state'] == 'error' and manager.get(sid)['calls'] == 1


@pytest.mark.parametrize('interrupt', ['pause', 'budget'])
def test_retry_prepared_before_interrupt_is_not_sent_after_trace_storage(setup, monkeypatch, interrupt):
    import httpx
    from game_desktop.planner import ModelPlanner
    import game_desktop.manager as module

    manager, _, sid = setup
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    monkeypatch.setattr(module, '_MODEL_RETRY_DELAYS', (0,))
    entered, gate = threading.Event(), threading.Event()
    requests = []
    original_trace = manager.store.add_model_trace
    trace_count = [0]
    real_clock, offset = time.monotonic, [0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: real_clock() + offset[0])
    def blocked_trace(*args):
        trace_id = original_trace(*args)
        trace_count[0] += 1
        if trace_count[0] == 2:
            entered.set()
            assert gate.wait(3)
        return trace_id
    monkeypatch.setattr(manager.store, 'add_model_trace', blocked_trace)
    def handle(request):
        requests.append(request)
        return httpx.Response(503)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        manager.update_planner(ModelPlanner('https://model.test/v1', 'model', 'fake-key', client=client))
        manager.start(sid, RunBudget(max_calls=10, max_seconds=10))
        try:
            assert entered.wait(2)
            if interrupt == 'pause':
                manager.pause(sid)
            else:
                offset[0] = 11
        finally:
            gate.set()
        until(lambda: not manager.is_busy(sid))
    session = manager.get(sid)
    assert len(requests) == session['calls'] == 1
    assert session['state'] == ('paused' if interrupt == 'pause' else 'waiting')
    if interrupt == 'budget':
        assert session['outcome'] == 'budget'
    assert user_messages(manager, sid)[0]['status'] == 'queued'
    assert manager._entries[sid].desktop.inputs == []
    assert sorted(row['status'] for row in manager.store.list_model_traces(sid)) == ['cancelled', 'http_error']


def test_guidance_arriving_during_request_waits_for_next_decision(setup):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.gate.clear()
    manager.planner = planner
    first = manager.store.add_conversation_message(sid, 'user', 'Prefer blue targets')
    manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
    assert planner.entered.wait(2)
    later = manager.store.add_conversation_message(sid, 'user', 'Now avoid the red target')

    assert [row['id'] for row in planner.messages[0]] == [first['id']]
    assert [row['status'] for row in user_messages(manager, sid)] == ['processing', 'queued']
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))

    assert len(planner.messages) == 2
    assert later['id'] in [row['id'] for row in planner.messages[1]]
    assert all(row['status'] == 'processed' for row in user_messages(manager, sid))


@pytest.mark.parametrize('failure', ['request', 'invalid'])
def test_failed_decision_requeues_guidance(setup, failure):
    manager, _, sid = setup
    planner = RecordingPlanner()
    manager.planner = planner
    if failure == 'request':
        planner.failure = RuntimeError('model unavailable; token=guidance-secret')
    else:
        planner.result = {'actions': [{'type': 'shell', 'text': 'guidance-secret'}]}
    message = manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))

    assert planner.messages[0][0]['id'] == message['id']
    queued = user_messages(manager, sid)[0]
    assert queued['status'] == 'queued'
    assert queued['error']
    assert 'guidance-secret' not in queued['error']
    assert manager.get(sid)['state'] == 'error'
    replies = [row for row in manager.store.conversation_messages(sid) if row['role'] == 'assistant']
    assert replies and 'stopped' in replies[-1]['content'].lower()
    assert all('guidance-secret' not in row['content'] for row in replies)

    planner.failure = None
    planner.result = Decision(thought='The target is visible.', outcome='done')
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))

    accepted = user_messages(manager, sid)[0]
    assert accepted['status'] == 'processed'
    assert accepted['error'] == ''


@pytest.mark.parametrize('interrupt', ['pause', 'stop', 'manual'])
def test_interrupted_decision_requeues_guidance(setup, interrupt):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.gate.clear()
    manager.planner = planner
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    assert planner.entered.wait(2)

    assert user_messages(manager, sid)[0]['status'] == 'processing'
    getattr(manager, interrupt)(sid)
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))

    assert user_messages(manager, sid)[0]['status'] == 'queued'
    assert manager._entries[sid].desktop.inputs == []


def test_expired_decision_requeues_guidance(setup, monkeypatch):
    import game_desktop.manager as module
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.gate.clear()
    manager.planner = planner
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    assert planner.entered.wait(2)
    assert user_messages(manager, sid)[0]['status'] == 'processing'
    real_clock = time.monotonic
    monkeypatch.setattr(module.time, 'monotonic', lambda: real_clock() + 11)
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))

    assert user_messages(manager, sid)[0]['status'] == 'queued'
    assert manager.get(sid)['outcome'] == 'budget'
    assert manager._entries[sid].desktop.inputs == []


def test_accepted_guidance_stays_processed_when_action_execution_fails(setup):
    manager, _, sid = setup
    planner = RecordingPlanner()
    manager.planner = planner
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    def fail_actions(actions):
        raise RuntimeError('desktop unavailable')
    manager._entries[sid].desktop.actions = fail_actions

    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))

    assert user_messages(manager, sid)[0]['status'] == 'processed'
    assert manager.get(sid)['state'] == 'error'


def test_accepted_guidance_stays_processed_when_paused_during_actions(setup):
    manager, _, sid = setup
    planner = RecordingPlanner()
    manager.planner = planner
    manager.store.add_conversation_message(sid, 'user', 'Use the left path')
    action_entered = threading.Event()
    action_gate = threading.Event()
    desktop = manager._entries[sid].desktop
    original_actions = desktop.actions
    def blocked_actions(actions):
        action_entered.set()
        action_gate.wait(3)
        original_actions(actions)
    desktop.actions = blocked_actions
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    assert action_entered.wait(2)

    pausing = threading.Thread(target=manager.pause, args=(sid,))
    pausing.start()
    until(lambda: manager.get(sid)['state'] == 'paused')
    action_gate.set()
    pausing.join(2)
    until(lambda: not manager.is_busy(sid))

    assert user_messages(manager, sid)[0]['status'] == 'processed'
    assert len(desktop.inputs) == 1


def test_guidance_is_session_scoped_and_progress_is_readable(setup):
    manager, _, sid = setup
    planner = RecordingPlanner()
    manager.planner = planner
    own = manager.store.add_conversation_message(sid, 'user', 'Prefer blue targets')
    other = manager.store.add_conversation_message('another-session', 'user', 'Do not deliver here')
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))

    assert [row['id'] for row in planner.messages[0]] == [own['id']]
    assert manager.store.conversation_messages('another-session')[0]['id'] == other['id']
    assert manager.store.conversation_messages('another-session')[0]['status'] == 'queued'
    replies = [row for row in manager.store.conversation_messages(sid) if row['role'] == 'assistant']
    assert any('target is visible' in row['content'] for row in replies)
    assert all('"actions"' not in row['content'] and '"x"' not in row['content'] for row in replies)
    assert all(len(row['content']) <= 600 for row in replies)
    assert any(row['kind'] == 'decision' and row['payload']['actions'] for row in manager.get(sid)['events'])


def test_running_generation_keeps_captured_planner_then_next_start_uses_update(setup):
    manager, _, sid = setup
    first = RecordingPlanner()
    second = RecordingPlanner()
    first.gate.clear()
    manager.planner = first
    manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
    assert first.entered.wait(2)

    manager.update_planner(second)
    first.gate.set()
    until(lambda: not manager.is_busy(sid))

    assert len(first.messages) == 2
    assert second.messages == []
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))
    assert len(second.messages) == 1


def join_session_worker(manager, sid):
    worker = manager._entries[sid].worker
    worker.join(2)
    assert not worker.is_alive(), 'Session worker did not finish'


@pytest.mark.parametrize('interrupt', ['pause', 'manual'])
def test_resume_keeps_round_planner_then_new_start_uses_updated_planner(setup, interrupt):
    manager, _, sid = setup
    first, second = RecordingPlanner(), RecordingPlanner()
    first.gate.clear()
    manager.update_planner(first)
    original_budget = RunBudget(max_calls=2, max_seconds=10)
    manager.start(sid, original_budget)
    assert first.entered.wait(2)
    getattr(manager, interrupt)(sid)
    first.gate.set()
    join_session_worker(manager, sid)
    assert manager.get(sid)['calls'] == 1 and manager.get(sid)['steps'] == 0

    manager.update_planner(second)
    manager.resume(sid)
    join_session_worker(manager, sid)

    assert len(first.messages) == 2
    assert second.messages == []
    assert manager.get(sid)['calls'] == 2 and manager.get(sid)['steps'] == 1
    assert manager.get(sid)['active_budget'] == original_budget.model_dump()
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    join_session_worker(manager, sid)
    assert len(second.messages) == 1
    assert manager.get(sid)['calls'] == manager.get(sid)['steps'] == 1


def test_clearing_global_planner_allows_existing_round_resume_but_blocks_new_start(setup):
    manager, _, sid = setup
    first = RecordingPlanner()
    first.gate.clear()
    manager.update_planner(first)
    manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
    assert first.entered.wait(2)
    manager.pause(sid)
    first.gate.set()
    join_session_worker(manager, sid)

    manager.update_planner(None)
    manager.resume(sid)
    join_session_worker(manager, sid)

    assert len(first.messages) == 2
    assert manager.get(sid)['calls'] == 2 and manager.get(sid)['steps'] == 1
    with pytest.raises(ValueError, match='Configure a model API key'):
        manager.start(sid)


def test_first_manual_resume_captures_current_global_planner(setup):
    manager, _, sid = setup
    first, second = RecordingPlanner(), RecordingPlanner()
    manager.update_planner(first)
    manager.set_budget(sid, RunBudget(max_calls=1, max_seconds=10))
    manager.manual(sid)
    manager.update_planner(second)

    manager.resume(sid)
    join_session_worker(manager, sid)

    assert first.messages == []
    assert len(second.messages) == 1
    assert manager.get(sid)['calls'] == manager.get(sid)['steps'] == 1


def test_first_manual_resume_requires_configured_planner(setup):
    manager, _, sid = setup
    manager.manual(sid)
    manager.update_planner(None)
    with pytest.raises(ValueError, match='Configure a model API key'):
        manager.resume(sid)
    assert manager.get(sid)['state'] == 'manual'
    assert manager.get(sid)['calls'] == manager.get(sid)['steps'] == 0


def test_recovered_round_captures_current_planner_without_persisting_private_snapshot(setup):
    manager, _, sid = setup
    first, second = RecordingPlanner(), RecordingPlanner()
    first.api_key = 'private-planner-secret'
    first.gate.clear()
    manager.update_planner(first)
    manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
    assert first.entered.wait(2)
    manager.pause(sid)
    first.gate.set()
    join_session_worker(manager, sid)
    for session in (manager.get(sid), manager.store.get_session(sid)):
        assert 'active_planner' not in session
        assert 'private-planner-secret' not in repr(session)

    runtime = Runtime()
    runtime.recover = lambda session_id: {**runtime.create(session_id), 'running': True}
    restored = SessionManager(manager.store, runtime, second, desktop_factory=Desktop)
    restored._entries[sid].desktop.url = 'https://game.test/'
    try:
        restored.resume(sid)
        join_session_worker(restored, sid)
        assert len(first.messages) == 1
        assert len(second.messages) == 1
        assert restored.get(sid)['calls'] == 2 and restored.get(sid)['steps'] == 1
        assert 'active_planner' not in restored.get(sid)
        assert 'active_planner' not in restored.store.get_session(sid)
    finally:
        restored.shutdown()


def test_conversation_context_bounds_defer_guidance_without_losing_content(setup):
    manager, _, sid = setup
    planner = RecordingPlanner()
    planner.gate.clear()
    manager.planner = planner
    for index in range(25):
        manager.store.add_conversation_message(sid, 'assistant', f'Old update {index}', status='processed')
    originals = [manager.store.add_conversation_message(sid, 'user', str(index) * 6000) for index in range(6)]
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    assert planner.entered.wait(2)

    snapshot = planner.messages[0]
    delivered = {row['id'] for row in snapshot if row['role'] == 'user'}
    assert 0 < len(delivered) < len(originals)
    assert len(snapshot) <= 20
    assert sum(len(row['content']) for row in snapshot) <= 24000
    assert all(row['content'] == next(original['content'] for original in originals if original['id'] == row['id']) for row in snapshot if row['role'] == 'user')
    rows = user_messages(manager, sid)
    assert all(row['status'] == ('processing' if row['id'] in delivered else 'queued') for row in rows)

    planner.gate.set()
    until(lambda: not manager.is_busy(sid))
    rows = user_messages(manager, sid)
    assert all(row['status'] == ('processed' if row['id'] in delivered else 'queued') for row in rows)
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))
    assert all(row['status'] == 'processed' for row in user_messages(manager, sid))
    delivered_later = {row['id'] for row in planner.messages[1] if row['role'] == 'user' and row['status'] == 'processing'}
    assert delivered_later == {row['id'] for row in originals} - delivered


def test_conversation_count_bound_preserves_recent_history_and_prioritizes_pending(setup):
    manager, _, sid = setup
    planner = RecordingPlanner()
    manager.planner = planner
    for index in range(25):
        manager.store.add_conversation_message(sid, 'assistant', f'Update {index}', status='processed')
    pending = manager.store.add_conversation_message(sid, 'user', 'Choose the safe route')
    manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
    until(lambda: not manager.is_busy(sid))

    snapshot = planner.messages[0]
    assert len(snapshot) == 20
    assert snapshot[-1]['id'] == pending['id']
    assert snapshot[0]['content'] == 'Update 6'
    assert snapshot[-2]['content'] == 'Update 24'
