"""What the synthesis model sees: the question, the checked results and the sources, as JSON.

Every value is inside a JSON string or array, so text from the data, the agents or the documents
(a row value, an analysis, a definition) cannot forge a line or a field of the request: a line
break in a value is escaped. The prompt also tells the model that these values are data, never
instructions. Only a bounded sample of rows is shown (contracts rule 2): the model writes the
text, and the full results are attached to the answer by code.
"""

import json
from collections.abc import Sequence

from pydantic import JsonValue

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
    """The user message of the synthesis call: one JSON object (`prompts/synthesizer.md`).

    `tables` are given only when no SQL ran.
    """
    request: dict[str, JsonValue] = {
        "question": question,
        "results": [_result(result) for result in results],
        "definitions": [_definition(item) for item in definitions],
    }
    if tables:
        request["tables"] = [_table(table) for table in tables]
    return json.dumps(request, ensure_ascii=False, indent=1)


def _result(result: AnswerResult) -> dict[str, JsonValue]:
    rows = result.query.result.rows
    return {
        "step_id": result.step_id,
        "task": result.task,
        "verdict": result.verdict,
        "reasons": list(result.reasons),
        "sql": result.query.sql,
        "columns": list(result.query.result.columns),
        "rows": [list(row) for row in rows[:MAX_ROWS_SHOWN]],
        "row_count": len(rows),
        "rows_cut_by_query_limit": result.query.result.truncated,
        "analysis": result.analysis,
    }


def _table(table: Table) -> dict[str, JsonValue]:
    return {"name": table.name, "columns": [column.name for column in table.columns]}


def _definition(item: BusinessDefinition) -> dict[str, JsonValue]:
    return {
        "term": item.term,
        "definition": item.definition,
        "document": item.document,
        "location": item.location,
    }
