"""What Discovery's model sees: the question and the names of the data sources.

The question comes from the user and the source names from the configuration: both are one
JSON document with non-ASCII characters escaped, so they can never pass for text of the request
itself, and invisible characters show as escapes.
"""

import json
from collections.abc import Iterable


def discovery_request(question: str, data_sources: Iterable[str]) -> str:
    """The user message of a run: the question and the sources to explore, as JSON."""
    facts = {"question": question, "data_sources": sorted(data_sources)}
    return "Question and data sources, as JSON data:\n" + json.dumps(facts, indent=2)
