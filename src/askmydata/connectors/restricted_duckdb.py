"""DuckDB connection that can only read a database file and a fixed list of data files.

Rules and reasons: `docs/sql-validation.md`.
"""

from collections.abc import Sequence
from pathlib import Path

import duckdb

from askmydata.connectors.base import ConnectorLimits

LOCKED_SETTINGS: dict[str, str | bool | int | float | list[str]] = {
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "allow_community_extensions": False,
    "allow_unsigned_extensions": False,
    "allow_persistent_secrets": False,
    "temp_directory": "",
}


def connect_read_only(
    database: Path, readable_files: Sequence[Path], limits: ConnectorLimits
) -> duckdb.DuckDBPyConnection:
    """Open `database` read-only. Queries can read `readable_files` and no other file."""
    return _connect(database, readable_files, limits, read_only=True)


def connect_writable(
    database: Path, readable_files: Sequence[Path], limits: ConnectorLimits
) -> duckdb.DuckDBPyConnection:
    """Open or create `database` with the same restrictions, but writable: for trusted SQL only."""
    return _connect(database, readable_files, limits, read_only=False)


def _connect(
    database: Path, readable_files: Sequence[Path], limits: ConnectorLimits, read_only: bool
) -> duckdb.DuckDBPyConnection:
    files = [_regular_file(path) for path in readable_files]
    config = LOCKED_SETTINGS | {
        "memory_limit": f"{limits.duckdb_memory_mb}MB",
        "threads": limits.duckdb_threads,
    }
    connection = duckdb.connect(str(database), read_only=read_only, config=config)
    try:
        connection.execute("SET allowed_paths = ?", [[str(path) for path in files]])
        connection.execute("SET enable_external_access = false")
        connection.execute("SET TimeZone = 'UTC'")
        connection.execute("SET lock_configuration = true")
    except BaseException:
        connection.close()
        raise
    return connection


def _regular_file(path: Path) -> Path:
    absolute = path.absolute()
    if absolute.is_symlink() or not absolute.is_file():
        raise ValueError(f"Not a regular file: {absolute}")
    return absolute


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def qualified(table: str) -> str:
    """`schema.table` with both parts quoted; schema names contain no dot."""
    schema, name = table.split(".", 1)
    return f"{quoted(schema)}.{quoted(name)}"
