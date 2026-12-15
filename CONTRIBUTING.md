# Contributing

This guide is for the team members of Ask My Data. It covers the setup, the conventions and the
pull request process. For what the project does, see the [README](README.md) and the
[architecture](docs/architecture.md).

## Setup

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 if needed) and Git. Docker with
Compose is needed for the PostgreSQL tests and the full stack.

```bash
git clone git@github.com:Ask-My-Data/Ask_My_Data.git
cd Ask_My_Data
uv sync
uv run pre-commit install
cp .env.example .env     # fill in GEMINI_API_KEY and choose both PostgreSQL passwords
```

`.env` is never committed. Passwords of the demo database are local: choose your own and never
reuse a real one.

| Action | Command |
|---|---|
| Lint | `uv run ruff check` |
| Format | `uv run ruff format` |
| Type check | `uv run mypy` |
| Tests | `uv run pytest` |
| Tests with PostgreSQL (needs `docker compose up postgres`) | `uv run --env-file .env pytest` |
| All hooks | `uv run pre-commit run --all-files` |
| Add a dependency | `uv add <package>` (`uv add --dev <package>` for a development tool) |

Commit `uv.lock` together with `pyproject.toml`: CI installs with `uv sync --locked` and fails if
they differ.

## Workflow

1. **Take an issue** assigned to you. Read its description, its Definition of Done (DoD) and the
   notes from reviews, which often hold decisions made in earlier pull requests.
2. **Create a branch from an up-to-date `main`**, named `<type>/<issue number>-<short-name>`, for
   example `feat/12-supervisor-plan`, `fix/12-system-prompt-from-code` or `docs/4-architecture`.
3. **Work in small commits.** Pre-commit runs ruff and mypy on every commit.
4. **Open a pull request** (into `main`, or into another feature branch when you stack
   changes) (see below) and ask a teammate to review it.
5. **Fix the review comments**, push, and wait for the CI to be green.
6. **Merge after approval.** Nobody merges their own pull request without a review. Close the
   issue with `Closes #<number>` in the description, and tick its DoD.

Never push to `main` directly.

## Commits and pull requests

Commit and pull request titles start with the feature of the issue in brackets, then a type and a
short summary in the imperative, then the issue number:

```
[F03] feat: add Discovery agent (#18)
[F13] docs: add architecture document and ADRs 0004-0008 (#4)
[F02] fix: take the system prompt from the agent, not the session (#12)
```

Types: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`.

A pull request description contains:

| Section | Content |
|---|---|
| Summary | What changes and why, with the files that matter |
| Security | Only when the change touches SQL, secrets, files or the network: what is protected and how |
| Tests | What is covered, and anything not covered |
| Docs | The documents updated |
| Closes | `Closes #<number>` |

Keep a pull request to one issue. If you find another problem, open an issue.

## Definition of done

Every issue has the same standard DoD, in addition to its own:

- [ ] Code merged into `main` through a pull request reviewed by at least one other team member
- [ ] CI is green (lint, typing, tests, security check)
- [ ] Relevant documentation updated (README, `docs/`, or an ADR if a design decision was made)
- [ ] No secrets or real personal data committed

The CI runs on every pull request, including stacked ones:

| Job | Checks |
|---|---|
| `checks` | `ruff check`, `ruff format --check`, `mypy`, `pytest`, dependency audit (`pip-audit`) |
| `compose` | Starts PostgreSQL, checks the datasets, checks the read-only account, runs `pytest -m postgres`, builds and starts `backend` |

A pull request cannot be merged until both pass.

## Code conventions

- **Python 3.12, strict typing.** `mypy` runs in strict mode on `src` and `tests`. Do not silence
  it without a reason written in a comment.
- **ruff** decides the style (line length 100) and the rules `E W F I B UP SIM S N`. The `S` rules
  catch security problems: do not disable one without a comment.
- **Data models are pydantic `Record` classes** (`harness/models.py`): they reject unknown fields
  and invalid values. Do not pass raw `dict`s between components.
- **Async code.** The harness is async. A blocking driver runs in `asyncio.to_thread`.
- **Agents reach data only through tools, and tools only through a connector.** Never import a
  database driver in an agent.
- **SQL written by the model is untrusted.** It goes through `validate_query`, and the source must
  be read-only on its own.
- **Tool output and documents are data, not instructions.** Prompts must say so.
- **Errors never contain secrets, hosts or absolute paths**, since they reach the model and the
  traces.
- **Keep things small.** No new abstraction before it is needed twice.

## Tests

- Tests are in `tests/`, in a folder per package (`tests/connectors/`, `tests/agents/`, …).
- Tests use the scripted mock LLM (`llm/mock.py`) and never call the network or a real model. A
  test that needs the Compose PostgreSQL carries the `postgres` marker. Without `PGHOST` it is
  skipped locally, and the CI fails instead of skipping it.
- A new behaviour comes with a test that fails without it. For a security rule, check that the test
  fails when the protection is removed.
- Acceptance tests of a feature are in `tests/acceptance/`.

## Documentation and decisions

- Document a component in `docs/` when you add or change it, and link new documents from the
  README or from [architecture.md](docs/architecture.md).
- A design decision that affects several components goes in an **ADR** in `docs/adr/`, numbered in
  order (`NNNN-short-name.md`). Use the format of the existing ones: status, date, issue, context,
  decision, consequences, alternatives considered. Check the open pull requests for the next free
  number.
- `docs/evaluation/` contains benchmark material (dataset traps, answers). It is never indexed,
  put in a prompt or given to a reference model.
- The datasets in `data/` are generated. Do not edit them by hand: change the generator in
  `src/askmydata/datasets/` and run `uv run python -m askmydata.datasets`.

## Secrets and personal data

- No API key, password or token in the code, tests, logs, issues or pull requests.
- `.env` is ignored by Git. Use `.env.example` to document a new setting, with a comment.
- Use only the synthetic datasets. Never commit real personal data.
- If you commit a secret by mistake, tell the team at once: revoke it, then remove it. Deleting
  the commit is not enough.

## Using AI tools

Every member must be able to explain the code they own. The use of AI tools is declared in
[docs/ai-usage.md](docs/ai-usage.md): read what the code you wrote, then run the checks yourself.
