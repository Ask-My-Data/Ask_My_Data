"""The retry policy on its own: delays, retryable errors, exact attempt counts (#23)."""

import asyncio
import math

import pytest
from pydantic import ValidationError

from askmydata.connectors import QueryTimeoutError, SourceUnavailableError
from askmydata.harness.retry import MAX_ATTEMPTS_LIMIT, RetryPolicy, call_with_retries
from askmydata.harness.tools import ToolTimeoutError
from askmydata.llm import LLMConfigError, LLMOutputLimitError, LLMUnavailableError
from askmydata.sql import SQLValidationError


class Flaky:
    """Fails with `errors` in order, then returns "ok"; counts its calls."""

    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return "ok"


class Recorder:
    """A fake `sleep` and `on_retry` that keep what they were given."""

    def __init__(self) -> None:
        self.waits: list[float] = []
        self.retries: list[tuple[int, str, float]] = []

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)

    def on_retry(self, attempt: int, error: Exception, delay: float) -> None:
        self.retries.append((attempt, type(error).__name__, delay))


def run(operation: Flaky, policy: RetryPolicy, recorder: Recorder | None = None) -> str:
    recorder = recorder or Recorder()
    return asyncio.run(call_with_retries(operation, policy, recorder.on_retry, recorder.sleep))


def test_delays_grow_by_the_multiplier_up_to_the_maximum() -> None:
    policy = RetryPolicy(max_attempts=6, initial_delay=1, multiplier=2, max_delay=5)

    assert [policy.delay(attempt) for attempt in range(1, 6)] == [1, 2, 4, 5, 5]


def test_a_large_attempt_number_does_not_overflow() -> None:
    assert RetryPolicy(multiplier=10, max_delay=30).delay(5000) == 30


@pytest.mark.parametrize(
    "settings",
    [
        {"max_attempts": 0},
        {"max_attempts": MAX_ATTEMPTS_LIMIT + 1},
        {"multiplier": 0.5},
        {"initial_delay": -1},
        {"max_delay": math.inf},
    ],
)
def test_invalid_policies_are_refused(settings: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        RetryPolicy.model_validate(settings)


def test_retryable_failures_are_run_again_after_each_delay() -> None:
    operation, recorder = (
        Flaky(LLMUnavailableError("503"), SourceUnavailableError("busy")),
        Recorder(),
    )

    result = run(operation, RetryPolicy(max_attempts=3, initial_delay=1), recorder)

    assert (result, operation.calls) == ("ok", 3)
    assert recorder.waits == [1, 2]
    assert recorder.retries == [(1, "LLMUnavailableError", 1), (2, "SourceUnavailableError", 2)]


@pytest.mark.parametrize("max_attempts", [1, 2, 5])
def test_the_number_of_attempts_equals_the_configured_maximum(max_attempts: int) -> None:
    operation = Flaky(*(LLMUnavailableError(f"503 #{n}") for n in range(10)))
    recorder = Recorder()

    with pytest.raises(LLMUnavailableError, match=f"503 #{max_attempts - 1}"):
        run(operation, RetryPolicy(max_attempts=max_attempts), recorder)

    assert operation.calls == max_attempts
    assert len(recorder.retries) == len(recorder.waits) == max_attempts - 1


@pytest.mark.parametrize(
    "error",
    [
        SQLValidationError("Only SELECT queries are allowed"),
        LLMConfigError("GEMINI_API_KEY is not set"),
        LLMOutputLimitError("cut off"),
        ToolTimeoutError("too slow"),
        QueryTimeoutError("ran longer than 30 seconds"),
        RuntimeError("a bug"),
    ],
)
def test_errors_that_are_not_retryable_are_raised_at_the_first_failure(error: Exception) -> None:
    operation, recorder = Flaky(error), Recorder()

    with pytest.raises(type(error)):
        run(operation, RetryPolicy(max_attempts=5), recorder)

    assert operation.calls == 1
    assert recorder.retries == []


def test_a_cancellation_during_a_wait_stops_the_retries() -> None:
    operation = Flaky(LLMUnavailableError("503"))

    async def endless_sleep(_: float) -> None:
        await asyncio.Event().wait()

    async def scenario() -> None:
        retrying = call_with_retries(operation, RetryPolicy(), sleep=endless_sleep)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(retrying, 0.05)

    asyncio.run(scenario())

    assert operation.calls == 1
