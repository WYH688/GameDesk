"""Validated contracts shared by the planner, console and desktop driver."""

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def web_url(value: str) -> str:
    value = value.strip()
    parsed = urlsplit(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('An HTTP or HTTPS URL is required')
    if parsed.username or parsed.password:
        raise ValueError('URL credentials are unsupported')
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError('Invalid URL port') from exc
    return value


class Action(BaseModel):
    model_config = ConfigDict(extra='forbid')

    type: Literal['click', 'double_click', 'move', 'press', 'hold', 'type', 'scroll', 'wait', 'navigate']
    x: int | None = Field(default=None, ge=0, le=16383, strict=True)
    y: int | None = Field(default=None, ge=0, le=16383, strict=True)
    key: str | None = Field(default=None, min_length=1, max_length=32)
    keys: list[str] | None = Field(default=None, max_length=8)
    text: str | None = Field(default=None, max_length=2000)
    url: str | None = Field(default=None, max_length=4096)
    duration_ms: int = Field(default=100, ge=0, le=2000, strict=True)
    amount: int = Field(default=0, ge=-20, le=20, strict=True)

    @model_validator(mode='after')
    def check_fields(self):
        if self.type in ('click', 'double_click', 'move') and (self.x is None or self.y is None):
            raise ValueError('Mouse actions require x and y')
        if self.type in ('press', 'hold'):
            if not self.key and not self.keys:
                raise ValueError('Keyboard actions require key or keys')
            if self.key and self.keys:
                raise ValueError('Supply key or keys')
            for key in self.keys or [self.key]:
                if not key or len(key) > 32 or any(c in key for c in '\r\n\x00'):
                    raise ValueError('Invalid key name')
        if self.type == 'type' and self.text is None:
            raise ValueError('Type actions require text')
        if self.type == 'navigate':
            if not self.url:
                raise ValueError('Navigate actions require url')
            self.url = web_url(self.url)
        return self


def validate_batch(actions: list[Action]) -> list[Action]:
    if len(actions) > 20:
        raise ValueError('A batch supports at most 20 actions')
    if sum(action.duration_ms for action in actions) > 5000:
        raise ValueError('A batch supports at most 5000 ms of action time')
    return actions


LearningId = Annotated[int, Field(gt=0, strict=True)]


class ExperienceFeedback(BaseModel):
    model_config = ConfigDict(extra='forbid')

    experience_id: LearningId
    verdict: Literal['supported', 'contradicted', 'uncertain']


class TransitionReview(BaseModel):
    model_config = ConfigDict(extra='forbid')

    transition_id: LearningId
    result: Literal['success', 'failure', 'uncertain']
    failure_kind: Literal['strategy', 'execution', 'environment', 'unknown'] = 'unknown'
    evidence: str = Field(max_length=2000)
    lesson: str = Field(default='', max_length=2000)
    applicable_when: str = Field(default='', max_length=1000)
    feedback: list[ExperienceFeedback] = Field(default_factory=list, max_length=8)

    @model_validator(mode='after')
    def check_review(self):
        if self.result != 'uncertain' and not self.evidence.strip():
            raise ValueError('A conclusive review requires evidence')
        if self.lesson.strip() and not self.applicable_when.strip():
            raise ValueError('A lesson requires applicability conditions')
        if len({item.experience_id for item in self.feedback}) != len(self.feedback):
            raise ValueError('Feedback experience IDs must be unique')
        return self


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')

    thought: str = Field(default='', max_length=4000)
    rules: str = Field(default='', max_length=10000)
    memory: str = Field(default='', max_length=4000, description='Legacy unverified strategy proposal')
    outcome: Literal['continue', 'won', 'lost', 'done'] = 'continue'
    actions: list[Action] = Field(default_factory=list, max_length=20)
    expected_result: str = Field(default='', max_length=1000)
    applicable_when: str = Field(default='', max_length=1000)
    used_experience_ids: list[LearningId] = Field(default_factory=list, max_length=8)
    review: TransitionReview | None = None

    @field_validator('actions')
    @classmethod
    def check_batch(cls, value):
        return validate_batch(value)

    @field_validator('used_experience_ids')
    @classmethod
    def check_experience_ids(cls, value):
        if len(set(value)) != len(value):
            raise ValueError('Used experience IDs must be unique')
        return value


class RunBudget(BaseModel):
    model_config = ConfigDict(extra='forbid')

    max_steps: int = Field(default=30, ge=1, le=1000, strict=True)
    max_calls: int = Field(default=30, ge=1, le=1000, strict=True)
    max_seconds: int = Field(default=300, ge=1, le=3600, strict=True)


class ConversationMessageCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    content: str = Field(min_length=1, max_length=6000, strict=True)

    @field_validator('content', mode='before')
    @classmethod
    def strip_content(cls, value):
        return value.strip() if isinstance(value, str) else value


class SessionCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    url: str = Field(max_length=4096)
    goal: str = Field(min_length=1, max_length=4000)
    name: str = Field(default='', max_length=160)
    rules_urls: list[str] = Field(default_factory=list, max_length=8)
    rules_text: str = Field(default='', max_length=20000)
    budget: RunBudget = Field(default_factory=RunBudget)
    learning_scope: str = Field(default='', max_length=160)

    @field_validator('learning_scope', mode='before')
    @classmethod
    def strip_learning_scope(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator('url')
    @classmethod
    def validate_url(cls, value):
        return web_url(value)

    @field_validator('rules_urls')
    @classmethod
    def validate_rule_urls(cls, value):
        return [web_url(url) for url in value]

    @field_validator('goal')
    @classmethod
    def validate_goal(cls, value):
        if not value.strip():
            raise ValueError('A goal is required')
        return value.strip()
