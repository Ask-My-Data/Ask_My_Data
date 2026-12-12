# ADR 0008: Connectors and layered read-only access

- **Status:** Proposed
- **Date:** 2026-12-07
- **Issue:** #4 (connectors #27–#31, security #33–#38)

## Context

Users query PostgreSQL databases and CSV files. The SQL is written by a model, so it must be
treated as untrusted: the user can mislead the model, and so can instructions hidden in the data
it reads. A wrong or hostile query must not change data, read files, or expose credentials. The
same question should work on both source types.

## Decision

1. **One `Connector` interface** (`capabilities`, `schema()`, `execute(sql)`, `aclose()`). Agents
   reach data only through it, and tables are named `schema.table` on every source.
2. **PostgreSQL through psycopg** with a connection pool. The application connects with a
   dedicated read-only account. Each query runs in its own read-only transaction that is always
   rolled back, because that account could otherwise turn read-only mode off for its session.
3. **CSV files through DuckDB.** The files are copied into a private temporary database, then it
   is reopened read-only with no readable file, so queries cannot read the CSV files or any
   other file.
4. **Every query is parsed before execution** with sqlglot (`validate_query`). Only a single
   read query over allowed tables is accepted, and the decision depends on what the query does,
   not where it comes from.
5. **The checks are independent.** The parser, the database account and the restricted DuckDB
   connection each block writes on their own. A flaw in the parser alone is not enough to modify
   data.
6. **Results are bounded and normalised.** A result keeps at most `max_rows` rows and
   `max_result_chars` characters, a query stops at `query_timeout`, and the result says when it
   was cut (`truncated`). NaN, infinity and dates are converted to JSON-safe values. Error
   messages never contain paths or connection settings, since they reach prompts and logs.
7. **Adding a source means implementing the interface**, with the same checks. The connector
   guide (#32) explains how.

## Consequences

- The two sources behave the same for agents, so Discovery and the SQL Analyst need no
  source-specific code.
- Defence in depth costs more code and more tests (the security suite of #38), and some valid
  queries are refused (for example DuckDB file functions, `SHOW`, `EXPLAIN`).
- Tools see PostgreSQL types as text when they have no JSON form, so a value may arrive as
  PostgreSQL writes it.
- CSV data is read once when the source opens. A file changed later is only seen after reopening.
- Both connectors apply the same `ConnectorLimits` (#36): rows, result size, query timeout, and
  DuckDB memory and threads. One huge value built by a single function (`range`, `repeat`,
  `string_agg`) is outside the database memory limits and is loaded before the size limit can
  refuse it. Only a memory limit on the backend container bounds it (#53).
- Each new dialect needs its own validation rules and tests.

## Alternatives considered

- **Reading CSV files with pandas or Polars:** no SQL, so the agents would need another query
  language and another safety model.
- **Importing CSV files into PostgreSQL:** one engine, but requires write rights and a
  persistent import for every user file, against the read-only principle.
- **Trusting the model, or relying on the prompt to refuse writes:** a prompt is not a security
  boundary.
- **Relying only on the database account:** blocks writes, but does not limit what is read, nor
  produce a clear error message for the model to correct itself.
- **An ORM or a query builder instead of raw SQL:** limits what the model can express, which
  defeats open analytical questions.
