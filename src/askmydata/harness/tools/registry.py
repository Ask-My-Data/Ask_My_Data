"""Tool registry: declares the tools an agent can call, then validates and runs its calls.

A call never raises: every failure becomes an `error` observation sent back to the model, typed
by the code of its error (`errors.py`, `docs/errors.md`). A retryable failure can first be run
again, within the caller's `RetryPolicy` (#23).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, get_args

from pydantic import BaseModel, JsonValue, ValidationError

from askmydata.errors import AskMyDataError
from askmydata.harness.models import Observation, Record, ToolCall, ToolCallPayload, ToolSpec
from askmydata.harness.retry import NO_RETRY, OnRetry, RetryPolicy, Sleep, call_with_retries
from askmydata.harness.tools.errors import (
    DEFAULT_MAX_OUTPUT_CHARS,
    DEFAULT_TOOL_TIMEOUT,
    PASSED_ON,
    InvalidArgumentsError,
    ToolInternalError,
    ToolOutputTooLargeError,
    ToolTimeoutError,
    UnknownToolError,
)

logger = logging.getLogger(__name__)

Permission = Literal["read_data"]

NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

MAX_ECHO_LENGTH = 64


@dataclass(frozen=True)
class Tool[ParamsT: Record, OutputT: Record]:
    name: str
    description: str
    params: type[ParamsT]
    output: type[OutputT]
    permission: Permission
    run: Callable[[ParamsT], Awaitable[OutputT]]
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    timeout: float = DEFAULT_TOOL_TIMEOUT  # seconds; the call is cancelled after it


class ToolRegistry:
    """The tools available to an agent. It can be shared by several sessions at once."""

    def __init__(self, tools: Sequence[Tool[Any, Any]] = ()) -> None:
        self._tools: dict[str, Tool[Any, Any]] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool[Any, Any]) -> None:
        if not NAME_PATTERN.fullmatch(tool.name):
            raise ValueError(f"Invalid tool name: {tool.name!r}")
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        if tool.permission not in get_args(Permission):
            raise ValueError(f"Permission not allowed for tool {tool.name}: {tool.permission!r}")
        if not tool.description.strip():
            raise ValueError(f"Tool {tool.name} needs a description")
        if not (issubclass(tool.params, Record) and issubclass(tool.output, Record)):
            raise ValueError(f"Tool {tool.name} must use Record models for params and output")
        if tool.max_output_chars < 1:
            raise ValueError(f"Tool {tool.name} needs a positive max_output_chars")
        if not tool.timeout > 0:
            raise ValueError(f"Tool {tool.name} needs a positive timeout")
        self._tools[tool.name] = tool

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name=tool.name,
                description=tool.description,
                parameters=tool.params.model_json_schema(),
            )
            for tool in self._tools.values()
        ]

    async def run(
        self,
        call: ToolCall,
        retry: RetryPolicy = NO_RETRY,
        on_retry: OnRetry | None = None,
        sleep: Sleep | None = None,
    ) -> ToolCallPayload:
        """Run `call`, again after each retryable failure within `retry`.

        `on_retry` is told of each failed attempt before the wait. The duration covers every
        attempt and wait; the observation is the one of the last attempt.
        """
        start = time.perf_counter()
        try:
            output = await call_with_retries(lambda: self._call(call), retry, on_retry, sleep)
        except PASSED_ON as error:
            observation = _error_observation(call, error)
        else:
            observation = Observation(
                call_id=call.id, tool_name=call.name, status="ok", output=output
            )
        duration_ms = (time.perf_counter() - start) * 1000
        return ToolCallPayload(call=call, observation=observation, duration_ms=duration_ms)

    async def _call(self, call: ToolCall) -> JsonValue:
        """The checked output of the call as JSON, or one of the `PASSED_ON` errors."""
        tool = self._tools.get(call.name)
        if tool is None:
            available = ", ".join(self._tools) or "none"
            raise UnknownToolError(
                f"Unknown tool {_echo(call.name)!r}. Available tools: {available}"
            )

        try:
            params = tool.params.model_validate(call.arguments)
        except ValidationError as error:
            raise InvalidArgumentsError(
                f"Invalid arguments for {call.name!r}: {_describe(error)}"
            ) from None
        except Exception as error:
            logger.exception("Tool %s: argument validation failed", call.name)
            raise _internal(call) from error

        scope = asyncio.timeout(tool.timeout)
        try:
            async with scope:
                result = await tool.run(params)
        except PASSED_ON:
            raise
        except TimeoutError as error:
            if scope.expired():
                raise ToolTimeoutError(
                    f"Tool {call.name!r} did not finish within {tool.timeout:g} seconds and was "
                    "stopped: ask for less work (filter, aggregate or narrow the request)"
                ) from error
            logger.exception("Tool %s failed", call.name)
            raise _internal(call) from error
        except Exception as error:
            logger.exception("Tool %s failed", call.name)
            raise _internal(call) from error

        try:
            data = result.model_dump(warnings=False) if isinstance(result, BaseModel) else result
            output = tool.output.model_validate(data)
            size = len(output.model_dump_json())
            dumped: JsonValue = output.model_dump(mode="json")
        except Exception as error:
            logger.exception("Tool %s returned an invalid output", call.name)
            raise ToolInternalError(f"Tool {call.name!r} returned an invalid output") from error

        if size > tool.max_output_chars:
            raise ToolOutputTooLargeError(
                f"The output of {call.name!r} has {size} characters, over the limit of "
                f"{tool.max_output_chars}: ask for less data (filter, aggregate or select "
                "fewer columns)"
            )
        return dumped


def _error_observation(call: ToolCall, error: AskMyDataError) -> Observation:
    """The observation of a failed call: one of the `PASSED_ON` errors, typed by its code."""
    return Observation(
        call_id=call.id,
        tool_name=call.name,
        status="error",
        error=_message(error) or f"Tool {call.name!r} failed",
        error_code=error.code,
    )


def _internal(call: ToolCall) -> ToolInternalError:
    return ToolInternalError(f"Tool {call.name!r} failed because of an internal error")


def _echo(text: str) -> str:
    """Model-supplied text sent back to the model, cut so it cannot flood the conversation."""
    return text[:MAX_ECHO_LENGTH]


def _message(error: Exception) -> str:
    try:
        return str(error)
    except Exception:
        return ""


def _describe(error: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(_echo(str(part)) for part in item['loc']) or 'arguments'}: {item['msg']}"
        for item in error.errors(include_url=False)
    )
