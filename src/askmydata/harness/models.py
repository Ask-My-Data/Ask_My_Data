"""Core data models of the harness.

Provider SDKs are translated into these types by the LLM adapters, so the rest of the
harness (loop, tools, sessions, trace) never depends on a specific provider.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, model_validator

NonEmptyStr = Annotated[str, Field(min_length=1)]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def new_session_id() -> str:
    """A new unique session id, `s_` followed by 32 hex digits."""
    return f"s_{uuid4().hex}"


class Record(BaseModel):
    """Base for everything written to the history or the trace.

    Fields cannot be reassigned, but `frozen` is shallow: nested dicts and lists (tool
    arguments, outputs) can still be modified in place, so treat them as read-only.
    NaN and infinity are rejected because JSON cannot represent them.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


# --- Tool calls and observations ---


def _empty_object_schema() -> dict[str, JsonValue]:
    return {"type": "object", "properties": {}}


class ToolSpec(Record):
    """A tool as declared to the model: its parameters are a JSON schema."""

    name: NonEmptyStr
    description: NonEmptyStr
    parameters: dict[str, JsonValue] = Field(default_factory=_empty_object_schema)


class ToolCall(Record):
    """A request from the model to run a tool. The harness decides whether to run it."""

    id: NonEmptyStr
    name: NonEmptyStr
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class Observation(Record):
    """The result of a ToolCall. Tool errors are data, sent back to the model."""

    call_id: NonEmptyStr
    tool_name: NonEmptyStr
    status: Literal["ok", "error"]
    output: JsonValue = None
    error: str | None = None

    @model_validator(mode="after")
    def _status_matches_content(self) -> Self:
        if self.status == "ok" and self.error is not None:
            raise ValueError("an 'ok' observation cannot carry an error")
        if self.status == "error" and not self.error:
            raise ValueError("an 'error' observation needs an error message")
        if self.status == "error" and self.output is not None:
            raise ValueError("an 'error' observation cannot carry an output")
        return self


# --- Messages ---


class SystemMessage(Record):
    role: Literal["system"] = "system"
    content: NonEmptyStr


class UserMessage(Record):
    role: Literal["user"] = "user"
    content: NonEmptyStr


class ProviderData(Record):
    """Opaque data an adapter must send back unchanged, such as Gemini thought signatures.

    Only the adapter of the matching provider reads it; the rest of the harness keeps it as is.
    """

    provider: NonEmptyStr
    data: JsonValue


class AssistantMessage(Record):
    """Model output: text, tool calls, or both. Without tool calls, it is the final answer."""

    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    provider_data: ProviderData | None = None

    @model_validator(mode="after")
    def _has_content_and_unique_call_ids(self) -> Self:
        if not self.content and not self.tool_calls:
            raise ValueError("an assistant message needs content or at least one tool call")
        ids = [call.id for call in self.tool_calls]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate tool call ids: {ids}")
        return self

    @property
    def is_final(self) -> bool:
        return not self.tool_calls


class ToolMessage(Record):
    """Carries one observation back to the model."""

    role: Literal["tool"] = "tool"
    observation: Observation


Message = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolMessage,
    Field(discriminator="role"),
]


# --- Usage and stop reasons ---


class TokenUsage(Record):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


StopReason = Literal[
    "final_answer", "max_iterations", "call_budget_exhausted", "context_exhausted", "error"
]


# --- Events ---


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
    type: Literal["error"] = "error"
    error_type: NonEmptyStr
    message: str


class SessionEndedPayload(Record):
    type: Literal["session_ended"] = "session_ended"
    stop_reason: StopReason
    iterations: int = Field(ge=0)


class PlannedStep(Record):
    """A step of a supervisor plan, as recorded. The agent names are checked by the supervisor."""

    id: NonEmptyStr
    agent: NonEmptyStr
    task: NonEmptyStr
    reason: NonEmptyStr
    depends_on: tuple[NonEmptyStr, ...] = ()


class PlanPayload(Record):
    """The supervisor accepted a plan for the question."""

    type: Literal["plan"] = "plan"
    steps: tuple[PlannedStep, ...] = Field(min_length=1)


class DelegationStartedPayload(Record):
    """The supervisor gave a plan step to an agent, which runs in session `child_session_id`."""

    type: Literal["delegation_started"] = "delegation_started"
    step_id: NonEmptyStr
    agent: NonEmptyStr
    reason: NonEmptyStr
    child_session_id: NonEmptyStr
    depth: int = Field(ge=1)
    input: dict[str, JsonValue]


class DelegationEndedPayload(Record):
    """A delegated step finished. `output` is set when done, `error_type` when it failed."""

    type: Literal["delegation_ended"] = "delegation_ended"
    step_id: NonEmptyStr
    status: Literal["done", "failed", "cancelled"]
    duration_ms: float = Field(ge=0)
    output: dict[str, JsonValue] | None = None
    error_type: NonEmptyStr | None = None


EventPayload = Annotated[
    SessionStartedPayload
    | LLMCallPayload
    | ToolCallPayload
    | ErrorPayload
    | PlanPayload
    | DelegationStartedPayload
    | DelegationEndedPayload
    | SessionEndedPayload,
    Field(discriminator="type"),
]


class Event(Record):
    """One trace entry: a common envelope and a payload specific to the event type.

    The type is stored only in the payload, so the two can never disagree.
    """

    timestamp: AwareDatetime = Field(default_factory=_utc_now)
    session_id: NonEmptyStr
    actor: NonEmptyStr
    payload: EventPayload

    @property
    def type(self) -> str:
        return self.payload.type


# --- Session state ---


class SessionStateError(ValueError):
    """A session transition that is not allowed from the current state."""


class SessionState(BaseModel):
    """Mutable state of a session, updated by the agentic loop.

    A session is a conversation made of turns: each turn answers one user question and ends
    with a stop reason. `iterations` and `tool_calls` count the current turn, so the loop
    limits apply per question; `llm_calls` and `usage` count the whole session.

    `status` and `stop_reason` must only change through `start_turn`, `finish` and `close`,
    which check the transition before changing anything. Assignments are validated, but a
    failed assignment still leaves the invalid value in place, and in-place changes such as
    `messages.append()` are not validated at all.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, validate_assignment=True)

    id: NonEmptyStr = Field(default_factory=new_session_id)
    parent_session_id: NonEmptyStr | None = None  # the session that delegated this run
    created_at: AwareDatetime = Field(default_factory=_utc_now)
    status: Literal["active", "closed"] = "active"
    messages: list[Message] = Field(default_factory=list)
    turn: int = Field(default=0, ge=0)
    iterations: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    stop_reason: StopReason | None = None

    @property
    def in_turn(self) -> bool:
        """A turn was started and has no stop reason yet: it is running or was interrupted."""
        return self.turn > 0 and self.stop_reason is None

    @model_validator(mode="after")
    def _not_closed_during_a_turn(self) -> Self:
        if self.status == "closed" and self.in_turn:
            raise ValueError("a session cannot be closed during a turn")
        return self

    def start_turn(self, question: str) -> None:
        """Add a user question and reset the per-turn counters."""
        if self.status == "closed":
            raise SessionStateError("cannot ask a question in a closed session")
        if self.in_turn:
            raise SessionStateError("the previous turn has not finished")
        message = UserMessage(content=question)
        self.messages.append(message)
        self.turn += 1
        self.iterations = 0
        self.tool_calls = 0
        self.stop_reason = None

    def finish(self, reason: StopReason) -> None:
        """Record why the current run stopped."""
        if self.status == "closed":
            raise SessionStateError("cannot finish a run in a closed session")
        if self.stop_reason is not None:
            raise SessionStateError(f"the run has already finished ({self.stop_reason})")
        self.stop_reason = reason

    def close(self) -> None:
        """Close the session for good. Closing an already closed session does nothing."""
        if self.in_turn:
            raise SessionStateError("cannot close a session during a turn")
        self.status = "closed"
