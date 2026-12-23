import asyncio
from pathlib import Path
from typing import Annotated

import psycopg
import typer

from askmydata import __version__
from askmydata.logs import configure_logging
from askmydata.rag import (
    BusinessDocsMissingError,
    E5Embedder,
    index_business_docs,
    index_conninfo,
)

app = typer.Typer(help="AskMyData: query your data in natural language.", no_args_is_help=True)


@app.callback()
def main() -> None:
    configure_logging()


@app.command()
def version() -> None:
    """Show the installed AskMyData version."""
    typer.echo(f"askmydata {__version__}")


@app.command()
def reindex(
    root: Annotated[
        Path, typer.Option(help="Project folder that holds business-docs/.", show_default=False)
    ] = Path(),
) -> None:
    """Index the business documentation (business-docs/) again and list what changed."""
    try:
        conninfo = index_conninfo()
    except KeyError as error:
        typer.echo(
            f"Missing environment variable {error}: set RAG_PGUSER and RAG_PGPASSWORD.", err=True
        )
        raise typer.Exit(2) from None
    try:
        embedder = E5Embedder()
    except ImportError:
        typer.echo(
            "The embedding model needs the embeddings group: uv sync --group embeddings", err=True
        )
        raise typer.Exit(2) from None
    try:
        report = asyncio.run(index_business_docs(root, embedder, conninfo))
    except psycopg.OperationalError as error:
        typer.echo(f"Index database error: {str(error)!r}", err=True)
        raise typer.Exit(2) from None
    except BusinessDocsMissingError as error:
        typer.echo(f"{error}: the index was not changed.", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"Indexed {report.chunks} chunks.")
    for label, paths in (
        ("Added", report.added),
        ("Changed", report.changed),
        ("Removed", report.removed),
    ):
        for path in paths:
            typer.echo(f"{label}: {path!r}")
    if report.errors:
        typer.echo(f"Files not indexed: {len(report.errors)}, see the warnings above.", err=True)
        raise typer.Exit(1)
