# ADR 0006: PostgreSQL with pgvector as the vector store

- **Status:** Proposed
- **Date:** 2026-12-07
- **Issue:** #4 (RAG issues #39–#48)

## Context

The RAG layer retrieves the tables, columns, relations and business definitions that matter for a
question. It indexes only metadata and business documents, never table rows. The index needs
vector search for meaning (a question about "revenue" must find `order_items.unit_price`) and
keyword search for exact names (`customer_id`), combined with a ranking step (#41). Each item
must keep its provenance (source, table, column or document).

The demo stack already runs PostgreSQL, and the data sources already include PostgreSQL.

## Decision

1. **Store the index in PostgreSQL with the pgvector extension.** The Compose service uses the
   `pgvector/pgvector` image. One database engine holds vectors, text and metadata.
2. **Hybrid search in the same engine:** vector similarity from pgvector and keyword search from
   PostgreSQL full-text search, then one ranking step. Results are returned with scores.
3. **The index lives in its own schema (`rag`)**, with one account per role: the indexing
   account is the only writer, a search account only reads it, and the read-only account used
   by the connectors, so by the SQL the model writes, has no right on it. Neither RAG account
   can read the dataset tables (`docs/rag.md`, Accounts).
4. **Index only what the connectors describe and the business documentation folder contains.**
   `docs/` and `data/` are never indexed. `docs/evaluation/` holds the benchmark traps and must
   not reach the system under test (#44).
5. **Embeddings are created at indexing time**, and re-indexing is explicit after documents
   change (#46).
6. **Embeddings: `intfloat/multilingual-e5-base`** (768 dimensions) on the CPU, pinned to one
   commit in `rag/embeddings.py`, so French questions find English passages. **Ranking:
   reciprocal rank fusion** of the vector and keyword rankings (`1 / (60 + rank)`), which needs
   no comparable scores. Retrieval quality is measured on hand-written questions, never from the
   benchmark (`docs/rag.md`, Quality).

## Consequences

- No extra service to deploy, monitor or secure: the stack stays at two containers.
- A PostgreSQL outage takes down the index as well as the demo source. This is acceptable for a
  self-hosted tool.
- The index is only as good as its documents. Chunking and KPI metadata (#45) decide quality more
  than the store does.
- Changing the embedding model changes the vector size, so the index must be rebuilt.
- pgvector is slower than a dedicated engine on very large indexes. The indexed items are table
  and document descriptions, so the index stays small.
- Because the data source and the index share an engine in the demo, the separate schema and
  account in decision 3 are what keeps them apart. They must be covered by a test.

## Alternatives considered

- **Chroma, FAISS or Qdrant:** simple to start, but one more component, with its own storage and
  access rules, and no keyword search or SQL filtering in the same query.
- **DuckDB with its vector extension:** no new service, but the DuckDB instance we already have is
  deliberately locked down for CSV files ([ADR 0008](0008-connectors-and-layered-read-only-access.md)).
  Using it for the index would mix two roles.
- **A hosted vector service:** adds a third party that would receive the metadata, and a cost.
- **Keyword search only:** misses synonyms between the question and the column names.
