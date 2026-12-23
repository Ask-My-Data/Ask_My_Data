import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from typer.testing import CliRunner

from askmydata import __version__
from askmydata.cli import main as cli
from askmydata.cli.main import app
from askmydata.rag import BusinessDocsMissingError, BusinessIndexReport, FileIssue

runner = CliRunner()


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:], root.level = handlers, level
    logging.captureWarnings(False)


def test_version_prints_installed_version() -> None:
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert result.output.strip() == f"askmydata {__version__}"


class FakeEmbedder:
    pass


@pytest.fixture
def index_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAG_PGUSER", "indexer")
    monkeypatch.setenv("RAG_PGPASSWORD", "indexer-password")
    monkeypatch.setattr(cli, "E5Embedder", FakeEmbedder)


def fake_index(monkeypatch: pytest.MonkeyPatch, report: BusinessIndexReport) -> list[Any]:
    calls: list[Any] = []

    async def index_business_docs(root: Path, embedder: Any, conninfo: str) -> BusinessIndexReport:
        calls.append((root, embedder, conninfo))
        return report

    monkeypatch.setattr(cli, "index_business_docs", index_business_docs)
    return calls


@pytest.mark.usefixtures("index_env")
def test_reindex_lists_the_changed_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    report = BusinessIndexReport(
        chunks=12, added=("hr/new.md",), changed=("hr/kpi.md",), removed=("hr/a\nb.md",)
    )
    calls = fake_index(monkeypatch, report)

    result = runner.invoke(app, ["reindex", "--root", "project"])

    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        "Indexed 12 chunks.",
        "Added: 'hr/new.md'",
        "Changed: 'hr/kpi.md'",
        "Removed: 'hr/a\\nb.md'",
    ]
    [(root, embedder, conninfo)] = calls
    assert root == Path("project")
    assert isinstance(embedder, FakeEmbedder)
    assert "user=indexer" in conninfo


@pytest.mark.usefixtures("index_env")
def test_reindex_reads_the_current_folder_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_index(monkeypatch, BusinessIndexReport(chunks=0))

    result = runner.invoke(app, ["reindex"])

    assert result.exit_code == 0
    assert calls[0][0] == Path()


@pytest.mark.usefixtures("index_env")
def test_reindex_fails_when_a_file_is_not_indexed(monkeypatch: pytest.MonkeyPatch) -> None:
    error = FileIssue(path="hr/notes.txt", message="unsupported format")
    fake_index(monkeypatch, BusinessIndexReport(chunks=3, errors=(error,)))

    result = runner.invoke(app, ["reindex"])

    assert result.exit_code == 1
    assert result.stdout == "Indexed 3 chunks.\n"
    assert result.stderr == "Files not indexed: 1, see the warnings above.\n"


def test_reindex_needs_the_indexing_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RAG_PGUSER", raising=False)
    monkeypatch.setenv("RAG_PGPASSWORD", "indexer-password")

    result = runner.invoke(app, ["reindex"])

    assert result.exit_code == 2
    assert result.stderr == (
        "Missing environment variable 'RAG_PGUSER': set RAG_PGUSER and RAG_PGPASSWORD.\n"
    )


@pytest.mark.usefixtures("index_env")
def test_reindex_needs_the_embeddings_group(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> None:
        raise ImportError("No module named 'sentence_transformers'")

    monkeypatch.setattr(cli, "E5Embedder", missing)

    result = runner.invoke(app, ["reindex"])

    assert result.exit_code == 2
    assert result.stderr == (
        "The embedding model needs the embeddings group: uv sync --group embeddings\n"
    )


@pytest.mark.usefixtures("index_env")
def test_reindex_reports_an_unreachable_database(monkeypatch: pytest.MonkeyPatch) -> None:
    async def unreachable(root: Path, embedder: Any, conninfo: str) -> BusinessIndexReport:
        raise psycopg.OperationalError("connection refused\x1b[2J")

    monkeypatch.setattr(cli, "index_business_docs", unreachable)

    result = runner.invoke(app, ["reindex"])

    assert result.exit_code == 2
    assert result.stderr == "Index database error: 'connection refused\\x1b[2J'\n"


@pytest.mark.usefixtures("index_env")
def test_reindex_reports_a_missing_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    async def missing(root: Path, embedder: Any, conninfo: str) -> BusinessIndexReport:
        raise BusinessDocsMissingError("'elsewhere/business-docs' is not a folder")

    monkeypatch.setattr(cli, "index_business_docs", missing)

    result = runner.invoke(app, ["reindex"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert (
        result.stderr == "'elsewhere/business-docs' is not a folder: the index was not changed.\n"
    )
