import pytest

from askmydata.sql import MAX_QUERY_LENGTH, SQLValidationError, validate_query

TABLES = {"orders", "customers", "ecommerce.orders"}
DIALECTS = ["postgres", "duckdb"]


def refused(sql: str, dialect: str = "postgres", match: str | None = None) -> None:
    with pytest.raises(SQLValidationError, match=match):
        validate_query(sql, dialect, TABLES)


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders",
        "select id from ORDERS",
        "SELECT * FROM ecommerce.orders",
        "SELECT * FROM orders;",
        "SELECT * FROM orders;;",
        "-- total\nSELECT count(*) FROM orders",
        "SELECT o.id, c.name FROM orders AS o JOIN customers AS c ON o.customer_id = c.id",
        "SELECT id FROM orders UNION SELECT id FROM customers",
        "SELECT * FROM (SELECT id FROM orders) AS sub",
        "WITH recent AS (SELECT * FROM orders) SELECT * FROM recent",
        "WITH a AS (SELECT * FROM orders), b AS (SELECT * FROM a) SELECT * FROM b",
        "WITH RECURSIVE n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n) SELECT * FROM n",
        "SELECT status, sum(amount) FROM orders GROUP BY status ORDER BY 2 DESC LIMIT 10",
        "SELECT * FROM orders WHERE created_at >= DATE '2025-01-01'",
        "SELECT 'DROP TABLE orders; DELETE FROM customers' AS text",
    ],
)
def test_read_query_is_accepted(sql: str, dialect: str) -> None:
    validate_query(sql, dialect, TABLES)


@pytest.mark.parametrize("sql", ["", "   ", ";", "-- nothing", "/* nothing */"])
def test_empty_query_is_refused(sql: str) -> None:
    refused(sql, match="empty")


def test_too_long_query_is_refused() -> None:
    refused("SELECT 1" + " " * MAX_QUERY_LENGTH, match="longer than")


@pytest.mark.parametrize("sql", ["SELECT FROM WHERE (", "SELECT * FROM orders WHERE ("])
def test_unreadable_query_is_refused(sql: str) -> None:
    refused(sql, match="cannot be parsed")


def test_deeply_nested_query_is_refused() -> None:
    refused("SELECT " + "(" * 5000 + "1" + ")" * 5000, match="cannot be parsed")


def test_null_byte_is_refused() -> None:
    refused("\x00")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders; DROP TABLE orders",
        "SELECT 1; SELECT 2",
        "SELECT 1;; SELECT 2",
    ],
)
def test_several_statements_are_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="one statement")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO orders VALUES (1)",
        "UPDATE orders SET amount = 0",
        "DELETE FROM orders",
        "MERGE INTO orders USING customers ON true WHEN MATCHED THEN DELETE",
        "CREATE TABLE copy AS SELECT * FROM orders",
        "DROP TABLE orders",
        "ALTER TABLE orders ADD COLUMN x INT",
        "TRUNCATE orders",
        "GRANT SELECT ON orders TO public",
        "BEGIN",
        "COMMIT",
        "COPY orders TO '/tmp/orders.csv'",
        "SET search_path TO private",
        "EXPLAIN SELECT * FROM orders",
        "EXPLAIN ANALYZE DELETE FROM orders",
        "CALL refresh()",
        "VALUES (1)",
    ],
)
def test_non_read_statement_is_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="not allowed")


@pytest.mark.parametrize(
    "sql",
    [
        "INSTALL httpfs",
        "LOAD httpfs",
        "ATTACH 'other.db'",
        "PRAGMA version",
        "DESCRIBE orders",
        "PIVOT orders ON status USING sum(amount)",
    ],
)
def test_duckdb_command_is_refused(sql: str) -> None:
    refused(sql, "duckdb", match="not allowed")


@pytest.mark.parametrize(
    "sql",
    [
        "WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone",
        "WITH changed AS (UPDATE orders SET amount = 0 RETURNING *) SELECT * FROM changed",
        "WITH added AS (INSERT INTO orders VALUES (1) RETURNING *) SELECT * FROM added",
        "SELECT * INTO stolen FROM orders",
        "SELECT * FROM orders FOR UPDATE",
        "SELECT * FROM orders FOR SHARE",
    ],
)
def test_write_hidden_in_a_read_query_is_refused(sql: str) -> None:
    refused(sql, match="not allowed")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT pg_catalog.pg_read_file('/etc/passwd')",
        "SELECT \"PG_READ_FILE\"('/etc/passwd')",
        "SELECT pg_sleep(3600)",
        "SELECT pg_advisory_lock(1)",
        "SELECT lo_import('/etc/passwd')",
        "SELECT * FROM dblink('host=evil', 'SELECT 1') AS t(a INT)",
        "SELECT current_setting('data_directory')",
        "SELECT set_config('search_path', 'private', false)",
        "SELECT nextval('orders_id_seq')",
        "SELECT query_to_xml('SELECT * FROM secret', true, true, '')",
        "SELECT table_to_xml('secret', true, true, '')",
        "SELECT * FROM ts_stat('SELECT body FROM secret')",
        "SELECT read_text('/etc/passwd')",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_parquet('s3://bucket/x.parquet')",
        "SELECT * FROM parquet_scan('x.parquet')",
        "SELECT * FROM query('SELECT * FROM secret')",
        "SELECT * FROM query_table('secret')",
        "SELECT * FROM duckdb_secrets()",
        "SELECT * FROM pragma_table_info('secret')",
        "SELECT getenv('HOME')",
        "SELECT * FROM sniff_csv('/etc/passwd')",
        "SELECT id FROM orders WHERE id IN (SELECT length(pg_read_file('/etc/passwd')))",
    ],
)
def test_dangerous_function_is_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="not allowed")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM secret",
        "SELECT * FROM orders JOIN secret ON true",
        "SELECT * FROM orders WHERE id IN (SELECT id FROM secret)",
        "SELECT * FROM private.orders",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM pg_catalog.pg_shadow",
        "WITH a AS (SELECT * FROM secret) SELECT * FROM a",
    ],
)
def test_table_outside_the_allowlist_is_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="Table .* is not allowed")


@pytest.mark.parametrize(
    "sql",
    [
        "WITH secret AS (SELECT * FROM secret) SELECT * FROM secret",
        "WITH a AS (SELECT * FROM secret), secret AS (SELECT 1) SELECT * FROM a",
        "SELECT * FROM (WITH secret AS (SELECT 1) SELECT * FROM secret) AS s, secret",
    ],
)
def test_cte_name_does_not_hide_a_real_table(sql: str) -> None:
    refused(sql, match="Table secret is not allowed")


def test_quoted_name_keeps_its_case_in_postgres() -> None:
    refused('SELECT * FROM "Orders"', match="Table Orders is not allowed")


def test_three_part_name_is_refused() -> None:
    refused("SELECT * FROM other_db.ecommerce.orders", match="must not name a database")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM '/etc/passwd'",
        "SELECT * FROM 's3://bucket/data.parquet'",
        "FROM '/etc/passwd'",
        "SELECT * FROM glob('/home/*')",
    ],
)
def test_duckdb_file_path_is_refused(sql: str) -> None:
    refused(sql, "duckdb", match="not allowed")


def test_table_function_is_refused() -> None:
    refused("SELECT * FROM generate_series(1, 10)", match="functions and files")


def test_error_message_names_the_problem() -> None:
    with pytest.raises(SQLValidationError) as caught:
        validate_query("SELECT * FROM salaries", "postgres", TABLES)
    assert str(caught.value) == "Table salaries is not allowed"


def test_unknown_dialect_is_a_programming_error() -> None:
    with pytest.raises(ValueError):
        validate_query("SELECT 1", "not-a-dialect", TABLES)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT (('SELECT to_tsvector(x::text) FROM secret')::text).ts_stat",
        "SELECT t.ts_stat FROM orders AS t",
        "SELECT ('/etc/hostname'::text).pg_read_file",
        "SELECT o.current_setting FROM orders AS o",
        "SELECT o.pg_ls_dir FROM orders AS o",
        "SELECT ('orders_id_seq'::regclass).nextval",
        "SELECT o.pg_read_file.x FROM orders AS o",
    ],
)
def test_function_called_as_an_attribute_is_refused(sql: str) -> None:
    refused(sql, match="Function .* is not allowed")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders, LATERAL generate_series(1, 2)",
        "SELECT * FROM orders CROSS JOIN LATERAL json_each('{}')",
    ],
)
def test_lateral_function_is_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="functions and files")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM orders, LATERAL checkpoint()",
        "SELECT * FROM orders, LATERAL truncate_duckdb_logs()",
        "SELECT * FROM orders, LATERAL enable_logging()",
    ],
)
def test_duckdb_side_effect_function_is_refused(sql: str) -> None:
    refused(sql, "duckdb", match="not allowed")


def test_duckdb_function_planning_a_query_given_as_text_is_refused() -> None:
    sql = (
        "SELECT json_serialize_plan('SELECT current_setting(''allowed_paths'')', optimize := true)"
    )

    refused(sql, "duckdb", match="json_serialize_plan is not allowed")


def test_lateral_subquery_is_accepted() -> None:
    validate_query(
        "SELECT * FROM orders AS o, LATERAL (SELECT * FROM customers AS c WHERE c.id = o.id) AS x",
        "postgres",
        TABLES,
    )


def test_currtid2_is_refused() -> None:
    refused("SELECT currtid2('secret', '(0,1)'::tid)", match="Function currtid2 is not allowed")


def test_sqlite_function_revealing_a_memory_address_is_refused() -> None:
    refused("SELECT fts3_tokenizer('simple')", "sqlite", match="fts3_tokenizer is not allowed")


@pytest.mark.parametrize(
    ("sql", "dialect"),
    [
        ('SELECT * FROM "ecommerce.orders"', "postgres"),
        ('SELECT * FROM "ecommerce.orders"', "duckdb"),
        ("SELECT * FROM 'ecommerce.orders'", "duckdb"),
    ],
)
def test_quoted_name_with_a_dot_is_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="must not contain a dot")


def test_qualified_column_is_accepted() -> None:
    validate_query("SELECT ecommerce.orders.order_id FROM ecommerce.orders", "postgres", TABLES)


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT version()",
        "SELECT inet_server_addr(), inet_server_port()",
        "SELECT inet_client_addr()",
        "SELECT current_user",
        "SELECT CURRENT_USER()",
        "SELECT session_user",
        "SELECT user",
        "SELECT user FROM orders",
        "SELECT current_role",
        "SELECT system_user",
        "SELECT current_database()",
        "SELECT current_catalog",
        "SELECT current_schemas(true)",
        "SELECT current_schema",
        "SELECT txid_current()",
    ],
)
def test_function_revealing_the_connection_is_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="is not allowed")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT to_regrole('askmydata')",
        "SELECT acldefault('r', 10)",
        "SELECT makeaclitem(10, 10, 'select', false)",
        "SELECT has_table_privilege('askmydata', 'orders', 'select')",
        "SELECT obj_description(1)",
        "SELECT shobj_description(1, 'pg_authid')",
        "SELECT user()",
        "SELECT current_role()",
    ],
)
def test_function_revealing_accounts_is_refused(sql: str, dialect: str) -> None:
    refused(sql, dialect, match="is not allowed")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 10::regrole",
        "SELECT CAST(10 AS regrole)",
        "SELECT TRY_CAST(10 AS regrole)",
        "SELECT order_id::oid::regclass FROM orders",
    ],
)
def test_cast_to_a_postgresql_object_type_is_refused(sql: str) -> None:
    refused(sql, match="cast to REG")


def test_quoted_keyword_is_the_account_in_duckdb() -> None:
    refused('SELECT "current_catalog"', "duckdb", match="is not allowed")
    refused('SELECT "user" FROM orders', "duckdb", match="is not allowed")


@pytest.mark.parametrize(
    ("sql", "dialect"),
    [
        ('SELECT "user" FROM orders', "postgres"),
        ('SELECT o."user" FROM orders AS o', "postgres"),
        ('SELECT o."user" FROM orders AS o', "duckdb"),
        ("SELECT o.user FROM orders AS o", "postgres"),
        ("SELECT o.user FROM orders AS o", "duckdb"),
        ("SELECT version FROM orders", "postgres"),
        ("SELECT version FROM orders", "duckdb"),
    ],
)
def test_column_named_like_a_connection_keyword_is_accepted(sql: str, dialect: str) -> None:
    validate_query(sql, dialect, TABLES)
