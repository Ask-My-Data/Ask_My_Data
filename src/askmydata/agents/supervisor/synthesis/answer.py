"""The final answer to a question: text, results with their SQL, sources and verification.

The model writes only `text`; code adds every fact (queries, rows, verdicts, sources), as for the
agent contracts. See `docs/answer.md`.
"""

from typing import Any, Literal

from pydantic import JsonValue

from askmydata.agents.contracts import BusinessDefinition, ExecutedQuery
from askmydata.harness.models import NonEmptyStr, Record

Verification = Literal["verified", "unverified", "not_applicable"]
"""`verified`: every result was judged valid. `unverified`: at least one result is uncertain.
`not_applicable`: the plan ran no SQL (a question about definitions or available data)."""


class AnswerResult(Record):
    """The result of one `sql_analyst` step, as last checked by its validator."""

    step_id: NonEmptyStr
    task: NonEmptyStr
    query: ExecutedQuery
    analysis: NonEmptyStr
    verdict: Literal["valid", "uncertain"]
    reasons: tuple[NonEmptyStr, ...]


class AnswerSources(Record):
    """Where the answer comes from. `tables` are the tables given to the SQL steps (all tables
    found by discovery when no SQL ran); `definitions` are the business definitions in the same
    contexts, with their document and location."""

    data_source: NonEmptyStr
    tables: tuple[NonEmptyStr, ...] = ()
    definitions: tuple[BusinessDefinition, ...] = ()


class Answer(Record):
    question: NonEmptyStr
    text: NonEmptyStr
    verification: Verification
    results: tuple[AnswerResult, ...] = ()
    sources: AnswerSources

    def traced(self) -> dict[str, JsonValue]:
        """The answer as recorded in the trace, with query rows replaced by their count.

        The rows are already in the trace once, in the SQL Analyst's tool call.
        """
        dump: dict[str, Any] = self.model_dump(
            mode="json", exclude={"results": {"__all__": {"query": {"result": {"rows"}}}}}
        )
        for result, recorded in zip(self.results, dump["results"], strict=True):
            recorded["query"]["result"]["row_count"] = len(result.query.result.rows)
        return dump


def verification_of(results: tuple[AnswerResult, ...]) -> Verification:
    if not results:
        return "not_applicable"
    if all(result.verdict == "valid" for result in results):
        return "verified"
    return "unverified"
