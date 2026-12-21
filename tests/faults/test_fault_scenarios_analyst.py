"""Injected model and source faults through the real SQL Analyst, loop and DuckDB source (#25).

Only the model is scripted. Each scenario is the one of the benchmark protocol (step 7): it
recovers within the retry limits or ends with a clear error, and runs the same way twice.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from askmydata.agents import AgentError, RunContext
from askmydata.agents.contracts import DataContext, SQLAnalystInput, SQLAnalystOutput
from askmydata.agents.sql_analyst import SQLAnalyst
from askmydata.connectors import Column, Connector, CsvConnector, Table
from askmydata.faults import FaultInjector, FaultPlan, FaultyConnector, FaultyLLM
from askmydata.harness.models import AssistantMessage, TokenUsage, ToolCall
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter

pytestmark = pytest.mark.usefixtures("offline")

SOURCE = "shop"
COUNT = "SELECT COUNT(*) AS delivered FROM shop.orders WHERE status = 'delivered'"
ORDERS = Table(
    name="shop.orders",
    columns=(
        Column(name="order_id", data_type="BIGINT"),
        Column(name="status", data_type="VARCHAR"),
    ),
)


def run_sql(call_id: str) -> AssistantMessage:
    return AssistantMessage(
        tool_calls=(ToolCall(id=call_id, name="run_sql", arguments={"sql": COUNT}),)
    )


def reply(query_id: int) -> AssistantMessage:
    return AssistantMessage(content=json.dumps({"query_id": query_id, "analysis": "20 orders."}))


class Run:
    """One SQL Analyst run with faults injected into its model and source."""

    def __init__(self, tmp_path: Path, spec: str, *replies: AssistantMessage) -> None:
        usage = TokenUsage(input_tokens=10, output_tokens=5)
        self.model = MockAdapter(
            [LLMResponse(message=r, usage=usage, model="mock") for r in replies]
        )
        self.injector = FaultInjector(FaultPlan.parse(spec))
        self.trace = EventLog(tmp_path / "traces", {})
        self.context = RunContext().child()
        self.root = tmp_path / "data"
        if not self.root.exists():
            (self.root / SOURCE).mkdir(parents=True)
            rows = [f"{i},{'delivered' if i % 3 else 'cancelled'}" for i in range(1, 31)]
            (self.root / SOURCE / "orders.csv").write_text("order_id,status\n" + "\n".join(rows))

    def run(self) -> SQLAnalystOutput:
        async def go() -> SQLAnalystOutput:
            connector = await CsvConnector.open(self.root)
            source: Connector = FaultyConnector(connector, self.injector, SOURCE)
            try:
                llm = FaultyLLM(self.model, self.injector, "sql_analyst")
                analyst = SQLAnalyst(llm, {SOURCE: source}.__getitem__, self.trace)
                task = SQLAnalystInput(
                    task="Count delivered orders.",
                    context=DataContext(data_source=SOURCE, tables=(ORDERS,)),
                    capabilities=connector.capabilities,
                )
                return await analyst.run(task, self.context)
            finally:
                await source.aclose()

        return asyncio.run(go())

    def events(self, kind: str) -> list[dict[str, Any]]:
        events = self.trace.load(self.context.session_id)
        return [e.payload.model_dump(mode="json") for e in events if e.type == kind]

    def observations(self) -> list[tuple[str, str | None]]:
        return [
            (event["observation"]["status"], event["observation"]["error_code"])
            for event in self.events("tool_call")
        ]


def test_a_model_that_always_times_out_ends_the_run_after_the_retry_limit(tmp_path: Path) -> None:
    run = Run(tmp_path, "llm_timeout@sql_analyst", reply(1))

    with pytest.raises(AgentError):
        run.run()

    assert run.model.calls == []  # every attempt timed out before reaching the model
    retries = run.events("retry")
    assert [(r["attempt"], r["max_attempts"]) for r in retries] == [(1, 3), (2, 3)]
    assert {(r["error_type"], r["code"]) for r in retries} == {
        ("InjectedLLMTimeoutError", "llm_timeout")
    }
    assert run.injector.injected == 3


def test_a_model_timeout_once_is_recovered_by_a_retry(tmp_path: Path) -> None:
    run = Run(tmp_path, "llm_timeout:1", run_sql("c1"), reply(1))

    output = run.run()

    assert output.query.result.rows == ((20,),)
    assert len(run.events("retry")) == 1


def test_a_failing_query_is_sent_to_the_model_which_runs_it_again(tmp_path: Path) -> None:
    run = Run(tmp_path, "sql_error@shop:1", run_sql("c1"), run_sql("c2"), reply(1))

    output = run.run()

    assert output.query.result.rows == ((20,),)
    assert run.observations() == [("error", "source_error"), ("ok", None)]
    assert run.events("retry") == []  # a SQL error is not retried as is


def test_an_unavailable_source_is_retried_then_reported_to_the_model(tmp_path: Path) -> None:
    run = Run(tmp_path, "tool_unavailable@shop", run_sql("c1"), reply(1), reply(1))

    with pytest.raises(AgentError):
        run.run()  # no query succeeded, so the reply cannot point to one

    assert run.observations() == [("error", "source_unavailable")]
    [retry] = run.events("retry")
    assert (retry["tool_name"], retry["attempt"], retry["max_attempts"]) == ("run_sql", 1, 2)
    assert retry["error_type"] == "InjectedSourceUnavailableError"
    assert run.injector.injected == 2


def test_a_source_unavailable_once_is_recovered_by_a_retry(tmp_path: Path) -> None:
    run = Run(tmp_path, "tool_unavailable@shop:1", run_sql("c1"), reply(1))

    assert run.run().query.result.rows == ((20,),)
    assert run.observations() == [("ok", None)]


@pytest.mark.parametrize("spec", ["llm_timeout:2", "sql_error:1", "tool_unavailable:3"])
def test_the_same_faults_give_the_same_run(tmp_path: Path, spec: str) -> None:
    script = (run_sql("c1"), run_sql("c2"), reply(2), reply(1))

    def outcome(folder: Path) -> tuple[str, list[tuple[str, str | None]], int]:
        run = Run(folder, spec, *script)
        try:
            result = run.run().query.sql
        except AgentError as error:
            result = type(error).__name__
        return result, run.observations(), len(run.events("retry"))

    assert outcome(tmp_path / "first") == outcome(tmp_path / "second")
