"""What the SQL Analyst's model sees: the task, the schema found, the limits and the feedback.

Everything that comes from the user, the data or another model (task, table and column names,
definitions, validator feedback) is one JSON document with non-ASCII characters escaped, so it
can never pass for text of the request itself, and invisible characters show as escapes.
"""

import json

from pydantic import JsonValue

from askmydata.agents.contracts import SQLAnalystInput


def analysis_request(request: SQLAnalystInput) -> str:
    """The user message of a run: the task and its facts, as JSON."""
    capabilities = request.capabilities
    facts: dict[str, JsonValue] = {
        "task": request.task,
        "data_source": request.context.data_source,
        "dialect": capabilities.dialect,
        "supports_joins": capabilities.supports_joins,
        "limits": {
            "max_rows": capabilities.max_rows,
            "max_result_chars": capabilities.max_result_chars,
            "query_timeout_seconds": capabilities.query_timeout,
        },
        "tables": [table.model_dump(mode="json") for table in request.context.tables],
        "definitions": [item.model_dump(mode="json") for item in request.context.definitions],
    }
    if request.feedback:
        facts["validator_feedback"] = list(request.feedback)
    return "Task and facts, as JSON data:\n" + json.dumps(facts, indent=2)
