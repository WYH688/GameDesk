import copy
import json

import httpx
import pytest
from pydantic import ValidationError

from game_desktop.planner import ModelPlanner, planning_history
from game_desktop.schemas import Decision, SessionCreate


def review(**overrides):
    return {
        'transition_id': 17,
        'result': 'success',
        'evidence': 'The exit opened after the switch was pressed.',
        **overrides,
    }


def test_learning_decision_accepts_legacy_and_evidence_based_responses():
    legacy = Decision.model_validate({'memory': 'Try the lower corridor.'})
    assert legacy.memory == 'Try the lower corridor.'
    assert legacy.expected_result == legacy.applicable_when == ''
    assert legacy.used_experience_ids == []
    assert legacy.review is None

    decision = Decision.model_validate({
        'expected_result': 'The lever will move.',
        'applicable_when': 'The lever is visible.',
        'used_experience_ids': [3],
        'review': review(
            lesson='Press the switch first.',
            applicable_when='The exit is closed.',
            feedback=[{'experience_id': 2, 'verdict': 'supported'}],
        ),
    })
    assert decision.review.transition_id == 17
    assert decision.review.failure_kind == 'unknown'
    assert decision.review.feedback[0].experience_id == 2
    assert Decision.model_validate({'review': review(result='uncertain', evidence='')}).review


@pytest.mark.parametrize('payload', [
    {'used_experience_ids': [0]},
    {'used_experience_ids': ['1']},
    {'used_experience_ids': [True]},
    {'used_experience_ids': [1.0]},
    {'used_experience_ids': [1, 1]},
    {'used_experience_ids': list(range(1, 10))},
    {'expected_result': 'x' * 1001},
    {'applicable_when': 'x' * 1001},
    {'review': review(transition_id=True)},
    {'review': review(transition_id='17')},
    {'review': review(transition_id=0)},
    {'review': review(result='complete')},
    {'review': review(failure_kind='random')},
    {'review': review(evidence=' \t')},
    {'review': review(evidence='x' * 2001)},
    {'review': review(lesson='x' * 2001, applicable_when='in the cave')},
    {'review': review(applicable_when='x' * 1001)},
    {'review': review(lesson='Always jump.')},
    {'review': review(lesson='Always jump.', applicable_when=' \t')},
    {'review': review(confidence=1)},
    {'review': review(feedback=[{'experience_id': 0, 'verdict': 'supported'}])},
    {'review': review(feedback=[{'experience_id': '1', 'verdict': 'supported'}])},
    {'review': review(feedback=[{'experience_id': 1, 'verdict': 'proven'}])},
    {'review': review(feedback=[{'experience_id': 1, 'verdict': 'supported', 'confidence': 1}])},
    {'review': review(feedback=[{'experience_id': 1, 'verdict': 'uncertain'}] * 2)},
    {'review': review(feedback=[{'experience_id': i, 'verdict': 'uncertain'} for i in range(1, 10)])},
])
def test_invalid_learning_decisions_are_rejected(payload):
    with pytest.raises(ValidationError) as raised:
        Decision.model_validate(payload)
    error, = raised.value.errors()
    if error['type'] == 'extra_forbidden':
        assert len(error['loc']) > 1


def test_learning_scope_is_optional_trimmed_and_bounded():
    session = {'url': 'https://game.example/level', 'goal': 'Play'}
    assert SessionCreate(**session).learning_scope == ''
    assert SessionCreate(**session, learning_scope='  Level 3 \n').learning_scope == 'Level 3'
    assert SessionCreate(**session, learning_scope='  ' + 'x' * 160).learning_scope == 'x' * 160
    with pytest.raises(ValidationError):
        SessionCreate(**session, learning_scope='x' * 161)


def request_for(observation, *, vision=True, output=None):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={'output_text': json.dumps(output or {'outcome': 'done'})})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        planner = ModelPlanner('https://model.example/v1', 'model', 'key', client=client, vision=vision)
        decision = planner.decide(observation, 'open the exit', [], [])
    request, = requests
    return request, decision


@pytest.fixture
def learning_observation():
    return {
        'png_base64': 'Y3VycmVudA==',
        'learning': {
            'private_rules': 'private rules here',
            'previous_transition': {
                'id': 17,
                'before': {'title': 'Before', 'conversation': 'before private conversation'},
                'after': {'title': 'After', 'png_base64': 'nested image data'},
                'before_png_base64': 'YmVmb3Jl',
                'after_png_base64': 'YWZ0ZXI=',
                'actions': [{'type': 'press', 'key': 'left'}],
                'expected_result': 'The gate opens.',
                'execution_status': 'completed',
                'used_experience_ids': [3],
                'api_key': 'private token',
            },
            'experiences': [
                {
                    'id': index, 'status': 'candidate',
                    'lesson': 'x' * 10000, 'evidence': 'y' * 10000,
                    'applicable_when': 'z' * 10000, 'conversation': 'private messages',
                }
                for index in range(1, 12)
            ],
        },
    }


def test_planner_projects_bounded_learning_metadata_and_parses_review(learning_observation):
    request, decision = request_for(learning_observation, vision=False, output={'review': review()})
    messages = request['input'][1]['content']
    assert [message['type'] for message in messages] == ['input_text']
    encoded_context = messages[0]['text']
    context = json.loads(encoded_context)['learning']
    assert context['previous_transition'] == {
        'id': 17,
        'before': {'title': 'Before'},
        'after': {'title': 'After'},
        'actions': [{'type': 'press', 'key': 'left'}],
        'expected_result': 'The gate opens.',
        'execution_status': 'completed',
        'used_experience_ids': [],
        'applied_experiences': [],
    }
    assert len(context['experiences']) == 8
    first = context['experiences'][0]
    assert set(first) == {'id', 'status', 'lesson', 'evidence', 'applicable_when'}
    assert first['id'] == 1 and first['status'] == 'candidate'
    assert 0 < len(first['lesson']) <= 2000
    assert 0 < len(first['evidence']) <= 2000
    assert 0 < len(first['applicable_when']) <= 1000
    assert all(value not in encoded_context for value in ('private', 'base64', 'nested image data'))
    assert decision.review.transition_id == 17


def test_planner_projects_store_recall_content_and_text_only_evidence():
    request, _ = request_for({
        'learning': {
            'previous_transition': {
                'id': 17,
                'before': {'browser_error': True},
                'after': {
                    'browser_error': 'Browser became unavailable.' * 30,
                    'elements': [{'tag': 'button', 'text': 'Exit', 'x': 100, 'api_token': 'secret'}],
                },
            },
            'experiences': [{
                'id': 3, 'status': 'verified', 'content': 'Use the lower corridor.',
                'applicable_when': 'The upper gate is locked.',
                'supports': 2, 'contradictions': 0, 'session_id': 'owner-session',
            }],
        },
    }, vision=False)
    learning = json.loads(request['input'][1]['content'][0]['text'])['learning']
    assert learning['previous_transition']['before']['browser_error'] is True
    browser_error = learning['previous_transition']['after']['browser_error']
    assert browser_error.startswith('Browser became unavailable.')
    assert len(browser_error) <= 300
    assert learning['previous_transition']['after']['elements'] == [
        {'tag': 'button', 'text': 'Exit', 'x': 100},
    ]
    assert learning['experiences'] == [{
        'id': 3, 'status': 'verified', 'lesson': 'Use the lower corridor.',
        'applicable_when': 'The upper gate is locked.', 'supports': 2, 'contradictions': 0,
    }]


def test_planner_retains_feedback_only_for_described_applied_experiences(learning_observation):
    previous = learning_observation['learning']['previous_transition']
    previous['used_experience_ids'] = [3, 4, 5, 6]
    previous['applied_experiences'] = [
        {
            'id': 3, 'status': 'verified', 'content': 'Use the lower corridor.',
            'applicable_when': 'The upper gate is locked.', 'evidence': 'x' * 2100,
            'supports': 3, 'contradictions': 0, 'session_id': 'owner-session',
        },
        {'id': 5, 'status': 'revoked', 'lesson': 'Revoked advice.'},
        {'id': 6, 'status': 'candidate', 'lesson': '  '},
        {'id': 7, 'status': 'candidate', 'lesson': 'Never applied.'},
    ]
    feedback = [{'experience_id': index, 'verdict': 'supported'} for index in range(3, 8)]
    request, decision = request_for(learning_observation, output={'review': review(feedback=feedback)})
    projected = json.loads(request['input'][1]['content'][0]['text'])['learning']['previous_transition']
    assert projected['used_experience_ids'] == [3]
    assert projected['applied_experiences'] == [{
        'id': 3, 'status': 'verified', 'lesson': 'Use the lower corridor.',
        'applicable_when': 'The upper gate is locked.', 'evidence': 'x' * 2000,
        'supports': 3, 'contradictions': 0,
    }]
    assert [vote.experience_id for vote in decision.review.feedback] == [3]


def test_planner_accepts_legacy_transition_review_without_guessing_feedback(learning_observation):
    request, decision = request_for(learning_observation, output={
        'review': review(feedback=[{'experience_id': 3, 'verdict': 'supported'}]),
    })
    projected = json.loads(request['input'][1]['content'][0]['text'])['learning']['previous_transition']
    assert projected['used_experience_ids'] == projected['applied_experiences'] == []
    assert decision.review.transition_id == 17
    assert decision.review.feedback == []


def test_planner_labels_current_and_transition_images_in_order(learning_observation):
    request, _ = request_for(learning_observation)
    messages = request['input'][1]['content']
    assert [message['type'] for message in messages] == [
        'input_text', 'input_text', 'input_image', 'input_text', 'input_image', 'input_text', 'input_image',
    ]
    assert [messages[index]['text'] for index in (1, 3, 5)] == [
        'Current screenshot', 'Before transition 17', 'After transition 17',
    ]
    assert [messages[index]['image_url'] for index in (2, 4, 6)] == [
        'data:image/png;base64,Y3VycmVudA==',
        'data:image/png;base64,YmVmb3Jl',
        'data:image/png;base64,YWZ0ZXI=',
    ]


def test_planner_keeps_current_image_position_without_learning():
    request, _ = request_for({'png_base64': 'Y3VycmVudA=='})
    messages = request['input'][1]['content']
    assert [message['type'] for message in messages] == ['input_text', 'input_image']
    assert 'learning' not in json.loads(messages[0]['text'])


def test_planner_prompt_requires_evidence_based_conditional_review():
    request, _ = request_for({})
    prompt = request['input'][0]['content'][0]['text'].lower()
    for term in (
        'expected_result', 'observable', 'previous_transition', 'before and after', 'current screenshot',
        'uncertain', 'missing', 'delayed', 'ambiguous', 'execution', 'environment', 'randomness',
        'conditional', 'used_experience_ids', 'actually applied', 'confidence', 'unverified',
        'applied_experiences', 'browser_error',
    ):
        assert term in prompt


def test_planning_history_never_replays_learning_narratives():
    decision = {
        'id': 1,
        'kind': 'decision',
        'payload': {
            'actions': [{'type': 'press', 'key': 'left'}],
            'outcome': 'continue',
            'expected_result': 'Deleted forecast.',
            'applicable_when': 'Revoked conditions.',
            'used_experience_ids': [3],
            'review': review(lesson='Revoked lesson.', applicable_when='Elsewhere.'),
        },
    }
    events = [decision, {'id': 2, 'kind': 'learning_review', 'payload': {'lesson': 'Revoked lesson.'}}]
    original = copy.deepcopy(events)
    assert planning_history(events) == [{
        'id': 1, 'kind': 'decision',
        'payload': {'actions': [{'type': 'press', 'key': 'left'}], 'outcome': 'continue'},
    }]
    assert events == original
