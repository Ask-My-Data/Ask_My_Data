import os
import re
from pathlib import Path

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Tests marked `postgres` need the Compose PostgreSQL, reached through the `PG*` variables.

    Without `PGHOST` they are skipped, or fail the run when `REQUIRE_POSTGRES` is set (CI).
    """
    needs_postgres = [item for item in items if "postgres" in item.keywords]
    if not needs_postgres or os.environ.get("PGHOST"):
        return
    if os.environ.get("REQUIRE_POSTGRES"):
        raise pytest.UsageError("PGHOST is not set: the PostgreSQL tests cannot run")
    skip = pytest.mark.skip(reason="needs the Compose PostgreSQL: uv run --env-file .env pytest")
    for item in needs_postgres:
        item.add_marker(skip)


@pytest.fixture(scope="session")
def dataset_tables() -> list[str]:
    """Qualified names of `data/*/schema.sql`: every source must expose exactly these."""
    schemas = "".join(path.read_text() for path in Path("data").glob("*/schema.sql"))
    return sorted(re.findall(r"CREATE TABLE (\w+\.\w+)", schemas))
