"""Accounts of the retrieval index: the server comes from the `PG*` variables, as for connectors."""

import os
from collections.abc import Mapping

from psycopg.conninfo import make_conninfo


def index_conninfo(environ: Mapping[str, str] = os.environ) -> str:
    """The account that writes the index: `RAG_PGUSER` and `RAG_PGPASSWORD`."""
    return make_conninfo(user=environ["RAG_PGUSER"], password=environ["RAG_PGPASSWORD"])


def search_conninfo(environ: Mapping[str, str] = os.environ) -> str:
    """The read-only account that searches the index: `SEARCH_PGUSER` and `SEARCH_PGPASSWORD`."""
    return make_conninfo(user=environ["SEARCH_PGUSER"], password=environ["SEARCH_PGPASSWORD"])
