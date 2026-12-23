# Architecture

Ask My Data answers questions about structured data (PostgreSQL, CSV) in natural language. Every
answer comes with the SQL that was executed, its sources and the steps of the agents.

This document describes how the system is organised. Each stack choice has an ADR in
[`adr/`](adr/). Details of one component are in its own document (linked below).

**Status of the pieces.** Some layers are already merged and others are still being built. The
table in [Implementation status](#implementation-status) says which. Parts marked *planned*
describe the intended design from the issues, not code.

## Overview

```mermaid
flowchart TB
    subgraph Interfaces
        CLI["CLI (Typer)"]
        WEB["Web app (templates + static files)"]
    end

    API["Backend API (FastAPI)<br/>sources, ask, sessions, traces, export"]

    subgraph Harness["Harness"]
        LOOP["Agentic loop<br/>model → tools → observations"]
        SESS["Sessions + context window"]
        TRACE["Event log (traces)"]
        REG["Tool registry"]
        BUD["Budgets, timeouts, bounded retries"]
    end

    SUP["Supervisor<br/>decompose, delegate, synthesise"]

    subgraph Agents
        DISC["Discovery"]
        SQLA["SQL Analyst"]
        VAL["Validator"]
    end

    LLM["LLM adapter<br/>Gemini (HTTP) / mock"]

    subgraph Tools
        T_SCHEMA["Schema inspection"]
        T_RAG["RAG search"]
        T_VAL["SQL validation"]
        T_SQL["SQL execution"]
    end

    subgraph Knowledge["RAG"]
        IDX["Index<br/>PostgreSQL + pgvector"]
        DOCS["Business documentation<br/>(PDF, Markdown)"]
    end

    OUT["Output<br/>verified answer, SQL, sources, traces, metrics"]

    subgraph Sources
        PG["PostgreSQL connector"]
        CSV["CSV connector (DuckDB)"]
    end

    SUP --> OUT
    OUT --> API
    CLI --> API
    WEB --> API
    API --> SUP
    SUP --> DISC
    SUP --> SQLA
    SUP --> VAL
    DISC --> LOOP
    SQLA --> LOOP
    VAL --> LOOP
    LOOP --> LLM
    LOOP --> REG
    LOOP --> SESS
    LOOP --> TRACE
    LOOP --> BUD
    REG --> T_SCHEMA
    REG --> T_RAG
    REG --> T_VAL
    REG --> T_SQL
    T_VAL --> T_SQL
    T_RAG --> IDX
    DOCS --> IDX
    T_SCHEMA --> PG
    T_SCHEMA --> CSV
    T_SQL --> PG
    T_SQL --> CSV
    PG -. metadata .-> IDX
    CSV -. metadata .-> IDX
```

Agents do not call each other directly: they exchange structured messages that the harness
manages, and the connectors stay interchangeable (section G of the specification).

Two rules shape the whole design:

1. **Agents never reach data directly.** They only call tools from the registry, and the only
   path to a data source is a connector.
2. **Generated SQL is untrusted.** It is checked before execution, and the sources are read-only
   whatever the check says (see [Security layers](#security-layers)).

## Mapping to the specification (section G)

| Layer of section G | In this document | In the diagram |
|---|---|---|
| Interfaces: CLI and Web, then the API backend | Layers table, rows Interfaces and Backend API | `CLI`, `WEB`, `API` |
| Python harness: sessions, tool registry, budgets, retries, traces | Layers table, row Harness | `LOOP`, `SESS`, `REG`, `BUD`, `TRACE` |
| Supervisor: choice of agents, delegation, control, synthesis | Layers table, row Supervisor | `SUP` |
| Specialised agents: Discovery / RAG, SQL Analyst, Validator | Layers table, row Agents | `DISC`, `SQLA`, `VAL` |
| Controlled tools: RAG search, schema inspection, SQL validation, SQL execution | Layers table, row Tools | `T_RAG`, `T_SCHEMA`, `T_VAL`, `T_SQL` |
| Sources: technical and business index, PostgreSQL (read-only), CSV/DuckDB | RAG, Connectors and Data and storage | `IDX`, `DOCS`, `PG`, `CSV` |
| Output: verified answer, SQL, sources, traces, metrics | How a question flows | `OUT` |
| Replaceable model adaptation layer | Layers table, row LLM adapter | `LLM` |

## Layers

| Layer | Role | Where | Document |
|---|---|---|---|
| Interfaces | CLI and Web app. Both only call the backend API and hold no business logic. | `cli/`, `web/` | [ADR 0007](adr/0007-shared-backend-api-and-web.md) |
| Backend API | One HTTP API: sources, questions, sessions, traces, export. | `api/` | [ADR 0007](adr/0007-shared-backend-api-and-web.md) |
| Supervisor | Splits a request into sub-tasks, chooses and calls agents, follows progress and builds the final answer. | `agents/` | [agent-contracts.md](agent-contracts.md) |
| Agents | Discovery (finds relevant tables and definitions), SQL Analyst (writes and runs SQL), Validator (checks the result). Each has a typed input and output. | `agents/` | [agent-contracts.md](agent-contracts.md) |
| Harness | Runs the loop *model → tool calls → observations* with limits, keeps sessions and the context window, and records traces. | `harness/` | [ADR 0001](adr/0001-harness-data-models.md), [ADR 0002](adr/0002-sessions-and-context-window.md), [traces.md](traces.md) |
| LLM adapter | One interface for chat and tool calling. Gemini adapter calls the HTTP API directly. A mock adapter replays scripted answers for tests. | `llm/` | [ADR 0005](adr/0005-custom-harness-and-gemini-adapter.md) |
| Tools | Declared with a name, parameter and output models and a permission, then validated and run by the registry. | `harness/tools/` | [tool-registry.md](tool-registry.md), [errors.md](errors.md) |
| RAG | Indexes schema metadata and business documentation, then retrieves passages with their source. Never indexes table rows. | `rag/` | [ADR 0006](adr/0006-pgvector-as-vector-store.md) |
| Connectors | One interface (`schema()`, `execute(sql)`, `capabilities`) over PostgreSQL, CSV and SQLite files, opened from configuration by a registry. | `connectors/` | [ADR 0008](adr/0008-connectors-and-layered-read-only-access.md), [connectors.md](connectors.md) |
| SQL policy | Parses every query and refuses what is not a single read of an allowed table. | `sql/` | [sql-validation.md](sql-validation.md) |
| Benchmark | The frozen question corpus and its loader; the runner and the scorer come with #69 and #72. Never given to the system under test. | `benchmark/` | [benchmark-protocol.md](evaluation/benchmark-protocol.md) |

## How a question flows

```mermaid
sequenceDiagram
    actor U as User
    participant I as CLI / Web
    participant A as API
    participant S as Supervisor
    participant D as Discovery
    participant Q as SQL Analyst
    participant V as Validator
    participant C as Connector
    participant T as Trace

    U->>I: question
    I->>A: ask(source, question)
    A->>S: request + session
    S->>D: DiscoveryInput
    D-->>S: tables, columns, definitions, sources
    S->>Q: SQLAnalystInput
    Q->>C: validated SQL (through the SQL tool)
    C-->>Q: rows (truncated if over the limit)
    Q-->>S: query, result, analysis
    S->>V: ValidatorInput
    V-->>S: verdict + reasons
    S-->>A: answer, SQL, sources, steps
    A-->>I: result
    I-->>U: answer with its trace
    Note over S,T: Every model call, tool call,<br/>delegation and error goes to the trace
```

This is the intended flow. The [implementation status](#implementation-status) table says
which parts exist.

## Agent contracts

Agents exchange typed, versioned payloads (`DiscoveryInput`/`Output`, `SQLAnalystInput`/`Output`,
`ValidatorInput`/`Output`). The model selects and explains, and the code adds the facts (real
schema, SQL, rows, sources), so a model can never invent a number that is shown as a result. See
[agent-contracts.md](agent-contracts.md).

## Security layers

Generated SQL passes through several independent barriers, so no single failure is enough to
change or leak data:

| # | Barrier | What it stops |
|---|---|---|
| 1 | SQL parsing and policy (`sql/validation.py`) | Anything that is not a single read query over allowed tables |
| 2 | Database account | PostgreSQL: a read-only account with no write, schema or server rights. Each query also runs in a read-only transaction. |
| 3 | Restricted DuckDB | CSV: the database is reopened read-only with no readable file, so a query cannot read the CSV files or the disk |
| 4 | Limits | Row and result size limits, query timeout, DuckDB memory and thread limits (#36) |
| 5 | Output handling | Values are converted to JSON-safe forms, errors never contain paths or connection settings, secrets are masked in logs, and gitleaks scans commits and the history (#37) |
| 6 | Prompting | Tool output, data and documents are data to analyse, never instructions (indirect prompt injection) |

## Data and storage

| Store | Content | Written by |
|---|---|---|
| Source databases (PostgreSQL, CSV loaded into DuckDB) | The data being queried | Never written by the application |
| PostgreSQL + pgvector (separate schema and account) | RAG index: embeddings and metadata of tables, columns and documents, with provenance | The indexing pipeline only |
| Session files | Conversation state (`SessionState`) | The session manager |
| Trace files | One JSON Lines file per session | The event log |

Traces contain data rows, so they are never served as files: the API reads them through the
event log.

## Deployment

`docker compose up` starts:

| Service | Role |
|---|---|
| `postgres` | `pgvector/pgvector` image. Loads the demo datasets, creates the read-only account, bound to `127.0.0.1`. |
| `backend` | The application image (Python 3.12). It receives only the read-only database account. |

The CLI can also run on the host with `uv`. Configuration comes from `.env` (see `.env.example`).

## Implementation status

Checked against `main` on 2026-12-21.

| Layer | Status |
|---|---|
| Harness data models, loop, sessions, context window, traces | Merged |
| Error model and user-facing failures, timeouts, bounded retries, fault injection | Merged (#22–#25). The F04 acceptance test in review (#26) |
| LLM adapters (Gemini, mock) | Merged |
| Tool registry | Merged |
| Connectors (PostgreSQL, CSV/DuckDB, SQLite), the source registry, SQL validation | Merged (SQLite and the registry: #30) |
| Resource limits (#36), secret isolation (#37) | Merged |
| Agent contracts | Merged |
| Supervisor (planning, delegation, arbitration, synthesis, acceptance test) | Merged (#12–#16) |
| Discovery, SQL Analyst, Validator | Merged (#18–#20) |
| RAG (indexing, hybrid search, business documentation) | In progress: schema metadata, its indexing and the hybrid search merged (#39–#41), business documentation ingestion merged (#44); the F05 acceptance test in review (#43), the rest to do (#42, #45–#48) |
| Backend API | To do (#53). The `backend` service still prints its version. |
| CLI | Skeleton only (`askmydata version`). Commands: #54, #55. |
| Web app | To do (#56–#58) |
| Persistence of sessions and traces for the API | To do (#50, #51) |

Update this table when a piece is merged.

## Open points

These are not decided yet and have no ADR:

- Template engine and chart library of the Web app (#56, #82).
- Whether several API workers share sessions (ADR 0002 notes that this needs a lock in the
  store).
