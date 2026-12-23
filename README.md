# Ask My Data

[![CI](https://github.com/Ask-My-Data/Ask_My_Data/actions/workflows/ci.yml/badge.svg)](https://github.com/Ask-My-Data/Ask_My_Data/actions/workflows/ci.yml)

Multi-agent engine to query structured data (PostgreSQL, CSV) in natural language, with traceable answers: executed SQL, sources and agent steps.

## Requirements

- [uv](https://docs.astral.sh/uv/) (also installs Python 3.12 if needed)
- Git

## Installation

```bash
git clone git@github.com:Ask-My-Data/Ask_My_Data.git
cd Ask_My_Data
uv sync
uv run pre-commit install
uv run askmydata --help
```

## Running with Docker

Requires [Docker](https://docs.docker.com/get-docker/) with Compose.

```bash
cp .env.example .env    # then fill in GEMINI_API_KEY and choose both PostgreSQL passwords
docker compose up
```

| Service | Role |
|---------|------|
| `postgres` | PostgreSQL with pgvector, on `127.0.0.1:5432` (`POSTGRES_PORT` in `.env`) |
| `backend` | The application. It only prints its version until the API server is added (#53) |

On its first start, `postgres` runs the scripts of `docker/postgres/initdb/` in name order: it loads the three datasets of `data/` (see [docs/datasets.md](docs/datasets.md)), then creates the read-only account. The data is kept in a Docker volume between restarts, and these scripts do not run again. To reload the data after the files in `data/` or these scripts change, or after a first start that failed, delete the volume and start again:

```bash
docker compose down -v
docker compose up
```

### Secrets

Secrets are read from environment variables only, never from a file of the repository: `GEMINI_API_KEY` by the Gemini adapter, the `PG*` variables by the PostgreSQL driver. `.env` holds them locally; it is ignored by Git and Docker and must never be committed. Only `.env.example`, with placeholder values, is versioned.

They are masked before leaving the process, by the rules of `askmydata.redaction`: in traces ([docs/traces.md](docs/traces.md)) and in logs (`askmydata.logs`, used by the CLI), including driver logs and tracebacks. The values of variables named like secrets (`KEY`, `PASSWORD`, `TOKEN`…) are masked wherever they appear. Queries cannot read connection or account details either: functions such as `version()`, `inet_server_addr()` or `current_user` and casts such as `::regrole` are refused ([docs/sql-validation.md](docs/sql-validation.md)).

The CI scans the whole Git history for secrets with [gitleaks](https://github.com/gitleaks/gitleaks), and the pre-commit hook scans each commit.

### Database accounts

| Account | Used by | Rights |
|---------|---------|--------|
| `POSTGRES_USER` | Database setup only | Superuser: creates the tables, loads the CSV files, creates the two other accounts and the `vector` extension |
| `POSTGRES_READER_USER` | The application | Reads the dataset tables of the application database and cannot connect to the others. Cannot write, change the schema, create temporary tables or large objects, run server commands or read server files. Its transactions are read-only by default, but the account can turn this off for its own session, so the connector must run each query in a read-only transaction (#28) |
| `POSTGRES_INDEXER_USER` | Writing the retrieval index (`docs/rag.md`) | Owns the `rag` schema and nothing else: cannot read the dataset tables, create schemas, run server commands or read server files. The read-only account cannot read `rag` |
| `POSTGRES_SEARCHER_USER` | Searching the retrieval index | Reads the `rag` tables only, in read-only transactions: cannot write the index, create tables or read the dataset tables; 20 connections, 5 s per statement |

`backend` receives the read-only account, as the standard PostgreSQL variables `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER` and `PGPASSWORD`, and the search account as `SEARCH_PGUSER` and `SEARCH_PGPASSWORD`. On the host, the indexing account is `RAG_PGUSER` and `RAG_PGPASSWORD`. The four passwords must differ.

Accounts are created when the database volume is empty: after adding one, recreate it with `docker compose down --volumes`.

Open a SQL shell on the demo database:

```bash
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Open a SQL shell as the application, with the read-only account:

```bash
docker compose exec postgres sh -c 'PGPASSWORD="$POSTGRES_READER_PASSWORD" psql -h postgres -U "$POSTGRES_READER_USER" -d "$POSTGRES_DB"'
```

The CI runs three checks on every pull request:

- `./docker/postgres/check-datasets.sh` compares the row count of every table with its CSV file;
- `./docker/postgres/check-roles.sh` checks that the read-only account can read every table and that writes, schema changes, server commands, server files and the retrieval index are refused; that the indexing account can only write to `rag` and the search account only read it; that no account password contains another; and that `backend` receives neither the superuser nor the indexing password.
- `uv run pytest -m postgres` runs the tests marked `postgres` (the PostgreSQL connector and the retrieval index). Without `PGHOST` these tests are skipped, and the CI fails instead of skipping them.

## Development commands

| Action | Command |
|--------|---------|
| Lint | `uv run ruff check` |
| Format | `uv run ruff format` |
| Type check | `uv run mypy` |
| Tests | `uv run pytest` |
| Tests with the PostgreSQL connector (needs `docker compose up postgres` and the `PG*` values of `.env`) | `uv run --env-file .env pytest` |
| All hooks | `uv run pre-commit run --all-files` |
| Web app on `http://127.0.0.1:8000` ([docs/web.md](docs/web.md)) | `uv run uvicorn --factory askmydata.api.app:create_app --host 127.0.0.1 --port 8000` |

Pre-commit hooks automatically run lint, formatting and type checking on every commit.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the workflow and conventions, [docs/user-guide.md](docs/user-guide.md) to use the tool and [docs/known-limitations.md](docs/known-limitations.md) for its limits.

The CI pipeline (`.github/workflows/ci.yml`) runs on every pull request, including stacked ones whose base is another branch, and on every push to `main`: lint, format check, type check, tests, dependency vulnerability audit, and a start of the Docker stack that checks the datasets are loaded. A pull request cannot be merged until it passes.

Add a dependency: `uv add <package>` (or `uv add --dev <package>` for a development tool). The `uv.lock` file is committed.

## Repository layout

```
src/askmydata/
├── harness/      Agentic loop, sessions, tool registry, traces
├── llm/          Provider-agnostic LLM interface, Gemini HTTP adapter, scripted mock
├── agents/       Supervisor, Discovery, SQL Analyst, Validator
├── connectors/   Common interface, PostgreSQL, CSV/DuckDB, SQLite, source registry
├── sql/          SQL validation and read-only policy
├── rag/          Indexing and retrieval (schemas and business documentation)
├── api/          FastAPI backend shared by the CLI and the Web app
├── cli/          Command-line interface (Typer)
├── web/          Web interface (templates and static files)
└── datasets/     Generator of the synthetic demo datasets
data/             Generated datasets (CSV and PostgreSQL schema)
sources.toml      Data sources offered by the CLI and the Web app
docker/           Database initialization and check scripts
tests/            Unit, integration and end-to-end tests
docs/adr/         Architecture decision records
```

## Documentation

- [Architecture](docs/architecture.md): layers, question flow, security layers and the status of each part.
- [Architecture decision records](docs/adr/): one file per stack or design choice.
- Component documents in `docs/`: connectors, SQL validation, tool registry, traces, agent contracts, datasets.
