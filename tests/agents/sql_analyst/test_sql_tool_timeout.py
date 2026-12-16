"""The timeout of `run_sql`: longer than the connector's own, and still stopping the query."""

import asyncio
import time
from dataclasses import replace

import psycopg
import pytest

from askmydata.agents.sql_analyst.sql_tool import TIMEOUT_MARGIN, QueryLog, sql_tool
from askmydata.connectors import Capabilities, ConnectorLimits, PostgresConnector, QueryResult
from askmydata.connectors import postgres as postgres_module
from askmydata.connectors.base import Schema
from askmydata.harness.models import ToolCall
from askmydata.harness.tools import ToolRegistry

ENDLESS = "SELECT count(*) FROM ecommerce.orders a, ecommerce.orders b, ecommerce.orders c"
OTHER_QUERIES = "FROM pg_stat_activity WHERE usename = current_user AND pid <> pg_backend_pid()"


class FakeConnector:
    def __init__(self, limits: ConnectorLimits, grace: float = 0.0) -> None:
        self._capabilities = Capabilities.of("duckdb", limits, grace)

    @property
    def capabilities(self) -> Capabilities:
        return self._capabilities

    async def schema(self) -> Schema:
        return Schema()

    async def execute(self, sql: str) -> QueryResult:
        return QueryResult(columns=("n",), rows=((1,),))

    async def aclose(self) -> None:
        return None


def test_the_tool_waits_longer_than_the_connector_stops_a_query() -> None:
    limits = ConnectorLimits(connect_timeout=10, query_timeout=30)
    connector = FakeConnector(limits, grace=postgres_module.SERVER_TIMEOUT_GRACE)

    tool = sql_tool(connector, QueryLog())

    budget = limits.connect_timeout + limits.query_timeout + postgres_module.SERVER_TIMEOUT_GRACE
    assert tool.timeout == budget + TIMEOUT_MARGIN
    assert tool.timeout > budget


def test_the_tool_timeout_follows_the_connector_limits() -> None:
    short = sql_tool(FakeConnector(ConnectorLimits(connect_timeout=1, query_timeout=2)), QueryLog())

    assert short.timeout == 3 + TIMEOUT_MARGIN


async def active_queries() -> list[str]:
    async with await psycopg.AsyncConnection.connect() as connection:
        cursor = await connection.execute(f"SELECT query {OTHER_QUERIES} AND state = 'active'")
        return [row[0] for row in await cursor.fetchall()]


@pytest.mark.postgres
def test_a_tool_timeout_stops_the_query_on_the_server() -> None:
    async def scenario() -> tuple[str | None, float, list[str]]:
        connector = await PostgresConnector.open("", ConnectorLimits(query_timeout=30))
        try:
            tool = replace(sql_tool(connector, QueryLog()), timeout=0.5)
            call = ToolCall(id="c1", name=tool.name, arguments={"sql": ENDLESS})
            start = time.perf_counter()
            event = await ToolRegistry([tool]).run(call)
            elapsed = time.perf_counter() - start
            return event.observation.error_code, elapsed, await active_queries()
        finally:
            await connector.aclose()

    code, elapsed, still_running = asyncio.run(scenario())

    assert code == "tool_timeout"
    assert elapsed < 5
    assert still_running == []
