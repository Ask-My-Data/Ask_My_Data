# SQL validation

Every query written by the model goes through `askmydata.sql.validate_query` before it reaches a
connector:

```python
validate_query(sql, dialect, allowed_tables)
```

`dialect` is a sqlglot dialect name (`postgres`, `duckdb`). `allowed_tables` lists the tables the
query may read. The function returns nothing when the query is accepted and raises
`SQLValidationError` otherwise.

The query is parsed into a syntax tree with sqlglot and judged on what it does, never on where it
comes from: the model may have been misled by the user or by instructions hidden in the data it
read. Text inside a string literal (`'DROP TABLE x'`) is harmless.

## Accepted

A single read query: `SELECT`, `UNION`, `INTERSECT` or `EXCEPT`, with or without `WITH`. A
trailing `;` is allowed.

## Refused

| Rule | Examples |
|---|---|
| Empty, unreadable, or longer than `MAX_QUERY_LENGTH` (20,000) characters | `SELECT FROM WHERE (` |
| More than one statement | `SELECT 1; DROP TABLE orders` |
| A statement that is not a read | `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `CREATE`, `DROP`, `ALTER`, `TRUNCATE`, `GRANT`, `COPY`, `SET`, `BEGIN`, `CALL`, `EXPLAIN`, `VALUES`, DuckDB `INSTALL`, `LOAD`, `ATTACH`, `PRAGMA`, `DESCRIBE`, `PIVOT` |
| A write inside a read query | `WITH d AS (DELETE ... RETURNING *) SELECT ...`, `SELECT ... INTO`, `FOR UPDATE`, `FOR SHARE` |
| A dangerous function | see below |
| A table that is not in `allowed_tables` | `information_schema.tables`, `pg_catalog.pg_shadow` |
| A three-part name | `other_db.ecommerce.orders` |
| A function or a file used as a table | `generate_series(1, 10)`, `LATERAL json_each(...)`, DuckDB `FROM '/etc/passwd'`, `FROM read_csv(...)` |
| A quoted name containing a dot | `"ecommerce.orders"` |

Dangerous functions are refused by family, in both dialects. PostgreSQL also reads `x.f` as
`f(x)`, so the same rules apply to every part after the first of a qualified column name
(`t.pg_read_file`, `('x'::text).ts_stat`):

| Family | Names |
|---|---|
| Server files, settings and locks | `pg_*`, `current_setting`, `set_config` |
| Row and index access outside the allowed tables | `currtid`, `currtid2`, `brin_*`, `gin_*` |
| Large objects and remote connections | `lo_*`, `dblink*` |
| A query given as text | `query*`, `*_to_xml*`, `ts_stat`, `ts_rewrite`, `json_execute*`, `json_serialize_plan` (plans the query and reveals settings) |
| Sequence writes | `nextval`, `setval` |
| The connection, the server and the accounts: results reach the model and the traces | `inet_*` (server and client address), `version`, `current_user`, `session_user`, `user`, `current_role`, `system_user`, `current_database`, `current_catalog`, `current_schema(s)`, `txid_*`, `to_reg*`, `acl*`, `makeaclitem`, `*_privilege`, `*_description`; casts to PostgreSQL object types (`::regrole`, `::regclass`). Unquoted, `user` and `current_role` are refused even where a column is expected, since they return the account name; DuckDB also reads `"user"` that way, so a real column is written `t."user"` |
| DuckDB files, extensions, metadata and secrets | `read_*`, `*_scan`, `parquet_*`, `iceberg_*`, `delta_*`, `load_*`, `glob`, `sniff_csv`, `duckdb_*`, `pragma_*`, `which_secret`, `getenv` |
| DuckDB settings, logs and checkpoints | `enable_*`, `disable_*`, `checkpoint`, `force_checkpoint`, `truncate_duckdb_logs`, `write_log` |

## Table names

Table names are compared after the dialect's case folding: in PostgreSQL, `ORDERS` is `orders` but
`"Orders"` is not. A name is compared as written in the query, `table` or `schema.table`, so
`allowed_tables` must use the form the model writes.

A CTE name is accepted only where the CTE is visible. In
`WITH secret AS (SELECT * FROM secret) SELECT * FROM secret`, the inner `secret` is the real table
and must be allowed.

## Errors

`SQLValidationError` says what was refused, for example `Table salaries is not allowed`. The model
must rewrite the query: running the same query again cannot succeed.

An unknown dialect raises `ValueError`: it is a programming error, not a refused query.

## Limits

- The function rules are a deny list: a dangerous function that is not listed passes. A new
  dialect or extension requires reviewing the list.
- A column whose name matches a forbidden function is refused when it is qualified (`t.read_at`).
- Queries nested deeper than about 40 levels of parentheses cannot be parsed and are refused.
- Casts to a type named after a table (`'secret'::regclass`, `NULL::secret`) reveal that the table
  exists and its columns, but not its rows.
- In DuckDB, `FROM 'orders'` reads a file named `orders` but looks like the table `orders`.

Validation is therefore not the only barrier. Connectors must:

- execute the exact string that was validated, as a single statement;
- connect with the read-only PostgreSQL account (the `PG*` variables of `backend`, see the README)
  and run each query in a read-only transaction, since the account can turn off its read-only
  default; use a DuckDB connection without file or network access (#35);
- enforce a timeout and a row limit (#36).

DuckDB connections are opened with `connect_read_only`
(`src/askmydata/connectors/restricted_duckdb.py`):

- the database file is opened read-only;
- queries can read the listed data files and no other file. Files are allowed one by one: allowing
  a directory would also let queries write files into it (`COPY ... TO`, `EXPORT DATABASE`).
  Symbolic links and missing files are refused when the connection is opened;
- spilling to disk is turned off (`temp_directory` is empty): otherwise DuckDB allows writing into
  `<database>.tmp/`. A query too large for memory fails instead (limits: #36);
- no network access, no extension install or load, and the settings are locked so a query cannot
  undo them, including memory and thread settings, which must be set before the lock (#36);
- temporary tables and views are still allowed in memory, and they last as long as the connection or
  cursor that created them.

`connect_writable` opens a database with the same restrictions but writable, to load data with
SQL written by the application, never by the model (CSV files, #29).

DuckDB shares one database object per file in a process: a second `connect_read_only` on the same
file fails while the first is open. Open one connection per source and run each query on a new
cursor (`connection.cursor()`), closed after use, so a temporary view cannot replace a table for
later queries.
