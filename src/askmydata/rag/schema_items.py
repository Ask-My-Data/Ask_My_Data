"""Passages describing the tables, columns and joins of a source, built from its schema only.

No table data is read: a passage only holds names, types and keys.
"""

from typing import Literal

from askmydata.connectors.base import Column, ForeignKey, Schema, Table
from askmydata.connectors.csv_files import DIALECT as CSV_DIALECT
from askmydata.harness.models import NonEmptyStr, Record

POSTGRES_CATALOG = "PostgreSQL catalog"


class SchemaItem(Record):
    """A passage on one table, column or join, and where it comes from.

    `declared_in`: where its keys and required columns are declared, when it states some.
    """

    source: NonEmptyStr
    kind: Literal["table", "column", "join"]
    table: NonEmptyStr
    column: NonEmptyStr | None = None
    declared_in: NonEmptyStr | None = None
    text: NonEmptyStr


def schema_items(schema: Schema, source: str, dialect: str) -> list[SchemaItem]:
    """Passages of `schema`. CSV sources declare their keys in `<schema>/schema.sql`."""
    items: list[SchemaItem] = []
    for table in schema.tables:
        declared_in = (
            f"{table.name.split('.')[0]}/schema.sql" if dialect == CSV_DIALECT else POSTGRES_CATALOG
        )
        has_keys = bool(table.primary_key or table.foreign_keys)
        items.append(
            SchemaItem(
                source=source,
                kind="table",
                table=table.name,
                declared_in=declared_in if has_keys else None,
                text=_table_text(table),
            )
        )
        for column in table.columns:
            in_key = column.name in table.primary_key
            items.append(
                SchemaItem(
                    source=source,
                    kind="column",
                    table=table.name,
                    column=column.name,
                    declared_in=declared_in if in_key or not column.nullable else None,
                    text=_column_text(table, column),
                )
            )
        for key in table.foreign_keys:
            items.append(
                SchemaItem(
                    source=source,
                    kind="join",
                    table=table.name,
                    column=key.column,
                    declared_in=declared_in,
                    text=_join_text(table, key),
                )
            )
    return items


def _table_text(table: Table) -> str:
    text = f"Table {table.name}, columns: {', '.join(c.name for c in table.columns)}."
    if table.primary_key:
        text += f" Primary key: {', '.join(table.primary_key)}."
    for key in table.foreign_keys:
        text += f" {key.column} references {key.references_table}.{key.references_column}."
    return text


def _column_text(table: Table, column: Column) -> str:
    text = f"Column {column.name} of table {table.name}: type {column.data_type}, "
    text += "required" if not column.nullable else "can be empty"
    if column.name in table.primary_key:
        text += ", part of the primary key"
    return text + "."


def _join_text(table: Table, key: ForeignKey) -> str:
    return (
        f"Join {table.name} with {key.references_table}: "
        f"{table.name}.{key.column} = {key.references_table}.{key.references_column}."
    )
