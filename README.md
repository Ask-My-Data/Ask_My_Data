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
cp .env.example .env    # then fill in GEMINI_API_KEY and choose POSTGRES_PASSWORD
docker compose up
```

| Service | Role |
|---------|------|
| `postgres` | PostgreSQL with pgvector, on `127.0.0.1:5432` (`POSTGRES_PORT` in `.env`) |
| `backend` | The application. It only prints its version until the API server is added (#53) |

On its first start, `postgres` loads the three datasets of `data/` (see [docs/datasets.md](docs/datasets.md)). The data is kept in a Docker volume between restarts. To reload it after the files in `data/` change, delete the volume and start again:

```bash
docker compose down -v
docker compose up
```

Open a SQL shell on the demo database:

```bash
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

`./docker/postgres/check-datasets.sh` compares the row count of every table with its CSV file. The CI runs it on every pull request.

## Development commands

| Action | Command |
|--------|---------|
| Lint | `uv run ruff check` |
| Format | `uv run ruff format` |
| Type check | `uv run mypy` |
| Tests | `uv run pytest` |
| All hooks | `uv run pre-commit run --all-files` |

Pre-commit hooks automatically run lint, formatting and type checking on every commit.

The CI pipeline (`.github/workflows/ci.yml`) runs on every pull request to `main`: lint, format check, type check, tests, dependency vulnerability audit, and a start of the Docker stack that checks the datasets are loaded. A pull request cannot be merged until it passes.

Add a dependency: `uv add <package>` (or `uv add --dev <package>` for a development tool). The `uv.lock` file is committed.

## Repository layout

```
src/askmydata/
├── harness/      Agentic loop, sessions, tool registry, traces
├── llm/          Provider-agnostic LLM interface, Gemini HTTP adapter, scripted mock
├── agents/       Supervisor, Discovery, SQL Analyst, Validator
├── connectors/   Common interface, PostgreSQL, CSV/DuckDB
├── sql/          SQL validation and read-only policy
├── rag/          Indexing and retrieval (schemas and business documentation)
├── api/          FastAPI backend shared by the CLI and the Web app
├── cli/          Command-line interface (Typer)
├── web/          Web interface (templates and static files)
└── datasets/     Generator of the synthetic demo datasets
data/             Generated datasets (CSV and PostgreSQL schema)
docker/           Database initialization and dataset check scripts
tests/            Unit, integration and end-to-end tests
docs/adr/         Architecture decision records
```
