import asyncio
from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from askmydata.harness.context import OMITTED_OUTPUT, ContextLimits, estimate_tokens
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
    ToolCallPayload,
    ToolMessage,
    UserMessage,
)
from askmydata.harness.tools import Tool, ToolError, ToolRegistry
from askmydata.llm import LLMError, LLMResponse
from askmydata.llm.mock import MockAdapter

ANSWER = AssistantMessage(content="There were 1532 orders.")


def ask(*call_ids: str) -> AssistantMessage:
    """A model reply requesting one tool call per id."""
    calls = tuple(ToolCall(id=i, name="run_sql", arguments={"sql": i}) for i in call_ids)
    return AssistantMessage(tool_calls=calls)


def new_state() -> SessionState:
    return SessionState(messages=[UserMessage(content="How many orders?")])


def observations(state: SessionState) -> list[Observation]:
    return [m.observation for m in state.messages if isinstance(m, ToolMessage)]


def scripted(*replies: AssistantMessage) -> MockAdapter:
    usage = TokenUsage(input_tokens=10, output_tokens=2)
    return MockAdapter([LLMResponse(message=r, usage=usage, model="mock") for r in replies])


class SqlParams(Record):
    sql: str


class SqlOutput(Record):
    value: str


class ScriptedLoop(AgentLoop):
    """The real loop, LLM adapter interface and tool registry, with a mock model and a fake tool."""

    def __init__(
        self,
        replies: Sequence[AssistantMessage],
        limits: LoopLimits | None = None,
        failing_calls: Sequence[str] = (),
    ) -> None:
        self.model = scripted(*replies)
        self.failing_calls = failing_calls
        self.executed: list[str] = []
        tool = Tool("run_sql", "Run a SQL query.", SqlParams, SqlOutput, "read_data", self._run_sql)
        super().__init__("test_agent", self.model, ToolRegistry([tool]), limits)

    @property
    def seen(self) -> list[list[Message]]:
        """Messages sent to the model on each turn."""
        return [messages for messages, _ in self.model.calls]

    async def _run_sql(self, params: SqlParams) -> SqlOutput:
        self.executed.append(params.sql)
        if params.sql in self.failing_calls:
            raise ToolError("no such table")
        return SqlOutput(value=params.sql)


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
    state = new_state()

    with pytest.raises(LLMError, match="no scripted response left"):
        asyncio.run(AgentLoop("test_agent", scripted(), ToolRegistry()).run(state))

    assert state.stop_reason == "error"
    assert (state.iterations, state.llm_calls) == (1, 1)


class FailingRegistry(ToolRegistry):
    """A registry that fails unexpectedly on the second call of a turn."""

    def __init__(self) -> None:
        super().__init__()
        self.runs = 0

    async def run(self, call: ToolCall) -> ToolCallPayload:
        self.runs += 1
        if self.runs == 2:
            raise RuntimeError("registry crashed")
        observation = Observation(call_id=call.id, tool_name=call.name, status="ok", output=1)
        return ToolCallPayload(call=call, observation=observation, duration_ms=0)


def test_calls_left_unanswered_by_an_exception_get_an_error_observation() -> None:
    state = new_state()
    loop = AgentLoop("test_agent", scripted(ask("c1", "c2", "c3")), FailingRegistry())

    with pytest.raises(RuntimeError, match="registry crashed"):
        asyncio.run(loop.run(state))

    assert state.stop_reason == "error"
    assert [(o.call_id, o.status, o.error) for o in observations(state)] == [
        ("c1", "ok", None),
        ("c2", "error", "not executed: the run stopped because of an error"),
        ("c3", "error", "not executed: the run stopped because of an error"),
    ]
    check_history(state.messages)


# --- Context window ---


def test_stops_when_the_context_cannot_fit() -> None:
    limits = LoopLimits(context=ContextLimits(max_tokens=5, reserved_output_tokens=0))
    loop, state = ScriptedLoop([ANSWER], limits), new_state()

    assert asyncio.run(loop.run(state)) == "context_exhausted"

    assert state.stop_reason == "context_exhausted"
    assert (loop.seen, state.llm_calls) == ([], 0)


def test_model_receives_a_view_that_fits_and_the_state_keeps_everything() -> None:
    replies = [ask("c" * 400), ask("d"), ANSWER]  # the first output echoes 400 characters
    # Measure what the last model call receives without a limit, then allow 1 token less.
    unlimited = ScriptedLoop(replies)
    asyncio.run(unlimited.run(new_state()))
    needed = sum(estimate_tokens(item) for item in [*unlimited.seen[-1], *unlimited.tools.specs()])
    limits = LoopLimits(context=ContextLimits(max_tokens=needed - 1, reserved_output_tokens=0))
    loop, state = ScriptedLoop(replies, limits), new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"

    assert observations(state)[0].output == {"value": "c" * 400}  # full history kept
    last_view = loop.seen[-1]
    assert len(last_view) == len(state.messages) - 1  # everything but the final answer
    assert isinstance(last_view[2], ToolMessage)
    assert last_view[2].observation.output == OMITTED_OUTPUT  # older output shortened
    assert last_view[-1] == state.messages[-2]  # latest group kept


def test_model_is_called_through_the_llm_adapter() -> None:
    model = scripted(ANSWER)
    loop, state = AgentLoop("test_agent", model, ToolRegistry()), new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"

    assert model.calls == [([UserMessage(content="How many orders?")], [])]
    assert state.usage == TokenUsage(input_tokens=10, output_tokens=2)


def test_tools_are_declared_to_the_model_and_run_through_the_registry() -> None:
    loop, state = ScriptedLoop([ask("c1"), ANSWER]), new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"

    assert [tools for _, tools in loop.model.calls] == [loop.tools.specs()] * 2
    assert [spec.name for spec in loop.tools.specs()] == ["run_sql"]
    assert observations(state) == [
        Observation(call_id="c1", tool_name="run_sql", status="ok", output={"value": "c1"})
    ]


def test_unknown_tool_is_sent_back_to_the_model() -> None:
    call = ToolCall(id="c1", name="drop_table")
    loop = ScriptedLoop([AssistantMessage(tool_calls=(call,)), ANSWER])
    state = new_state()

    assert asyncio.run(loop.run(state)) == "final_answer"

    assert observations(state)[0].error == "Unknown tool 'drop_table'. Available tools: run_sql"
    assert loop.executed == []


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
