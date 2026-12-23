"""Acceptance test F07: the same question gives the same answer on PostgreSQL and on CSV files
(#31).

Everything is real except the model: the supervisor, Discovery, the SQL Analyst, the Validator,
and the sources, opened from a source configuration by the registry (#30). The model is the
scripted mock adapter, with the same script on every source, so the only difference between two
runs is the source. A third, in-memory source shows that a new kind of source needs no change to
the supervisor or the agents.
"""

import asyncio
import csv
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pytest

from askmydata.agents import RunContext
from askmydata.agents.contracts import DiscoveryOutput
from askmydata.agents.discovery import Discovery, DiscoverySource
from askmydata.agents.sql_analyst import SQLAnalyst
from askmydata.agents.supervisor import AgentTeam, Answer, Supervisor
from askmydata.agents.validator import Validator
from askmydata.connectors import (
    Capabilities,
    Column,
    Connector,
    ConnectorLimits,
    QueryResult,
    Schema,
    Table,
    registry,
)
from askmydata.connectors.registry import SourceConfig, load_sources, open_source
from askmydata.harness.models import (
    AssistantMessage,
    DelegationEndedPayload,
    TokenUsage,
    ToolCall,
)
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter
from askmydata.rag import SearchResult

DATA = Path("data").resolve()
QUESTION = (
    "In 2025, what was the revenue of delivered orders for each product category, rounded to "
    "the cent, and how many order lines does it come from?"
)
TASK = "Revenue of delivered orders in 2025 by product category, with the number of order lines."
SQL = (
    "SELECT p.category, ROUND(SUM(i.quantity * i.unit_price), 2) AS revenue, "
    "COUNT(*) AS order_lines "
    "FROM ecommerce.orders o "
    "JOIN ecommerce.order_items i ON i.order_id = o.order_id "
    "JOIN ecommerce.products p ON p.product_id = i.product_id "
    "WHERE o.status = 'delivered' AND EXTRACT(YEAR FROM o.order_date) = 2025 "
    "GROUP BY p.category "
    "ORDER BY revenue DESC, p.category"
)
CHOSEN = {
    "ecommerce.orders": ["order_id", "order_date", "status"],
    "ecommerce.order_items": ["order_id", "product_id", "quantity", "unit_price"],
    "ecommerce.products": ["product_id", "category"],
}
TEXT = "Electronics brought the most revenue from delivered orders in 2025."
COLUMNS = ("category", "revenue", "order_lines")


def step(step_id: str, agent: str, task: str, *depends_on: str) -> dict[str, Any]:
    reason = "Needed for the answer."
    return {"id": step_id, "agent": agent, "task": task, "reason": reason, "depends_on": depends_on}


PLAN = {
    "steps": [
        step("t1", "discovery", "Find the order, item and product tables."),
        step("t2", "sql_analyst", TASK, "t1"),
        step("t3", "validator", "Check the revenue by category.", "t2"),
    ]
}
VERDICT = {"verdict": "valid", "reasons": ["Delivered orders of 2025, grouped by category."]}
CONFIG = f"""
[sources.files]
type = "csv"
path = "{DATA}"

[sources.warehouse]
type = "postgres"

[sources.memory]
type = "memory"
"""


def expected_rows() -> tuple[tuple[str, float, int], ...]:
    """The result, computed from the CSV files without any database."""

    def read(table: str) -> list[dict[str, str]]:
        with (DATA / "ecommerce" / f"{table}.csv").open(newline="") as file:
            return list(csv.DictReader(file))

    delivered = {
        order["order_id"]
        for order in read("orders")
        if order["status"] == "delivered" and order["order_date"].startswith("2025-")
    }
    category = {product["product_id"]: product["category"] for product in read("products")}
    revenue: defaultdict[str, Decimal] = defaultdict(Decimal)
    lines: Counter[str] = Counter()
    for item in read("order_items"):
        if item["order_id"] in delivered:
            name = category[item["product_id"]]
            revenue[name] += int(item["quantity"]) * Decimal(item["unit_price"])
            lines[name] += 1
    rows = [(name, float(round(total, 2)), lines[name]) for name, total in revenue.items()]
    return tuple(sorted(rows, key=lambda row: (-row[1], row[0])))


class MemoryConfig(SourceConfig):
    type: Literal["memory"]


class MemoryConnector:
    """A kind of source the supervisor and the agents have never seen: the ecommerce tables
    held in memory, answering with the expected result."""

    def __init__(self, limits: ConnectorLimits) -> None:
        self.capabilities = Capabilities.of("duckdb", limits)

    async def schema(self) -> Schema:
        return Schema(
            tables=tuple(
                Table(name=name, columns=tuple(Column(name=c, data_type="TEXT") for c in columns))
                for name, columns in CHOSEN.items()
            )
        )

    async def execute(self, sql: str) -> QueryResult:
        return QueryResult(columns=COLUMNS, rows=expected_rows())

    async def aclose(self) -> None:
        pass


async def open_memory(config: MemoryConfig, limits: ConnectorLimits) -> Connector:
    return MemoryConnector(limits)


@pytest.fixture(autouse=True)
def memory_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_CONNECTORS", dict(registry._CONNECTORS))
    registry.register_connector("memory", MemoryConfig, open_memory)


def replies(*contents: AssistantMessage) -> MockAdapter:
    usage = TokenUsage(input_tokens=100, output_tokens=20)
    return MockAdapter([LLMResponse(message=c, usage=usage, model="mock") for c in contents])


def text(content: dict[str, Any]) -> AssistantMessage:
    return AssistantMessage(content=json.dumps(content))


def call(name: str, arguments: dict[str, Any]) -> AssistantMessage:
    return AssistantMessage(tool_calls=(ToolCall(id=name, name=name, arguments=arguments),))


async def no_passages(question: str) -> list[SearchResult]:
    return []


@dataclass(frozen=True)
class Run:
    """The question answered on one source."""

    answer: Answer
    tables: list[tuple[str, list[str]]]
    """Names of the tables and columns Discovery returned, read from the source's schema:
    never their types (`BIGINT` in DuckDB, `bigint` in PostgreSQL)."""

    @property
    def rows(self) -> tuple[tuple[object, ...], ...]:
        [result] = self.answer.results
        return result.query.result.rows


def discovered(trace: EventLog, session_id: str) -> list[tuple[str, list[str]]]:
    """The tables of Discovery's output, as the supervisor recorded it in the user's session."""
    [output] = [
        DiscoveryOutput.model_validate(event.payload.output)
        for event in trace.load(session_id)
        if isinstance(event.payload, DelegationEndedPayload) and event.payload.step_id == "t1"
    ]
    return [(t.name, [c.name for c in t.columns]) for t in output.context.tables]


async def ask(name: str, connector: Connector, traces: Path) -> Run:
    """The question on the source `name`, with the same model script as on every source."""
    trace = EventLog(traces, {})
    choice = {
        "data_source": name,
        "tables": [{"name": table, "columns": columns} for table, columns in CHOSEN.items()],
    }

    def connector_for(_: str) -> Connector:
        return connector

    def capabilities(_: str) -> Capabilities:
        return connector.capabilities

    team = AgentTeam(
        Discovery(
            replies(
                call("describe_tables", {"data_source": name, "tables": list(CHOSEN)}), text(choice)
            ),
            {name: DiscoverySource(connector, no_passages)},
            trace,
        ),
        SQLAnalyst(
            replies(call("run_sql", {"sql": SQL}), text({"query_id": 1, "analysis": TEXT})),
            connector_for,
            trace,
        ),
        Validator(replies(text(VERDICT)), trace, capabilities),
    )
    supervisor = Supervisor(replies(text(PLAN), text({"answer": TEXT})), team, capabilities, trace)
    context = RunContext()
    answer = await supervisor.answer(QUESTION, name, context)
    return Run(answer, discovered(trace, context.session_id))


def run_on(tmp_path: Path, *names: str) -> list[Run]:
    path = tmp_path / "sources.toml"
    path.write_text(CONFIG)
    sources = load_sources(path)

    async def scenario() -> list[Run]:
        runs = []
        for name in names:
            connector = await open_source(sources[name])
            try:
                runs.append(await ask(name, connector, tmp_path / name))
            finally:
                await connector.aclose()
        return runs

    return asyncio.run(scenario())


@pytest.mark.usefixtures("offline")
def test_the_question_is_answered_from_the_csv_files(tmp_path: Path) -> None:
    [run] = run_on(tmp_path, "files")

    assert run.answer.verification == "verified"
    assert run.answer.results[0].query.result.columns == COLUMNS
    assert run.rows == expected_rows()
    assert run.tables == [(table, columns) for table, columns in CHOSEN.items()]


@pytest.mark.usefixtures("offline")
def test_a_new_kind_of_source_needs_no_change_to_the_supervisor(tmp_path: Path) -> None:
    [run] = run_on(tmp_path, "memory")

    assert run.answer.verification == "verified"
    assert run.rows == expected_rows()


@pytest.mark.postgres
def test_postgresql_and_the_csv_files_give_the_same_answer(
    tmp_path: Path, dataset_tables: list[str]
) -> None:
    files, warehouse = run_on(tmp_path, "files", "warehouse")

    assert set(CHOSEN) <= set(dataset_tables)
    assert warehouse.answer.verification == "verified"
    assert warehouse.answer.results[0].query.result.columns == COLUMNS
    assert warehouse.rows == expected_rows()
    assert warehouse.tables == files.tables
