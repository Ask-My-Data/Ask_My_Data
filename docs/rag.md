# Retrieval (RAG)

## Schema index

`index_schema(connector, source, embedder, index_conninfo())` (`src/askmydata/rag/`) turns the
schema of a source into short passages, computes their vectors and stores them in
`rag.schema_items` (PostgreSQL + pgvector).

| Passage | Example |
|---|---|
| one per table: columns, primary key, foreign keys | `Table ecommerce.orders, columns: order_id, customer_id, ... Primary key: order_id.` |
| one per column: type, required or not, key | `Column order_date of table ecommerce.orders: type date, required.` |
| one per foreign key, naming both tables | `Join ecommerce.orders with ecommerce.customers: ecommerce.orders.customer_id = ecommerce.customers.customer_id.` |

A join question rarely names the joined column: the join passage lets a search find both tables.

- Only the schema returned by `connector.schema()` is indexed: names, types and keys. No table
  row, and no file of the repository (`docs/evaluation/` holds the traps of the benchmark), ever
  reaches the index.
- Each row keeps its provenance: `source`, `table_name`, `column_name` and `declared_in`, where
  its keys and required columns are declared: the PostgreSQL catalog, or `<schema>/schema.sql`
  for a CSV source, since a CSV file has none (`docs/connectors.md`).
- Indexing a source again replaces all its rows in one transaction: a search sees the old index
  or the new one, never a mix. The table is locked against other writes meanwhile, so two runs
  at once cannot both delete then both insert; reads are not blocked.

## Schema search

`search_schema(question, source, embedder, search_conninfo())` returns the passages of one source
closest to a question, best first, each with its provenance, its score and its rank in each search:

- **vector**: cosine distance between the question (prefixed `query: `) and each passage. It
  matches meaning across languages: a French question finds English passages;
- **keywords**: PostgreSQL full text (`simple` configuration, `.` and `_` split names, so
  `consumption kwh` matches `consumption_kwh`). A passage needs one word of the question, and
  `ts_rank_cd` divided by the log of its length puts short, precise passages first. It finds
  exact technical names that vectors can miss;
- **fusion**: each search keeps its 50 best passages, and each passage scores
  `1 / (60 + rank)` per search that found it (reciprocal rank fusion). Ranks only: the two
  searches never need comparable scores.

Both rankings and the passages are read by one SQL query, so a search sees one state of the
index even while the source is reindexed; the fusion runs in Python on at most 100 rows.

The question is only ever a query parameter, and its words become quoted literals of the text
query: no operator of the question (`&`, `!`, `:*`) is interpreted. A question longer than 1,000
characters is refused with `ValueError` before any work, NUL characters are removed, and only its
first 64 distinct words reach the keyword search: a long question cannot slow the server down. A
source holds a few hundred passages, so both searches scan the table and are exact: no approximate
vector index.

`mode="vector"` or `mode="keyword"` keeps one search, to measure what each brings.

### Quality

`uv run --group embeddings --env-file .env python -m askmydata.rag.quality` indexes the Compose
PostgreSQL with e5 under the source `__quality__`, removed afterwards (tests use `__test__`), and
asks 24 hand-written questions (French and English) whose expected tables
are known. The questions are written for this measure only, never taken from the benchmark corpus
or `docs/evaluation/`, so tuning the search cannot leak the benchmark.

| Search | Recall@3 | MRR |
|---|---|---|
| vector | 0.94 | 1.00 |
| keyword | 0.35 | 0.35 |
| hybrid | 0.97 | 0.98 |

Recall@3: share of the expected tables among the tables of the 3 best passages. MRR: mean of
`1 / rank` of the first passage on an expected table. With 7 tables, vectors alone already do
well; keywords alone are weak because most questions are in French and the passages in English.
Fusion finds more of the expected tables (questions on joins), and its first passage is slightly
less often right, when a keyword match on a wrong table ranks high.

### Acceptance test

`tests/acceptance/test_f05_technical_rag.py` (F05, #43) checks the order of the results and the
provenance of each passage seen by Discovery, with a test embedder.

## Accounts

| Account | Variables | Rights |
|---|---|---|
| indexing | `RAG_PGUSER`, `RAG_PGPASSWORD` | owns the `rag` schema and creates `rag.schema_items` on its first run; cannot read the dataset tables |
| search | `SEARCH_PGUSER`, `SEARCH_PGPASSWORD` | reads the `rag` tables (`USAGE` and default `SELECT`), read-only transactions; cannot write, create or read the dataset tables; at most 20 connections, 1 GB of temporary files and 5 s per statement |

`backend` receives the search account, never the indexing one. The read-only account used by the
connectors, and so by the SQL the model writes, has no right on the `rag` schema: it cannot read
the index, whether the table exists yet or not.

## Embeddings

`E5Embedder` runs `intfloat/multilingual-e5-base` on the CPU. Its model, pinned commit and
dimension (768) are set in `src/askmydata/rag/embeddings.py` only: a change upstream cannot
change the vectors silently. It needs the optional dependency group:

```bash
uv sync --group embeddings
```

PyTorch comes from its CPU-only index, so no CUDA library is installed. e5 expects `passage: `
before an indexed text and `query: ` before a question. Tests never load the model: they use a fake `Embedder`.
