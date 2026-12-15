"""Keys and required columns declared in `<root>/<schema>/schema.sql`, for sources that have none.

The file is parsed, never run, and the data is checked against what it declares. Rules and
reasons: `docs/connectors.md`.
"""

from collections.abc import Iterable
from pathlib import Path
from typing import NoReturn

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from askmydata.connectors.base import ConnectorError, ForeignKey, Schema, Table
from askmydata.connectors.restricted_duckdb import qualified, quoted

SCHEMA_FILE = "schema.sql"
MAX_SCHEMA_FILE_BYTES = 1_000_000


def declared_schema(
    connection: duckdb.DuckDBPyConnection, schema: Schema, root: Path, directories: Iterable[str]
) -> Schema:
    """`schema` with the primary keys, foreign keys and `NOT NULL` columns of the schema files.

    Raises `ConnectorError` when a file is wrong or the data loaded on `connection` breaks it.
    """
    tables = {table.name: table for table in schema.tables}
    declared: dict[str, Table] = {}
    for directory in sorted(directories):
        shown = f"{directory}/{SCHEMA_FILE}"
        for statement in _create_tables(root / directory / SCHEMA_FILE, shown):
            table = _declared_table(statement, directory, tables)
            if table.name in declared:
                raise ConnectorError(f"{shown} declares {table.name} twice")
            declared[table.name] = table
    for table in declared.values():
        _check(connection, table)
    return Schema(tables=tuple(declared.get(table.name, table) for table in schema.tables))


def _create_tables(path: Path, shown: str) -> list[exp.Schema]:
    if not path.exists():
        return []
    if path.is_symlink() or not path.is_file():
        raise ConnectorError(f"Not a regular file: {shown}")
    if path.stat().st_size > MAX_SCHEMA_FILE_BYTES:
        raise ConnectorError(f"{shown} is larger than {MAX_SCHEMA_FILE_BYTES} bytes")
    try:
        statements = sqlglot.parse(path.read_text("utf-8"), read="postgres")
    except (SqlglotError, UnicodeDecodeError, RecursionError) as error:
        raise ConnectorError(f"{shown} is not valid SQL") from error
    return [
        normalize_identifiers(statement, dialect="postgres").this
        for statement in statements
        if isinstance(statement, exp.Create)
        and statement.args.get("kind") == "TABLE"
        and isinstance(statement.this, exp.Schema)
    ]


def _declared_table(statement: exp.Schema, directory: str, tables: dict[str, Table]) -> Table:
    shown = f"{directory}/{SCHEMA_FILE}"

    def fail(problem: str) -> NoReturn:
        raise ConnectorError(f"{shown} {problem}")

    def table_name(table: exp.Table) -> str:
        if table.catalog:
            fail(f"names {table.sql()}, outside the CSV source")
        return f"{table.db or directory}.{table.name}"

    def column_name(identifier: exp.Expression) -> str:
        if identifier.name not in columns:
            fail(f"declares {name}.{identifier.name}, which is not in the CSV file")
        return identifier.name

    def foreign_key(sources: list[exp.Expression], reference: exp.Reference) -> ForeignKey:
        target = reference.this
        if not isinstance(target, exp.Schema):
            fail(f"a foreign key of {name} must name the column it references")
        if len(sources) != 1 or len(target.expressions) != 1:
            fail(f"a foreign key of {name} must link one column to one column")
        referenced_name = table_name(target.this)
        referenced = tables.get(referenced_name)
        if referenced is None:
            fail(f"a foreign key of {name} references {referenced_name}, with no CSV file")
        referenced_column = target.expressions[0].name
        if referenced_column not in {column.name for column in referenced.columns}:
            fail(f"{referenced_name} has no column {referenced_column}")
        return ForeignKey(
            column=column_name(sources[0]),
            references_table=referenced_name,
            references_column=referenced_column,
        )

    name = table_name(statement.this)
    if not name.startswith(f"{directory}."):
        fail(f"declares {name}, outside the {directory} schema")
    table = tables.get(name)
    if table is None:
        fail(f"declares {name}, which has no CSV file")
    columns = {column.name for column in table.columns}

    primary_keys: list[tuple[str, ...]] = []
    foreign_keys: list[ForeignKey] = []
    required: set[str] = set()
    for definition in statement.expressions:
        if isinstance(definition, exp.ColumnDef):
            column = column_name(definition.this)
            for constraint in definition.constraints:
                kind = constraint.args.get("kind")
                if isinstance(kind, exp.NotNullColumnConstraint) and not kind.args.get(
                    "allow_null"
                ):
                    required.add(column)
                elif isinstance(kind, exp.PrimaryKeyColumnConstraint):
                    primary_keys.append((column,))
                elif isinstance(kind, exp.Reference):
                    foreign_keys.append(foreign_key([definition.this], kind))
            continue
        named = definition.expressions if isinstance(definition, exp.Constraint) else []
        for constraint in named or [definition]:
            if isinstance(constraint, exp.PrimaryKey):
                primary_keys.append(tuple(column_name(c) for c in constraint.expressions))
            elif isinstance(constraint, exp.ForeignKey):
                foreign_keys.append(
                    foreign_key(constraint.expressions, constraint.args["reference"])
                )
    if len(primary_keys) > 1:
        fail(f"declares two primary keys for {name}")
    primary_key = primary_keys[0] if primary_keys else ()
    required.update(primary_key)
    return table.model_copy(
        update={
            "columns": tuple(
                column.model_copy(update={"nullable": False}) if column.name in required else column
                for column in table.columns
            ),
            "primary_key": primary_key,
            "foreign_keys": tuple(foreign_keys),
        }
    )


def _check(connection: duckdb.DuckDBPyConnection, table: Table) -> None:
    """Every name in these queries comes from the loaded tables and is quoted."""
    target = qualified(table.name)
    required = [column.name for column in table.columns if not column.nullable]
    if required:
        counts = ", ".join(f"count(*) - count({quoted(column)})" for column in required)
        empty = _row(connection, f"SELECT {counts} FROM {target}")  # noqa: S608
        for column, count in zip(required, empty, strict=True):
            if count:
                _mismatch(f"{table.name}.{column} is declared NOT NULL but has empty values")
    if table.primary_key:
        key = ", ".join(quoted(column) for column in table.primary_key)
        duplicates = (
            f"SELECT count(*) FROM (SELECT 1 FROM {target} GROUP BY {key} HAVING count(*) > 1)"  # noqa: S608
        )
        if _row(connection, duplicates)[0]:
            _mismatch(f"the primary key of {table.name} has duplicate values")
    for foreign_key in table.foreign_keys:
        source = f"{table.name}.{foreign_key.column}"
        referenced = f"{foreign_key.references_table}.{foreign_key.references_column}"
        column = quoted(foreign_key.column)
        orphans = (
            f"SELECT count(*) FROM {target} AS t WHERE t.{column} IS NOT NULL AND NOT EXISTS"  # noqa: S608
            f" (SELECT 1 FROM {qualified(foreign_key.references_table)} AS r"
            f" WHERE r.{quoted(foreign_key.references_column)} = t.{column})"
        )
        try:
            missing = _row(connection, orphans)[0]
        except duckdb.Error:
            _mismatch(f"{source} cannot be compared with {referenced}: their types differ")
        if missing:
            _mismatch(f"{source} has values missing from {referenced}")


def _row(connection: duckdb.DuckDBPyConnection, sql: str) -> tuple[int, ...]:
    row = connection.execute(sql).fetchone()
    return tuple(row) if row else ()


def _mismatch(problem: str) -> NoReturn:
    raise ConnectorError(f"The data does not match the schema file: {problem}")
