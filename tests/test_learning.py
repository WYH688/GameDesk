from concurrent.futures import ThreadPoolExecutor
import base64
import json

import pytest

from game_desktop.memory import MemoryStore


PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8'
    '/x8AAwMCAO+aSuoAAAAASUVORK5CYII='
)


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / 'learning.db')


def record(learning, session='original', game='game', scope='level 1', **changes):
    observation = {
        'text': 'Door closed', 'width': 1280, 'height': 720,
        'png_base64': base64.b64encode(PNG).decode('ascii'),
    }
    arguments = {
        'before': observation, 'after': {**observation, 'text': 'Door open'},
        'actions': [{'type': 'press', 'key': 'x'}], 'expected_result': 'Door opens',
    }
    arguments.update(changes)
    return learning.record_transition(session, game, scope, **arguments)


def review(learning, transition, session='original', **changes):
    assessment = {'result': 'success', 'failure_kind': 'unknown', 'evidence': 'Door opened'}
    assessment.update(changes)
    return learning.review_transition(session, transition, assessment)


def recommend(learning, **changes):
    origin = record(
        learning, proposed_lesson='Use X to open the door', applicable_when='Door is closed',
        **changes,
    )
    return origin, learning.recall(
        changes.get('session', 'original'), changes.get('game', 'game'),
        changes.get('scope', 'level 1'),
    )[0]['id']


def feedback(experience, verdict='supported'):
    return {'experience_id': experience, 'verdict': verdict}


def trial(learning, experience, session='original', verdict='supported', **changes):
    transition = record(learning, session=session, used_experience_ids=[experience])
    assert review(learning, transition, session, feedback=[feedback(experience, verdict)], **changes)
    return transition


def test_retains_evidence_and_small_owner_scoped_summary_across_restart(store):
    transition = record(store.learning, generation=4)
    assert review(store.learning, transition)
    learning = MemoryStore(store.path).learning

    summary = learning.list_session('original')['transitions'][0]
    assert summary['id'] == transition
    assert summary['expected_result'] == 'Door opens'
    assert summary['execution_status'] == 'executed'
    assert summary['review']['result'] == 'success'
    assert 'png_base64' not in json.dumps(summary)
    assert learning.list_session('separate')['transitions'] == []
    assert learning.get_transition('separate', transition) is None
    detail = learning.get_transition('original', transition)
    assert detail['generation'] == 4
    assert detail['before']['text'] == 'Door closed'
    assert detail['after']['text'] == 'Door open'
    assert detail['before_png'] == detail['after_png'] == PNG
    assert 'png_base64' not in detail['before']
    assert 'png_base64' not in detail['after']


def test_candidates_require_two_later_trials_and_one_vote_per_transition(store):
    learning = store.learning
    origin, experience = recommend(learning)
    assert review(
        learning, origin, lesson='Use X to open the door', applicable_when='Door is closed',
        feedback=[feedback(experience)],
    )
    assert learning.recall('original', 'game')[0]['supports'] == 0

    first = record(learning, used_experience_ids=[experience, experience])
    assert review(learning, first, feedback=[feedback(experience), feedback(experience)])
    assert review(learning, first, feedback=[feedback(experience)]) is None
    assert learning.recall('original', 'game')[0]['status'] == 'candidate'
    assert learning.recall('original', 'game')[0]['supports'] == 1

    trial(learning, experience)
    assert learning.recall('original', 'game')[0]['status'] == 'verified'
    assert learning.recall('original', 'game')[0]['supports'] == 2
    trial(learning, experience, verdict='contradicted', result='failure', failure_kind='strategy')
    row = learning.recall('original', 'game')[0]
    assert row['status'] == 'disputed'
    assert row['contradictions'] == 1
    assert learning.recall('separate', 'game', 'level 1') == []


@pytest.mark.parametrize(('result', 'failure_kind'), [
    ('uncertain', 'unknown'), ('failure', 'execution'), ('failure', 'environment'), ('failure', 'unknown'),
])
def test_uncertain_and_infrastructure_reviews_cannot_create_lessons_or_vote(store, result, failure_kind):
    learning = store.learning
    _, experience = recommend(learning)
    trial(
        learning, experience, result=result, failure_kind=failure_kind,
        lesson='A different rule', applicable_when='Anytime',
    )
    rows = learning.recall('original', 'game')
    assert len(rows) == 1
    assert rows[0]['supports'] == rows[0]['contradictions'] == 0


@pytest.mark.parametrize('execution_status', ['error', 'interrupted'])
def test_review_requires_an_executed_transition(store, execution_status):
    learning = store.learning
    transition = record(learning, execution_status=execution_status)
    assert review(learning, transition) is None


def test_review_requires_before_and_after_evidence_and_the_matching_transition(store):
    learning = store.learning
    transition = record(learning, after={})
    assert review(learning, transition) is None
    transition = record(learning)
    assert review(learning, transition, evidence='  ') is None
    assert review(learning, transition, result='invalid') is None
    assert review(learning, transition, session='other') is None
    assert review(learning, transition, transition_id=transition + 1) is None
    assert review(learning, transition, transition_id=transition)


def test_sharing_requires_exact_game_and_nonempty_scope_and_applied_ids(store):
    learning = store.learning
    _, experience = recommend(learning)
    assert learning.recall('visitor', 'game', 'level 1') == []
    candidate_trial = record(learning, session='visitor', used_experience_ids=[experience])
    trial(learning, experience)
    trial(learning, experience)
    assert learning.recall('visitor', 'game', 'level 1')[0]['id'] == experience
    assert learning.recall('visitor', 'game', '') == []
    assert learning.recall('visitor', 'game', 'Level 1') == []
    assert learning.recall('visitor', 'other', 'level 1') == []

    not_applied = record(learning, session='visitor')
    wrong_game = record(learning, session='visitor', game='other', used_experience_ids=[experience])
    wrong_level = record(learning, session='visitor', scope='', used_experience_ids=[experience])
    for transition in (candidate_trial, not_applied, wrong_game, wrong_level):
        assert review(learning, transition, 'visitor', feedback=[feedback(experience), feedback(42000)])
    assert learning.recall('original', 'game')[0]['supports'] == 2
    trial(learning, experience, session='visitor')
    assert learning.recall('original', 'game')[0]['supports'] == 3


def test_revoked_lessons_are_excluded_and_cannot_be_recreated_by_dedup(store):
    learning = store.learning
    _, experience = recommend(learning)
    assert not learning.revoke('visitor', experience)
    assert learning.revoke('original', experience)
    transition = record(learning, proposed_lesson='Use X to open the door', applicable_when='Door is closed')
    assert review(learning, transition, lesson='Use X to open the door', applicable_when='Door is closed')
    assert learning.recall('original', 'game') == []
    experiences = learning.list_session('original')['experiences']
    assert [(row['id'], row['status']) for row in experiences] == [(experience, 'revoked')]


def test_deletion_removes_owned_evidence_and_recalculates_surviving_experiences(store):
    learning = store.learning
    origin, experience = recommend(learning)
    trial(learning, experience)
    trial(learning, experience)
    counterexample = trial(
        learning, experience, session='counterexample', verdict='contradicted',
        result='failure', failure_kind='strategy',
    )
    assert learning.recall('original', 'game')[0]['status'] == 'disputed'

    store.delete_session('counterexample')
    assert learning.get_transition('counterexample', counterexample) is None
    assert learning.recall('original', 'game')[0]['status'] == 'verified'
    assert learning.recall('original', 'game')[0]['contradictions'] == 0

    surviving_trial = trial(learning, experience, session='surviving')
    store.delete_session('original')
    assert learning.get_transition('original', origin) is None
    assert learning.list_session('original')['experiences'] == []
    assert learning.recall('visitor', 'game', 'level 1') == []
    survivor = learning.get_transition('surviving', surviving_trial)
    assert survivor['used_experience_ids'] == []
    assert survivor['review']['feedback'] == []


def test_concurrent_reviews_persist_once(store):
    learning = store.learning
    _, experience = recommend(learning)
    transition = record(learning, used_experience_ids=[experience])
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(
            lambda _: review(learning, transition, feedback=[feedback(experience)]), range(8),
        ))
    assert sum(result is not None for result in results) == 1
    assert learning.recall('original', 'game')[0]['supports'] == 1


@pytest.mark.parametrize('observation', [
    {'title': 'Game', 'url': 'https://example.test/', 'width': 1280, 'height': 720},
    {'elements': [{'tag': '', 'text': '', 'width': None}]},
    {'text': 'Looked useful', 'browser_error': 'BrowserUnreachable'},
])
def test_review_requires_gameplay_evidence_and_no_browser_error(store, observation):
    learning = store.learning
    transition = record(learning, after=observation, proposed_lesson='Unfounded')
    detail = learning.get_transition('original', transition)
    assert not detail['reviewable']
    assert detail['after'].get('browser_error') == observation.get('browser_error')
    assert review(learning, transition) is None
    assert learning.recall('original', 'game') == []


def test_before_browser_error_blocks_learning_even_with_a_screenshot(store):
    learning = store.learning
    transition = record(learning, before={
        'png_base64': base64.b64encode(PNG).decode('ascii'),
        'browser_error': 'RuntimeError',
    }, proposed_lesson='Unfounded')
    detail = learning.get_transition('original', transition)
    assert detail['before']['browser_error'] == 'RuntimeError'
    assert detail['before_png'] == PNG
    assert review(learning, transition) is None
    assert learning.recall('original', 'game') == []


def test_blank_uncertain_assessment_closes_pending_without_learning(store):
    learning = store.learning
    _, experience = recommend(learning)
    transition = record(learning, used_experience_ids=[experience])
    assessment = review(
        learning, transition, result='uncertain', evidence='', lesson='Do not save this',
        applicable_when='Always', feedback=[feedback(experience)],
    )
    assert assessment['result'] == 'uncertain'
    assert assessment['evidence'] == ''
    assert assessment['feedback'] == []
    assert review(learning, transition) is None
    assert len(learning.recall('original', 'game')) == 1
    assert learning.recall('original', 'game')[0]['supports'] == 0
    summary = learning.list_session('original')
    assert summary['stats']['reviewed'] == 1
    assert summary['stats']['closed'] == 0
    assert summary['stats']['pending'] == 1
    assert summary['transitions'][0]['review']['closed'] is False


def test_visible_elements_can_supply_evidence_without_text_or_screenshot(store):
    learning = store.learning
    transition = record(learning, after={'elements': [{'tag': 'canvas', 'width': 90}]})
    assert review(learning, transition)


def test_complete_action_chords_and_typed_text_survive_storage(store):
    learning = store.learning
    actions = [
        {'type': 'hold', 'keys': ['Shift', 'Right'], 'duration_ms': 1800},
        {'type': 'type', 'text': ' ' + 'x' * 1998 + ' ', 'duration_ms': 0},
    ]
    transition = record(learning, actions=actions)
    assert learning.get_transition('original', transition)['actions'] == actions


def test_empty_action_batch_does_not_teach_or_support_a_strategy(store):
    learning = store.learning
    _, experience = recommend(learning)
    transition = record(
        learning, actions=[], used_experience_ids=[experience], proposed_lesson='Do nothing',
    )
    assessed = review(learning, transition, lesson='Do nothing', feedback=[feedback(experience)])
    assert assessed['feedback'] == []
    rows = learning.recall('original', 'game')
    assert len(rows) == 1 and rows[0]['supports'] == 0


@pytest.mark.parametrize(('result', 'failure_kind', 'verdict'), [
    ('success', 'unknown', 'contradicted'),
    ('failure', 'strategy', 'supported'),
    ('failure', 'unknown', 'contradicted'),
    ('failure', 'unknown', 'supported'),
    ('success', 'unknown', 'uncertain'),
])
def test_feedback_must_agree_with_a_conclusive_trial(store, result, failure_kind, verdict):
    learning = store.learning
    _, experience = recommend(learning)
    transition = record(learning, used_experience_ids=[experience])
    assessed = review(
        learning, transition, result=result, failure_kind=failure_kind,
        feedback=[feedback(experience, verdict)],
    )
    assert assessed['feedback'] == []
    row = learning.recall('original', 'game')[0]
    assert row['supports'] == row['contradictions'] == 0


def test_recall_returns_bounded_source_evidence_only_for_recalled_experience(store):
    learning = store.learning
    origin, experience = recommend(learning)
    evidence = 'Source: Door opened. ' + 'x' * 1900
    assert review(learning, origin, evidence=evidence)
    later = record(learning, used_experience_ids=[experience])
    assert review(learning, later, evidence='Private trial detail', feedback=[feedback(experience)])
    assert learning.recall('visitor', 'game', 'level 1') == []
    trial(learning, experience)
    owner_row = learning.recall('original', 'game')[0]
    shared_row = learning.recall('visitor', 'game', 'level 1')[0]
    for row in (owner_row, shared_row):
        assert row['evidence'] == evidence[:400]
        assert set(row) == {
            'id', 'session_id', 'content', 'applicable_when', 'status',
            'supports', 'contradictions', 'source_transition_id', 'evidence',
        }
    assert learning.get_transition('visitor', origin) is None


def test_close_pending_keeps_evidence_and_rejects_late_reviews(store):
    learning = store.learning
    reviewed = record(learning)
    assert review(learning, reviewed)
    pending = record(learning)
    interrupted = record(learning, execution_status='interrupted')
    foreign = record(learning, session='foreign')

    assert learning.close_pending('original', 'Manual control started') == 1
    assert learning.close_pending('original', 'Another reason') == 0
    assert review(learning, pending, lesson='Late strategy') is None
    summary = learning.list_session('original')
    assert summary['stats']['pending'] == 0
    assert summary['stats']['reviewed'] == 1
    assert summary['stats']['closed'] == 1
    rows = {row['id']: row for row in summary['transitions']}
    assert rows[pending]['review']['closed'] is True
    assert rows[pending]['reviewable'] is True
    assert rows[interrupted]['reviewable'] is False
    assert rows[interrupted]['review'] is None
    detail = learning.get_transition('original', pending)
    assert detail['review']['result'] == 'uncertain'
    assert detail['review']['evidence'] == 'Manual control started'
    assert detail['execution_status'] == 'executed'
    assert detail['before_png'] == detail['after_png'] == PNG
    assert detail['actions'] == [{'type': 'press', 'key': 'x'}]
    assert learning.get_transition('original', reviewed)['review']['result'] == 'success'
    assert learning.get_transition('original', interrupted)['review'] is None
    assert learning.get_transition('foreign', foreign)['review'] is None


def test_applied_experiences_are_owned_and_use_current_access_without_recall_ranking(store):
    learning = store.learning
    source, experience = recommend(learning)
    assert review(learning, source, evidence='The door opened after X')
    trial(learning, experience)
    trial(learning, experience)
    _, foreign_candidate = recommend(learning, session='third')
    foreign_trial = record(learning, session='visitor', used_experience_ids=[experience, foreign_candidate])
    owned_trial = record(learning, used_experience_ids=[experience])
    for index in range(10):
        record(learning, session='visitor', proposed_lesson=f'Closer target result {index}')
    assert all(row['id'] != experience for row in learning.recall('visitor', 'game', 'level 1', 'target'))
    assert learning.get_applied_experiences('original', foreign_trial) == []
    assert learning.get_applied_experiences('visitor', 0) == []
    applied = learning.get_applied_experiences('visitor', foreign_trial)
    assert [row['id'] for row in applied] == [experience]
    assert applied[0]['content'] == 'Use X to open the door'
    assert applied[0]['applicable_when'] == 'Door is closed'
    assert applied[0]['evidence'] == 'The door opened after X'

    trial(learning, experience, verdict='contradicted', result='failure', failure_kind='strategy')
    assert learning.get_applied_experiences('visitor', foreign_trial) == []
    assert learning.get_applied_experiences('original', owned_trial)[0]['status'] == 'disputed'
    assert learning.revoke('original', experience)
    assert learning.get_applied_experiences('original', owned_trial) == []


def test_applied_experiences_are_bounded_to_eight(store):
    learning = store.learning
    for index in range(9):
        record(learning, proposed_lesson=f'Lesson {index}')
    ids = [row['id'] for row in learning.recall('original', 'game', limit=12)]
    transition = record(learning, used_experience_ids=ids)
    assert len(learning.get_applied_experiences('original', transition)) == 8
