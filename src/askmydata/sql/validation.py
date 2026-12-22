"""Static validation of a SQL query before it reaches a connector.

The query is parsed into a syntax tree and judged on what it does, never on where it comes from:
the model may have been misled by the user or by instructions hidden in the data it read.
Only a single read query over allowed tables passes. The read-only database role (#34) and the
restricted DuckDB connection (#35) remain the barriers for anything this check misses.
"""

from collections.abc import Collection
from typing import NoReturn

from sqlglot import exp, parse
from sqlglot.dialects.dialect import Dialect
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from askmydata.errors import AskMyDataError

MAX_QUERY_LENGTH = 20_000
NOT_A_TABLE = "Only tables can be read: functions and files are not allowed"

READ_QUERIES = (exp.Select, exp.SetOperation)

FORBIDDEN_NODES = (
    exp.DML,
    exp.DDL,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Command,
    exp.Into,
    exp.Lock,
    exp.Set,
    exp.Pragma,
    exp.Attach,
    exp.Detach,
    exp.Install,
    exp.Use,
    exp.Grant,
    exp.Revoke,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.LoadData,
    exp.Kill,
)

FORBIDDEN_FUNCTION_PREFIXES = (
    "pg_",
    "lo_",
    "inet_",
    "txid_",
    "to_reg",
    "acl",
    "dblink",
    "read_",
    "query",
    "duckdb_",
    "pragma_",
    "parquet_",
    "iceberg_",
    "delta_",
    "load_",
    "json_execute",
    "brin_",
    "gin_",
    "enable_",
    "disable_",
)
FORBIDDEN_FUNCTION_SUFFIXES = ("_scan", "_privilege", "_description")
FORBIDDEN_FUNCTION_PARTS = ("_to_xml",)
CONNECTION_KEYWORDS = frozenset(
    {
        "user",
        "current_user",
        "current_role",
        "session_user",
        "system_user",
        "current_catalog",
        "current_schema",
    }
)
FORBIDDEN_FUNCTIONS = frozenset(
    {
        "current_setting",
        "set_config",
        "nextval",
        "setval",
        "ts_stat",
        "ts_rewrite",
        "glob",
        "getenv",
        "sniff_csv",
        "which_secret",
        "currtid",
        "currtid2",
        "checkpoint",
        "force_checkpoint",
        "truncate_duckdb_logs",
        "write_log",
        "json_serialize_plan",
        "version",
        "current_version",
        "current_database",
        "current_schemas",
        "makeaclitem",
        "fts3_tokenizer",
    }
)


class SQLValidationError(AskMyDataError):
    """The query was refused. It must be rewritten: running it again cannot succeed."""

    code = "sql_refused"
    user_message = (
        "A generated query was refused: only one read-only query on the allowed tables can run."
    )


def validate_query(sql: str, dialect: str, allowed_tables: Collection[str]) -> None:
    """Raise `SQLValidationError` unless `sql` is a single read query over `allowed_tables`.

    Table names are compared as the database resolves them (unquoted names are case-folded),
    in the same form as the query: `table` or `schema.table`.
    """
    Dialect.get_or_raise(dialect)
    if len(sql) > MAX_QUERY_LENGTH:
        raise SQLValidationError(f"The query is longer than {MAX_QUERY_LENGTH} characters")
    try:
        _validate(sql, dialect, frozenset(allowed_tables))
    except SQLValidationError:
        raise
    except Exception as error:
        raise SQLValidationError("The query cannot be parsed") from error


def _validate(sql: str, dialect: str, allowed_tables: frozenset[str]) -> None:
    statements = [statement for statement in parse(sql, dialect=dialect) if statement is not None]
    if not statements:
        raise SQLValidationError("The query is empty")
    if len(statements) > 1:
        raise SQLValidationError("Only one statement is allowed")
    tree = normalize_identifiers(statements[0], dialect=dialect)
    if not isinstance(tree, READ_QUERIES):
        raise SQLValidationError(f"{tree.key.upper()} is not allowed: only a read query can run")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise SQLValidationError(f"{node.key.upper()} is not allowed in a read query")
        if isinstance(node, exp.Func):
            name = node.name if isinstance(node, exp.Anonymous) else node.sql_name()
            _check_function_name(name)
            _check_connection_keyword(name)
        if isinstance(node, exp.Column):
            if node.table:
                for part in node.parts[1:]:
                    _check_function_name(part.name)
            elif _reads_as_keyword(node.this, dialect):
                _check_connection_keyword(node.name)
        if isinstance(node, exp.ObjectIdentifier):
            raise SQLValidationError(f"A cast to {node.name.upper()} is not allowed")
        if isinstance(node, exp.Dot):
            _check_function_name(node.name)
        if isinstance(node, exp.Lateral) and not isinstance(node.this, exp.Subquery):
            raise SQLValidationError(NOT_A_TABLE)
        if isinstance(node, exp.Table):
            _check_table(node, allowed_tables)


def _check_function_name(name: str) -> None:
    """PostgreSQL also reads `x.f` as `f(x)`, so qualified column names are checked too."""
    name = name.lower()
    if (
        name in FORBIDDEN_FUNCTIONS
        or name.startswith(FORBIDDEN_FUNCTION_PREFIXES)
        or name.endswith(FORBIDDEN_FUNCTION_SUFFIXES)
        or any(part in name for part in FORBIDDEN_FUNCTION_PARTS)
    ):
        _refuse_function(name)


def _check_connection_keyword(name: str) -> None:
    if name.lower() in CONNECTION_KEYWORDS:
        _refuse_function(name.lower())


def _reads_as_keyword(identifier: exp.Expr, dialect: str) -> bool:
    """Unquoted, `user` is the connected account, not a column. DuckDB also reads `"user"` so
    when no column has that name: `t."user"` stays a column in both dialects.
    """
    return isinstance(identifier, exp.Identifier) and (not identifier.quoted or dialect == "duckdb")


def _refuse_function(name: str) -> NoReturn:
    raise SQLValidationError(f"Function {name} is not allowed")


def _check_table(table: exp.Table, allowed_tables: frozenset[str]) -> None:
    if not isinstance(table.this, exp.Identifier):
        raise SQLValidationError(NOT_A_TABLE)
    if "." in table.name or "." in table.db:
        raise SQLValidationError(
            f"Table {table.sql()} is not allowed: a name must not contain a dot"
        )
    if table.catalog:
        raise SQLValidationError(f"Table {table.sql()} must not name a database")
    if not table.db and _is_cte_reference(table):
        return
    name = f"{table.db}.{table.name}" if table.db else table.name
    if name not in allowed_tables:
        raise SQLValidationError(f"Table {name} is not allowed")


def _is_cte_reference(table: exp.Table) -> bool:
    """Whether `table` names a common table expression visible where it is used.

    A CTE sees only the CTEs declared before it, and itself when the WITH is recursive. Any other
    name reaches a real table, even if a CTE with the same name is declared later or elsewhere.
    """
    child: exp.Expr = table
    parent = table.parent
    while parent is not None:
        if isinstance(parent, exp.With):
            position = next(i for i, cte in enumerate(parent.expressions) if cte is child)
            end = position + 1 if parent.args.get("recursive") else position
            visible = parent.expressions[:end]
        else:
            with_ = parent.args.get("with_")
            visible = with_.expressions if with_ is not None and with_ is not child else []
        if any(cte.alias == table.name for cte in visible):
            return True
        child, parent = parent, parent.parent
    return False
