"""The data sources the interfaces offer, read from the source configuration (#30, #56)."""

import os
from collections.abc import Mapping
from pathlib import Path

from askmydata.connectors.registry import load_sources
from askmydata.harness.models import NonEmptyStr, Record

SOURCES_VAR = "ASKMYDATA_SOURCES"
DEFAULT_SOURCES = Path("sources.toml")


class SourceSummary(Record):
    """What an interface shows of a source: never its path or its connection settings."""

    name: NonEmptyStr
    type: NonEmptyStr


def sources_path(environ: Mapping[str, str] | None = None) -> Path:
    """The source configuration file: `ASKMYDATA_SOURCES`, or `sources.toml`."""
    environ = os.environ if environ is None else environ
    return Path(environ.get(SOURCES_VAR) or DEFAULT_SOURCES)


def configured_sources(path: Path) -> tuple[SourceSummary, ...]:
    """The sources of `path`, in file order. Raises `SourceConfigError` when it is invalid."""
    return tuple(
        SourceSummary(name=name, type=config.type) for name, config in load_sources(path).items()
    )
