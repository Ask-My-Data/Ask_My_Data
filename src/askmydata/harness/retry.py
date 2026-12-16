"""Bounded retries of one model or tool call that failed for a passing reason (#23, ADR 0013).

Only errors marked `retryable` are run again (`askmydata.errors.is_retryable`): an overloaded
provider, a timeout, a busy source. Anything else, a refused query or a bug included, is raised
at the first failure. Delays grow by `multiplier` with no random part, so a run with the same
inputs makes the same calls and waits the same time.
"""

import asyncio
from collections.abc import Awaitable, Callable

from pydantic import Field, NonNegativeFloat

from askmydata.errors import is_retryable
from askmydata.harness.models import Record

MAX_ATTEMPTS_LIMIT = 10
"""Upper bound of `max_attempts`, so a configuration mistake cannot make a run endless."""

Sleep = Callable[[float], Awaitable[None]]
"""Waits a number of seconds. `asyncio.sleep` in production, a recording fake in tests."""

OnRetry = Callable[[int, Exception, float], None]
"""Called before each wait with the attempt that failed (from 1), its error and the delay."""


class RetryPolicy(Record):
    """How often a call may run, and how long to wait between two attempts.

    `max_attempts` counts the first call: 1 means no retry.
    """

    max_attempts: int = Field(default=3, ge=1, le=MAX_ATTEMPTS_LIMIT)
    initial_delay: NonNegativeFloat = 1.0
    multiplier: float = Field(default=2.0, ge=1)
    max_delay: NonNegativeFloat = 10.0

    def delay(self, attempt: int) -> float:
        """Seconds to wait after the failed `attempt` (from 1), at most `max_delay`."""
        delay = self.initial_delay
        for _ in range(attempt - 1):
            delay = min(delay * self.multiplier, self.max_delay)
        return min(delay, self.max_delay)


NO_RETRY = RetryPolicy(max_attempts=1)


async def wait(seconds: float) -> None:
    """The default wait between attempts. Looked up at each retry, so tests can replace it."""
    await asyncio.sleep(seconds)


async def call_with_retries[T](
    operation: Callable[[], Awaitable[T]],
    policy: RetryPolicy,
    on_retry: OnRetry | None = None,
    sleep: Sleep | None = None,
) -> T:
    """The result of `operation`, run again after each retryable failure within `policy`.

    The last error is raised as is once the attempts are used up. A cancellation is never
    retried: it stops the wait as well as the call.
    """
    attempt = 1
    while True:
        try:
            return await operation()
        except Exception as error:
            if attempt >= policy.max_attempts or not is_retryable(error):
                raise
            delay = policy.delay(attempt)
            if on_retry is not None:
                on_retry(attempt, error, delay)
            await (sleep or wait)(delay)
            attempt += 1
