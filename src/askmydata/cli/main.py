import typer

from askmydata import __version__
from askmydata.logs import configure_logging

app = typer.Typer(help="AskMyData: query your data in natural language.", no_args_is_help=True)


@app.callback()
def main() -> None:
    configure_logging()


@app.command()
def version() -> None:
    """Show the installed AskMyData version."""
    typer.echo(f"askmydata {__version__}")
