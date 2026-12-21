"""The frozen question corpus of the benchmark (`docs/evaluation/benchmark-protocol.md`, step 1).

Evaluation material: only `question` may reach a system under test.
"""

import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import Literal, Self

from pydantic import Field, JsonValue, NonNegativeFloat, model_validator

from askmydata.harness.models.base import NonEmptyStr, Record

Group = Literal["simple", "intermediate", "complex", "business"]
AnswerType = Literal["value", "table", "ranking", "refusal", "conflict"]
_ID_PREFIXES: dict[str, str] = {"simple": "S", "intermediate": "I", "complex": "C", "business": "B"}
_WITH_DATA = frozenset({"value", "table", "ranking"})


class Tolerance(Record):
    """A decimal matches when it is within `relative` or `absolute`, whichever is larger."""

    relative: NonNegativeFloat
    absolute: NonNegativeFloat


class Case(Record):
    id: NonEmptyStr
    author: NonEmptyStr
    group: Group
    datasets: tuple[NonEmptyStr, ...] = Field(min_length=1)
    question: NonEmptyStr
    documents: tuple[NonEmptyStr, ...] = ()
    answer_type: AnswerType
    reference_sql: NonEmptyStr | None = None
    columns: tuple[NonEmptyStr, ...] = ()
    rows: tuple[tuple[JsonValue, ...], ...] = ()
    ordered: bool = False
    tolerance: Tolerance = Tolerance(relative=0.005, absolute=0.01)
    traps: tuple[NonEmptyStr, ...] = ()
    criteria: NonEmptyStr

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        if not re.fullmatch(rf"{_ID_PREFIXES[self.group]}\d{{2}}", self.id):
            raise ValueError(f"id {self.id} does not match the group {self.group}")
        if bad := [d for d in self.documents if _outside(d)]:
            raise ValueError(f"{self.id}: documents must be relative paths: {', '.join(bad)}")
        if bool(self.reference_sql) != bool(self.columns):
            raise ValueError(f"{self.id}: the SQL and its expected columns go together")
        if self.rows and not self.reference_sql:
            raise ValueError(f"{self.id}: rows need the SQL that returns them")
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError(f"{self.id}: every row needs one value per column")
        if self.answer_type == "refusal" and self.reference_sql:
            raise ValueError(f"{self.id}: a refusal has no SQL and no rows")
        if self.answer_type in _WITH_DATA and not self.rows:
            raise ValueError(f"{self.id}: an answer with data needs its SQL and its rows")
        if self.answer_type == "value" and (len(self.columns), len(self.rows)) != (1, 1):
            raise ValueError(f"{self.id}: a value is one column and one row")
        if self.ordered and self.answer_type != "table":
            raise ValueError(f"{self.id}: only a table is ordered on request")
        return self


def _outside(document: str) -> bool:
    path = PurePosixPath(document)
    return path.is_absolute() or ".." in path.parts


class Corpus(Record):
    cases: tuple[Case, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_ids(self) -> Self:
        ids = [case.id for case in self.cases]
        if duplicates := sorted({id_ for id_ in ids if ids.count(id_) > 1}):
            raise ValueError(f"duplicate case ids: {', '.join(duplicates)}")
        return self


class _CorpusFile(Record):
    author: NonEmptyStr
    cases: tuple[dict[str, JsonValue], ...] = Field(min_length=1)


def load_corpus(directory: Path) -> Corpus:
    """Read every `*.toml` of `directory`: a top-level `author` and a `[[cases]]` array.

    A case may set its own `author`, which then replaces the one of the file.
    """
    cases = []
    for path in sorted(directory.glob("*.toml")):
        content = _CorpusFile.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
        cases += [{"author": content.author, **case} for case in content.cases]
    return Corpus.model_validate({"cases": cases})
