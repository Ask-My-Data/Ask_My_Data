"""Tool registry: declares the tools an agent can call, then validates and runs its calls.

A call never raises: every failure becomes an `error` observation sent back to the model.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, get_args

from pydantic import BaseModel, ValidationError

from askmydata.connectors.base import ConnectorError
from askmydata.harness.models import Observation, Record, ToolCall, ToolCallPayload
from askmydata.llm.base import ToolSpec

logger = logging.getLogger(__name__)

Permission = Literal["read_data"]

NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

MAX_ECHO_LENGTH = 64


class ToolError(Exception):
    """An expected tool failure. Its message is sent to the model and stored in the trace."""


@dataclass(frozen=True)
class Tool[ParamsT: Record, OutputT: Record]:
    name: str
    description: str
    params: type[ParamsT]
    output: type[OutputT]
    permission: Permission
    run: Callable[[ParamsT], Awaitable[OutputT]]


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

    async def run(self, call: ToolCall) -> ToolCallPayload:
        start = time.perf_counter()
        observation = await self._execute(call)
        duration_ms = (time.perf_counter() - start) * 1000
        return ToolCallPayload(call=call, observation=observation, duration_ms=duration_ms)

    async def _execute(self, call: ToolCall) -> Observation:
        tool = self._tools.get(call.name)
        if tool is None:
            available = ", ".join(self._tools) or "none"
            return _error(call, f"Unknown tool {_echo(call.name)!r}. Available tools: {available}")

        try:
            params = tool.params.model_validate(call.arguments)
        except ValidationError as error:
            return _error(call, f"Invalid arguments for {call.name!r}: {_describe(error)}")
        except Exception:
            logger.exception("Tool %s: argument validation failed", call.name)
            return _error(call, f"Tool {call.name!r} failed because of an internal error")

        try:
            result = await tool.run(params)
        except (ToolError, ConnectorError) as error:
            return _error(call, _message(error) or f"Tool {call.name!r} failed")
        except Exception:
            logger.exception("Tool %s failed", call.name)
            return _error(call, f"Tool {call.name!r} failed because of an internal error")

        try:
            data = result.model_dump(warnings=False) if isinstance(result, BaseModel) else result
            output = tool.output.model_validate(data).model_dump(mode="json")
            return Observation(call_id=call.id, tool_name=call.name, status="ok", output=output)
        except Exception:
            logger.exception("Tool %s returned an invalid output", call.name)
            return _error(call, f"Tool {call.name!r} returned an invalid output")


def _error(call: ToolCall, message: str) -> Observation:
    return Observation(call_id=call.id, tool_name=call.name, status="error", error=message)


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
