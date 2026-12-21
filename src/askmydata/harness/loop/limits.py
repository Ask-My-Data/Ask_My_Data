"""Limits of one turn of the agentic loop: iterations, tool calls, context, timeout, retries."""

from pydantic import Field, PositiveFloat

from askmydata.harness.context import ContextLimits
from askmydata.harness.models import Record
from askmydata.harness.retry import RetryPolicy

DEFAULT_MAX_ITERATIONS = 10
"""Default number of model calls allowed to answer one question."""

DEFAULT_MAX_TOOL_CALLS = 20
"""Default number of tool calls allowed to answer one question."""

DEFAULT_LLM_TIMEOUT = 60.0
"""Default time, in seconds, one model call may take before it fails with `LLMTimeoutError`."""

DEFAULT_LLM_RETRY = RetryPolicy(max_attempts=3, initial_delay=1.0, max_delay=10.0)
"""A model call runs at most 3 times, after waits of 1 s then 2 s (ADR 0013)."""

DEFAULT_TOOL_RETRY = RetryPolicy(max_attempts=2, initial_delay=0.5, max_delay=10.0)
"""A tool call runs at most twice, after a wait of 0.5 s (ADR 0013)."""


class LoopLimits(Record):
    """Limits for one turn.

    An iteration is one model turn, which can request several tool calls. Tool calls have their
    own timeout, set on each tool (`Tool.timeout`). Retries apply to one call each and only to
    retryable errors (`askmydata.harness.retry`).
    """

    max_iterations: int = Field(default=DEFAULT_MAX_ITERATIONS, ge=1)
    max_tool_calls: int = Field(default=DEFAULT_MAX_TOOL_CALLS, ge=0)
    llm_timeout: PositiveFloat = DEFAULT_LLM_TIMEOUT
    llm_retry: RetryPolicy = DEFAULT_LLM_RETRY
    tool_retry: RetryPolicy = DEFAULT_TOOL_RETRY
    context: ContextLimits = Field(default_factory=ContextLimits)
