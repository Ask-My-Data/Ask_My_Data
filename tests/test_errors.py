"""The error model (`docs/errors.md`): one base, stable codes, documented types."""

import importlib
import inspect
import pkgutil
import re
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

import askmydata
from askmydata.errors import (
    INTERNAL_ERROR_CODE,
    INTERNAL_ERROR_MESSAGE,
    AskMyDataError,
    error_code,
    is_retryable,
    user_message,
)
from askmydata.harness.models import Observation

DOC = Path(__file__).parents[1] / "docs" / "errors.md"
CODE = re.compile(r"[a-z]+(?:_[a-z]+)*")


def project_errors() -> list[type[BaseException]]:
    """Every exception class defined in the package."""
    for info in pkgutil.walk_packages(askmydata.__path__, "askmydata."):
        if not info.name.endswith(".__main__"):  # running it generates the datasets
            importlib.import_module(info.name)
    found: dict[str, type[BaseException]] = {}
    for module_name, module in list(sys.modules.items()):
        if not module_name.startswith("askmydata"):
            continue
        for _, value in inspect.getmembers(module, inspect.isclass):
            if issubclass(value, BaseException) and value.__module__.startswith("askmydata"):
                found[f"{value.__module__}.{value.__qualname__}"] = value
    return sorted(found.values(), key=lambda error: error.__qualname__)


ERRORS = project_errors()


def test_the_package_defines_errors() -> None:
    assert len(ERRORS) > 20


@pytest.mark.parametrize("error", ERRORS, ids=lambda error: error.__qualname__)
def test_every_error_has_the_common_base(error: type[BaseException]) -> None:
    assert issubclass(error, AskMyDataError)


@pytest.mark.parametrize("error", ERRORS, ids=lambda error: error.__qualname__)
def test_every_error_has_a_code_and_a_user_message(error: type[AskMyDataError]) -> None:
    assert CODE.fullmatch(error.code)
    assert error.user_message.endswith(".")
    assert error.user_message[0].isupper()


@pytest.mark.parametrize("error", ERRORS, ids=lambda error: error.__qualname__)
def test_every_error_is_documented(error: type[AskMyDataError]) -> None:
    doc = DOC.read_text(encoding="utf-8")

    assert f"`{error.__qualname__}`" in doc
    assert f"`{error.code}`" in doc


def test_other_exceptions_are_internal_errors_and_never_quoted() -> None:
    error = RuntimeError("row: alice@example.com")

    assert error_code(error) == INTERNAL_ERROR_CODE
    assert user_message(error) == INTERNAL_ERROR_MESSAGE
    assert not is_retryable(error)


def test_the_user_message_never_quotes_the_exception() -> None:
    class SomeError(AskMyDataError):
        code = "some_error"
        retryable = True
        user_message = "Something failed."

    error = SomeError("SELECT * FROM people WHERE email = 'alice@example.com'")

    assert (error_code(error), user_message(error), is_retryable(error)) == (
        "some_error",
        "Something failed.",
        True,
    )


def test_an_ok_observation_cannot_carry_an_error_code() -> None:
    with pytest.raises(ValidationError, match="cannot carry an error"):
        Observation(call_id="c1", tool_name="t", status="ok", error_code="tool_error")
