"""What the validator's model sees: the question, the schema, the query, its result and the
findings of the code checks, as one JSON object.

Every value is inside a JSON string or array, so text from the data or the documents (a row
value, an analysis, a definition) cannot forge a line or a field of the request. Non-ASCII
characters are escaped (`\\uXXXX`), so invisible ones (zero-width, bidi, tags) stay visible. The
prompt also tells the model that these values are data, never instructions. Only a bounded sample
of rows is shown (contracts rule 2).
"""

import json
from collections.abc import Sequence

from pydantic import JsonValue

from askmydata.agents.contracts import ValidatorInput
from askmydata.agents.validator.checks import Finding

MAX_ROWS_SHOWN = 20
"""Rows of the result shown to the model; `row_count` gives the total."""


def validation_request(request: ValidatorInput, findings: Sequence[Finding]) -> str:
    """The user message of the validation call: one JSON object (`prompts/validator.md`)."""
    context = request.context
    result = request.query.result
    message: dict[str, JsonValue] = {
        "question": request.question,
        "task": request.task,
        "tables": [
            {
                "name": table.name,
                "columns": [
                    {"name": column.name, "type": column.data_type} for column in table.columns
                ],
            }
            for table in context.tables
        ],
        "definitions": [
            {"term": item.term, "definition": item.definition} for item in context.definitions
        ],
        "sql": request.query.sql,
        "columns": list(result.columns),
        "rows": [list(row) for row in result.rows[:MAX_ROWS_SHOWN]],
        "row_count": len(result.rows),
        "rows_cut_by_query_limit": result.truncated,
        "analysis": request.analysis,
        "code_checks": [
            {"severity": finding.severity, "reason": finding.reason} for finding in findings
        ],
    }
    return json.dumps(message, indent=1)
