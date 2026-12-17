"""Common interface of the agents."""

from typing import Protocol

from pydantic import Field

from askmydata.agents.contracts import Contract
from askmydata.errors import AskMyDataError
from askmydata.harness.models import NonEmptyStr, Record, SessionState, new_session_id


class AgentError(AskMyDataError):
    """Raised when an agent cannot return a valid output.

    For example: a limit was reached, its model call failed or its answer is invalid. A new
    run can succeed, because model answers vary (ADR 0009).
    """

    code = "agent_failed"
    retryable = True
    user_message = "An agent could not complete its task."


class RunContext(Record):
    """Where an agent run sits in a question: its own session and the session that started it.

    The user's session has depth 0 and no parent. Each delegation creates a child context one
    level deeper, so every agent run can be traced back to the user's question.
    """

    session_id: NonEmptyStr = Field(default_factory=new_session_id)
    parent_session_id: NonEmptyStr | None = None
    depth: int = Field(default=0, ge=0)

    def child(self) -> "RunContext":
        """The context of a run delegated from this one."""
        return RunContext(parent_session_id=self.session_id, depth=self.depth + 1)

    def new_session(self) -> SessionState:
        """The session an agent uses for this run, linked to its parent in the trace."""
        return SessionState(id=self.session_id, parent_session_id=self.parent_session_id)


class Agent[InputT: Contract, OutputT: Contract](Protocol):
    """An agent with a typed input and output.

    The same agent can handle several requests at once, so `run` must not store anything
    specific to a request on the agent. Each run uses its own session, created with
    `context.new_session()`.
    """

    @property
    def name(self) -> str: ...

    async def run(self, request: InputT, context: RunContext) -> OutputT:
        """Return a complete output, or raise `AgentError`."""
        ...
