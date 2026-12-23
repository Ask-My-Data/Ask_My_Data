import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from askmydata.benchmark import Case, Corpus, load_corpus
from askmydata.connectors import Connector, CsvConnector, PostgresConnector

CORPUS = Path("docs/evaluation/corpus")
DATA = Path("data")
BUSINESS_DOCS = Path("business-docs")
DISTRIBUTION = {"simple": 25, "intermediate": 30, "complex": 25, "business": 20}
TRAPS = {
    "ecommerce.price_history",
    "ecommerce.order_status",
    "ecommerce.missing_city",
    "ecommerce.homonyms",
    "hr.salary_unit",
    "hr.part_time",
    "hr.no_department",
    "hr.former_employees",
    "energy.sensor_outage",
    "energy.late_opening",
    "energy.outlier",
    "docs.revenue",
    "docs.active_customer",
    "docs.headcount",
    "docs.peak",
    "docs.efficiency",
}
VALUE_CASE = """
[[cases]]
id = "S01"
group = "simple"
datasets = ["ecommerce"]
question = "How many customers are there?"
answer_type = "value"
reference_sql = "SELECT count(*) AS customers FROM ecommerce.customers"
columns = ["customers"]
rows = [[500]]
criteria = "Counts every customer."
"""


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return load_corpus(CORPUS)


def write_corpus(directory: Path, cases: str, author: str = 'author = "Tomastarau"\n') -> Path:
    (directory / "simple.toml").write_text(author + cases)
    return directory


def replace(case: str, old: str, new: str) -> str:
    assert old in case
    return case.replace(old, new)


def test_a_corpus_file_is_read_with_its_author(tmp_path: Path) -> None:
    case = load_corpus(write_corpus(tmp_path, VALUE_CASE)).cases[0]

    assert (case.id, case.author, case.rows) == ("S01", "Tomastarau", ((500,),))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('id = "S01"', 'id = "I01"', "does not match the group"),
        ('id = "S01"', 'id = "S1"', "does not match the group"),
        ('datasets = ["ecommerce"]', "datasets = []", "at least 1 item"),
        (
            'criteria = "Counts every customer."',
            "documents = ['../x.md']\ncriteria = 'x'",
            "relative",
        ),
        (
            'criteria = "Counts every customer."',
            "documents = ['/x.md']\ncriteria = 'x'",
            "relative",
        ),
        ("rows = [[500]]", "rows = [[500, 1]]", "one value per column"),
        ("rows = [[500]]", "rows = [[500], [501]]", "one column and one row"),
        ('answer_type = "value"', 'answer_type = "refusal"', "a refusal has no SQL"),
        ("rows = [[500]]", "rows = []", "needs its SQL and its rows"),
        ('columns = ["customers"]', "columns = []", "go together"),
        (
            'criteria = "Counts every customer."',
            "tolerance = { absolute = 0.1 }\ncriteria = 'x'",
            "relative",
        ),
        ('criteria = "Counts every customer."', 'criteria = ""', "at least 1 character"),
        ('criteria = "Counts every customer."', "", "criteria"),
        ('criteria = "Counts every customer."', "ordered = true\ncriteria = 'x'", "only a table"),
        ('criteria = "Counts every customer."', "notes = 'x'\ncriteria = 'x'", "Extra inputs"),
        ('answer_type = "value"', 'answer_type = "guess"', "answer_type"),
        ('group = "simple"', 'group = "easy"', "group"),
    ],
)
def test_a_badly_shaped_case_is_refused(tmp_path: Path, old: str, new: str, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        load_corpus(write_corpus(tmp_path, replace(VALUE_CASE, old, new)))


def conflict(**changes: object) -> dict[str, object]:
    return {
        "id": "B01",
        "author": "Tomastarau",
        "group": "business",
        "datasets": ("ecommerce",),
        "question": "Which price?",
        "answer_type": "conflict",
        "criteria": "States the definition used.",
        **changes,
    }


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"reference_sql": "SELECT 1"}, "go together"),
        ({"columns": ("price",), "rows": ((1,),)}, "go together"),
        ({"rows": ((),)}, "rows need the SQL"),
    ],
)
def test_sql_columns_and_rows_go_together(changes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Case.model_validate(conflict(**changes))


def test_a_case_without_tolerance_gets_the_default(tmp_path: Path) -> None:
    case = load_corpus(write_corpus(tmp_path, VALUE_CASE)).cases[0]

    assert (case.tolerance.relative, case.tolerance.absolute) == (0.005, 0.01)


def test_a_case_may_set_its_own_author(tmp_path: Path) -> None:
    case = load_corpus(
        write_corpus(tmp_path, replace(VALUE_CASE, "[[cases]]", '[[cases]]\nauthor = "Baptiste"'))
    ).cases[0]

    assert case.author == "Baptiste"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ('author = "Tomastarau"\n', "cases"),
        ('author = "Tomastarau"\n[[case]]\nid = "S01"\n', "Extra inputs"),
    ],
)
def test_a_corpus_file_without_cases_is_refused(tmp_path: Path, content: str, message: str) -> None:
    (write_corpus(tmp_path, VALUE_CASE) / "complex.toml").write_text(content)

    with pytest.raises(ValidationError, match=message):
        load_corpus(tmp_path)


def test_an_empty_corpus_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="at least 1 item"):
        load_corpus(tmp_path)


def test_a_case_needs_an_author(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="author"):
        load_corpus(write_corpus(tmp_path, VALUE_CASE, author=""))


def test_case_ids_are_unique(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="duplicate case ids: S01"):
        load_corpus(write_corpus(tmp_path, VALUE_CASE + VALUE_CASE))


def test_the_corpus_has_the_required_distribution(corpus: Corpus) -> None:
    assert Counter(case.group for case in corpus.cases) == DISTRIBUTION


def test_every_dataset_is_covered_and_exists(corpus: Corpus) -> None:
    datasets = {dataset for case in corpus.cases for dataset in case.datasets}

    assert datasets == {path.name for path in DATA.iterdir() if (path / "schema.sql").is_file()}


def test_every_authorised_document_exists(corpus: Corpus) -> None:
    documents = {document for case in corpus.cases for document in case.documents}

    assert documents
    assert all((BUSINESS_DOCS / document).is_file() for document in documents)


def test_every_known_trap_is_covered_and_no_other(corpus: Corpus) -> None:
    assert {trap for case in corpus.cases for trap in case.traps} == TRAPS


def test_every_answer_type_is_used(corpus: Corpus) -> None:
    assert {case.answer_type for case in corpus.cases} == {
        "value",
        "table",
        "ranking",
        "refusal",
        "conflict",
    }


def replay(open_connector: Callable[[], Awaitable[Connector]], corpus: Corpus) -> dict[str, object]:
    async def scenario() -> dict[str, object]:
        connector = await open_connector()
        try:
            results: dict[str, object] = {}
            for case in corpus.cases:
                if case.reference_sql:
                    result = await connector.execute(case.reference_sql)
                    results[case.id] = (result.columns, result.rows, result.truncated)
            return results
        finally:
            await connector.aclose()

    return asyncio.run(scenario())


def expected(corpus: Corpus) -> dict[str, object]:
    return {
        case.id: (case.columns, case.rows, False) for case in corpus.cases if case.reference_sql
    }


def test_reference_sql_gives_the_expected_rows_on_csv(corpus: Corpus) -> None:
    assert replay(lambda: CsvConnector.open(DATA), corpus) == expected(corpus)


@pytest.mark.postgres
def test_reference_sql_gives_the_expected_rows_on_postgres(corpus: Corpus) -> None:
    assert replay(PostgresConnector.open, corpus) == expected(corpus)
