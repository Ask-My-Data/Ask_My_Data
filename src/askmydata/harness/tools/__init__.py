"""Tools: `registry` declares and runs them, `errors` types their failures (`docs/errors.md`)."""

from askmydata.harness.tools.errors import (
    DEFAULT_MAX_OUTPUT_CHARS,
    NOT_EXECUTED,
    InvalidArgumentsError,
    ToolError,
    ToolInternalError,
    ToolOutputTooLargeError,
    UnknownToolError,
    not_executed,
)
from askmydata.harness.tools.registry import Permission, Tool, ToolRegistry

__all__ = [
    "DEFAULT_MAX_OUTPUT_CHARS",
    "NOT_EXECUTED",
    "InvalidArgumentsError",
    "Permission",
    "Tool",
    "ToolError",
    "ToolInternalError",
    "ToolOutputTooLargeError",
    "ToolRegistry",
    "UnknownToolError",
    "not_executed",
]
