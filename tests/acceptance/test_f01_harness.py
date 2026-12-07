"""Acceptance test F01: the custom harness runs a simulated 3-call sequence (#11).

Everything is real except the model: sessions saved to disk, the agentic loop, the tool registry
and the event log. The model is the scripted mock adapter and the network is blocked, so the test
is deterministic and runs offline.

The scripted model chains three different tools, each call using the result of the previous one:
list the tables, describe one, then query it.
"""

import asyncio
import socket
from pathlib import Path
from typing import Any, NoReturn

import pytest

from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import (
    AssistantMessage,
    Event,
    LLMCallPayload,
    Record,
    SessionEndedPayload,
    SessionStartedPayload,
    TokenUsage,
    ToolCall,
    ToolCallPayload,
    ToolMessage,
)
from askmydata.harness.sessions import JsonFileSessionStore, SessionManager
from askmydata.harness.tools import Tool, ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

QUESTION = "How many orders were delivered?"
ANSWER = AssistantMessage(content="1532 orders were delivered.")

CALLS = (
    ToolCall(id="c1", name="list_tables"),
    ToolCall(id="c2", name="describe_table", arguments={"table": "ecommerce.orders"}),
    ToolCall(
        id="c3",
        name="run_sql",
        arguments={"sql": "SELECT count(*) FROM ecommerce.orders WHERE status = 'delivered'"},
    ),
)
OUTPUTS = (
    {"tables": ["ecommerce.orders"]},
    {"columns": ["order_id", "status"]},
    {"rows": [[1532]]},
)


class NoParams(Record):
    pass


class TableParams(Record):
    table: str


class SqlParams(Record):
    sql: str


class Tables(Record):
    tables: list[str]


class Columns(Record):
    columns: list[str]


class Rows(Record):
    rows: list[list[Any]]


class FakeSource:
    """Answers the three tools with fixed data and remembers which ones ran."""

    def __init__(self) -> None:
        self.executed: list[str] = []

    async def list_tables(self, params: NoParams) -> Tables:
        self.executed.append("list_tables")
        return Tables(tables=["ecommerce.orders"])

    async def describe_table(self, params: TableParams) -> Columns:
        self.executed.append("describe_table")
        return Columns(columns=["order_id", "status"])

    async def run_sql(self, params: SqlParams) -> Rows:
        self.executed.append("run_sql")
        return Rows(rows=[[1532]])

    def registry(self) -> ToolRegistry:
        return ToolRegistry(
            [
                Tool(
                    "list_tables", "List tables.", NoParams, Tables, "read_data", self.list_tables
                ),
                Tool(
                    "describe_table",
                    "Describe a table.",
                    TableParams,
                    Columns,
                    "read_data",
                    self.describe_table,
                ),
                Tool("run_sql", "Run a read query.", SqlParams, Rows, "read_data", self.run_sql),
            ]
        )


def _no_network(*args: object, **kwargs: object) -> NoReturn:
    raise AssertionError("the F01 acceptance test must not use the network")


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any attempt to open a connection fails the test."""
    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", _no_network)
    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setattr(socket, "getaddrinfo", _no_network)


class Harness:
    """The real harness wired with the scripted model, like the application will wire it."""

    def __init__(self, root: Path, limits: LoopLimits | None = None) -> None:
        replies = [AssistantMessage(tool_calls=(call,)) for call in CALLS] + [ANSWER]
        usage = TokenUsage(input_tokens=10, output_tokens=2)
        self.model = MockAdapter(
            [LLMResponse(message=r, usage=usage, model="mock") for r in replies]
        )
        self.source = FakeSource()
        self.traces = root / "traces"
        loop = AgentLoop(
            "sql_analyst", self.model, self.source.registry(), EventLog(self.traces, {}), limits
        )
        self.sessions = SessionManager(JsonFileSessionStore(root / "sessions"), loop)

    def ask(self) -> str:
        session = self.sessions.create()
        asyncio.run(self.sessions.ask(session.id, QUESTION))
        return session.id

    def reloaded_trace(self, session_id: str) -> list[Event]:
        """The trace read back from disk by a new event log, as after the process ended."""
        return EventLog(self.traces, {}).load(session_id)


def tool_events(events: list[Event]) -> list[ToolCallPayload]:
    return [event.payload for event in events if isinstance(event.payload, ToolCallPayload)]


def test_trace_contains_the_three_calls_in_order_with_their_observations(tmp_path: Path) -> None:
    harness = Harness(tmp_path)

    session_id = harness.ask()

    events = harness.reloaded_trace(session_id)
    assert [event.type for event in events] == [
        "session_started",
        *["llm_call", "tool_call"] * 3,
        "llm_call",
        "session_ended",
    ]
    assert {(event.session_id, event.actor) for event in events} == {(session_id, "sql_analyst")}
    timestamps = [event.timestamp for event in events]
    assert timestamps == sorted(timestamps)

    started = events[0].payload
    assert isinstance(started, SessionStartedPayload)
    assert [message.role for message in started.messages] == ["user"]

    calls = tool_events(events)
    assert [event.call for event in calls] == list(CALLS)
    assert [(e.observation.call_id, e.observation.status) for e in calls] == [
        ("c1", "ok"),
        ("c2", "ok"),
        ("c3", "ok"),
    ]
    assert [event.observation.output for event in calls] == list(OUTPUTS)
    assert harness.source.executed == ["list_tables", "describe_table", "run_sql"]

    replies = [event.payload for event in events if isinstance(event.payload, LLMCallPayload)]
    assert [reply.reply for reply in replies[:3]] == [
        AssistantMessage(tool_calls=(call,)) for call in CALLS
    ]
    assert replies[-1].reply == ANSWER
    assert events[-1].payload == SessionEndedPayload(stop_reason="final_answer", iterations=4)


def test_each_observation_is_sent_back_to_the_model_before_the_next_call(tmp_path: Path) -> None:
    harness = Harness(tmp_path)

    harness.ask()

    # The model sees the question, then one more call and its observation on every turn.
    sent = [messages for messages, _ in harness.model.calls]
    assert [len(messages) for messages in sent] == [1, 3, 5, 7]
    last_seen = [messages[-1] for messages in sent[1:]]
    assert all(isinstance(message, ToolMessage) for message in last_seen)
    assert [m.observation.call_id for m in last_seen if isinstance(m, ToolMessage)] == [
        "c1",
        "c2",
        "c3",
    ]


def test_finished_session_is_saved_with_its_counters(tmp_path: Path) -> None:
    harness = Harness(tmp_path)

    session_id = harness.ask()

    state = harness.sessions.load(session_id)
    assert (state.stop_reason, state.iterations, state.llm_calls, state.tool_calls) == (
        "final_answer",
        4,
        4,
        3,
    )
    assert state.messages[-1] == ANSWER
    assert state.usage == TokenUsage(input_tokens=40, output_tokens=8)


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_loop_stops_exactly_at_the_iteration_limit(tmp_path: Path, limit: int) -> None:
    harness = Harness(tmp_path, LoopLimits(max_iterations=limit))

    session_id = harness.ask()

    events = harness.reloaded_trace(session_id)
    state = harness.sessions.load(session_id)
    assert len(harness.model.calls) == state.iterations == limit
    assert [event.call.id for event in tool_events(events)] == [c.id for c in CALLS[:limit]]
    assert state.stop_reason == "max_iterations"
    assert events[-1].payload == SessionEndedPayload(stop_reason="max_iterations", iterations=limit)


@pytest.mark.parametrize("budget", [0, 1, 2])
def test_loop_stops_exactly_at_the_tool_call_budget(tmp_path: Path, budget: int) -> None:
    harness = Harness(tmp_path, LoopLimits(max_tool_calls=budget))

    session_id = harness.ask()

    events = harness.reloaded_trace(session_id)
    state = harness.sessions.load(session_id)
    assert len(harness.source.executed) == state.tool_calls == budget
    assert state.stop_reason == "call_budget_exhausted"
    # The first call over the budget is answered with an error observation and ends the turn.
    calls = tool_events(events)
    assert [event.observation.status for event in calls] == ["ok"] * budget + ["error"]
    assert calls[-1].call == CALLS[budget]
    assert calls[-1].observation.error == "not executed: tool call budget exhausted"
    assert events[-1].payload == SessionEndedPayload(
        stop_reason="call_budget_exhausted", iterations=budget + 1
    )
