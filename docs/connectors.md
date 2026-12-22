# Connectors

Agents reach data only through a `Connector` (`src/askmydata/connectors/base.py`): `capabilities`,
`schema()`, `execute(sql)` and `aclose()`. PostgreSQL, CSV files and SQLite files answer with the
same records and the same table names, so one question works on every source.

Sources are described in a configuration file and opened through the registry
([Configuration](#configuration)). To add a new kind of source, follow the
[connector guide](connector-guide.md).

## Common rules

- Tables are named `schema.table` (`ecommerce.orders`), as in `data/<dataset>/schema.sql`.
- `execute` first calls `validate_query` (`docs/sql-validation.md`), then runs that exact string
  as a single statement. A refused query raises `SQLValidationError`: the model must rewrite it.
- Values go through `to_json_value`: NaN and infinity become `null`, dates become ISO strings.
- Queries run in UTC, whatever the time zone of the host or the server, so `now()`,
  `current_date` and `timestamptz` values are the same on every source. PostgreSQL sets it in
  each transaction (`set_config('TimeZone', 'UTC', true)`, next to `statement_timeout`), DuckDB
  when the connection opens, before its settings are locked. SQLite has no time zone.
- The same question gives the same result on every source of a dataset:
  `tests/acceptance/test_f07_same_question.py` (#31) runs one question through the supervisor
  and the agents on the CSV files and on PostgreSQL, and compares the rows and the table and
  column names (not the types: `BIGINT` in DuckDB, `bigint` in PostgreSQL). The same question on
  an in-memory source, registered only for the test, shows that a new kind of source needs no
  change to the supervisor or the agents.
- Rows are fetched 25 at a time (`ResultCollector`), and fetching stops at `max_rows` or before
  the result passes `max_result_chars`: the rest is never loaded. `truncated` is true when rows
  were cut, so the model never takes a partial result for a complete one.
- The size is the column names and rows as JSON with non-ASCII characters escaped, the form the
  model receives: an accented letter counts 6 characters, an emoji 12. Column names count too:
  DuckDB `PIVOT` builds them from the data. Column names alone, or a single row, longer than
  `max_result_chars` raise `ConnectorError`: the model must aggregate or select fewer columns.
- A query running longer than `query_timeout` is stopped in the database, not only waited for,
  and raises `QueryTimeoutError` ("ran longer than N seconds").
- A source that cannot be reached, or a pool with no free connection in time, raises
  `SourceUnavailableError`: the only connector error a new attempt can fix as is.
- Any other failure raises `ConnectorError`, the base of both. Its message is sent to the model
  and stored in traces: it never contains absolute paths or connection settings. Codes and
  retry rules: [errors.md](errors.md).

## Limits

Both connectors take one `ConnectorLimits` (`src/askmydata/connectors/base.py`):

| Limit | Default | Applies to |
|---|---|---|
| `max_rows` | 1000 | both |
| `max_result_chars` | 64 000 | both. The model context is 32 000 tokens (`ContextLimits`), about 128 000 characters |
| `query_timeout` | 30 s | both |
| `connect_timeout` | 10 s | PostgreSQL: opening the pool, and waiting for a free connection |
| `pool_size` | 4 | PostgreSQL |
| `duckdb_memory_mb`, `duckdb_threads` | 512, 2 | DuckDB: the connection that loads the files and the one that queries them, set before the configuration is locked |

```python
limits = ConnectorLimits(query_timeout=10, max_rows=200)
connector = await PostgresConnector.open(limits=limits)
```

`connector.capabilities` gives the model what it must know to write a query the source accepts:
`dialect`, `supports_joins`, and the limits `max_rows`, `max_result_chars` and `query_timeout`
(`Capabilities.of(dialect, limits)`). `execute_timeout` is not shown to the model: it is the
longest one `execute` call can take before the connector stops it by itself
(`connect_timeout + query_timeout`, plus the 5 s server grace on PostgreSQL), so that a caller's
own timeout, such as the one of `run_sql`, can be longer ([errors.md](errors.md#timeouts)).

The PostgreSQL read-only account also has its own limits, set by
`docker/postgres/initdb/20-create-reader.sh` and checked by `check-roles.sh`: at most 20
connections (`CONNECTION LIMIT`) and 1 GB of temporary files per connection (`temp_file_limit`,
which only a superuser can change), so at most 20 GB on the server disk. An existing database gets
them with:

```sh
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v reader="$POSTGRES_READER_USER"' <<'SQL'
ALTER ROLE :"reader" CONNECTION LIMIT 20;
ALTER ROLE :"reader" SET temp_file_limit = '1GB';
SQL
```

### What the limits do not cover

One huge value built by a function, such as `range(100000000)` or `repeat('x', 2000000000)` in
DuckDB, or a `string_agg` of up to 1 GB in PostgreSQL, is outside the database memory limits and
is fully loaded by the driver before `max_result_chars` can refuse it; a batch of 25 large rows
is loaded before it is measured. DuckDB also checks for
interruption only between steps, so such a query can stop well after `query_timeout`. Only a
memory limit on the process (the container running the backend) bounds these cases.

## PostgreSQL (`PostgresConnector`)

```python
connector = await PostgresConnector.open()
```

With no connection string, it connects with the `PG*` variables (`PGHOST`, `PGPORT`, `PGDATABASE`,
`PGUSER`, `PGPASSWORD`): the read-only account, the only one `backend` receives (README, "Database
accounts"). On the host, `.env` builds them from the `POSTGRES_*` values: `uv run --env-file .env ...`.

The tables are those the account can read, outside the system schemas: the datasets. `schema()`
returns their columns with their PostgreSQL types, primary keys and foreign keys, read once when
the source opens.

| Behaviour | Handling |
|---|---|
| The account can turn off its read-only default for its session | each query runs in its own read-only transaction (`BEGIN READ ONLY`), always rolled back |
| A result much larger than `max_rows` | the query runs in a server-side cursor (`DECLARE ... CURSOR`): only `max_rows + 1` rows leave the server |
| Several statements in one string | refused by validation, and by the server: a cursor accepts one statement only |
| Types with no JSON form (`money`, `point`, `xml`, …) | results are read as text, so they arrive as PostgreSQL writes them (`$1.00`, `(1,2)`) |
| Session state left by a query (settings, advisory locks, cursors) | the pool runs `DISCARD ALL` before a connection is used again |
| Parallel agents | a pool of `pool_size` connections; extra queries wait `connect_timeout` seconds for a free one, then fail with a "retry later" message |
| A query over `query_timeout` | each transaction sets `statement_timeout` (`set_config(..., true)`, the transaction's own value): the account cannot rely on a role-level value it could change, and the pool's `DISCARD ALL` cannot remove it. Each fetch of the cursor is a statement with its own timeout: a query slow across many fetches is stopped by the limit on the whole call (next row) |
| A query cancelled because the source is closing | reported as "The PostgreSQL source is closed", not as a timeout |
| The server does not answer, or fetches keep the call running | the whole call stops `query_timeout` + 5 s after it started; psycopg then cancels the query, and closes the connection if the cancel fails within 5 s. The query keeps running on the server only until its `statement_timeout` |
| A cancelled `execute()` (client gone) | psycopg cancels the query on the server and the caller gets `CancelledError`; cancelled twice, it closes the connection. `aclose()` closes the pool, so no query can start, then cancels the running ones |
| Connection errors contain host, port and user | replaced by `Cannot reach the PostgreSQL source`; a query error keeps only the server's primary message |
| `jsonb` nested deeper than the converter accepts, or a `RecursionError` while decoding it | `ConnectorError` |
| `NaN` and `Infinity` in `real`, `double precision` and `numeric` | become `null`; other `numeric` values stay exact (text when a float would lose precision) |
| `'infinity'::date` | the driver cannot convert it: the query fails with `date too large` |

## CSV files (`CsvConnector`)

```python
connector = await CsvConnector.open(Path("data"))
```

Every `<root>/<schema>/<table>.csv` file becomes the table `schema.table`. Names must be lowercase
letters, digits and underscores, and `main`, `information_schema`, `pg_catalog`, `temp` and
`system` cannot be schema names. Symbolic links are refused.

Opening the source:

1. the files are copied into a DuckDB database in a private temporary directory, through a
   connection that can only read the listed files. Column names and types are inferred from the
   whole file; the first line is always the header;
2. that connection is closed, and the database is reopened with `connect_read_only` and no
   readable file: queries cannot read any file, not even the CSV files;
3. `aclose()` stops the running queries, closes the connection and deletes the copy. A source
   that is never closed deletes its copy when it is garbage collected or when the process exits
   normally.

Data is read once: a file changed afterwards is seen only after reopening the source.

Each query runs on a new cursor, closed afterwards, in a worker thread: queries can run in parallel
and a temporary view lasts only for its own query. Passing `query_timeout`, or cancelling
`execute()` (a client that disconnects), interrupts the query in DuckDB instead of letting it run
in the background. The interrupt is repeated until the query ends: when every worker thread is
busy, the query starts after the timeout, and a single interrupt sent before it starts does
nothing.

Column names come from user files: they are kept as written (duplicates become `a_1`, empty names
`column2`) and must be quoted in SQL when they are not plain names. Names containing control
characters (line breaks, NUL…) are refused, since they reach prompts and logs.

### Keys and required columns

A CSV file has no keys. They come from `<root>/<schema>/schema.sql` when it exists, the file
that also creates the PostgreSQL tables (`data/<dataset>/schema.sql`), so both sources return
the same primary keys, foreign keys and `NOT NULL` columns. Without it, a table has no keys and
every column can be empty.

- The file is parsed with sqlglot (PostgreSQL syntax), never run: only its `CREATE TABLE`
  statements are read, and `COPY` or any other statement is ignored. Column types stay those
  inferred by DuckDB, since queries run on DuckDB.
- Unquoted names are lowercase, as in PostgreSQL. Its tables must be in the schema of its
  directory; a foreign key can reference a table of another directory, must name the referenced
  column, and links one column to one column.
- A file larger than 1 MB, that cannot be parsed, is a symbolic link, or names a table or column
  with no CSV file raises `ConnectorError` when the source opens: a wrong schema would lead the
  model to wrong joins.
- The data is checked against the file when the source opens, as PostgreSQL does when it loads
  it: a declared `NOT NULL` column with empty values, a primary key with duplicates, or a
  foreign key value missing from the referenced column, or of a type that cannot be compared
  with it, raises `ConnectorError`. These checks are queries, not DuckDB constraints: DuckDB
  refuses foreign keys between schemas, and a primary key index is slower to build than a
  `GROUP BY`.

### DuckDB specifics

Validation (`docs/sql-validation.md`) refuses file reads, table functions, `SHOW`/`SUMMARIZE` and
system catalogs. Behind it:

| Behaviour | Handling |
|---|---|
| `FROM 'file.csv'` reads a file | no file is readable, even if validation misses it |
| A temporary view named like a table | lasts only for its query; qualified names cannot be shadowed |
| Quoted names are case-insensitive (`"Orders"` is `orders`) | same table, allowed |
| `NaN` and infinity in `DOUBLE` columns, lists, structs and maps | become `null` |
| Paths in DuckDB errors | replaced by `<path>` (a path containing a space is only cut at the space) |
| `'infinity'::DATE` | returned as `9999-12-31` by the driver |
| A query using a lot of memory for tables, joins, sorts or aggregates | `duckdb_memory_mb` stops it with an out-of-memory error; nothing spills to disk (`temp_directory` is empty) |

## SQLite files (`SqliteConnector`)

`SqliteConnector.open(path, limits)` reads one SQLite file. Its tables are named after the file:
`ecommerce.sqlite` gives `ecommerce.orders`. The file name and table names follow the CSV rule
(lowercase letters, digits, underscores; not `main`, `temp`...), and the file must be a regular
file, not a link. Code: `connectors/sqlite.py`, `connectors/sqlite_schema.py`.

- **Schema**: read once when the source opens. Types are the declared ones (`ANY` when none),
  `nullable` comes from `NOT NULL`, and primary and foreign keys from the file itself, in their
  declared order. A foreign key that names no column points to the primary key of its table.
  Column names, foreign key targets included, may not hold control characters: they reach the
  model.
- **Queries**: each one runs on its own connection, so queries run in parallel and stop one by
  one. The connection is an empty in-memory database that attaches the file read-only and
  immutable (`mode=ro&immutable=1`) under the schema name, then allows no other attached
  database. Immutable means SQLite takes no lock and writes no file next to the database, so a
  program writing to the file never blocks a query.
- **WAL mode**: a database in WAL mode is refused when the source opens, with a message to
  convert it (`PRAGMA journal_mode=DELETE`). SQLite would create `-wal` and `-shm` files next to
  it even read-only, and an immutable read ignores the data still in the `-wal` file. The mode is
  read from the file header (bytes 18 and 19).
- **Authorizer**: before the query runs, SQLite is told to allow only reads of tables, function
  calls and `WITH RECURSIVE`. Writes, temporary tables and views, `ATTACH`, `PRAGMA`, `VACUUM`
  and the internal `sqlite_` tables are refused by SQLite itself, even if validation missed them.
  Extensions are never enabled, so `load_extension` cannot run. `fts3_tokenizer` is refused
  too (by validation and by the authorizer): it returns a memory address.
- **Limits**: one value (string or blob, such as `randomblob(n)`) is capped at 10 MB
  (`MAX_VALUE_BYTES`). `query_timeout` and cancellation stop the query inside SQLite: a progress
  handler checks a stop flag every 1,000 steps, even for a query that starts late.
- **Errors**: paths in SQLite errors (`unable to open database: file:///...`) are replaced by
  `<path>`.

## Configuration

`connectors/registry.py` opens sources described by a TOML file, one table per source:

```toml
[sources.shop]
type = "sqlite"
path = "data/shop/ecommerce.sqlite"   # relative to this file

[sources.files]
type = "csv"
path = "data"

[sources.warehouse]
type = "postgres"                    # reached through the PG* variables
```

```python
sources = load_sources(Path("sources.toml"))
connector = await open_source(sources["shop"], limits)
```

- Each `type` has a configuration model that refuses unknown fields: a password written in the
  file is refused, and PostgreSQL only uses the `PG*` variables.
- An unreadable file, an unknown type or an invalid field raises `SourceConfigError`
  (`source_config`, [errors.md](errors.md)).
- A new kind of source is added with `register_connector(type, config_model, opener)`; the
  supervisor and the agents only see the `Connector` it opens.
