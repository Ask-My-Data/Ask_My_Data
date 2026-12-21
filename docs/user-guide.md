# User guide

Ask My Data answers questions about your data in natural language and shows how it got there: the
SQL that was executed, the sources used, and the steps of the agents.

> **State of this guide.** It describes what exists in `main` today. The question and trace
> commands and most of the Web app are not merged yet: their sections are marked **Planned** and must be
> completed when each pull request is merged (see [Completing this guide](#completing-this-guide)).
> For the limits of the system, see [known-limitations.md](known-limitations.md).

## What you can query

| Source | What it is |
|---|---|
| PostgreSQL | A database you connect to with a read-only account |
| CSV files | A folder `<schema>/<table>.csv`, loaded into a local DuckDB database |
| SQLite | A database file, opened read-only |

The demo ships with three synthetic datasets (`ecommerce`, `hr`, `energy`), described in
[datasets.md](datasets.md). The system only reads data: it never changes it.

## Install

You need [uv](https://docs.astral.sh/uv/) and Git.

```bash
git clone git@github.com:Ask-My-Data/Ask_My_Data.git
cd Ask_My_Data
uv sync
uv run askmydata --help
```

## Configure

Copy the example settings and fill them in:

```bash
cp .env.example .env
```

| Setting | Meaning |
|---|---|
| `GEMINI_API_KEY` | Your Gemini API key, from <https://aistudio.google.com/apikey>. Keep it secret. |
| `GEMINI_MODEL` | The Gemini model to use. Optional: default `gemini-3.5-flash-lite`. |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | The demo database and its administrator account. Choose your own password. |
| `POSTGRES_READER_USER`, `POSTGRES_READER_PASSWORD` | The read-only account used by the application. The two passwords must differ. |
| `POSTGRES_PORT` | Port opened on `127.0.0.1` for the database (default 5432). |
| `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD` | Connection of the application to PostgreSQL, built from the values above. |

Your questions, the schema and the data rows the model needs are sent to Gemini. Do not use
data you are not allowed to send to a third party.

## Start the demo stack

Requires Docker with Compose.

```bash
docker compose up
```

| Service | Role |
|---|---|
| `postgres` | PostgreSQL with pgvector, on `127.0.0.1:5432`, loaded with the three demo datasets |
| `backend` | The application. It currently only prints its version. |

The data is kept in a Docker volume. To reload it after the files in `data/` change, or after a
first start that failed:

```bash
docker compose down -v
docker compose up
```

## Command line

Run `uv run askmydata --help` for the commands. Today:

| Command | What it does |
|---|---|
| `askmydata version` | Shows the installed version |
| `askmydata --help` | Lists the commands |

### Planned: configure a source and ask a question

Planned in #54. When merged, document here each command with its arguments, an example and the
output, for: configuring a PostgreSQL or CSV source, asking a question, and following up in the
same session.

### Planned: inspect a trace, run the benchmark, export

Planned in #55, #85 and #80. Document here: showing a trace, running the benchmark, exporting a
result to CSV or JSON, and browsing or searching past sessions.

## Web app

Start it with `uv run uvicorn --factory askmydata.api.app:create_app --host 127.0.0.1 --port 8000`
and open `http://127.0.0.1:8000/` ([web.md](web.md)).

### Choosing a data source

The home page lists the sources of the configuration file (`sources.toml`, or the file named by
`ASKMYDATA_SOURCES`), each with its kind (CSV files, PostgreSQL, SQLite file). Choose one and
select **Use this source**. The next page shows the chosen source; **Change source** goes back to
the list with that source still selected. To add a source, add it to the configuration file
([connectors.md](connectors.md#configuration)) and reload the page.

With the keyboard: Tab moves to the list, the arrow keys change the selected source, Tab then
Enter confirms. **Skip to main content**, the first link of every page, jumps over the header.

### Planned

**Planned** (#57, #58 and later). When merged, document here:

- asking a question and reading the table of results;
- the details panel: agent steps, executed SQL, RAG sources and metrics;
- charts and their text alternatives (#82, #62);
- history and search (#80, #81);
- exporting a result (#85);
- keyboard use (#60).

## Reading an answer

Every answer is meant to come with what is needed to check it (available once the agents and the
API are merged):

| Part | What it tells you |
|---|---|
| Answer | The result in plain language |
| SQL | The exact query that was executed |
| Sources | The tables, columns and business documents that were used |
| Steps | What each agent did, with the time of each step (the trace) |

Check the SQL when a number matters. The model proposes the query, but the numbers shown come
from the database and are never written by the model.

If the answer says that documents disagree, or asks you which meaning you want, answer it: the
system prefers asking over guessing.

## Limits on queries

Each query is bounded: at most 1000 rows, about 64 000 characters, and 30 seconds by default. When
a result is cut, the answer says so, and the system aggregates or narrows the query instead of
answering from partial rows.

## Safety

- The system only reads. Questions that ask to change, delete or create data are refused.
- The database account used by the application cannot write.
- Do not put secrets in a question. Traces keep what the model saw, including data rows.
- Secrets (API key, passwords) are masked in logs and traces, and a scan for secrets runs in the CI
  and in the pre-commit hook.

## Troubleshooting

| Problem | What to do |
|---|---|
| `docker compose up` stops with "Set POSTGRES_PASSWORD in .env" | Fill in `.env` from `.env.example`. |
| The two PostgreSQL passwords are refused | They must differ, and the reader password must not contain the other. |
| A table is missing after changing `data/` | Run `docker compose down -v`, then `docker compose up`. |
| PostgreSQL tests are skipped | Start `docker compose up postgres` and run `uv run --env-file .env pytest`. |
| The Gemini call fails | Check `GEMINI_API_KEY` and your network. The key is never shown in error messages. |

## Completing this guide

When a pull request adds a command or a Web feature, it updates this guide in the same pull
request. The issue is done when the guide covers:

- [ ] every CLI command (arguments, example, output, errors)
- [ ] every Web feature (steps, screenshots without secrets, keyboard use)
- [ ] the benchmark command
- [ ] the limits of each feature, linked to [known-limitations.md](known-limitations.md)
