"""Trace events: a common envelope (`Event`) and one payload per event type.

The payloads of the agentic loop are here; those of the supervisor are in `supervisor_events`.
"""

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from askmydata.harness.models.base import NonEmptyStr, Record, utc_now
from askmydata.harness.models.messages import AssistantMessage, Message, Observation, ToolCall
from askmydata.harness.models.supervisor_events import (
    AnswerPayload,
    ArbitrationPayload,
    DelegationEndedPayload,
    DelegationStartedPayload,
    FailurePayload,
    PlanPayload,
    StepStatusPayload,
)
from askmydata.harness.models.usage import StopReason, TokenUsage


class SessionStartedPayload(Record):
    """`system_prompt` is the agent's prompt for this run; `messages` is the session history."""

    type: Literal["session_started"] = "session_started"
    agent: NonEmptyStr
    parent_session_id: NonEmptyStr | None = None
    system_prompt: NonEmptyStr | None = None
    messages: tuple[Message, ...]


class LLMCallPayload(Record):
    type: Literal["llm_call"] = "llm_call"
    model: NonEmptyStr
    usage: TokenUsage
    duration_ms: float = Field(ge=0)
    reply: AssistantMessage


class ToolCallPayload(Record):
    type: Literal["tool_call"] = "tool_call"
    call: ToolCall
    observation: Observation
    duration_ms: float = Field(ge=0)

    @model_validator(mode="after")
    def _observation_answers_call(self) -> Self:
        if (self.observation.call_id, self.observation.tool_name) != (self.call.id, self.call.name):
            raise ValueError("the observation does not match the tool call")
        return self


class ErrorPayload(Record):
    """`code` is the error's stable code (`docs/errors.md`); absent in traces written before it."""

    type: Literal["error"] = "error"
    error_type: NonEmptyStr
    message: str
    code: NonEmptyStr | None = None


class RetryPayload(Record):
    """A call failed with a retryable error and will run again after `delay_ms` (#23).

    `attempt` is the attempt that failed, counted from 1. The error is described as in an
    `error` event: its type, its code, and its message only when our own code wrote it.
    """

    type: Literal["retry"] = "retry"
    target: Literal["llm", "tool"]
    tool_name: NonEmptyStr | None = None
    attempt: int = Field(ge=1)
    max_attempts: int = Field(ge=2)
    error_type: NonEmptyStr
    code: NonEmptyStr
    message: str
    delay_ms: float = Field(ge=0)


class SessionEndedPayload(Record):
    type: Literal["session_ended"] = "session_ended"
    stop_reason: StopReason
    iterations: int = Field(ge=0)


EventPayload = Annotated[
    SessionStartedPayload
    | LLMCallPayload
    | ToolCallPayload
    | ErrorPayload
    | RetryPayload
    | PlanPayload
    | DelegationStartedPayload
    | DelegationEndedPayload
    | StepStatusPayload
    | ArbitrationPayload
    | AnswerPayload
    | FailurePayload
    | SessionEndedPayload,
    Field(discriminator="type"),
]


class Event(Record):
    """One trace entry: a common envelope and a payload specific to the event type.

    The type is stored only in the payload, so the two can never disagree.
    """

    timestamp: AwareDatetime = Field(default_factory=utc_now)
    session_id: NonEmptyStr
    actor: NonEmptyStr
    payload: EventPayload

    @property
    def type(self) -> str:
        return self.payload.type
