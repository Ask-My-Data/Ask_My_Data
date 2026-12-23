# Web app

Server-rendered pages served by the backend application, without a front-end build
([ADR 0007](adr/0007-shared-backend-api-and-web.md)). The pages show what the shared code returns
and hold no business logic.

Code: `src/askmydata/web/` (routes, Jinja2 templates, CSS), `src/askmydata/api/app.py` (the
application), `src/askmydata/api/sources.py` (sources offered to the interfaces). Tests:
`tests/web/`, `tests/api/`.

## Running it

```sh
uv run uvicorn --factory askmydata.api.app:create_app --host 127.0.0.1 --port 8000
```

Then open `http://127.0.0.1:8000/`. The sources come from `sources.toml` in the current
directory (the repository root ships one), or from the file named by `ASKMYDATA_SOURCES` (format:
[connectors.md](connectors.md#configuration)). A PostgreSQL source needs the `PG*` variables
(`uv run --env-file .env uvicorn ...`). Serving it from the `backend` Compose service comes with
the API (#53).

## Pages

| Path | Page |
|---|---|
| `/` | Choose a data source: one radio button per configured source, with its kind. `?source=<name>` checks that source (the "Change source" link). |
| `/ask?source=<name>` | The chosen source, with a link to change it. Asking questions comes with #57. Without `source`, redirects to `/`. |
| `/static/...` | `app.css` |

- The chosen source travels in the URL, not in a cookie or a server session: a page can be
  bookmarked, the back button works, and there is no state to protect against cross-site
  requests. Pages that use the source (#57, #58) keep the `source` parameter.
- An unknown source gives a 404 page that does not repeat the name typed in the URL. An invalid
  source configuration gives a 503 page with the
  `user_message` of `SourceConfigError` ([errors.md](errors.md)), never the exception text or a
  path.
- A page never shows the path or the connection settings of a source: only its name and kind
  (`SourceSummary`).

## Rules for every page

**Structure.** Each template extends `base.html`: `lang="en"`, a page title ending in
`· AskMyData`, a skip link to `main`, the `header`, `nav` (with an `aria-label`), `main` and
`footer` landmarks, and exactly one `h1`.

**Keyboard.** Only native controls (links, buttons, radio buttons, form fields), in reading order,
so Tab, Shift+Tab, the arrow keys, Space and Enter work without script. No positive `tabindex`.
Focus is always visible (`:focus-visible`, 3px outline, white in the header).

**Layout.** Mobile first: one column, readable width (48rem at most), no fixed width. Below 40rem
the main button takes the full width. Long source names wrap. Controls are at least 48px high.

**Contrast.** Text and controls meet WCAG 2.2 AA: at least 4.5:1 for text, 3:1 for borders and
focus outlines. Colours are the variables at the top of `app.css`; a new colour goes there and is
checked against these ratios.

**Security.**
- Jinja2 escapes every value: a source name is plain text, whatever the configuration holds.
- Every response has the headers of `SECURITY_HEADERS` (`api/app.py`): a Content Security Policy
  that only allows the application itself and forbids framing, `nosniff` and no referrer. Pages
  therefore have no inline script, style or event handler, which the tests check: scripts and
  styles go in `static/`.
- Links are paths from the root without a host name (`/ask`), so they keep the scheme and host of
  the request behind a reverse proxy. A proxy that adds a path prefix is not supported.
- The application listens on `127.0.0.1` only (ADR 0007), and only answers requests whose `Host`
  is in `ALLOWED_HOSTS` (`127.0.0.1`, `localhost`); any other gives a 400. Without this check, a
  page from another site could point its own domain name at `127.0.0.1` and read the answers (DNS
  rebinding).
- There is no OpenAPI description until the JSON API exists (#53).

## Extending it

- A new page adds a route in `web/routes.py` and a template that extends `base.html`. Its data
  comes from a function shared with the API (as `configured_sources`), never from a connector or
  an agent called by the page.
- HTMX comes with the first page that updates without a full reload (#57), as a file in
  `static/`, so the CSP stays unchanged.
- The JSON API (#53) adds its routers to `create_app` and turns the OpenAPI description on; Web
  routes stay out of it (`include_in_schema=False`). The `SourceConfigError` handler of
  `install_web` answers with an HTML page for the whole application, so JSON routes need their
  own answer to it. Deploying behind a public host name (#53) makes `ALLOWED_HOSTS`
  configurable.
- The automated accessibility audit (#63) runs on these pages.
