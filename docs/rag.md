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

## Business documentation

`read_business_docs(project_root)` (`src/askmydata/rag/business_docs.py`) reads the business
documents into clean, located text, and returns an `IngestionReport`: the documents, the files
that could not be read (`errors`) and what was removed from the text (`warnings`). Chunking,
indexing and search: [Business chunks](#business-chunks).

**Only `business-docs/<source>/<file>` is read.** The folder name is fixed in the code
(`BUSINESS_DOCS_DIR`) and only the project root is given, so `docs/` and `data/` can never be
read. `docs/evaluation/` lists the traps hidden in the documents: it must never reach the system
under test. A `business-docs` folder, source folder or file that is a symbolic link is refused, and
folders are never entered below `<source>/`. A file is opened once, without following links, then
checked on that open file: it must be a regular file with a single name (a hard link to
`docs/evaluation/` is refused), and at most 5 MB are read. The source folder name is the data
source name, as in `data/<source>`.

| Format | Sections | Title |
|---|---|---|
| Markdown (`.md`, UTF-8) | One per heading, located by the path of the headings above it: `HR KPI definitions > Indicators > Turnover rate`. Headings inside code blocks are text. | First `#` heading, else the file name |
| PDF (`.pdf`) | One per page: `page 2`. Read with `pdfminer.six`, at most 200 pages. | File name |

HTML comments (`<!-- ... -->`) are removed from Markdown: they are hidden when the document is
shown. Their number is reported as a warning.

**Text cleaning** (`text_cleaning.py`). Line ends become `\n`, then the text is normalised
(Unicode NFKC: full-width letters become ASCII, `m²` becomes `m2`, `½` becomes `1⁄2`). Then the
characters a reader cannot see are removed: format characters (zero-width, bidi controls, tags,
byte order mark), control characters other than newline and tab, private use characters, fillers
that render as blank (Hangul fillers, blank Braille pattern) and variation selectors, which can
encode hidden text. They can hide or reorder text for a reader while the model still reads it.
Their number is reported as a warning.

**Hidden PDF text.** A character drawn in an invisible render mode (`3 Tr`, `7 Tr`, used for OCR
layers), in a font smaller than 4 points, filled in white or nearly white (95 % or more), or
outside the page is invisible to a reader. It is removed from the text and reported per page (`page 1: 12
hidden characters removed`): a definition nobody can see must not reach the model.

**Errors, per file.** A file that cannot be read is reported with its path and the reason, and the
other files are still read: unsupported type, symbolic link, folder, named pipe or hard link,
larger than 5 MB, file that cannot be opened (the system reason only, never the full path), not
valid UTF-8, PDF that cannot be parsed or has more than 200 pages, document with no text (a scanned
PDF has none: there is no OCR), file outside `<source>/`, source folder or file name with
characters other than letters, digits, `_` and `-` (and `.` in file names). Files are read in
path order, so two runs give the same report. What is not detected:
[known limitations](known-limitations.md#business-documentation).

## Business chunks

`business_chunks(report.documents)` (`business_chunks.py`) cuts the sections read above into the
passages that are indexed and searched.

| Rule | Value | Why |
|---|---|---|
| One chunk per section | a heading section of Markdown, a page of PDF | sections are short (160 characters in the median, 1,350 at most in `business-docs/`), and a section is one definition |
| One chunk per row of a Markdown table | the header line, then the row | a glossary term gets its own definition: Discovery copies the passage as the definition, so a whole glossary would define every term with every other |
| Longest chunk | `MAX_CHUNK_CHARS` = 1,500 characters, cut at line ends (a longer line is cut) | about 400 tokens, under the 512 tokens e5 reads, with room for the location |
| Overlap | none | a chunk is a whole section, a row, or a part cut at a line end |

Each chunk keeps its provenance: `source` (the folder), `document` (the path, `hr/glossary.md`),
`location` (the section or page) and a `term`: the first cell of a table row, else the last
heading of the location (`Turnover rate`), else the document title for a PDF page. A table
row keeps the location of its section.

`index_business_docs(project_root, embedder, index_conninfo())` (`business_index.py`) reads
`business-docs/`, chunks it, and replaces **every** row of `rag.business_chunks` in one
transaction, with the same lock as the schema index: the table mirrors the folder, so a removed
document is no longer found. The vector is computed on `location` + text, so a definition is
found by its heading even when its text does not repeat it; keywords cover the term, the location
and the text. A document cut into more than `MAX_CHUNKS_PER_DOCUMENT` = 1,000 chunks is not
indexed and is reported as an error (the largest document of `business-docs/` gives 18 chunks): a
5 MB file of short table rows would hold the embedder for hours. It returns a
`BusinessIndexReport`: the number of chunks, and the `errors` and `warnings`, each also logged as a
warning, never dropped.

### Reindexing

`askmydata reindex [--root <project>]` runs `index_business_docs` with e5 and the indexing account,
after a document of `business-docs/` was added, edited or removed. Every document is chunked and
embedded again (the current documentation takes a few seconds), so an edited definition replaces
the old one and a removed document is no longer found. The report also lists the documents
`added`, `changed` and `removed`: the old passages (location, term, text) are read in the same
transaction, before they are deleted, then compared with the new ones per document, whatever their
order. Indexing waits at most `LOCK_TIMEOUT` = 30 s for a session that holds the table, then fails.

| Case | Index | Exit code |
|---|---|---|
| Documents read | replaced | 0 |
| A file not indexed (unreadable, too many chunks) | replaced without it: it is listed in `errors`, and in `removed` if it was indexed | 1 |
| `business-docs/` is not a folder of `--root` (run from another folder) | left as it is (`BusinessDocsMissingError`) | 2 |
| `RAG_PGUSER` / `RAG_PGPASSWORD` missing, `embeddings` group not installed, database error (not reachable, table held more than 30 s) | not touched | 2 |

A file that cannot be read any more loses its rows rather than keep its last version: the index
holds what can be read now, and an unreadable file may have been tampered with. An empty
`business-docs/` empties the index. Reindexing is an administrator command: the backend API never
receives the indexing account (see Accounts), so it cannot rewrite the index.

`search_business_docs(question, embedder, search_conninfo())` (`business_search.py`) is the same
hybrid search as for the schema (`hybrid_search.py`: vectors, keywords, rank fusion, same limits),
over the documents of every dataset. Each result is a `BusinessChunk` with its score and ranks.
Discovery offers it as the `search_business_docs` tool and turns the passages it keeps into
`definitions` (`docs/discovery.md`).

## Accounts

| Account | Variables | Rights |
|---|---|---|
| indexing | `RAG_PGUSER`, `RAG_PGPASSWORD` | owns the `rag` schema and creates `rag.schema_items` and `rag.business_chunks` on their first run; cannot read the dataset tables |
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
