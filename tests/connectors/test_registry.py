import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import pytest

from askmydata.agents import RunContext
from askmydata.agents.contracts import DiscoveryInput, DiscoveryOutput
from askmydata.agents.discovery import Discovery, DiscoverySource
from askmydata.connectors import (
    Capabilities,
    Connector,
    ConnectorLimits,
    CsvConnector,
    ForeignKey,
    PostgresConnector,
    QueryResult,
    Schema,
    SourceConfig,
    SourceConfigError,
    SqliteConnector,
    load_sources,
    open_source,
    register_connector,
    registry,
    source_config,
)
from askmydata.connectors.registry import CsvSourceConfig, PostgresSourceConfig, SqliteSourceConfig
from askmydata.harness.models import AssistantMessage, TokenUsage, ToolCall
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMResponse
from askmydata.llm.mock import MockAdapter
from askmydata.rag import SearchResult


class FakeConfig(SourceConfig):
    type: Literal["fake"]
    rows: int


class FakeConnector:
    def __init__(self, rows: int, limits: ConnectorLimits) -> None:
        self.rows = rows
        self.capabilities = Capabilities.of("duckdb", limits)

    async def schema(self) -> Schema:
        return Schema()

    async def execute(self, sql: str) -> QueryResult:
        return QueryResult(columns=("n",), rows=tuple((n,) for n in range(self.rows)))

    async def aclose(self) -> None:
        pass


async def open_fake(config: FakeConfig, limits: ConnectorLimits) -> Connector:
    return FakeConnector(config.rows, limits)


def write_config(folder: Path, content: str) -> Path:
    path = folder / "sources.toml"
    path.write_text(content)
    return path


def opened(config: SourceConfig) -> Connector:
    async def scenario() -> Connector:
        connector = await open_source(config)
        await connector.aclose()
        return connector

    return asyncio.run(scenario())


def test_sources_are_read_from_a_toml_file_with_paths_from_its_folder(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        """
        [sources.shop]
        type = "sqlite"
        path = "files/shop.sqlite"

        [sources.csv]
        type = "csv"
        path = "/srv/data"

        [sources.warehouse]
        type = "postgres"
        """,
    )

    assert load_sources(path) == {
        "shop": SqliteSourceConfig(type="sqlite", path=tmp_path / "files" / "shop.sqlite"),
        "csv": CsvSourceConfig(type="csv", path=Path("/srv/data")),
        "warehouse": PostgresSourceConfig(type="postgres"),
    }


def test_each_type_opens_its_connector(sqlite_files: dict[str, Path]) -> None:
    sqlite = source_config({"type": "sqlite", "path": sqlite_files["hr"]})
    csv = source_config({"type": "csv", "path": "data"})

    assert isinstance(opened(sqlite), SqliteConnector)
    assert isinstance(opened(csv), CsvConnector)


@pytest.mark.postgres
def test_a_postgres_source_uses_the_pg_variables() -> None:
    assert isinstance(opened(source_config({"type": "postgres"})), PostgresConnector)


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"path": "x"}, "Unknown source type: None"),
        ({"type": "oracle"}, "Unknown source type: 'oracle'"),
        ({"type": "sqlite"}, "Invalid sqlite source: path: Field required"),
        ({"type": "postgres", "password": "secret"}, "password: Extra inputs are not permitted"),
    ],
)
def test_invalid_entries_are_refused(entry: dict[str, object], message: str) -> None:
    with pytest.raises(SourceConfigError, match=message) as error:
        source_config(entry)

    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "Cannot read the source configuration sources.toml"),
        ("[sources", "Cannot read the source configuration sources.toml"),
        ("title = 'x'", r"No \[sources.<name>\] table"),
        ("[sources]", r"No \[sources.<name>\] table"),
        ("[sources]\nshop = 'x'", "Source 'shop' is not a table"),
        ('[sources." "]\ntype = "postgres"', "A source name is empty in sources.toml"),
    ],
)
def test_invalid_files_are_refused(tmp_path: Path, content: str | None, message: str) -> None:
    path = tmp_path / "sources.toml"
    if content is not None:
        path.write_text(content)

    with pytest.raises(SourceConfigError, match=message):
        load_sources(path)


def test_a_type_is_registered_once() -> None:
    with pytest.raises(ValueError, match="already registered for 'sqlite'"):
        register_connector("sqlite", SqliteSourceConfig, open_fake)


def test_a_new_kind_of_source_needs_only_a_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "_CONNECTORS", dict(registry._CONNECTORS))
    register_connector("fake", FakeConfig, open_fake)
    [config] = load_sources(
        write_config(tmp_path, "[sources.demo]\ntype = 'fake'\nrows = 3")
    ).values()

    async def scenario() -> QueryResult:
        connector = await open_source(config)
        return await connector.execute("SELECT n")

    assert asyncio.run(scenario()).rows == ((0,), (1,), (2,))


def test_discovery_runs_unchanged_on_a_sqlite_source_from_the_configuration(
    tmp_path: Path, sqlite_files: dict[str, Path]
) -> None:
    path = write_config(
        tmp_path, f"[sources.shop]\ntype = 'sqlite'\npath = '{sqlite_files['ecommerce']}'"
    )
    usage = TokenUsage(input_tokens=100, output_tokens=50)
    choice = {
        "data_source": "shop",
        "tables": [
            {"name": "ecommerce.orders", "columns": ["order_id", "customer_id"]},
            {"name": "ecommerce.customers", "columns": ["customer_id"]},
        ],
    }
    describe = ToolCall(
        id="c1",
        name="describe_tables",
        arguments={"data_source": "shop", "tables": ["ecommerce.orders", "ecommerce.customers"]},
    )
    model = MockAdapter(
        [
            LLMResponse(message=message, usage=usage, model="mock")
            for message in (
                AssistantMessage(tool_calls=(describe,)),
                AssistantMessage(content=json.dumps(choice)),
            )
        ]
    )

    async def no_passages(question: str) -> Sequence[SearchResult]:
        return ()

    async def scenario() -> DiscoveryOutput:
        connector = await open_source(load_sources(path)["shop"])
        try:
            sources = {"shop": DiscoverySource(connector, no_passages)}
            discovery = Discovery(model, sources, EventLog(tmp_path / "traces", {}))
            return await discovery.run(DiscoveryInput(question="Orders?"), RunContext().child())
        finally:
            await connector.aclose()

    output = asyncio.run(scenario())

    orders, customers = output.context.tables
    assert customers.primary_key == ("customer_id",)
    assert orders.name == "ecommerce.orders"
    assert orders.foreign_keys == (
        ForeignKey(
            column="customer_id",
            references_table="ecommerce.customers",
            references_column="customer_id",
        ),
    )
