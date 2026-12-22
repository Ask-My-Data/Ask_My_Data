# Known limitations

Limits of the system that are known and accepted for now. Each one says where it comes from and
what would remove it. Keep this list up to date: add a limitation when you find or accept one,
and delete it (in the same pull request) when it is fixed.

**State of this list:** updated on 2026-12-16, from the documents and ADRs in `main` at that date.
Check the status of the linked issues before relying on a line.

## Product

| Limitation | Detail | Removed by |
|---|---|---|
| Only part of the system is built | The harness, error model, connectors, SQL validation and agent contracts exist, and so do the supervisor (planning, delegation, arbitration, synthesis), the three agents (Discovery, SQL Analyst, Validator), the technical RAG (schema metadata, indexing, hybrid search) and the ingestion of business documents. The rest of the business RAG (chunking, reindexing, citations), the backend API and the Web app are not merged. The CLI only has `version`. | #45–#48, #53–#58 |
| No authentication | The API is meant to listen on `127.0.0.1` only. Exposing it on a network needs authentication and a new decision (ADR 0007). | A new issue |
| One model provider | Only Gemini is implemented. Other providers are planned for the benchmark baselines only. | #70 |
| Questions and data leave the machine | Gemini is a hosted service: the question, the schema and the rows shown to the model are sent to it. Limits on rows shown to the model reduce this. | #19, #36 |
| Synthetic demo data | The datasets in `data/` are generated. Results on real data are not measured. | n/a |
| Read-only | The system never changes data. Writes are refused by design. | n/a |

## SQL validation

From [sql-validation.md](sql-validation.md).

| Limitation | Detail |
|---|---|
| Deny list of functions | A dangerous function that is not listed passes the validation. A new dialect or extension needs the list to be reviewed. The database account and connection are the other barriers. |
| Qualified columns named like a forbidden function | A column like `t.read_at` is refused when qualified. |
| Deep nesting | Queries nested deeper than about 40 levels of parentheses are refused. |
| Type casts leak existence | `'secret'::regclass` reveals that a table exists and its columns, not its rows. |
| DuckDB `FROM 'orders'` | It reads a file named `orders` but looks like the table. The restricted connection has no readable file, which stops it. |
| Some valid queries are refused | `EXPLAIN`, `SHOW`, `PIVOT`, `DESCRIBE`, table functions and file reads are not allowed. |

## Connectors

From [connectors.md](connectors.md).

| Limitation | Detail | Removed by |
|---|---|---|
| One huge value is not bounded by the database | A value built by one function (`range(100000000)`, `repeat('x', 2000000000)` in DuckDB, a `string_agg` of up to 1 GB in PostgreSQL) is outside the memory limits and is loaded by the driver before the size limit can refuse it. Only a memory limit on the backend container bounds it. | #53 (container limits) |
| DuckDB interruption is late | DuckDB checks for interruption between steps, so a query can stop well after `query_timeout`. | n/a |
| Reader account limits | The read-only account allows at most 20 connections and 1 GB of temporary files per connection. An existing database volume needs the `ALTER ROLE` commands of `connectors.md`. | n/a |
| CSV data is read once | A file changed after the source opens is seen only after reopening. | n/a |
| CSV keys come from `schema.sql` | CSV files have no keys of their own: they are read from the dataset's `schema.sql` (#39). Without that file, a CSV table has no keys. | n/a |
| Types with no JSON form | PostgreSQL `money`, `point`, `xml` arrive as text. | n/a |
| Infinite dates | `'infinity'::date` fails on PostgreSQL (`date too large`) and returns `9999-12-31` on DuckDB. | n/a |
| One DuckDB connection per file | DuckDB shares one database object per file in a process: a source is opened once. | n/a |
| SQLite memory is not capped | One SQLite value is capped at 10 MB, but sorts, joins and temporary data have no memory limit of their own. Only the backend container's memory limit bounds them. | #53 (container limits) |
| A SQLite file changed while open can give wrong results | The file is read immutable (no lock), like the CSV files read once: a query running while a program writes to it can read a mix of old and new pages. Change the file only while the source is closed. | n/a |
| One PostgreSQL source | A `postgres` source in the configuration uses the `PG*` variables, so all of them reach the same database. | A new issue if needed |
| Registry not used yet | The registry and its configuration file exist, but the API and the CLI do not use them yet. | #53 |

## Business documentation

From [rag.md](rag.md#business-documentation). The documents in `business-docs/` are written by the
team, so these are accepted for now.

| Limitation | Detail | Removed by |
|---|---|---|
| A crafted PDF can use a lot of memory or time | `pdfminer.six` has no limit on decompressed streams or on the work per page: a 5 MB file can expand to gigabytes, and the process can be stopped by the system. Only the file size and the page count are limited. | Parsing in a separate process with memory and time limits |
| Some hidden PDF text is kept | Text covered by a shape, cut by a clipping path, white on a coloured background, in a pattern or ICC colour, or outside the crop box but inside the media box is invisible to a reader but kept. | n/a |
| Hidden Markdown HTML other than comments is kept | `<div hidden>`, `<span style="display:none">` and similar HTML stay in the text. | n/a |
| No OCR | A scanned PDF has no text and is reported as an error. | n/a |
| PDF tables are not split by row | `pdfminer.six` reads a table column by column, so a PDF page stays one chunk: a definition taken from it is the whole page. Markdown tables are split by row. | Markdown versions of the PDF glossaries |
| French terms find English definitions by meaning only | The documents are in English and keywords are matched as written: a French question finds a definition only through the vectors, which miss some terms (`panier moyen` does not find `Average order value`). Discovery's prompt asks it to also search with the English terms. | Measured by the F06 acceptance test (#48) |

## Harness and sessions

From the ADRs [0001](adr/0001-harness-data-models.md) and
[0002](adr/0002-sessions-and-context-window.md), and from [agent-contracts.md](agent-contracts.md).

| Limitation | Detail |
|---|---|
| Stored data cannot change shape freely | Unknown fields are refused, so removing or renaming a field prevents older sessions and traces from loading unless they are migrated. |
| Nested values are mutable | `frozen` is shallow: nested dicts and lists can be modified in place. They must be treated as read-only. |
| Several processes on one session | Two processes sharing one session store are not protected against using the same session at once. Several API workers would need a lock in the store. |
| Token count is an estimate | The context window uses an estimate that can be wrong for non-Latin text and very short numbers. |
| Older results can be shortened | After shortening or dropping, the model no longer sees some earlier results. The full history is kept for later turns. |
| One huge tool output | A single very large tool output in the latest group cannot be shortened: limits on tool output (#36) keep it under the budget. |
| Traces contain data rows | A trace keeps what the model saw, including data rows. Traces are never served as files. |

## Accessibility

The Web app is not built. The target is WCAG 2.2 AA (F11). The residual non-conformities will be
listed in the accessibility statement (#64).

## Benchmark

| Limitation | Detail |
|---|---|
| Small corpus | 100 questions: one case is 1% of the score. |
| Baselines are not identical | Reference models run without the supervisor and validator. See the report (#75). |
| Model versions change | Results depend on the model version at the time of the run, which the report records. |
| Latency depends on the machine | Compare latency only between runs made in the same conditions. |
