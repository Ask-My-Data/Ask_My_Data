"""Common interface of the agents."""

from typing import Protocol

from askmydata.agents.contracts import Contract


class AgentError(Exception):
    """Raised when an agent cannot return a valid output.

    For example: a limit was reached, its model call failed or its answer is invalid.
    """


class Agent[InputT: Contract, OutputT: Contract](Protocol):
    """An agent with a typed input and output.

    The same agent can handle several requests at once, so `run` must not store anything
    specific to a request on the agent. Each model run needs its own `SessionState`.
    """

    @property
    def name(self) -> str: ...

    async def run(self, request: InputT) -> OutputT:
        """Return a complete output, or raise `AgentError`."""
        ...
