import asyncio

import pytest
from pydantic import ValidationError

from askmydata.connectors import (
    Capabilities,
    Column,
    Connector,
    ConnectorError,
    ConnectorLimits,
    ForeignKey,
    QueryResult,
    Schema,
    Table,
)

SCHEMA = Schema(
    tables=(
        Table(
            name="customers",
            columns=(Column(name="id", data_type="integer", nullable=False),),
            primary_key=("id",),
        ),
        Table(
            name="orders",
            columns=(
                Column(name="id", data_type="integer", nullable=False),
                Column(name="customer_id", data_type="integer"),
            ),
            primary_key=("id",),
            foreign_keys=(
                ForeignKey(
                    column="customer_id", references_table="customers", references_column="id"
                ),
            ),
        ),
    )
)


class FakeConnector:
    def __init__(self) -> None:
        self.closed = False

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(dialect="fake", supports_joins=False, max_rows=100)

    async def schema(self) -> Schema:
        return SCHEMA

    async def execute(self, sql: str) -> QueryResult:
        if sql != "SELECT count(*) FROM orders":
            raise ConnectorError("unknown query")
        return QueryResult(columns=("count",), rows=((1284,),))

    async def aclose(self) -> None:
        self.closed = True


async def ask(connector: Connector, sql: str) -> QueryResult:
    try:
        return await connector.execute(sql)
    finally:
        await connector.aclose()


def test_fake_connector_satisfies_the_interface() -> None:
    connector = FakeConnector()
    result = asyncio.run(ask(connector, "SELECT count(*) FROM orders"))

    assert result.rows == ((1284,),)
    assert connector.closed


def test_connector_errors_use_the_common_type() -> None:
    with pytest.raises(ConnectorError):
        asyncio.run(ask(FakeConnector(), "DROP TABLE orders"))


def test_schema_json_round_trip() -> None:
    assert Schema.model_validate_json(SCHEMA.model_dump_json()) == SCHEMA


def test_query_result_json_round_trip() -> None:
    result = QueryResult(columns=("name", "total"), rows=(("Alice", 12.5), (None, 0)))
    assert QueryResult.model_validate_json(result.model_dump_json()) == result


def test_query_result_rejects_rows_of_the_wrong_length() -> None:
    with pytest.raises(ValidationError):
        QueryResult(columns=("id", "name"), rows=((1,),))


def test_query_result_rejects_nan() -> None:
    with pytest.raises(ValidationError):
        QueryResult(columns=("total",), rows=((float("nan"),),))


def test_capabilities_require_a_positive_row_limit() -> None:
    with pytest.raises(ValidationError):
        Capabilities(dialect="fake", supports_joins=True, max_rows=0)


def test_the_execute_timeout_covers_the_connection_wait_the_query_and_the_grace() -> None:
    limits = ConnectorLimits(connect_timeout=2, query_timeout=7)

    assert Capabilities.of("fake", limits).execute_timeout == 9
    assert Capabilities.of("fake", limits, grace=1.5).execute_timeout == 10.5
