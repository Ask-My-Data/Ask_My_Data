"""Tables, columns and keys of a SQLite file attached under the name `schema`."""

import sqlite3
from typing import Any

from askmydata.connectors.base import Column, ConnectorError, ForeignKey, Schema, Table
from askmydata.connectors.names import CONTROL_CHARACTERS, checked_name

TABLES = (
    "SELECT name FROM {schema}.sqlite_schema"
    " WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
)


def read_schema(connection: sqlite3.Connection, schema: str, shown: str) -> Schema:
    """`schema` and the table names are checked names, so they can be written into SQL."""
    names = [row[0] for row in connection.execute(TABLES.format(schema=schema))]
    if not names:
        raise ConnectorError(f"No table found in {shown}")
    return Schema(
        tables=tuple(
            _table(connection, schema, checked_name(name, f"{shown}, table {name}"), shown)
            for name in names
        )
    )


def _table(connection: sqlite3.Connection, schema: str, table: str, shown: str) -> Table:
    shown = f"{shown}, table {table}"
    columns = []
    for _, column, data_type, not_null, _, _ in _pragma(connection, schema, "table_info", table):
        if CONTROL_CHARACTERS.search(column):
            raise ConnectorError(f"Invalid column name in {shown}: control character")
        columns.append(Column(name=column, data_type=data_type or "ANY", nullable=not not_null))
    foreign_keys = []
    keys = _pragma(connection, schema, "foreign_key_list", table)
    for _, position, target, column, target_column, *_ in sorted(keys, key=_declared_order):
        checked_name(target, shown)
        if CONTROL_CHARACTERS.search(target_column or ""):
            raise ConnectorError(f"Invalid foreign key in {shown}: control character")
        if target_column is None:
            target_key = _primary_key(connection, schema, target)
            if position >= len(target_key):
                raise ConnectorError(f"Invalid foreign key in {shown}")
            target_column = target_key[position]
        foreign_keys.append(
            ForeignKey(
                column=column,
                references_table=f"{schema}.{target}",
                references_column=target_column,
            )
        )
    return Table(
        name=f"{schema}.{table}",
        columns=tuple(columns),
        primary_key=tuple(_primary_key(connection, schema, table)),
        foreign_keys=tuple(foreign_keys),
    )


def _declared_order(key: tuple[int, int, object]) -> tuple[int, int]:
    """SQLite lists the foreign keys of a table from the last declared one."""
    return -key[0], key[1]


def _primary_key(connection: sqlite3.Connection, schema: str, table: str) -> list[str]:
    info = _pragma(connection, schema, "table_info", table)
    return [row[1] for row in sorted(info, key=lambda row: row[5]) if row[5]]


def _pragma(connection: sqlite3.Connection, schema: str, pragma: str, table: str) -> list[Any]:
    return connection.execute(f"PRAGMA {schema}.{pragma}({table})").fetchall()
