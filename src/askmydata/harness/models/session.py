"""The mutable state of a session, updated by the agentic loop."""

from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from askmydata.errors import AskMyDataError
from askmydata.harness.models.base import NonEmptyStr, new_session_id, utc_now
from askmydata.harness.models.messages import Message, UserMessage
from askmydata.harness.models.usage import StopReason, TokenUsage


class SessionStateError(AskMyDataError, ValueError):
    """A session transition that is not allowed from the current state."""

    code = "session_state"
    user_message = "The session cannot do this in its current state."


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
    created_at: AwareDatetime = Field(default_factory=utc_now)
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
