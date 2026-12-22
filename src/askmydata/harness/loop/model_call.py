"""One model call of the loop: a timeout on each attempt, and bounded retries (#22, #23)."""

import asyncio
import time
from collections.abc import Callable, Sequence

from askmydata.harness.loop.limits import LoopLimits
from askmydata.harness.models import EventPayload, Message, SessionState, ToolSpec
from askmydata.harness.retry import Sleep, call_with_retries
from askmydata.harness.trace import retry_payload
from askmydata.llm import LLMAdapter, LLMResponse, LLMTimeoutError


async def call_model(
    llm: LLMAdapter,
    messages: Sequence[Message],
    tools: Sequence[ToolSpec],
    limits: LoopLimits,
    state: SessionState,
    record: Callable[[EventPayload], None],
    sleep: Sleep | None,
) -> tuple[LLMResponse, float]:
    """The model's response and the duration of the attempt that gave it, in milliseconds.

    Every attempt counts in `state.llm_calls`, since each one is paid for. A retryable failure
    is recorded as a `retry` event before the wait; the last failure is raised.
    """
    policy = limits.llm_retry

    async def attempt() -> tuple[LLMResponse, float]:
        state.llm_calls += 1
        start = time.perf_counter()
        response = await complete_once(llm, messages, tools, limits)
        return response, (time.perf_counter() - start) * 1000

    def on_retry(failed: int, error: Exception, delay: float) -> None:
        record(retry_payload("llm", failed, policy.max_attempts, error, delay))

    return await call_with_retries(attempt, policy, on_retry, sleep)


async def complete_once(
    llm: LLMAdapter, messages: Sequence[Message], tools: Sequence[ToolSpec], limits: LoopLimits
) -> LLMResponse:
    """One attempt, stopped after `llm_timeout` with an `LLMTimeoutError`."""
    timeout = limits.llm_timeout
    scope = asyncio.timeout(timeout)
    try:
        async with scope:
            return await llm.complete(
                messages, tools, max_output_tokens=limits.context.reserved_output_tokens
            )
    except TimeoutError as error:
        if not scope.expired():
            raise  # raised by the adapter itself, not by this timeout
        raise LLMTimeoutError(f"The model did not answer within {timeout:g} seconds") from error
