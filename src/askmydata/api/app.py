"""The HTTP application: the Web app now, the shared JSON API with #53 (ADR 0007)."""

from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from askmydata import __version__
from askmydata.api.sources import sources_path
from askmydata.web import install_web

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
ALLOWED_HOSTS = ("127.0.0.1", "localhost")


def create_app(sources: Path | None = None) -> FastAPI:
    """The application, reading its data sources from `sources` or `ASKMYDATA_SOURCES`.

    Run it with `uvicorn --factory askmydata.api.app:create_app` (`docs/web.md`).
    """
    app = FastAPI(
        title="AskMyData", version=__version__, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.sources_path = sources or sources_path()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(ALLOWED_HOSTS))

    @app.middleware("http")
    async def add_security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    install_web(app)
    return app
