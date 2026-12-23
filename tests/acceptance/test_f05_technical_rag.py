"""Acceptance test F05: a schema question returns the expected tables and columns, and every
excerpt shows where it comes from (#43).

Everything is real except the two models: Discovery and its tools, the PostgreSQL connector, the
hybrid search over the index in the Compose PostgreSQL, and the event log on disk. The language
model is the scripted mock adapter. The embedding model is `WordsEmbedder`, so nothing is
downloaded: this test checks how the pieces fit, and the quality of e5 is measured by
`askmydata.rag.quality` (`docs/rag.md`). The only server reached is PostgreSQL, so the test does
not use the `offline` guard of the other acceptance tests. Runs in the `compose` CI job.
"""

import asyncio
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from askmydata.agents import RunContext
from askmydata.agents.contracts import DiscoveryInput, DiscoveryOutput
from askmydata.agents.discovery import Discovery, DiscoverySource
from askmydata.agents.discovery.tools import SearchOutput
from askmydata.connectors import ForeignKey, PostgresConnector
from askmydata.harness.models import (
    AssistantMessage,
    TokenUsage,
    ToolCall,
    ToolCallPayload,
    ToolMessage,
)
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter
from askmydata.rag import Embedder, search_conninfo, search_schema
from askmydata.rag.schema_items import POSTGRES_CATALOG

QUESTION = "Which customer placed each order?"
QUERY = "join ecommerce orders with ecommerce customers"
ORDERS = "ecommerce.orders"
CUSTOMERS = "ecommerce.customers"


def call(source: str, name: str, call_id: str, **arguments: Any) -> AssistantMessage:
    arguments = {"data_source": source} | arguments
    return AssistantMessage(tool_calls=(ToolCall(id=call_id, name=name, arguments=arguments),))


def replies(source: str) -> list[AssistantMessage]:
    choice = {
        "data_source": source,
        "tables": [
            {"name": ORDERS, "columns": ["order_id", "customer_id"]},
            {"name": CUSTOMERS, "columns": ["customer_id", "first_name", "last_name"]},
        ],
    }
    return [
        call(source, "search_schema", "c1", query=QUERY),
        call(source, "describe_tables", "c2", tables=[ORDERS, CUSTOMERS]),
        AssistantMessage(content=json.dumps(choice)),
    ]


def run_discovery(
    model: MockAdapter, source: str, embedder: Embedder, trace: EventLog
) -> tuple[DiscoveryOutput, str]:
    context = RunContext().child()

    async def scenario() -> DiscoveryOutput:
        connector = await PostgresConnector.open()
        try:
            search = partial(
                search_schema, source=source, embedder=embedder, conninfo=search_conninfo()
            )
            discovery = Discovery(model, {source: DiscoverySource(connector, search)}, trace)
            return await discovery.run(DiscoveryInput(question=QUESTION), context)
        finally:
            await connector.aclose()

    return asyncio.run(scenario()), context.session_id


@pytest.mark.postgres
def test_a_schema_question_finds_its_tables_and_shows_where_each_excerpt_comes_from(
    tmp_path: Path, index_postgres: Callable[[], int], source: str, embedder: Embedder
) -> None:
    index_postgres()
    usage = TokenUsage(input_tokens=100, output_tokens=50)
    model = MockAdapter(
        [LLMResponse(message=r, usage=usage, model="mock") for r in replies(source)]
    )
    trace = EventLog(tmp_path / "traces", {})

    output, session_id = run_discovery(model, source, embedder, trace)

    [search] = [
        event.payload.observation
        for event in trace.load(session_id)
        if isinstance(event.payload, ToolCallPayload) and event.payload.call.name == "search_schema"
    ]
    assert search.status == "ok"
    passages = SearchOutput.model_validate(search.output).passages
    best = passages[0]
    assert (best.kind, best.table, best.column) == ("join", ORDERS, "customer_id")
    assert best.declared_in == POSTGRES_CATALOG
    assert CUSTOMERS in best.text
    assert {ORDERS, CUSTOMERS} <= {passage.table for passage in passages}
    assert all(passage.source == source for passage in passages)

    messages, _ = model.calls[1]
    [seen] = [m.observation for m in messages if isinstance(m, ToolMessage)]
    assert seen.output == search.output

    context = output.context
    assert context.data_source == source
    assert [table.name for table in context.tables] == [ORDERS, CUSTOMERS]
    orders, customers = context.tables
    assert [column.name for column in orders.columns] == ["order_id", "customer_id"]
    assert orders.foreign_keys == (
        ForeignKey(
            column="customer_id", references_table=CUSTOMERS, references_column="customer_id"
        ),
    )
    assert customers.primary_key == ("customer_id",)
