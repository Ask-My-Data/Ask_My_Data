# Connector guide

How to add a new data source (for example SQLite or MySQL) to AskMyData. Read
[connectors.md](connectors.md) first: it shows how the two existing connectors, PostgreSQL and
CSV/DuckDB, behave. This guide says what a new one must do.

A connector is the only way agents reach data. Everything the model sees from a source, and every
protection around its queries, goes through it. Treat a new connector as security code.

## Checklist

| # | Step | Where |
|---|---|---|
| 1 | Implement the `Connector` interface | `src/askmydata/connectors/<name>.py` |
| 2 | Name tables `schema.table` and return the schema with keys | `schema()` |
| 3 | Validate every query, then run exactly that string | `execute()` |
| 4 | Make the source read-only at the database level | `open()` |
| 5 | Limit rows, time and memory | `execute()` |
| 6 | Convert values and clean errors | `connectors/values.py` |
| 7 | Close cleanly, even with running queries | `aclose()` |
| 8 | Register the connector | `connectors/__init__.py` |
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
| `capabilities` | `Capabilities(dialect, supports_joins, max_rows)` | `dialect` is a sqlglot dialect name (`postgres`, `duckdb`, `sqlite`, `mysql`). The model reads it to write SQL the source accepts. |
| `schema()` | `Schema` of `Table`s with `Column`s, `primary_key` and `foreign_keys` | Read once when the source opens, then returned from memory. |
| `execute(sql)` | `QueryResult(columns, rows, truncated)` | Every row has one value per column. |
| `aclose()` | nothing | Releases connections and temporary files. |

All the records are pydantic models that reject unknown fields and invalid values. Every method
raises `ConnectorError` when the source fails, never a driver exception.

Create the source with an async `open()` class method (see `CsvConnector.open` and
`PostgresConnector.open`). It loads or connects, reads the schema, and returns the connector. Blocking
drivers must run in a thread (`asyncio.to_thread`), as the harness is async.

## 2. Table names and schema

- Name tables `schema.table` in lowercase, as in `data/<dataset>/schema.sql`. If the engine has no
  schemas (SQLite), choose a schema name for the source and keep it consistent between `schema()`
  and the allowed tables.
- Return primary and foreign keys when the engine has them. If it does not (CSV), leave them
  empty. Do not invent them.
- Include only tables the application account can read, and leave out system tables.

The same question must work on every source, so the table and column names must match the other
connectors for the same dataset. The acceptance test compares them (#31).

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
| Only `max_rows + 1` rows leave the database | Server-side cursor or `fetchmany(max_rows + 1)` |
| A query has a time limit and can be cancelled | Cancelling `execute()` must stop the query on the server |
| Secrets stay out of errors, traces and prompts | See below |

Secrets and paths:

- Never put passwords, hosts, ports, users or absolute paths in a `ConnectorError`. Its message
  goes to the model and into traces. Replace them (`Cannot reach the PostgreSQL source`,
  `<path>`).
- Read credentials from the environment or the connection settings, never from the question or
  from data.
- Treat column and table names from a user file as untrusted text. Refuse control characters.

## 5. Limits and results

Build the result with `query_result(columns, rows, max_rows)` from `connectors/values.py`, after
fetching `max_rows + 1` rows. It converts the values and sets `truncated` when there were more
rows. The model must never take a cut result for a complete one.

`to_json_value` converts what drivers return: NaN and infinity become `None`, dates become ISO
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

> **Today there is no connector registry.** Sources are created by the code that opens them.
> The extensibility demo (#30) and the shared API (#53) are meant to choose a connector from
> configuration. When that registry exists, update this section with the call to make. A new
> connector must never require a change in the supervisor or agent code.

## 8. Tests

Put the tests in `tests/connectors/test_<name>.py`. Use the existing ones as models:
`test_csv_files.py` and `test_postgres.py`.

| Test | Checks |
|---|---|
| Interface | The class satisfies `Connector` (see `FakeConnector` in `test_interface.py`) |
| Table names | `schema()` returns the same qualified names as `dataset_tables` (fixture in `tests/conftest.py`) |
| Query result | Plain JSON values, correct columns, rows match the CSV files |
| Row limit | A query larger than `max_rows` is cut and `truncated` is true |
| Validation | A refused query raises `SQLValidationError` and never reaches the database |
| Write attempts | `INSERT`, `DROP`, `ATTACH` and similar fail even when validation is bypassed in the test |
| Files and server | Reading files and running commands fails |
| Errors | `ConnectorError` messages contain no path, host, user or password |
| Cancel and close | Cancelling stops the query, closing stops running queries, and a closed source refuses queries |
| Parallel use | Several queries at once return correct results |
| Same question | Both sources return equivalent results for a dataset question (#31) |

If the tests need a running server, mark them `postgres`-style with their own marker, declare it in
`pyproject.toml`, and make sure that CI fails instead of skipping them when the service is
missing (see `tests/conftest.py`).

The CI runs `ruff`, `mypy` (strict) and `pytest` on every pull request. Keep types strict:
`uv run mypy` must pass.

## 9. Documentation

Add a section to [connectors.md](connectors.md) for the new source: how to open it, what the tables
are, and a table of its behaviours and limits, like the PostgreSQL and CSV sections. Say what is
not done yet.

## Worked example: a minimal connector

The smallest valid connector is the fake one in `tests/connectors/test_interface.py`: it keeps one
schema in memory and answers one query. A real connector adds the steps above. In outline:

```python
class SqliteConnector:
    DIALECT = "sqlite"

    @classmethod
    async def open(cls, path: Path, max_rows: int = DEFAULT_MAX_ROWS) -> Self:
        # open with mode=ro, read the schema, return the connector
        ...

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(dialect=self.DIALECT, supports_joins=True, max_rows=self._max_rows)

    async def schema(self) -> Schema:
        return self._schema

    async def execute(self, sql: str) -> QueryResult:
        validate_query(sql, self.DIALECT, self._tables)
        columns, rows = await asyncio.to_thread(self._run, sql)  # fetchmany(max_rows + 1)
        return query_result(columns, rows, self._max_rows)

    async def aclose(self) -> None:
        # stop running queries, close the connection
        ...
```

## Review checklist

A reviewer of a new connector checks that:

- [ ] `validate_query` is called, and the same string is executed
- [ ] the database blocks writes, files and extensions on its own
- [ ] rows are cut at `max_rows` and `truncated` is set
- [ ] errors contain no secret or path
- [ ] cancelling and closing work, and a closed source refuses queries
- [ ] table names match `dataset_tables`
- [ ] no change in `agents/` or the supervisor
- [ ] `docs/connectors.md` is updated
