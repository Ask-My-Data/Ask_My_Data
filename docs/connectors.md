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
