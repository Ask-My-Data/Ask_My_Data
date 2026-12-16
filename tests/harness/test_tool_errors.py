"""Typed tool failures: every error observation has a code, and every output has a size cap."""

import asyncio
from dataclasses import replace

import pytest

from askmydata.connectors import ConnectorError, QueryTimeoutError
from askmydata.harness.models import Record, ToolCall
from askmydata.harness.tools import (
    DEFAULT_MAX_OUTPUT_CHARS,
    NOT_EXECUTED,
    Tool,
    ToolError,
    ToolRegistry,
    not_executed,
)
from askmydata.sql.validation import SQLValidationError


class EchoParams(Record):
    text: str = ""
    fail: str = ""


class EchoOutput(Record):
    text: str


async def echo(params: EchoParams) -> EchoOutput:
    errors: dict[str, Exception] = {
        "tool": ToolError("Table x does not exist"),
        "source": ConnectorError("column y does not exist"),
        "timeout": QueryTimeoutError("The query ran longer than 30 seconds"),
        "sql": SQLValidationError("Only SELECT queries are allowed"),
        "bug": RuntimeError("row: alice@example.com"),
    }
    if params.fail:
        raise errors[params.fail]
    return EchoOutput(text=params.text)


ECHO = Tool("echo", "Echo a text.", EchoParams, EchoOutput, "read_data", echo)


def run(registry: ToolRegistry, name: str = "echo", **arguments: object) -> tuple[str, str, str]:
    call = ToolCall(id="c1", name=name, arguments=dict(arguments))
    observation = asyncio.run(registry.run(call)).observation
    return observation.status, observation.error or "", observation.error_code or ""


def test_a_successful_call_has_no_error_code() -> None:
    assert run(ToolRegistry([ECHO]), text="hi") == ("ok", "", "")


@pytest.mark.parametrize(
    ("fail", "code", "message"),
    [
        ("tool", "tool_error", "Table x does not exist"),
        ("source", "source_error", "column y does not exist"),
        ("timeout", "query_timeout", "The query ran longer than 30 seconds"),
        ("sql", "sql_refused", "Only SELECT queries are allowed"),
        ("bug", "internal_error", "Tool 'echo' failed because of an internal error"),
    ],
)
def test_tool_failures_carry_the_code_of_their_error(fail: str, code: str, message: str) -> None:
    assert run(ToolRegistry([ECHO]), fail=fail) == ("error", message, code)


def test_calls_the_registry_refuses_are_typed() -> None:
    registry = ToolRegistry([ECHO])

    assert run(registry, name="nope")[2] == "unknown_tool"
    assert run(registry, text=["not", "a", "string"])[2] == "invalid_arguments"
    assert run(registry, extra=1)[2] == "invalid_arguments"


def test_the_default_cap_applies_to_every_tool() -> None:
    assert ECHO.max_output_chars == DEFAULT_MAX_OUTPUT_CHARS


def test_an_output_over_the_cap_is_refused_not_truncated() -> None:
    registry = ToolRegistry([replace(ECHO, max_output_chars=50)])
    size = len(EchoOutput(text="x" * 100).model_dump_json())

    status, error, code = run(registry, text="x" * 100)

    assert (status, code) == ("error", "tool_output_too_large")
    assert f"has {size} characters, over the limit of 50" in error
    assert "x" * 50 not in error


def test_an_output_at_the_cap_is_accepted() -> None:
    size = len(EchoOutput(text="x" * 20).model_dump_json())
    registry = ToolRegistry([replace(ECHO, max_output_chars=size)])

    assert run(registry, text="x" * 20)[0] == "ok"


@pytest.mark.parametrize("cap", [0, -1])
def test_the_cap_must_be_positive(cap: int) -> None:
    with pytest.raises(ValueError, match="max_output_chars"):
        ToolRegistry([replace(ECHO, max_output_chars=cap)])


def test_calls_the_loop_did_not_run_are_typed() -> None:
    observation = not_executed(ToolCall(id="c1", name="echo"), "tool call budget exhausted")

    assert observation.error == "not executed: tool call budget exhausted"
    assert observation.error_code == NOT_EXECUTED


def run_echo(tool: Tool[EchoParams, EchoOutput]) -> tuple[str | None, str | None]:
    event = asyncio.run(ToolRegistry([tool]).run(ToolCall(id="c1", name="echo", arguments={})))
    return event.observation.error_code, event.observation.error


def test_a_call_over_the_tool_timeout_is_a_typed_retryable_error() -> None:
    async def endless(_: EchoParams) -> EchoOutput:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    code, error = run_echo(replace(ECHO, run=endless, timeout=0.05))

    assert code == "tool_timeout"
    assert error is not None
    assert error.startswith("Tool 'echo' did not finish within 0.05 seconds")


def test_a_timeout_raised_inside_the_tool_is_an_internal_error() -> None:
    async def times_out(_: EchoParams) -> EchoOutput:
        raise TimeoutError

    assert run_echo(replace(ECHO, run=times_out)) == (
        "internal_error",
        "Tool 'echo' failed because of an internal error",
    )


@pytest.mark.parametrize("timeout", [0, -1, float("nan")])
def test_a_tool_needs_a_positive_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="positive timeout"):
        ToolRegistry([replace(ECHO, timeout=timeout)])
