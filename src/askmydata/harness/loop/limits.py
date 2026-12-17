"""Limits of one turn of the agentic loop: iterations, tool calls, context and model timeout."""

from pydantic import Field, PositiveFloat

from askmydata.harness.context import ContextLimits
from askmydata.harness.models import Record

DEFAULT_MAX_ITERATIONS = 10
"""Default number of model calls allowed to answer one question."""

DEFAULT_MAX_TOOL_CALLS = 20
"""Default number of tool calls allowed to answer one question."""

DEFAULT_LLM_TIMEOUT = 60.0
"""Default time, in seconds, one model call may take before it fails with `LLMTimeoutError`."""


class LoopLimits(Record):
    """Limits for one turn.

    An iteration is one model turn, which can request several tool calls. Tool calls have their
    own timeout, set on each tool (`Tool.timeout`).
    """

    max_iterations: int = Field(default=DEFAULT_MAX_ITERATIONS, ge=1)
    max_tool_calls: int = Field(default=DEFAULT_MAX_TOOL_CALLS, ge=0)
    llm_timeout: PositiveFloat = DEFAULT_LLM_TIMEOUT
    context: ContextLimits = Field(default_factory=ContextLimits)
