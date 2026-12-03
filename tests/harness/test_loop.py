import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest
from pydantic import ValidationError

from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import (
    AssistantMessage,
    ErrorPayload,
    Event,
    EventPayload,
    LLMCallPayload,
    Message,
    Observation,
    ProviderData,
    Record,
    SessionEndedPayload,
    SessionStartedPayload,
    SessionState,
    TokenUsage,
    ToolCall,
    ToolCallPayload,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from askmydata.harness.tools import Tool, ToolError, ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter, LLMError, LLMResponse
from askmydata.llm.mock import MockAdapter

ANSWER = AssistantMessage(content="There were 1532 orders.")


def ask(*call_ids: str) -> AssistantMessage:
    """A model reply requesting one tool call per id."""
    calls = tuple(ToolCall(id=i, name="run_sql", arguments={"sql": i}) for i in call_ids)
    return AssistantMessage(tool_calls=calls)


@pytest.fixture(autouse=True)
def in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def new_trace(environ: dict[str, str] | None = None) -> EventLog:
    return EventLog(environ=environ or {})


def plain_loop(llm: LLMAdapter) -> AgentLoop:
    """The real loop with no tools."""
    return AgentLoop("test_agent", llm, ToolRegistry(), new_trace())


def trace_text(state: SessionState) -> str:
    return Path("traces", f"{state.id}.jsonl").read_text()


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
        trace: EventLog | None = None,
    ) -> None:
        self.model = scripted(*replies)
        self.failing_calls = failing_calls
        self.executed: list[str] = []
        tool = Tool("run_sql", "Run a SQL query.", SqlParams, SqlOutput, "read_data", self._run_sql)
        super().__init__(
            "test_agent", self.model, ToolRegistry([tool]), trace or new_trace(), limits
        )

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
        asyncio.run(plain_loop(scripted()).run(state))

    assert state.stop_reason == "error"
    assert (state.iterations, state.llm_calls) == (1, 1)


def test_model_is_called_through_the_llm_adapter() -> None:
    model = scripted(ANSWER)
    loop, state = plain_loop(model), new_state()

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


def events(loop: AgentLoop, state: SessionState) -> list[Event]:
    return loop.trace.load(state.id)


def test_every_step_is_recorded_in_order() -> None:
    loop, state = ScriptedLoop([ask("c1"), ANSWER]), new_state()

    asyncio.run(loop.run(state))

    recorded = events(loop, state)
    assert [event.type for event in recorded] == [
        "session_started",
        "llm_call",
        "tool_call",
        "llm_call",
        "session_ended",
    ]
    assert {(event.session_id, event.actor) for event in recorded} == {(state.id, "test_agent")}
    started, first_call, tool_call, last_call, ended = (event.payload for event in recorded)
    assert isinstance(started, SessionStartedPayload)
    assert started.messages == (UserMessage(content="How many orders?"),)
    assert isinstance(first_call, LLMCallPayload)
    assert (first_call.model, first_call.reply) == ("mock", ask("c1"))
    assert isinstance(tool_call, ToolCallPayload)
    assert tool_call.observation.output == {"value": "c1"}
    assert isinstance(last_call, LLMCallPayload)
    assert last_call.reply == ANSWER
    assert ended == SessionEndedPayload(stop_reason="final_answer", iterations=2)


def test_provider_data_is_not_recorded() -> None:
    reply = ANSWER.model_copy(update={"provider_data": ProviderData(provider="gemini", data="x")})
    loop, state = ScriptedLoop([reply]), new_state()

    asyncio.run(loop.run(state))

    llm_call = events(loop, state)[1].payload
    assert isinstance(llm_call, LLMCallPayload)
    assert llm_call.reply == ANSWER


def test_refused_calls_are_recorded() -> None:
    loop = ScriptedLoop([ask("c1", "c2"), ANSWER], LoopLimits(max_tool_calls=1))
    state = new_state()

    asyncio.run(loop.run(state))

    tool_calls = [e.payload for e in events(loop, state) if isinstance(e.payload, ToolCallPayload)]
    refused = tool_calls[1]
    assert (refused.call.id, refused.observation.error, refused.duration_ms) == (
        "c2",
        "not executed: tool call budget exhausted",
        0,
    )


def test_llm_errors_are_recorded_with_their_message() -> None:
    loop, state = plain_loop(scripted()), new_state()

    with pytest.raises(LLMError):
        asyncio.run(loop.run(state))

    recorded = [event.payload for event in events(loop, state)]
    assert [payload.type for payload in recorded] == ["session_started", "error", "session_ended"]
    assert recorded[1] == ErrorPayload(
        error_type="LLMError", message="Mock adapter has no scripted response left"
    )
    assert recorded[2] == SessionEndedPayload(stop_reason="error", iterations=1)


class LeakingAdapter:
    async def complete(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> LLMResponse:
        raise RuntimeError("row 42: alice@example.com, card 4111111111111111")


def test_other_errors_are_recorded_without_their_message() -> None:
    loop, state = plain_loop(LeakingAdapter()), new_state()

    with pytest.raises(RuntimeError):
        asyncio.run(loop.run(state))

    assert events(loop, state)[1].payload == ErrorPayload(error_type="RuntimeError", message="")
    assert "alice" not in trace_text(state)


class BrokenTrace(EventLog):
    """Fails on the given event types, like a full disk."""

    def __init__(self, failing: set[str]) -> None:
        super().__init__(environ={})
        self.failing = failing

    def record(self, session_id: str, actor: str, payload: EventPayload) -> Event:
        if payload.type in self.failing:
            raise OSError("disk full")
        return super().record(session_id, actor, payload)


@pytest.mark.parametrize(
    ("replies", "failing", "raised"),
    [
        ([ANSWER], {"llm_call"}, OSError),
        ([ANSWER], {"llm_call", "error"}, OSError),
        ([ANSWER], {"session_started"}, OSError),
        ([], {"error", "session_ended"}, LLMError),
    ],
)
def test_a_failing_trace_never_hides_the_error_or_leaves_the_session_open(
    replies: list[AssistantMessage], failing: set[str], raised: type[Exception]
) -> None:
    loop = ScriptedLoop(replies, trace=BrokenTrace(failing))
    state = new_state()

    with pytest.raises(raised):
        asyncio.run(loop.run(state))

    assert state.stop_reason == "error"


def test_continuing_a_run_does_not_record_a_second_start() -> None:
    loop, state = ScriptedLoop([ANSWER]), new_state()
    state.iterations = 1

    asyncio.run(loop.run(state))

    assert [event.type for event in events(loop, state)] == ["llm_call", "session_ended"]


def test_secrets_never_reach_the_trace() -> None:
    value = "hunter2-reader-value"
    call = ToolCall(id="c1", name="run_sql", arguments={"sql": f"SELECT '{value}'"})
    loop = ScriptedLoop(
        [AssistantMessage(tool_calls=(call,)), ANSWER], trace=new_trace({"PGPASSWORD": value})
    )
    state = new_state()

    asyncio.run(loop.run(state))

    assert value in str(state.messages)
    assert value not in trace_text(state)


def test_provider_data_of_earlier_turns_is_not_recorded() -> None:
    earlier = ANSWER.model_copy(update={"provider_data": ProviderData(provider="gemini", data="x")})
    loop, state = ScriptedLoop([ANSWER]), new_state()
    state.messages.append(earlier)

    asyncio.run(loop.run(state))

    started = events(loop, state)[0].payload
    assert isinstance(started, SessionStartedPayload)
    assert started.messages[-1] == ANSWER
