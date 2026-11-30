import asyncio
from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Observation,
    SessionState,
    TokenUsage,
    ToolCall,
    ToolMessage,
    UserMessage,
)

ANSWER = AssistantMessage(content="There were 1532 orders.")


def ask(*call_ids: str) -> AssistantMessage:
    """A model reply requesting one tool call per id."""
    return AssistantMessage(tool_calls=tuple(ToolCall(id=i, name="run_sql") for i in call_ids))


def new_state() -> SessionState:
    return SessionState(messages=[UserMessage(content="How many orders?")])


def observations(state: SessionState) -> list[Observation]:
    return [m.observation for m in state.messages if isinstance(m, ToolMessage)]


class ScriptedLoop(AgentLoop):
    """The real loop, with scripted model replies and fake tools."""

    def __init__(
        self,
        replies: Sequence[AssistantMessage],
        limits: LoopLimits | None = None,
        failing_calls: Sequence[str] = (),
    ) -> None:
        super().__init__("test_agent", limits)
        self.replies = list(replies)
        self.failing_calls = failing_calls
        self.seen: list[list[Message]] = []  # messages sent to the model on each turn
        self.executed: list[str] = []

    async def _call_model(self, messages: Sequence[Message]) -> tuple[AssistantMessage, TokenUsage]:
        self.seen.append(list(messages))
        return self.replies[len(self.seen) - 1], TokenUsage(input_tokens=10, output_tokens=2)

    async def _run_tool(self, call: ToolCall) -> Observation:
        self.executed.append(call.id)
        if call.id in self.failing_calls:
            return Observation(
                call_id=call.id, tool_name=call.name, status="error", error="no such table"
            )
        return Observation(call_id=call.id, tool_name=call.name, status="ok", output=call.id)


# --- Stop conditions ---


def test_stops_on_immediate_final_answer() -> None:
    loop, state = ScriptedLoop([ANSWER]), new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"

    assert state.stop_reason == "final_answer"
    assert state.messages[-1] == ANSWER
    assert (state.iterations, state.llm_calls, state.tool_calls) == (1, 1, 0)


def test_chains_tool_calls_until_final_answer() -> None:
    replies = [ask("c1"), ask("c2"), ask("c3"), ANSWER]
    loop, state = ScriptedLoop(replies), new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"

    assert [m.role for m in state.messages] == ["user", *["assistant", "tool"] * 3, "assistant"]
    assert [o.call_id for o in observations(state)] == loop.executed == ["c1", "c2", "c3"]
    assert (state.iterations, state.llm_calls, state.tool_calls) == (4, 4, 3)
    assert state.usage == TokenUsage(input_tokens=40, output_tokens=8)
    # Each turn, the model receives the whole conversation so far.
    assert [len(messages) for messages in loop.seen] == [1, 3, 5, 7]


def test_stops_exactly_at_max_iterations() -> None:
    replies = [ask("c1"), ask("c2"), ask("c3"), ANSWER]
    loop, state = ScriptedLoop(replies, LoopLimits(max_iterations=3)), new_state()

    assert asyncio.run(loop.run(state)) == "max_iterations"

    assert state.stop_reason == "max_iterations"
    assert (state.iterations, len(loop.seen)) == (3, 3)
    assert [o.call_id for o in observations(state)] == ["c1", "c2", "c3"]


def test_stops_when_a_call_exceeds_the_budget() -> None:
    replies = [ask("c1"), ask("c2"), ask("c3"), ANSWER]
    loop, state = ScriptedLoop(replies, LoopLimits(max_tool_calls=2)), new_state()

    assert asyncio.run(loop.run(state)) == "call_budget_exhausted"

    assert state.stop_reason == "call_budget_exhausted"
    assert loop.executed == ["c1", "c2"]
    assert (state.iterations, state.tool_calls) == (3, 2)


def test_every_call_gets_an_observation_when_a_turn_exceeds_the_budget() -> None:
    loop = ScriptedLoop([ask("c1", "c2", "c3")], LoopLimits(max_tool_calls=2))
    state = new_state()

    assert asyncio.run(loop.run(state)) == "call_budget_exhausted"

    assert loop.executed == ["c1", "c2"]
    assert [(o.call_id, o.status) for o in observations(state)] == [
        ("c1", "ok"),
        ("c2", "ok"),
        ("c3", "error"),
    ]
    assert observations(state)[-1].error == "not executed: tool call budget exhausted"
    assert state.tool_calls == 2


def test_model_can_still_answer_after_using_the_whole_budget() -> None:
    loop = ScriptedLoop([ask("c1", "c2"), ANSWER], LoopLimits(max_tool_calls=2))
    state = new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"
    assert state.tool_calls == 2


def test_zero_budget_runs_no_tools() -> None:
    loop, state = ScriptedLoop([ask("c1")], LoopLimits(max_tool_calls=0)), new_state()

    assert asyncio.run(loop.run(state)) == "call_budget_exhausted"
    assert loop.executed == []


# --- Errors ---


def test_tool_error_is_sent_back_to_the_model() -> None:
    loop = ScriptedLoop([ask("c1"), ask("c2"), ANSWER], failing_calls=["c1"])
    state = new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"

    last_message = loop.seen[1][-1]
    assert isinstance(last_message, ToolMessage)
    assert last_message.observation.error == "no such table"
    assert loop.executed == ["c1", "c2"]


def test_unexpected_exception_is_recorded_and_raised() -> None:
    class BrokenModelLoop(AgentLoop):
        async def _call_model(
            self, messages: Sequence[Message]
        ) -> tuple[AssistantMessage, TokenUsage]:
            raise ConnectionError("network down")

    state = new_state()

    with pytest.raises(ConnectionError, match="network down"):
        asyncio.run(BrokenModelLoop("test_agent").run(state))

    assert state.stop_reason == "error"
    assert (state.iterations, state.llm_calls) == (1, 1)


def test_placeholders_fail_until_components_are_available() -> None:
    loop = AgentLoop("test_agent")

    assert loop.agent == "test_agent"

    with pytest.raises(NotImplementedError, match="#6"):
        asyncio.run(loop._call_model([]))
    with pytest.raises(NotImplementedError, match="#7"):
        asyncio.run(loop._run_tool(ToolCall(id="c1", name="run_sql")))


# --- State and configuration ---


@pytest.mark.parametrize(
    "state", [SessionState(status="closed"), SessionState(stop_reason="final_answer")]
)
def test_closed_or_finished_session_cannot_run(state: SessionState) -> None:
    loop = ScriptedLoop([ANSWER])

    with pytest.raises(ValueError, match="closed or already finished"):
        asyncio.run(loop.run(state))

    assert loop.seen == []


def test_continuing_a_run_does_not_reset_its_limits() -> None:
    limits = LoopLimits(max_iterations=3, max_tool_calls=5)
    loop, state = ScriptedLoop([ask("c1"), ANSWER], limits), new_state()
    state.iterations = 2

    assert asyncio.run(loop.run(state)) == "max_iterations"
    assert len(loop.seen) == 1


@pytest.mark.parametrize("limits", [{"max_iterations": 0}, {"max_tool_calls": -1}])
def test_invalid_limits_are_rejected(limits: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="greater_than_equal"):
        LoopLimits.model_validate(limits)
