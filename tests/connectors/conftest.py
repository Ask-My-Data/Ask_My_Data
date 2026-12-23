import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from askmydata.connectors import ConnectorLimits, CsvConnector, QueryResult, Schema, Table

DATA = Path("data")
ALL_ROWS = ConnectorLimits(max_rows=100_000, max_result_chars=100_000_000)


@pytest.fixture(scope="session")
def sqlite_files(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """One `<schema>.sqlite` file per dataset, with the rows and keys of the CSV source."""
    folder = tmp_path_factory.mktemp("sqlite")
    schema, rows = asyncio.run(_read_csv_source())
    files: dict[str, Path] = {}
    for table in schema.tables:
        name, _ = table.name.split(".")
        files[name] = folder / f"{name}.sqlite"
        with closing(sqlite3.connect(files[name])) as connection, connection:
            connection.execute(_create_table(table, rows[table.name]))
            values = ", ".join("?" * len(table.columns))
            connection.executemany(
                f"INSERT INTO {_short(table.name)} VALUES ({values})", rows[table.name].rows
            )
    return files


async def _read_csv_source() -> tuple[Schema, dict[str, QueryResult]]:
    connector = await CsvConnector.open(DATA, ALL_ROWS)
    try:
        schema = await connector.schema()
        rows = {t.name: await connector.execute(f"SELECT * FROM {t.name}") for t in schema.tables}
    finally:
        await connector.aclose()
    return schema, rows


def _create_table(table: Table, rows: QueryResult) -> str:
    """SQLite stores NaN as NULL: a column holding one is declared nullable."""
    parts = []
    for index, column in enumerate(table.columns):
        required = not column.nullable and all(row[index] is not None for row in rows.rows)
        parts.append(f'"{column.name}" {column.data_type}{" NOT NULL" if required else ""}')
    if table.primary_key:
        parts.append(f"PRIMARY KEY ({', '.join(table.primary_key)})")
    parts += [
        f"FOREIGN KEY ({key.column}) REFERENCES {_short(key.references_table)}"
        f" ({key.references_column})"
        for key in table.foreign_keys
    ]
    return f"CREATE TABLE {_short(table.name)} ({', '.join(parts)})"


def _short(name: str) -> str:
    return name.split(".")[1]
