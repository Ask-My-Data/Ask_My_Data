"""Data sources described by configuration, opened by the connector registered for their type.

A new kind of source is added with `register_connector`: the supervisor and the agents only see
the `Connector` it opens. Rules and file format: `docs/connectors.md`.
"""

import tomllib
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from askmydata.connectors.base import DEFAULT_LIMITS, Connector, ConnectorLimits
from askmydata.connectors.csv_files import CsvConnector
from askmydata.connectors.postgres import PostgresConnector
from askmydata.connectors.sqlite import SqliteConnector
from askmydata.errors import AskMyDataError
from askmydata.harness.models import NonEmptyStr, Record

type Opener = Callable[[Any, ConnectorLimits], Awaitable[Connector]]


class SourceConfigError(AskMyDataError):
    """The source configuration is invalid: it must be fixed before any source opens."""

    code = "source_config"
    user_message = "The data sources are not configured correctly."


class SourceConfig(Record):
    type: NonEmptyStr


class PostgresSourceConfig(SourceConfig):
    """Reached through the `PG*` variables: no password in the configuration file."""

    type: Literal["postgres"]


class CsvSourceConfig(SourceConfig):
    type: Literal["csv"]
    path: Path


class SqliteSourceConfig(SourceConfig):
    type: Literal["sqlite"]
    path: Path


_CONNECTORS: dict[str, tuple[type[SourceConfig], Opener]] = {}


def register_connector(source_type: str, config: type[SourceConfig], opener: Opener) -> None:
    """Sources of `source_type` are checked by `config` and opened by `opener`."""
    if source_type in _CONNECTORS:
        raise ValueError(f"A connector is already registered for {source_type!r}")
    _CONNECTORS[source_type] = (config, opener)


def source_config(entry: Mapping[str, object]) -> SourceConfig:
    """`entry` checked by the configuration model of its `type`."""
    source_type = entry.get("type")
    if not isinstance(source_type, str) or source_type not in _CONNECTORS:
        raise SourceConfigError(f"Unknown source type: {source_type!r}")
    try:
        return _CONNECTORS[source_type][0].model_validate(entry)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())
        raise SourceConfigError(f"Invalid {source_type} source: {problems}") from error


def load_sources(path: Path) -> dict[str, SourceConfig]:
    """Sources of a TOML file, one `[sources.<name>]` table each.

    A relative `path` in an entry is read from the folder of the file.
    """
    try:
        document = tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SourceConfigError(f"Cannot read the source configuration {path.name}") from error
    sources = document.get("sources")
    if not isinstance(sources, dict) or not sources:
        raise SourceConfigError(f"No [sources.<name>] table in {path.name}")
    configs = {}
    for name, entry in sources.items():
        if not name.strip():
            raise SourceConfigError(f"A source name is empty in {path.name}")
        if not isinstance(entry, dict):
            raise SourceConfigError(f"Source {name!r} is not a table")
        if isinstance(entry.get("path"), str):
            entry = entry | {"path": path.parent / entry["path"]}
        configs[name] = source_config(entry)
    return configs


async def open_source(config: SourceConfig, limits: ConnectorLimits = DEFAULT_LIMITS) -> Connector:
    """The source of `config`, opened by the connector registered for its type."""
    if config.type not in _CONNECTORS:
        raise SourceConfigError(f"Unknown source type: {config.type!r}")
    return await _CONNECTORS[config.type][1](config, limits)


async def _open_postgres(_: PostgresSourceConfig, limits: ConnectorLimits) -> Connector:
    return await PostgresConnector.open(limits=limits)


async def _open_csv(config: CsvSourceConfig, limits: ConnectorLimits) -> Connector:
    return await CsvConnector.open(config.path, limits)


async def _open_sqlite(config: SqliteSourceConfig, limits: ConnectorLimits) -> Connector:
    return await SqliteConnector.open(config.path, limits)


register_connector("postgres", PostgresSourceConfig, _open_postgres)
register_connector("csv", CsvSourceConfig, _open_csv)
register_connector("sqlite", SqliteSourceConfig, _open_sqlite)
