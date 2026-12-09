# Connectors

Agents reach data only through a `Connector` (`src/askmydata/connectors/base.py`): `capabilities`,
`schema()`, `execute(sql)` and `aclose()`. PostgreSQL and CSV files answer with the same records and
the same table names, so one question works on both sources.

## Common rules

- Tables are named `schema.table` (`ecommerce.orders`), as in `data/<dataset>/schema.sql`.
- `execute` first calls `validate_query` (`docs/sql-validation.md`), then runs that exact string
  as a single statement. A refused query raises `SQLValidationError`: the model must rewrite it.
- Values go through `to_json_value`: NaN and infinity become `null`, dates become ISO strings.
- A result keeps at most `capabilities.max_rows` rows. `truncated` is true when rows were cut, so
  the model never takes a partial result for a complete one.
- Any other failure raises `ConnectorError`. Its message is sent to the model and stored in
  traces: it never contains absolute paths or connection settings.

## PostgreSQL (`PostgresConnector`)

```python
connector = await PostgresConnector.open(max_rows=1000)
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
| Parallel agents | a pool of `pool_size` connections (4 by default); extra queries wait `timeout` seconds for a free one, then fail with a "retry later" message |
| A cancelled `execute()` (timeout, client gone) | psycopg cancels the query on the server and the caller gets `CancelledError`; `aclose()` closes the pool, so no query can start, then cancels the running ones |
| Connection errors contain host, port and user | replaced by `Cannot reach the PostgreSQL source`; a query error keeps only the server's primary message |
| `jsonb` nested deeper than the converter accepts, or a `RecursionError` while decoding it | `ConnectorError` |
| `NaN` and `Infinity` in `real`, `double precision` and `numeric` | become `null`; other `numeric` values stay exact (text when a float would lose precision) |
| `'infinity'::date` | the driver cannot convert it: the query fails with `date too large` |

No statement timeout is set yet (#36): a query runs until it ends or is cancelled.

## CSV files (`CsvConnector`)

```python
connector = await CsvConnector.open(Path("data"), max_rows=1000)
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
and a temporary view lasts only for its own query. Cancelling `execute()` (a timeout, a client that
disconnects) interrupts the query in DuckDB instead of letting it run in the background.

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

Memory, thread and time limits are not set yet (#36): a query can still use a lot of memory or
time, for example `SELECT range(1000000000)`.
