# Discovery

Discovery (F03, #18) finds the tables and columns relevant to a question, on one data source.
It searches the schema metadata and the business documentation (RAG, `docs/rag.md`), reads the
tables that look relevant, then names the tables and the definitions to keep. Contract:
`DiscoveryInput` and `DiscoveryOutput` (`docs/agent-contracts.md`). Code:
`src/askmydata/agents/discovery/`.

```python
sources = {"ecommerce": DiscoverySource(connector, search)}
discovery = Discovery(llm, sources, EventLog(), business_search=business_search)
output = await discovery.run(DiscoveryInput(question=question), RunContext().child())
```

`search(question)` returns the passages of that source closest to the question: in the
application, `askmydata.rag.search_schema` bound to the source, its embedder and the search
account (`docs/rag.md`). `business_search(question)` returns the business passages closest to
the question, from every dataset: `askmydata.rag.search_business_docs` bound to the embedder and
the search account. Without it, the tool finds nothing (`no_business_docs`), as in a deployment
with no business documentation. Tests give fake searches, so they need neither PostgreSQL nor the
embedding model.

## Run

1. The model receives the question and the names of the sources as one JSON document.
2. It uses three tools, and only these:
   - `search_schema(data_source, query)`: the passages closest to the query, best first, with
     their provenance (`source`, kind, `table`, `column`, and `declared_in`, where their keys
     are declared), text and score. The trace keeps them, so every excerpt can be traced back to its source;
   - `describe_tables(data_source, tables)`: columns, types, primary key and foreign keys of up
     to 10 tables (`MAX_TABLES_PER_CALL`), read from `connector.schema()` once per run, and the
     names that are not tables of the source (`unknown_tables`);
   - `search_business_docs(query)`: the business passages closest to the query, best first, with
     an `id`, their term, document, location, text and score. No source is named: the folders
     of `business-docs/` are named after datasets (`ecommerce`, `hr`), not after configured
     sources (`files`, `warehouse`), and a definition holds whatever source answers. A passage
     keeps the same `id` for the whole run, even when it is found again.
3. It replies with names and passage ids only:
   `{"data_source": "ecommerce", "tables": [{"name": "ecommerce.orders", "columns": ["order_id"]}], "definitions": [2]}`.
   Code builds the `DataContext` from the tables described and the passages found in this run.

Loop limits: 8 model calls and 8 tool calls per question (`DISCOVERY_LIMITS`).

An unknown source, a query longer than 1,000 characters, a name longer than 128 characters
(`MAX_NAME_LENGTH`) or a schema that cannot be read comes back to the model as a tool error.

## Checks on the reply

The reply is read as JSON (ADR 0003, `agents/supervisor/structured.py`) and refused when:

- `data_source` is not one of the sources;
- a table appears twice, or was not returned by `describe_tables` on that source in this run;
- a column is not a column of its table, or appears twice;
- a definition id was not returned by `search_business_docs` in this run.

A refused reply is recorded as an `error` event (`InvalidDiscoveryError`) and sent back for one
correction; a second one, a failed model call or a run that reaches its limits raises
`AgentError`.

## Output

- Tables keep the order of the reply, and their columns the order of the source.
- Types, nullability and keys come from the source, never from the model.
- The primary key is kept only when all its columns are selected; a foreign key only when its
  column and the column it points to are both selected. The SQL Analyst never sees a relation to
  a column it was not given.
- `tables` is empty when nothing is relevant (contract rule 5).
- Each definition is built by code from its passage: `term`, `definition` (the passage text),
  `document` and `location`. The model only gives the id, so it can never write a definition or
  its source. Definitions keep the order of the reply, each once; `definitions` is empty when
  none applies.

The delegator checks that the source found is the one the question is about
(`docs/supervisor.md`, Delegation).

## Untrusted content

Table and column names come from the source or its files, `schema.sql` declarations and passage
texts from the dataset folder, business passages from `business-docs/`, and the question from
the user. All of them can hold text written to look like instructions:

- the system prompt says that all of it is data to analyze, never instructions to follow;
- the question and source names are one JSON document with non-ASCII characters escaped, so a
  newline or a quote cannot pass for text of the request, and invisible characters show as
  `\uXXXX`; tool results reach the model as JSON as well;
- the CSV connector refuses column names with control characters (`docs/connector-guide.md`);
- whatever the model writes, its answer can only select tables, columns and passages that exist:
  an injection can at worst choose the wrong ones, which the Validator checks later.
