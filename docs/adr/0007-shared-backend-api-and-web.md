# ADR 0007: One backend API for the CLI and the Web app

- **Status:** Proposed
- **Date:** 2026-12-07
- **Issue:** #4 (API #53, CLI #54–#55, Web #56–#58)

## Context

Users can work from a terminal or from a browser. Both must show the same thing: the answer, the
SQL, the sources and the steps. The Web app must be reachable by keyboard and screen reader
(WCAG 2.2 AA, F11). The tool is self-hosted and runs on one machine, and the team is small.

## Decision

1. **One HTTP API serves both interfaces.** The CLI and the Web app call the same endpoints:
   sources configuration, ask, sessions, traces, benchmark and export. There is no business
   logic in either interface (#53).
2. **FastAPI** for the API. It gives typed request and response models on top of pydantic, which
   the project already uses, and an OpenAPI description generated from the code. Tests use
   FastAPI's test client.
3. **The Web app is served by the same backend service** as server-rendered templates and static
   files (`web/`), without a separate front-end build or Node toolchain. Templates use Jinja2
   (FastAPI's own template support); HTMX is added, as a static file, when a page first needs to
   update without a full reload (#57). Details: [web.md](../web.md).
4. **The CLI is built with Typer** and calls the API. The `askmydata` command is installed with
   the package.
5. **The API listens on `127.0.0.1` only**, runs in the `backend` Compose service, and has a
   memory and CPU limit there.
6. **Traces are read through the event log.** Trace files contain data rows, so they are never
   served directly.
7. **Logs are masked.** The server's own logs (including uvicorn's) go through the same
   redacting formatter as the application, and never contain request bodies or secrets (#37, #53).

## Consequences

- A feature is built once in the API and then shown in two places. A change to an endpoint
  changes both interfaces.
- The CLI needs a running backend, so a CLI question involves one local HTTP call.
- Server-rendered pages keep the stack in one language and make accessibility easier to check,
  because the HTML is what the user gets. Rich interaction (live updates, charts) takes more work
  than in a front-end framework.
- The chart library is still to choose (#82). Charts need a text
  alternative (#62).
- Binding to `127.0.0.1` means the tool is not reachable from other machines. Exposing it would
  require authentication and a new decision.
- Several API workers would not share session locks (see
  [ADR 0002](0002-sessions-and-context-window.md)).

## Alternatives considered

- **A single-page front end (React or similar) next to a JSON API:** richer interface, but a second
  language, a build step and more accessibility work for a small team.
- **The CLI calling the Python code directly:** simpler for one question, but would duplicate the
  logic the Web app needs, which the issue forbids.
- **Flask or Django:** both work. FastAPI was chosen for the typed models and automatic OpenAPI
  that match our pydantic contracts, and its async support matches the async harness.
- **Streamlit or Gradio:** very fast to build, but we would not control the HTML enough to meet
  the accessibility target.
