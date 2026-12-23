from pathlib import Path

import pytest

from askmydata.api.sources import (
    DEFAULT_SOURCES,
    SOURCES_VAR,
    SourceSummary,
    configured_sources,
    sources_path,
)
from askmydata.connectors.registry import SourceConfigError


def test_the_sources_file_comes_from_the_environment_or_the_default() -> None:
    assert sources_path({SOURCES_VAR: "/etc/askmydata/sources.toml"}) == Path(
        "/etc/askmydata/sources.toml"
    )
    assert sources_path({SOURCES_VAR: ""}) == DEFAULT_SOURCES
    assert sources_path({}) == DEFAULT_SOURCES


def test_the_default_sources_are_the_csv_files_and_postgres() -> None:
    assert configured_sources(DEFAULT_SOURCES) == (
        SourceSummary(name="files", type="csv"),
        SourceSummary(name="warehouse", type="postgres"),
    )


def test_a_summary_never_holds_the_path(tmp_path: Path) -> None:
    path = tmp_path / "sources.toml"
    path.write_text('[sources.shop]\ntype = "sqlite"\npath = "secret/shop.sqlite"\n')

    (summary,) = configured_sources(path)

    assert summary.model_dump() == {"name": "shop", "type": "sqlite"}


def test_an_invalid_configuration_raises_the_source_config_error(tmp_path: Path) -> None:
    with pytest.raises(SourceConfigError):
        configured_sources(tmp_path / "missing.toml")
