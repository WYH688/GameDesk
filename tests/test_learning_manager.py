import copy
import threading

import pytest

from game_desktop.manager import SessionManager
from game_desktop.memory import MemoryStore
from game_desktop.schemas import Action, Decision, RunBudget, SessionCreate
from test_manager import Desktop, Runtime, until


class ChangingDesktop(Desktop):
    def __init__(self, handle):
        super().__init__(handle)
        self.position = 0
        self.fail_actions = False

    def observe(self):
        return {**super().observe(), 'text': f'Position {self.position}; visible target'}

    def actions(self, actions):
        if self.fail_actions:
            raise RuntimeError('driver unavailable')
        super().actions(actions)
        self.position += 1


class ScriptedPlanner:
    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.observations = []

    def decide(self, observation, goal, memories, history, messages=()):
        self.observations.append(copy.deepcopy(observation))
        value = self.decisions.pop(0)
        return value(observation) if callable(value) else value


def make_manager(tmp_path, planner, **request):
    manager = SessionManager(MemoryStore(tmp_path/'learning.db'), Runtime(), planner,
                             desktop_factory=ChangingDesktop)
    session = manager.create(SessionCreate(url='https://game.test/', goal='Reach target', **request))
    until(lambda: manager.get(session['id'])['state'] == 'ready')
    return manager, session['id']


def run(manager, sid, calls=2):
    manager.start(sid, RunBudget(max_steps=10, max_calls=calls, max_seconds=10))
    until(lambda: not manager.is_busy(sid))
    assert manager.get(sid)['state'] == 'waiting', manager.get(sid)


def action_decision(**kwargs):
    return Decision(actions=[Action(type='press', key='right')], **kwargs)


def test_unverified_model_memory_is_not_authoritative_and_next_call_gets_actual_transition(tmp_path):
    planner = ScriptedPlanner([
        action_decision(memory='Try moving right near the target'), Decision(outcome='done'),
    ])
    manager, sid = make_manager(tmp_path, planner)
    try:
        run(manager, sid)
        assert not any(m['kind'] == 'strategy' for m in manager.get(sid)['memories'])
        learning = planner.observations[1]['learning']
        transition = learning['previous_transition']
        assert transition['before']['text'].startswith('Position 0')
        assert transition['after']['text'].startswith('Position 1')
        assert transition['actions'][0]['key'] == 'right'
        assert manager.get(sid)['calls'] == 2
        assert all(row['status'] != 'verified' for row in learning['experiences'])
    finally:
        manager.shutdown()


def test_failure_review_becomes_candidate_in_following_context(tmp_path):
    def review(observation):
        transition = observation['learning']['previous_transition']
        return action_decision(expected_result='Position 2 is visible', review={
            'transition_id': transition['id'], 'result': 'failure', 'failure_kind': 'strategy',
            'evidence': 'Position changed to 1 but the target was not reached',
            'lesson': 'Move closer before attempting the target',
            'applicable_when': 'The target is still ahead after one right move',
        })
    planner = ScriptedPlanner([
        action_decision(expected_result='Target reached'), review, Decision(outcome='done'),
    ])
    manager, sid = make_manager(tmp_path, planner)
    try:
        run(manager, sid, 3)
        experiences = planner.observations[2]['learning']['experiences']
        assert any(e['content'] == 'Move closer before attempting the target' and e['status'] == 'candidate'
                   for e in experiences)
        assert manager.get(sid)['calls'] == 3
    finally:
        manager.shutdown()


def test_budget_boundary_retains_exact_post_action_evidence_for_next_explicit_round(tmp_path):
    planner = ScriptedPlanner([
        action_decision(memory='Move right cautiously'), Decision(outcome='done'),
    ])
    manager, sid = make_manager(tmp_path, planner)
    try:
        run(manager, sid, 1)
        assert len(planner.observations) == 1
        run(manager, sid, 1)
        assert planner.observations[1]['learning']['previous_transition']['after']['text'].startswith('Position 1')
    finally:
        manager.shutdown()


def test_manual_takeover_clears_pending_attribution(tmp_path):
    planner = ScriptedPlanner([action_decision(), Decision(outcome='done')])
    manager, sid = make_manager(tmp_path, planner)
    try:
        run(manager, sid, 1)
        manager.manual(sid)
        manager.manual_actions(sid, [Action(type='press', key='left')])
        run(manager, sid, 1)
        assert planner.observations[1]['learning']['previous_transition'] is None
    finally:
        manager.shutdown()


def test_driver_error_records_error_and_does_not_create_accepted_strategy(tmp_path):
    planner = ScriptedPlanner([action_decision(memory='Right movement wins')])
    manager, sid = make_manager(tmp_path, planner)
    try:
        manager._entry(sid).desktop.fail_actions = True
        manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
        until(lambda: not manager.is_busy(sid))
        assert manager.get(sid)['state'] == 'error'
        transitions = manager.store.learning.list_session(sid)['transitions']
        assert len(transitions) == 1
        assert transitions[0]['execution_status'] == 'error'
        assert not manager.store.learning.recall(sid, manager.get(sid)['game_id'])
    finally:
        manager.shutdown()


def test_legacy_model_strategy_excluded_but_user_rules_remain(tmp_path):
    planner = ScriptedPlanner([Decision(outcome='done')])
    manager, sid = make_manager(tmp_path, planner)
    try:
        manager.store.add_session_memory(sid, 'strategy', 'Unvalidated old tactic', 'model:session:' + sid)
        manager.store.add_session_memory(sid, 'rules', 'Arrows move the player', 'user')
        assert 'Unvalidated old tactic' not in str(manager._session_memories(sid))
        assert 'Arrows move the player' in str(manager._session_memories(sid))
    finally:
        manager.shutdown()


def test_unknown_applied_experience_id_is_not_recorded(tmp_path):
    planner = ScriptedPlanner([action_decision(used_experience_ids=[99999]), Decision(outcome='done')])
    manager, sid = make_manager(tmp_path, planner)
    try:
        run(manager, sid)
        assert planner.observations[1]['learning']['previous_transition']['used_experience_ids'] == []
    finally:
        manager.shutdown()


def test_pause_while_model_is_pending_does_not_accept_its_review(tmp_path):
    entered, gate = threading.Event(), threading.Event()
    def blocked_review(observation):
        transition = observation['learning']['previous_transition']
        entered.set()
        gate.wait(3)
        return Decision(review={
            'transition_id': transition['id'], 'result': 'failure', 'failure_kind': 'strategy',
            'evidence': 'Target not reached', 'lesson': 'Stale tactic', 'applicable_when': 'Near target',
        })
    planner = ScriptedPlanner([action_decision(), blocked_review])
    manager, sid = make_manager(tmp_path, planner)
    try:
        manager.start(sid, RunBudget(max_calls=2, max_seconds=10))
        assert entered.wait(2)
        manager.pause(sid)
        gate.set()
        until(lambda: not manager.is_busy(sid))
        assert not manager.store.learning.list_session(sid)['experiences']
        assert manager.get(sid)['state'] == 'paused'
    finally:
        gate.set()
        manager.shutdown()


def test_session_learning_scope_is_persisted(tmp_path):
    manager, sid = make_manager(tmp_path, ScriptedPlanner([]), learning_scope=' v2 / level 1 ')
    try:
        assert manager.get(sid)['learning_scope'] == 'v2 / level 1'
        assert manager.store.get_session(sid)['learning_scope'] == 'v2 / level 1'
    finally:
        manager.shutdown()


def test_pause_during_context_preparation_does_not_dispatch_model(tmp_path, monkeypatch):
    entered, gate = threading.Event(), threading.Event()
    planner = ScriptedPlanner([])
    manager, sid = make_manager(tmp_path, planner)
    event = manager._event
    def blocked_event(entry, kind, payload):
        if kind == 'observation':
            entered.set()
            gate.wait(3)
        return event(entry, kind, payload)
    monkeypatch.setattr(manager, '_event', blocked_event)
    try:
        manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
        assert entered.wait(2)
        manager.pause(sid)
        gate.set()
        until(lambda: not manager.is_busy(sid))
        assert not planner.observations
        assert manager.get(sid)['calls'] == 0
    finally:
        gate.set()
        manager.shutdown()


def test_expired_context_preparation_does_not_consume_call(tmp_path, monkeypatch):
    import time
    planner = ScriptedPlanner([])
    manager, sid = make_manager(tmp_path, planner)
    event = manager._event
    def delayed_event(entry, kind, payload):
        if kind == 'observation':
            time.sleep(1.1)
        return event(entry, kind, payload)
    monkeypatch.setattr(manager, '_event', delayed_event)
    try:
        manager.start(sid, RunBudget(max_calls=1, max_seconds=1))
        until(lambda: not manager.is_busy(sid))
        assert not planner.observations
        assert manager.get(sid)['calls'] == 0
        assert manager.get(sid)['outcome'] == 'budget'
    finally:
        manager.shutdown()


def test_superseded_and_interrupted_transitions_are_not_left_pending(tmp_path):
    planner = ScriptedPlanner([action_decision(), action_decision()])
    manager, sid = make_manager(tmp_path, planner)
    try:
        run(manager, sid, 2)
        records = manager.store.learning.list_session(sid)
        assert records['stats']['pending'] == 1
        assert any(t['review'] and t['review']['result'] == 'uncertain' for t in records['transitions'])
        manager.manual(sid)
        assert manager.store.learning.list_session(sid)['stats']['pending'] == 0
    finally:
        manager.shutdown()


def test_legacy_strategy_cannot_crowd_out_user_rule(tmp_path):
    manager, sid = make_manager(tmp_path, ScriptedPlanner([]))
    try:
        manager.store.add_session_memory(sid, 'rules', 'Use arrow keys', 'user')
        for number in range(20):
            manager.store.add_session_memory(sid, 'strategy', 'Reach target ' + str(number), 'model:session:' + sid)
        assert any(row['content'] == 'Use arrow keys' for row in manager._session_memories(sid, 'Reach target'))
    finally:
        manager.shutdown()


def test_candidate_requires_two_later_trials_and_is_shared_only_with_exact_scope(tmp_path):
    def failed(observation):
        t = observation['learning']['previous_transition']
        return Decision(outcome='done', review={
            'transition_id': t['id'], 'result': 'failure', 'failure_kind': 'strategy',
            'evidence': 'Only one step moved; target remains ahead',
            'lesson': 'Approach the target before trying to finish', 'applicable_when': 'Target is ahead',
        })
    def apply(observation):
        experience = next(e for e in observation['learning']['experiences'] if e['content'].startswith('Approach'))
        return action_decision(expected_result='Advance one position', used_experience_ids=[experience['id']])
    def support(observation, finish=False):
        t = observation['learning']['previous_transition']
        assert t['before']['text'] != t['after']['text']
        assert t['applied_experiences'][0]['content'].startswith('Approach')
        review = {'transition_id': t['id'], 'result': 'success', 'evidence': 'Position advanced one step',
                  'feedback': [{'experience_id': t['used_experience_ids'][0], 'verdict': 'supported'}]}
        if finish:
            return Decision(outcome='done', review=review)
        decision = apply(observation)
        return Decision.model_validate({**decision.model_dump(), 'review': review})
    planner = ScriptedPlanner([
        action_decision(expected_result='Finish'), failed, apply, support,
        lambda observation: support(observation, finish=True),
    ])
    manager, sid = make_manager(tmp_path, planner, learning_scope='v1 / stage1')
    try:
        run(manager, sid, 2)
        assert manager.store.learning.list_session(sid)['experiences'][0]['status'] == 'candidate'
        run(manager, sid, 3)
        experience = manager.store.learning.list_session(sid)['experiences'][0]
        assert experience['status'] == 'verified' and experience['supports'] == 2
        game_id = manager.get(sid)['game_id']
        assert manager.store.learning.recall('other', game_id, 'v1 / stage1')[0]['id'] == experience['id']
        assert not manager.store.learning.recall('other', game_id, '')
        assert not manager.store.learning.recall('other', game_id, 'v2 / stage1')
        assert manager.get(sid)['calls'] == 3
    finally:
        manager.shutdown()


def test_interrupted_batch_keeps_the_generation_that_issued_it(tmp_path):
    entered, gate = threading.Event(), threading.Event()
    manager, sid = make_manager(tmp_path, ScriptedPlanner([action_decision()]))
    desktop = manager._entry(sid).desktop
    original = desktop.actions
    def blocked(actions):
        entered.set()
        gate.wait(3)
        return original(actions)
    desktop.actions = blocked
    pauser = None
    try:
        manager.start(sid, RunBudget(max_calls=1, max_seconds=10))
        assert entered.wait(2)
        issued_generation = manager._entry(sid).generation
        pauser = threading.Thread(target=manager.pause, args=(sid,))
        pauser.start()
        until(lambda: manager.get(sid)['state'] == 'paused')
        gate.set()
        pauser.join(3)
        until(lambda: not manager.is_busy(sid))
        tid = manager.store.learning.list_session(sid)['transitions'][0]['id']
        transition = manager.store.learning.get_transition(sid, tid)
        assert transition['execution_status'] == 'interrupted'
        assert transition['generation'] == issued_generation
    finally:
        gate.set()
        if pauser:
            pauser.join(3)
        manager.shutdown()
