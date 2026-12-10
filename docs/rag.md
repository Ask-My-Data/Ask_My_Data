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

## Accounts

The index is written with its own account (`RAG_PGUSER`, `RAG_PGPASSWORD`), which owns the `rag`
schema and cannot read the dataset tables. It creates `rag.schema_items` on its first run. The
read-only account used by the connectors, and so by the SQL the model writes, has no right on the
`rag` schema: it cannot read the index, whether the table exists yet or not.

## Embeddings

`E5Embedder` runs `intfloat/multilingual-e5-base` on the CPU. Its model, pinned commit and
dimension (768) are set in `src/askmydata/rag/embeddings.py` only: a change upstream cannot
change the vectors silently. It needs the optional dependency group:

```bash
uv sync --group embeddings
```

PyTorch comes from its CPU-only index, so no CUDA library is installed. e5 expects `passage: `
before an indexed text. Tests never load the model: they use a fake `Embedder`.
