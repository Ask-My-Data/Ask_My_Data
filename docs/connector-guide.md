# Connector guide

How to add a new data source (for example MySQL) to AskMyData. Read
[connectors.md](connectors.md) first: it shows how the existing connectors, PostgreSQL,
CSV/DuckDB and SQLite, behave. This guide says what a new one must do.

A connector is the only way agents reach data. Everything the model sees from a source, and every
protection around its queries, goes through it. Treat a new connector as security code.

## Checklist

| # | Step | Where |
|---|---|---|
| 1 | Implement the `Connector` interface | `src/askmydata/connectors/<name>.py` |
| 2 | Name tables `schema.table` and return the schema with keys | `schema()` |
| 3 | Validate every query, then run exactly that string | `execute()` |
| 4 | Make the source read-only at the database level | `open()` |
| 5 | Apply `ConnectorLimits`: rows, result size, time, memory | `open()`, `execute()` |
| 6 | Build results with `ResultCollector`, convert values, clean errors | `connectors/values.py` |
| 7 | Close cleanly, even with running queries | `aclose()` |
| 8 | Register the connector | `connectors/registry.py` |
| 9 | Write the tests | `tests/connectors/` |
| 10 | Document it | `docs/connectors.md` |

## 1. The interface

The interface is `Connector` in `src/askmydata/connectors/base.py`. It is a `Protocol`: a class
only needs these members, without inheriting anything.

```python
class Connector(Protocol):
    @property
    def capabilities(self) -> Capabilities: ...
    async def schema(self) -> Schema: ...
    async def execute(self, sql: str) -> QueryResult: ...
    async def aclose(self) -> None: ...
```

| Member | Returns | Notes |
|---|---|---|
| `capabilities` | `Capabilities.of(DIALECT, limits)`: `dialect`, `supports_joins`, and `max_rows`, `max_result_chars` and `query_timeout` taken from the limits | `dialect` is a sqlglot dialect name (`postgres`, `duckdb`, `sqlite`, `mysql`). The model reads it to write SQL the source accepts. |
| `schema()` | `Schema` of `Table`s with `Column`s, `primary_key` and `foreign_keys` | Read once when the source opens, then returned from memory. |
| `execute(sql)` | `QueryResult(columns, rows, truncated)` | Every row has one value per column. |
| `aclose()` | nothing | Releases connections and temporary files. |

All the records are pydantic models that reject unknown fields and invalid values. Every method
raises `ConnectorError` when the source fails, never a driver exception.

Create the source with an async `open()` class method that takes the limits (see `CsvConnector.open`
and `PostgresConnector.open`):

```python
connector = await CsvConnector.open(root, limits=ConnectorLimits(query_timeout=10, max_rows=200))
```

It loads or connects, reads the schema, and returns the connector. Blocking drivers must run in a
thread (`asyncio.to_thread`), as the harness is async.

## 2. Table names and schema

- Name tables `schema.table` in lowercase, as in `data/<dataset>/schema.sql`. If the engine has no
  schemas (SQLite), choose a schema name for the source and keep it consistent between `schema()`
  and the allowed tables.
- Return primary and foreign keys when the engine has them. If it does not (CSV), leave them
  empty. Do not invent them.
- Include only tables the application account can read, and leave out system tables.

The same question must work on every source, so the table and column names must match the other
connectors for the same dataset. The F07 acceptance test compares them
(`tests/acceptance/test_f07_same_question.py`).

## 3. Validate, then run the same string

Call `validate_query` before anything reaches the database:

```python
validate_query(sql, DIALECT, self._tables)
```

`self._tables` are the table names from `schema()`. The function raises `SQLValidationError` for a
query that is not a single read of an allowed table (see [sql-validation.md](sql-validation.md)).
Let it propagate: the model reads the message and rewrites the query.

Then run **the exact string that was validated**, as a single statement. Do not rewrite, add a
`LIMIT` by editing the text, or split it.

A new dialect needs a check of the validator: its deny list covers known dangerous functions, so
dialect-specific commands (`PRAGMA`, `ATTACH`, `LOAD_EXTENSION`, `pg_read_file`, …) must be
refused. Add tests for them in `tests/sql/`.

## 4. Security requirements

SQL written by the model is untrusted. Validation is not enough on its own: each protection below
must work even if validation misses a query.

| Requirement | Example |
|---|---|
| The account or connection cannot write, change the schema or run server commands | PostgreSQL: read-only account (#34). SQLite: open with `mode=ro`. |
| Each query runs in read-only mode that the query cannot turn off | PostgreSQL: `BEGIN READ ONLY`, always rolled back |
| The connection cannot read files, load extensions or reach the network | DuckDB: `connect_read_only` with no readable file (`restricted_duckdb.py`) |
| A query cannot see state left by an earlier query | Run each query on a new cursor, or reset the session (`DISCARD ALL`) |
| Rows leave the database in small batches and stop at the limits | `ResultCollector`: batches of 25 rows (`next_batch_size()`), stopped at `max_rows` or `max_result_chars`. Use a server-side cursor or `fetchmany`. |
| A query has a time limit, and the query itself is stopped | `asyncio.timeout(limits.query_timeout)`, then stop the query in the database and raise `timed_out(seconds)`. PostgreSQL also sets `statement_timeout` in each transaction. |
| A cancelled `execute()` stops the query on the server | Cancelling must not leave the query running in the background |
| Memory is bounded | DuckDB: `duckdb_memory_mb` and `duckdb_threads`, set before the configuration is locked |
| Secrets stay out of errors, traces and prompts | See below |

Secrets and paths:

- Never put passwords, hosts, ports, users or absolute paths in a `ConnectorError`. Its message
  goes to the model and into traces. Replace them (`Cannot reach the PostgreSQL source`,
  `<path>`).
- Read credentials from the environment variables or the connection settings, never from a file of
  the repository, the question or the data. Secrets are masked in logs and traces by
  `askmydata.redaction`, but that is a safety net: the model and the tools must never see them.
- Treat column and table names from a user file as untrusted text. Refuse control characters.

## 5. Limits and results

Both connectors take one `ConnectorLimits` (`connectors/base.py`, `DEFAULT_LIMITS` by default):

| Limit | Default | Meaning |
|---|---|---|
| `max_rows` | 1000 | Rows kept in a result |
| `max_result_chars` | 64 000 | Size of the result as the model receives it (JSON, non-ASCII escaped) |
| `query_timeout` | 30 s | A longer query is stopped in the database |
| `connect_timeout` | 10 s | Opening a connection, or waiting for a free one |
| `pool_size` | 4 | PostgreSQL connections |
| `duckdb_memory_mb`, `duckdb_threads` | 512, 2 | DuckDB |

Build the result with `ResultCollector(columns, limits)` from `connectors/values.py`:

```python
collector = ResultCollector(columns, self._limits)
while (size := collector.next_batch_size()) > 0:
    rows = cursor.fetchmany(size)
    if not rows:
        break
    collector.add(rows)
return collector.result()
```

It converts the values, stops at `max_rows` or `max_result_chars`, and sets `truncated` when rows
were cut. The model must never take a cut result for a complete one. A single row, or the column
names alone, longer than `max_result_chars` raise `ConnectorError`.

`to_json_value` (used by the collector) converts what drivers return: NaN and infinity become `None`, dates become ISO
strings, decimals stay exact, bytes become hexadecimal, and unknown types become text. If your
driver returns a type that cannot be converted, the function raises `ConnectorError`.

## 6. Closing

`aclose()` must stop running queries, close the connection or pool and delete temporary files.
After it, `execute()` fails with a `ConnectorError` instead of starting a query. A source that is
garbage collected without being closed should still clean up (`weakref.finalize`, as in
`CsvConnector`).

## 7. Registration

A connector is passed to the agents as an object: they never import the class. Export the
class from `src/askmydata/connectors/__init__.py` and add it to `__all__`.

Then register it, so sources of its type can be described in the configuration file
([connectors.md](connectors.md#configuration)):

```python
class MySourceConfig(SourceConfig):
    type: Literal["mysource"]
    path: Path


async def _open_mysource(config: MySourceConfig, limits: ConnectorLimits) -> Connector:
    return await MySourceConnector.open(config.path, limits)


register_connector("mysource", MySourceConfig, _open_mysource)
```

The built-in types are registered at the end of `connectors/registry.py`. A new connector never
requires a change in the supervisor or agent code: `SqliteConnector` (#30) is the example, and
`tests/connectors/test_registry.py` runs Discovery on it unchanged.

## 8. Tests

Put the tests in `tests/connectors/test_<name>.py`. Use the existing ones as models:
`test_csv_files.py` and `test_postgres.py`.

| Test | Checks |
|---|---|
| Interface | The class satisfies `Connector` (see `FakeConnector` in `test_interface.py`) |
| Table names | `schema()` returns the same qualified names as `dataset_tables` (fixture in `tests/conftest.py`) |
| Query result | Plain JSON values, correct columns, rows match the CSV files |
| Row and size limits | A query larger than `max_rows` or `max_result_chars` is cut and `truncated` is true; a single row over the size limit raises `ConnectorError` |
| Timeout | A query over `query_timeout` is stopped in the database and raises `ConnectorError` |
| Validation | A refused query raises `SQLValidationError` and never reaches the database |
| Write attempts | `INSERT`, `DROP`, `ATTACH` and similar fail even when validation is bypassed in the test |
| Files and server | Reading files and running commands fails |
| Errors | `ConnectorError` messages contain no path, host, user or password |
| Cancel and close | Cancelling stops the query, closing stops running queries, and a closed source refuses queries |
| Parallel use | Several queries at once return correct results |
| Same question | Add the source to `tests/acceptance/test_f07_same_question.py`: the same question returns the same rows and table and column names as the CSV files |
| Time zone | Queries run in UTC whatever the host's zone (`docs/connectors.md`) |

If the tests need a running server, mark them `postgres`-style with their own marker, declare it in
`pyproject.toml`, and make sure that CI fails instead of skipping them when the service is
missing (see `tests/conftest.py`).

The CI runs `ruff`, `mypy` (strict) and `pytest` on every pull request. Keep types strict:
`uv run mypy` must pass.

## 9. Documentation

Add a section to [connectors.md](connectors.md) for the new source: how to open it, what the tables
are, and a table of its behaviours and limits, like the PostgreSQL and CSV sections. Say what is
not done yet.

## Worked example: SQLite

The smallest valid connector is the fake one in `tests/connectors/test_interface.py`: it keeps one
schema in memory and answers one query. `SqliteConnector` (`connectors/sqlite.py`,
`connectors/sqlite_schema.py`) is a complete one, small enough to copy: read-only file, schema
with keys, validation, an authorizer behind it, value and time limits, cancellation, errors
without paths. Its tests (`tests/connectors/test_sqlite.py`) cover every row of the table in §8,
and `tests/connectors/test_registry.py` shows the registration.

## Review checklist

A reviewer of a new connector checks that:

- [ ] `validate_query` is called, and the same string is executed
- [ ] the database blocks writes, files and extensions on its own
- [ ] rows are cut at `max_rows` and `max_result_chars` through `ResultCollector`, and `truncated` is set
- [ ] `query_timeout` stops the query in the database
- [ ] memory is bounded (and what is not covered is documented, see "What the limits do not cover" in `connectors.md`)
- [ ] errors contain no secret or path
- [ ] cancelling and closing work, and a closed source refuses queries
- [ ] table names match `dataset_tables`
- [ ] no change in `agents/` or the supervisor
- [ ] `docs/connectors.md` is updated
