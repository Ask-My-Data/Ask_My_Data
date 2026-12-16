"""Timeouts of model and tool calls, and runs cancelled from outside (#22)."""

import asyncio
import json
import math
from collections.abc import Sequence
from pathlib import Path

import pytest

from askmydata.harness.context import ContextLimits
from askmydata.harness.history import check_history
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
from askmydata.harness.tools import NOT_EXECUTED, Tool, ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter, LLMResponse, LLMTimeoutError
from askmydata.llm.mock import MockAdapter

ANSWER = AssistantMessage(content="There were 1532 orders.")
USAGE = TokenUsage(input_tokens=10, output_tokens=2)


@pytest.fixture(autouse=True)
def in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


class Params(Record):
    sql: str


class Output(Record):
    rows: int


class SlowAdapter:
    """A model that never answers, or raises `error` once called."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error

    async def complete(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        max_output_tokens: int | None = None,
    ) -> LLMResponse:
        if self.error is not None:
            raise self.error
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def scripted(*replies: AssistantMessage) -> MockAdapter:
    return MockAdapter([LLMResponse(message=r, usage=USAGE, model="mock") for r in replies])


def ask(*call_ids: str) -> AssistantMessage:
    calls = tuple(ToolCall(id=i, name="run_sql", arguments={"sql": i}) for i in call_ids)
    return AssistantMessage(tool_calls=calls)


def endless_tool(timeout: float = 30.0) -> Tool[Params, Output]:
    async def run(_: Params) -> Output:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    return Tool("run_sql", "Run SQL.", Params, Output, "read_data", run, timeout=timeout)


def new_loop(
    llm: LLMAdapter, tools: Sequence[Tool[Params, Output]] = (), **limits: float
) -> AgentLoop:
    loop_limits = LoopLimits.model_validate(limits)
    return AgentLoop("test_agent", llm, ToolRegistry(tools), EventLog(environ={}), loop_limits)


def new_state() -> SessionState:
    return SessionState(messages=[UserMessage(content="How many orders?")])


def events(state: SessionState) -> list[dict[str, object]]:
    lines = Path("traces", f"{state.id}.jsonl").read_text().splitlines()
    return [json.loads(line)["payload"] for line in lines]


def observations(state: SessionState) -> list[Observation]:
    return [m.observation for m in state.messages if isinstance(m, ToolMessage)]


def test_a_slow_model_call_fails_with_a_typed_timeout_in_the_trace() -> None:
    state = new_state()

    with pytest.raises(LLMTimeoutError, match=r"within 0\.05 seconds"):
        asyncio.run(new_loop(SlowAdapter(), llm_timeout=0.05).run(state))

    assert state.stop_reason == "error"
    error, ended = events(state)[-2:]
    assert error["type"] == "error"
    assert error["code"] == "llm_timeout"
    assert error["error_type"] == "LLMTimeoutError"
    assert ended == {"type": "session_ended", "stop_reason": "error", "iterations": 1}


def test_a_timeout_raised_by_the_adapter_itself_is_not_taken_for_the_loop_timeout() -> None:
    state = new_state()

    with pytest.raises(TimeoutError) as raised:
        asyncio.run(new_loop(SlowAdapter(TimeoutError()), llm_timeout=5).run(state))

    assert not isinstance(raised.value, LLMTimeoutError)
    assert events(state)[-2]["code"] == "internal_error"


@pytest.mark.parametrize("timeout", [0, -1, math.nan, math.inf])
def test_the_model_timeout_must_be_a_positive_number(timeout: float) -> None:
    with pytest.raises(ValueError, match="llm_timeout"):
        LoopLimits(llm_timeout=timeout)


def test_the_reserved_output_tokens_are_sent_as_the_output_limit() -> None:
    llm = scripted(ANSWER)
    limits = LoopLimits(context=ContextLimits(max_tokens=10_000, reserved_output_tokens=1234))
    loop = AgentLoop("test_agent", llm, ToolRegistry(), EventLog(environ={}), limits)

    asyncio.run(loop.run(new_state()))

    assert llm.max_output_tokens == [1234]


def test_a_slow_tool_call_is_stopped_and_the_model_reads_why() -> None:
    llm = scripted(ask("a"), ANSWER)
    state = new_state()

    reason = asyncio.run(new_loop(llm, [endless_tool(timeout=0.05)]).run(state))

    assert reason == "final_answer"
    [observation] = observations(state)
    assert observation.error_code == "tool_timeout"
    assert observation.error is not None
    assert "within 0.05 seconds" in observation.error
    assert llm.calls[1][0][-1] == ToolMessage(observation=observation)


async def run_then_cancel(loop: AgentLoop, state: SessionState) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(loop.run(state), 0.05)


def test_a_run_cancelled_while_the_model_answers_ends_with_a_stop_reason() -> None:
    state = new_state()

    asyncio.run(run_then_cancel(new_loop(SlowAdapter()), state))

    assert state.stop_reason == "cancelled"
    assert not state.in_turn
    assert events(state)[-1] == {
        "type": "session_ended",
        "stop_reason": "cancelled",
        "iterations": 1,
    }
    state.start_turn("And how many customers?")  # the session can go on


def test_a_run_cancelled_during_a_tool_call_answers_every_requested_call() -> None:
    state = new_state()

    asyncio.run(run_then_cancel(new_loop(scripted(ask("a", "b")), [endless_tool()]), state))

    assert state.stop_reason == "cancelled"
    assert [o.error_code for o in observations(state)] == [NOT_EXECUTED, NOT_EXECUTED]
    assert all(o.error == "not executed: the run was cancelled" for o in observations(state))
    check_history(state.messages)
    *_, last_call, ended = events(state)
    assert last_call["type"] == "tool_call"
    assert ended["stop_reason"] == "cancelled"
