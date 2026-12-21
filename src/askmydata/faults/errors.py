"""Errors raised by injected faults (#25).

Each one subclasses the real error it imitates, so it keeps its code, its `retryable` flag and
its handling (retries, observations, arbitration). Only the type name differs, which the trace
records as `error_type`: an injected failure can always be told apart from a real one.
"""

from askmydata.agents.base import AgentError
from askmydata.connectors import ConnectorError, SourceUnavailableError
from askmydata.llm import LLMTimeoutError

PREFIX = "Injected fault: "


class InjectedLLMTimeoutError(LLMTimeoutError):
    """`llm_timeout`: the model call fails as if it ran past the loop's `llm_timeout`."""


class InjectedSQLError(ConnectorError):
    """`sql_error`: the source refuses the query, as when the SQL fails on the server."""


class InjectedSourceUnavailableError(SourceUnavailableError):
    """`tool_unavailable`: the source cannot be reached, so the tool using it fails."""


class InjectedAgentError(AgentError):
    """`agent_failure`: the agent fails before doing anything."""
