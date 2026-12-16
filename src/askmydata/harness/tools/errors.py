"""Typed tool errors, the output size cap and the codes of failed tool calls."""

from askmydata.connectors.base import ConnectorError
from askmydata.errors import INTERNAL_ERROR_CODE, AskMyDataError
from askmydata.harness.models import Observation, ToolCall
from askmydata.sql.validation import SQLValidationError

DEFAULT_MAX_OUTPUT_CHARS = 32_000
"""Default size cap of one tool output, as JSON: about 8,000 tokens (`docs/tool-registry.md`)."""

DEFAULT_TOOL_TIMEOUT = 30.0
"""Default time, in seconds, one tool call may take before it fails with `ToolTimeoutError`."""

NOT_EXECUTED = "not_executed"
"""Error code of a requested call the loop did not run (budget exhausted or failed run)."""


class ToolError(AskMyDataError):
    """An expected tool failure. Its message is sent to the model and stored in the trace."""

    code = "tool_error"
    user_message = "A tool could not complete its task."


class UnknownToolError(ToolError):
    code = "unknown_tool"


class InvalidArgumentsError(ToolError):
    code = "invalid_arguments"


class ToolOutputTooLargeError(ToolError):
    """The output is over the tool's `max_output_chars`: the model must ask for less data."""

    code = "tool_output_too_large"


class ToolTimeoutError(ToolError):
    """The call ran longer than the tool's `timeout` and was stopped.

    Not retried: the same call would likely take as long again, and the message asks the model
    for less work (ADR 0013).
    """

    code = "tool_timeout"
    user_message = "A tool took too long to answer."


class ToolInternalError(ToolError):
    """A bug in a tool: an unexpected exception or an output that breaks its model."""

    code = INTERNAL_ERROR_CODE


PASSED_ON = (ToolError, ConnectorError, SQLValidationError)
"""Errors whose message is written for the model and sent to it as is."""


def not_executed(call: ToolCall, reason: str) -> Observation:
    """The answer to a call the loop did not run."""
    return Observation(
        call_id=call.id,
        tool_name=call.name,
        status="error",
        error=f"not executed: {reason}",
        error_code=NOT_EXECUTED,
    )
