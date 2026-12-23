"""Pages of the Web app. Rules (layout, accessibility, security): `docs/web.md`."""

from pathlib import Path

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from askmydata import __version__
from askmydata.api.sources import SourceSummary, configured_sources
from askmydata.connectors.registry import SourceConfigError

HERE = Path(__file__).parent
KINDS = {"csv": "CSV files", "postgres": "PostgreSQL", "sqlite": "SQLite file"}

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals.update(version=__version__, kinds=KINDS)
router = APIRouter(include_in_schema=False)


def install_web(app: FastAPI) -> None:
    """Add the pages, the static files and the error page of an invalid configuration."""
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.add_exception_handler(SourceConfigError, _configuration_error)


@router.get("/")
def choose_source(request: Request, source: str | None = None) -> Response:
    sources = _sources(request)
    names = [s.name for s in sources]
    selected = source if source in names else names[0]
    return templates.TemplateResponse(
        request, "sources.html", {"sources": sources, "selected": selected}
    )


@router.get("/ask")
def ask(request: Request, source: str | None = None) -> Response:
    if not source:
        return RedirectResponse(request.url_for("choose_source").path, status_code=303)
    found = next((s for s in _sources(request) if s.name == source), None)
    if found is None:
        return _error_page(request, 404, "Unknown data source", "This data source does not exist.")
    return templates.TemplateResponse(request, "ask.html", {"source": found})


def _sources(request: Request) -> tuple[SourceSummary, ...]:
    return configured_sources(request.app.state.sources_path)


def _configuration_error(request: Request, _: Exception) -> Response:
    return _error_page(request, 503, "Data sources unavailable", SourceConfigError.user_message)


def _error_page(request: Request, status: int, title: str, message: str) -> Response:
    return templates.TemplateResponse(
        request, "error.html", {"title": title, "message": message}, status_code=status
    )
