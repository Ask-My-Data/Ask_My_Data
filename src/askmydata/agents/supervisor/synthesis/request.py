"""What the synthesis model sees: the question, the checked results and the sources, as text.

Only a bounded sample of rows is shown (contracts rule 2): the model writes the text, and the
full results are attached to the answer by code.
"""

from collections.abc import Sequence

from askmydata.agents.contracts import BusinessDefinition
from askmydata.agents.supervisor.synthesis.answer import AnswerResult
from askmydata.connectors import Table

MAX_ROWS_SHOWN = 20
"""Rows of each result shown to the model; the answer keeps them all."""


def synthesis_request(
    question: str,
    results: Sequence[AnswerResult],
    definitions: Sequence[BusinessDefinition],
    tables: Sequence[Table] = (),
) -> str:
    """The user message of the synthesis call. `tables` are shown only when no SQL ran."""
    parts = [f"Question: {question}"]
    if results:
        parts.append("Results:\n\n" + "\n\n".join(_result(result) for result in results))
    else:
        parts.append("Results: none. No query was needed or run for this question.")
    if tables:
        parts.append("Tables found:\n" + "\n".join(_table(table) for table in tables))
    if definitions:
        parts.append(
            "Business definitions:\n" + "\n".join(_definition(item) for item in definitions)
        )
    return "\n\n".join(parts)


def _result(result: AnswerResult) -> str:
    rows = result.query.result.rows
    shown = rows[:MAX_ROWS_SHOWN]
    count = f"{len(rows)} row(s)"
    if len(shown) < len(rows):
        count += f", first {len(shown)} shown"
    if result.query.result.truncated:
        count += "; the query result itself was cut at the row limit"
    lines = [
        f"## Step {result.step_id}: {result.task}",
        f"Verdict: {result.verdict} ({'; '.join(result.reasons)})",
        f"SQL: {result.query.sql}",
        f"Columns: {', '.join(result.query.result.columns)}",
        f"Rows ({count}):",
        *("| " + " | ".join(_cell(value) for value in row) + " |" for row in shown),
        f"Analysis: {result.analysis}",
    ]
    return "\n".join(lines)


def _table(table: Table) -> str:
    columns = ", ".join(column.name for column in table.columns)
    return f"- {table.name} ({columns})"


def _definition(item: BusinessDefinition) -> str:
    return f"- {item.term}: {item.definition} ({item.document}, {item.location})"


def _cell(value: object) -> str:
    return "NULL" if value is None else str(value)
