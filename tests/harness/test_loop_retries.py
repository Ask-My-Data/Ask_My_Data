"""Retries of model and tool calls inside the agentic loop, and their trace events (#23)."""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from askmydata.connectors import SourceUnavailableError
from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Observation,
    Record,
    SessionState,
    TokenUsage,
    ToolCall,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from askmydata.harness.retry import RetryPolicy
from askmydata.harness.tools import Tool, ToolRegistry, ToolTimeoutError
from askmydata.harness.trace import EventLog
from askmydata.llm import (
    LLMConfigError,
    LLMOutputLimitError,
    LLMResponse,
    LLMUnavailableError,
)
from askmydata.sql import SQLValidationError

ANSWER = AssistantMessage(content="There were 1532 orders.")
ASK = AssistantMessage(tool_calls=(ToolCall(id="c1", name="run_sql", arguments={"sql": "x"}),))
USAGE = TokenUsage(input_tokens=10, output_tokens=2)


@pytest.fixture(autouse=True)
def in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


class FlakyModel:
    """Raises or answers in the scripted order; counts its calls."""

    def __init__(self, *script: Exception | AssistantMessage) -> None:
        self.script = list(script)
        self.calls = 0

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        self.calls += 1
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return LLMResponse(message=step, usage=USAGE, model="mock")


class Params(Record):
    sql: str


class Output(Record):
    rows: int


def flaky_tool(*errors: Exception) -> tuple[Tool[Params, Output], list[int]]:
    """A tool that fails with `errors` in order, then returns; and the list of its runs."""
    remaining, runs = list(errors), []

    async def run(_: Params) -> Output:
        runs.append(1)
        if remaining:
            raise remaining.pop(0)
        return Output(rows=3)

    return Tool("run_sql", "Run SQL.", Params, Output, "read_data", run), runs


class Waits:
    def __init__(self) -> None:
        self.seconds: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.seconds.append(seconds)


def run_loop(
    model: FlakyModel, tools: Sequence[Tool[Params, Output]] = (), waits: Waits | None = None
) -> tuple[SessionState, list[dict[str, object]]]:
    limits = LoopLimits(
        llm_retry=RetryPolicy(max_attempts=3, initial_delay=1),
        tool_retry=RetryPolicy(max_attempts=2, initial_delay=0.5),
    )
    loop = AgentLoop(
        "test_agent", model, ToolRegistry(tools), EventLog(environ={}), limits, sleep=waits
    )
    state = SessionState(messages=[UserMessage(content="How many orders?")])
    try:
        asyncio.run(loop.run(state))
    finally:
        lines = Path("traces", f"{state.id}.jsonl").read_text().splitlines()
    return state, [json.loads(line)["payload"] for line in lines]


def of_type(events: list[dict[str, object]], kind: str) -> list[dict[str, object]]:
    return [event for event in events if event["type"] == kind]


def observations(state: SessionState) -> list[Observation]:
    return [m.observation for m in state.messages if isinstance(m, ToolMessage)]


def test_a_model_call_that_fails_then_passes_is_retried_and_each_retry_is_traced() -> None:
    model, waits = (
        FlakyModel(LLMUnavailableError("HTTP 503"), LLMUnavailableError("HTTP 429"), ANSWER),
        Waits(),
    )

    state, events = run_loop(model, waits=waits)

    assert state.stop_reason == "final_answer"
    assert (model.calls, state.llm_calls, state.iterations) == (3, 3, 1)
    assert waits.seconds == [1, 2]
    assert of_type(events, "retry") == [
        {
            "type": "retry",
            "target": "llm",
            "tool_name": None,
            "attempt": attempt,
            "max_attempts": 3,
            "error_type": "LLMUnavailableError",
            "code": "llm_unavailable",
            "message": message,
            "delay_ms": delay_ms,
        }
        for attempt, message, delay_ms in [(1, "HTTP 503", 1000), (2, "HTTP 429", 2000)]
    ]
    assert len(of_type(events, "llm_call")) == 1


def test_a_model_call_stops_after_the_configured_attempts() -> None:
    model = FlakyModel(*(LLMUnavailableError("HTTP 503") for _ in range(5)))

    with pytest.raises(LLMUnavailableError):
        run_loop(model)

    assert model.calls == 3


def test_the_last_failure_ends_the_run_after_its_retries_in_the_trace() -> None:
    model = FlakyModel(*(LLMUnavailableError("HTTP 503") for _ in range(3)))
    state = SessionState(messages=[UserMessage(content="How many orders?")])
    loop = AgentLoop("test_agent", model, ToolRegistry(), EventLog(environ={}))

    with pytest.raises(LLMUnavailableError):
        asyncio.run(loop.run(state))

    lines = Path("traces", f"{state.id}.jsonl").read_text().splitlines()
    kinds = [json.loads(line)["payload"]["type"] for line in lines]
    assert kinds == ["session_started", "retry", "retry", "error", "session_ended"]
    assert (state.stop_reason, state.llm_calls) == ("error", 3)


@pytest.mark.parametrize(
    "error", [LLMConfigError("bad key"), LLMOutputLimitError("cut off"), RuntimeError("bug")]
)
def test_a_model_error_that_is_not_retryable_is_raised_at_once(error: Exception) -> None:
    model = FlakyModel(error, ANSWER)

    with pytest.raises(type(error)):
        run_loop(model)

    assert model.calls == 1


def test_a_tool_call_that_fails_then_passes_is_retried_once() -> None:
    tool, runs = flaky_tool(SourceUnavailableError("No connection was free in time"))
    waits = Waits()

    state, events = run_loop(FlakyModel(ASK, ANSWER), [tool], waits)

    assert len(runs) == 2
    assert state.tool_calls == 1  # a retried call still counts once in the budget
    assert [o.status for o in observations(state)] == ["ok"]
    assert waits.seconds == [0.5]
    [retry] = of_type(events, "retry")
    assert retry["target"] == "tool"
    assert retry["tool_name"] == "run_sql"
    assert (retry["attempt"], retry["max_attempts"]) == (1, 2)
    assert retry["code"] == "source_unavailable"


def test_a_tool_call_still_failing_sends_its_last_error_to_the_model() -> None:
    tool, runs = flaky_tool(*(SourceUnavailableError(f"busy #{n}") for n in range(3)))

    state, _ = run_loop(FlakyModel(ASK, ANSWER), [tool])

    assert len(runs) == 2
    [observation] = observations(state)
    assert (observation.error_code, observation.error) == ("source_unavailable", "busy #1")
    assert state.stop_reason == "final_answer"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (SQLValidationError("Only SELECT queries are allowed"), "sql_refused"),
        (ToolTimeoutError("too slow"), "tool_timeout"),
        (RuntimeError("row: alice@example.com"), "internal_error"),
    ],
)
def test_a_tool_error_that_is_not_retryable_goes_to_the_model_at_once(
    error: Exception, code: str
) -> None:
    tool, runs = flaky_tool(error)

    state, events = run_loop(FlakyModel(ASK, ANSWER), [tool])

    assert len(runs) == 1
    assert [o.error_code for o in observations(state)] == [code]
    assert of_type(events, "retry") == []


def test_a_run_cancelled_while_waiting_for_a_retry_ends_as_cancelled() -> None:
    async def endless(_: float) -> None:
        await asyncio.Event().wait()

    model = FlakyModel(LLMUnavailableError("HTTP 503"), ANSWER)
    loop = AgentLoop("test_agent", model, ToolRegistry(), EventLog(environ={}), sleep=endless)
    state = SessionState(messages=[UserMessage(content="How many orders?")])

    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(loop.run(state), 0.05)

    asyncio.run(scenario())

    assert (model.calls, state.stop_reason) == (1, "cancelled")
