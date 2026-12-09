import logging
import sys
import warnings
from collections.abc import Iterator

import pytest

from askmydata.logs import RedactingFormatter, configure_logging
from askmydata.redaction import REDACTED

ENV_VALUE = "hunter2-very-secret"


@pytest.fixture(autouse=True)
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:], root.level = handlers, level
    logging.captureWarnings(False)


def format_error(message: str, *args: object) -> str:
    try:
        raise ConnectionError("connection to postgresql://reader:topsecret@db/askmydata failed")
    except ConnectionError:
        record = logging.getLogger("psycopg.pool").makeRecord(
            "psycopg.pool", logging.ERROR, __file__, 1, message, args, sys.exc_info()
        )
    return RedactingFormatter([ENV_VALUE]).format(record)


def test_message_and_arguments_are_masked() -> None:
    line = format_error("cannot connect with %s and password=%s", ENV_VALUE, "plain-password")

    assert ENV_VALUE not in line
    assert "plain-password" not in line
    assert line.count(REDACTED) >= 2


def test_traceback_is_masked() -> None:
    line = format_error("pool failed")

    assert "Traceback" in line
    assert "topsecret" not in line
    assert f"postgresql://reader:{REDACTED}@db/askmydata" in line


def test_configure_logging_masks_every_logger(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(environ={"PGPASSWORD": ENV_VALUE})

    logging.getLogger("psycopg.pool").warning("connection failed: password=%s", ENV_VALUE)
    logging.getLogger("askmydata.harness.tools").error("dsn host=db password=other-one")

    errors = capsys.readouterr().err
    assert ENV_VALUE not in errors
    assert "other-one" not in errors
    assert "psycopg.pool" in errors
    assert "askmydata.harness.tools" in errors


def test_a_message_that_cannot_be_formatted_does_not_print_its_arguments(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(environ={})

    logging.getLogger("askmydata").error("%s %s", ENV_VALUE)

    errors = capsys.readouterr().err
    assert ENV_VALUE not in errors
    assert "askmydata: a log message could not be formatted" in errors


def test_warnings_are_masked(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(environ={"PGPASSWORD": ENV_VALUE})

    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn(f"retrying with password {ENV_VALUE}", RuntimeWarning, stacklevel=1)

    errors = capsys.readouterr().err
    assert "retrying with password" in errors
    assert ENV_VALUE not in errors
