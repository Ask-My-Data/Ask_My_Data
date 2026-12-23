import asyncio
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from askmydata.rag import (
    BUSINESS_DOCS_DIR,
    EMBEDDING_DIMENSIONS,
    BusinessDocsMissingError,
    BusinessIndexReport,
    BusinessSearchResult,
    Embedder,
    business_index,
    index_business_docs,
    index_conninfo,
    search_business_docs,
    search_conninfo,
)
from askmydata.rag.business_index import CREATE_TABLE

pytestmark = pytest.mark.postgres

KPI = """# HR KPI definitions

## Indicators

### Turnover rate

Leavers divided by the average headcount.

### Hires

Employees whose hire date falls in the period.
"""

GLOSSARY = """# HR glossary

| Term | Meaning |
|---|---|
| Leaver | An employee whose employment ends in the period. |
| Intern | A temporary placement of a student. |
"""

Index = Callable[[Path], BusinessIndexReport]


def rows(sql: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(index_conninfo()) as connection:
        return connection.execute(sql).fetchall()


def write_docs(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = root / BUSINESS_DOCS_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return root


@pytest.fixture
def index_docs(embedder: Embedder) -> Iterator[Index]:
    """Indexes a test folder into a table created by the code under test; the chunks indexed
    before the test are put back after it, even when the test failed before creating the table."""
    saved: list[tuple[Any, ...]] = []
    if rows("SELECT to_regclass('rag.business_chunks')")[0][0]:
        saved = rows(
            "SELECT source, document, location, term, content, embedding::text"
            " FROM rag.business_chunks ORDER BY id"
        )
        with psycopg.connect(index_conninfo()) as connection:
            connection.execute("DROP TABLE rag.business_chunks")

    def index(root: Path) -> BusinessIndexReport:
        return asyncio.run(index_business_docs(root, embedder, index_conninfo()))

    yield index
    with psycopg.connect(index_conninfo()) as connection:
        connection.execute(CREATE_TABLE)
        connection.execute("DELETE FROM rag.business_chunks")
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO rag.business_chunks"
                " (source, document, location, term, content, embedding)"
                " VALUES (%s, %s, %s, %s, %s, %s::vector)",
                saved,
            )


def search(question: str, embedder: Embedder, limit: int = 3) -> list[BusinessSearchResult]:
    return asyncio.run(search_business_docs(question, embedder, search_conninfo(), limit=limit))


def test_chunks_are_indexed_with_their_provenance(index_docs: Index, tmp_path: Path) -> None:
    root = write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY})

    report = index_docs(root)

    indexed = rows(
        "SELECT source, document, location, term, vector_dims(embedding)"
        " FROM rag.business_chunks ORDER BY id"
    )
    assert report == BusinessIndexReport(
        chunks=4, added=("hr/glossary.md", "hr/kpi-definitions.md")
    )
    assert indexed == [
        ("hr", "hr/glossary.md", "HR glossary", "Leaver", EMBEDDING_DIMENSIONS),
        ("hr", "hr/glossary.md", "HR glossary", "Intern", EMBEDDING_DIMENSIONS),
        (
            "hr",
            "hr/kpi-definitions.md",
            "HR KPI definitions > Indicators > Turnover rate",
            "Turnover rate",
            EMBEDDING_DIMENSIONS,
        ),
        (
            "hr",
            "hr/kpi-definitions.md",
            "HR KPI definitions > Indicators > Hires",
            "Hires",
            EMBEDDING_DIMENSIONS,
        ),
    ]


def test_files_not_read_are_reported_and_logged(
    index_docs: Index, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = write_docs(
        tmp_path,
        {
            "hr/kpi-definitions.md": KPI,
            "hr/notes.txt": "plain text",
            "hr/hidden.md": "# Hidden\n\nText <!-- an HTML comment -->",
        },
    )

    with caplog.at_level(logging.WARNING, logger="askmydata.rag.business_index"):
        report = index_docs(root)

    [error] = report.errors
    [warning] = report.warnings
    assert error.path == "hr/notes.txt"
    assert warning.path == "hr/hidden.md"
    assert report.chunks == 3
    assert caplog.messages == [
        f"Business document not indexed: 'hr/notes.txt': {error.message!r}",
        f"Business document changed when read: 'hr/hidden.md': {warning.message!r}",
    ]


def glossary(terms: int) -> str:
    return "# Glossary\n\n| Term | Meaning |\n|---|---|\n" + "".join(
        f"| Term {n} | Meaning {n} |\n" for n in range(terms)
    )


def test_a_document_cut_into_too_many_chunks_is_not_indexed(
    index_docs: Index, tmp_path: Path
) -> None:
    root = write_docs(tmp_path, {"hr/large.md": glossary(1000), "hr/too-large.md": glossary(1001)})

    report = index_docs(root)

    assert report.chunks == 1000
    assert [(e.path, e.message) for e in report.errors] == [
        ("hr/too-large.md", "more than 1000 chunks")
    ]
    assert rows("SELECT DISTINCT document FROM rag.business_chunks") == [("hr/large.md",)]


def test_a_newline_in_a_file_name_cannot_forge_a_log_line(
    index_docs: Index, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = write_docs(tmp_path, {"hr/a\nforged.txt": "plain text"})

    with caplog.at_level(logging.WARNING, logger="askmydata.rag.business_index"):
        index_docs(root)

    [message] = caplog.messages
    assert "\n" not in message
    assert message.startswith("Business document not indexed: 'hr/a\\nforged.txt': ")


def test_indexing_again_mirrors_the_folder(index_docs: Index, tmp_path: Path) -> None:
    root = write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY})
    index_docs(root)
    (root / BUSINESS_DOCS_DIR / "hr" / "glossary.md").unlink()

    report = index_docs(root)

    assert report == BusinessIndexReport(chunks=2, removed=("hr/glossary.md",))
    assert rows("SELECT DISTINCT document FROM rag.business_chunks") == [("hr/kpi-definitions.md",)]


def test_an_edited_definition_replaces_the_old_one(
    index_docs: Index, tmp_path: Path, embedder: Embedder
) -> None:
    root = write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY})
    index_docs(root)
    edited = KPI.replace("Leavers divided by the average headcount.", "Leavers per 100 employees.")
    write_docs(root, {"hr/kpi-definitions.md": edited})

    report = index_docs(root)

    assert report == BusinessIndexReport(chunks=4, changed=("hr/kpi-definitions.md",))
    texts = [result.chunk.text for result in search("turnover rate", embedder, limit=4)]
    assert "Leavers per 100 employees." in texts
    assert "Leavers divided by the average headcount." not in texts


def test_indexing_unchanged_documents_reports_no_change(index_docs: Index, tmp_path: Path) -> None:
    root = write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY})
    index_docs(root)

    assert index_docs(root) == BusinessIndexReport(chunks=4)


def test_a_document_that_cannot_be_read_any_more_is_removed(
    index_docs: Index, tmp_path: Path
) -> None:
    root = write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY})
    index_docs(root)
    (root / BUSINESS_DOCS_DIR / "hr" / "glossary.md").write_bytes(b"# Glossary \xff")

    report = index_docs(root)

    assert [error.path for error in report.errors] == ["hr/glossary.md"]
    assert report.removed == ("hr/glossary.md",)
    assert rows("SELECT DISTINCT document FROM rag.business_chunks") == [("hr/kpi-definitions.md",)]


def test_an_empty_folder_empties_the_index(index_docs: Index, tmp_path: Path) -> None:
    root = write_docs(tmp_path, {"hr/kpi-definitions.md": KPI})
    index_docs(root)
    (root / BUSINESS_DOCS_DIR / "hr" / "kpi-definitions.md").unlink()

    report = index_docs(root)

    assert report == BusinessIndexReport(chunks=0, removed=("hr/kpi-definitions.md",))
    assert rows("SELECT count(*) FROM rag.business_chunks") == [(0,)]


def test_indexing_stops_waiting_for_a_session_that_holds_the_table(
    index_docs: Index, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = write_docs(tmp_path, {"hr/kpi-definitions.md": KPI})
    index_docs(root)
    monkeypatch.setattr(business_index, "LOCK_TIMEOUT", "200ms")

    with psycopg.connect(index_conninfo()) as holder:
        holder.execute("SET idle_in_transaction_session_timeout = '5s'")
        holder.execute("LOCK TABLE rag.business_chunks IN SHARE MODE")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            index_docs(root)


def test_a_missing_folder_leaves_the_index_as_it_is(index_docs: Index, tmp_path: Path) -> None:
    index_docs(write_docs(tmp_path / "project", {"hr/kpi-definitions.md": KPI}))

    with pytest.raises(BusinessDocsMissingError, match="elsewhere/business-docs' is not a folder"):
        index_docs(tmp_path / "elsewhere")

    assert rows("SELECT count(*) FROM rag.business_chunks") == [(2,)]


def test_search_finds_a_definition_by_its_heading(
    index_docs: Index, tmp_path: Path, embedder: Embedder
) -> None:
    index_docs(write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY}))

    [best, *_] = search("turnover rate", embedder)

    assert best.chunk.term == "Turnover rate"
    assert best.chunk.text == "Leavers divided by the average headcount."
    assert best.chunk.location == "HR KPI definitions > Indicators > Turnover rate"
    assert best.chunk.document == "hr/kpi-definitions.md"
    assert best.vector_rank == 1
    assert best.keyword_rank == 1


def test_keywords_find_a_definition_by_its_location(
    index_docs: Index, tmp_path: Path, embedder: Embedder
) -> None:
    index_docs(write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY}))

    results = asyncio.run(
        search_business_docs("indicators", embedder, search_conninfo(), mode="keyword")
    )

    assert [result.chunk.term for result in results] == ["Turnover rate", "Hires"]


def test_search_finds_a_glossary_row(index_docs: Index, tmp_path: Path, embedder: Embedder) -> None:
    index_docs(write_docs(tmp_path, {"hr/kpi-definitions.md": KPI, "hr/glossary.md": GLOSSARY}))

    results = search("intern student", embedder)

    assert results[0].chunk.term == "Intern"
    assert [r.score for r in results] == sorted((r.score for r in results), reverse=True)


def test_the_read_only_account_cannot_read_the_business_index(
    index_docs: Index, tmp_path: Path
) -> None:
    index_docs(write_docs(tmp_path, {"hr/kpi-definitions.md": KPI}))

    with psycopg.connect() as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("SELECT 1 FROM rag.business_chunks")


def test_the_search_account_cannot_write_the_business_index(
    index_docs: Index, tmp_path: Path
) -> None:
    index_docs(write_docs(tmp_path, {"hr/kpi-definitions.md": KPI}))

    with (
        psycopg.connect(search_conninfo()) as connection,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        connection.execute("SET TRANSACTION READ WRITE")
        connection.execute("DELETE FROM rag.business_chunks")
