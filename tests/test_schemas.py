import pytest
from pydantic import ValidationError

from game_desktop import schemas
from game_desktop.schemas import Action, Decision, RunBudget, SessionCreate


@pytest.mark.parametrize('payload', [
    {'type': 'hold', 'key': 'left', 'duration_ms': 2001},
    {'type': 'click', 'x': -1, 'y': 10},
    {'type': 'click', 'x': 10},
    {'type': 'press'},
    {'type': 'navigate', 'url': 'file:///etc/passwd'},
    {'type': 'shell', 'text': 'echo hello'},
])
def test_invalid_actions_are_rejected(payload):
    with pytest.raises(ValidationError):
        Action.model_validate(payload)


def test_decision_enforces_total_duration():
    with pytest.raises(ValidationError):
        Decision(actions=[Action(type='wait', duration_ms=2000)] * 3)


def test_accepts_generic_mouse_and_keyboard_actions():
    decision = Decision(actions=[Action(type='click', x=100, y=200), Action(type='hold', keys=['w', 'shift'], duration_ms=300)])
    assert decision.actions[1].keys == ['w', 'shift']


def test_session_rejects_non_web_urls_and_empty_goal():
    with pytest.raises(ValidationError):
        SessionCreate(url='file:///etc/passwd', goal='play')
    with pytest.raises(ValidationError):
        SessionCreate(url='https://example.com', goal='   ')
    with pytest.raises(ValidationError):
        RunBudget(max_calls=0)


def test_session_budget_defaults_and_validates():
    session = SessionCreate(url='https://example.com', goal='play')
    assert session.budget == RunBudget()

    custom = SessionCreate(url='https://example.com', goal='play', budget={'max_steps': 8, 'max_calls': 4})
    assert custom.budget == RunBudget(max_steps=8, max_calls=4)

    with pytest.raises(ValidationError):
        SessionCreate(url='https://example.com', goal='play', budget={'max_calls': 0})


def test_conversation_message_strips_and_accepts_length_boundary():
    contract = getattr(schemas, 'ConversationMessageCreate', None)
    assert contract is not None, 'Conversation message contract is required'
    assert contract(content='  Use arrows\n').content == 'Use arrows'
    assert len(contract(content='x' * 6000).content) == 6000


@pytest.mark.parametrize('payload', [
    {'content': ''}, {'content': ' \n\t '}, {'content': 'x' * 6001},
    {'content': 123}, {'content': {'nested': 'value'}},
    {'content': 'hello', 'role': 'assistant'}, {'content': 'hello', 'actions': []},
])
def test_conversation_message_rejects_invalid_content_and_extra_fields(payload):
    contract = getattr(schemas, 'ConversationMessageCreate', None)
    assert contract is not None, 'Conversation message contract is required'
    with pytest.raises(ValidationError):
        contract.model_validate(payload)
