"""Agentic loop: call the model, run the requested tools, send the results back, repeat.

The model is called through an LLM adapter (#6), tools through the tool registry (#7), and
every step is recorded in the event log (#10).

The system prompt belongs to the agent, not to the session: the loop adds it before the history
on every model call, so a prompt change reaches existing sessions and a session file cannot
replace it (ADR 0002).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence

from askmydata.harness.context import ContextExhaustedError, fit_context
from askmydata.harness.loop.ending import (
    STOPPED_BY_CANCEL,
    STOPPED_BY_ERROR,
    answer_pending_calls,
    without_provider_data,
)
from askmydata.harness.loop.limits import LoopLimits
from askmydata.harness.models import (
    EventPayload,
    LLMCallPayload,
    Message,
    SessionEndedPayload,
    SessionStartedPayload,
    SessionState,
    StopReason,
    SystemMessage,
    ToolCallPayload,
    ToolMessage,
)
from askmydata.harness.tools import ToolRegistry, not_executed
from askmydata.harness.trace import EventLog, error_payload
from askmydata.llm import LLMAdapter, LLMResponse, LLMTimeoutError

logger = logging.getLogger(__name__)


class AgentLoop:
    """Runs one agent until it gives a final answer or reaches a limit."""

    def __init__(
        self,
        agent: str,
        llm: LLMAdapter,
        tools: ToolRegistry,
        trace: EventLog,
        limits: LoopLimits | None = None,
        system_prompt: str | None = None,
    ) -> None:
        self.agent = agent  # identifies the agent in the trace
        self.system_prompt = system_prompt  # sent first on every model call, never stored
        self.llm = llm
        self.tools = tools
        self.trace = trace
        self.limits = limits or LoopLimits()

    async def run(self, state: SessionState) -> StopReason:
        """Run until a stop condition is met, updating `state` along the way.

        Limits apply to the counters in `state`, so continuing an unfinished run does not
        reset them. Unexpected exceptions set the stop reason to "error" and are re-raised; a
        cancellation (a caller's timeout, a client that went away) sets it to "cancelled" and
        is re-raised too, so the session never stays in a turn that nothing runs.
        """
        if state.status == "closed" or state.stop_reason is not None:
            raise ValueError("cannot run a session that is closed or already finished")
        if any(isinstance(message, SystemMessage) for message in state.messages):
            raise ValueError("the system prompt comes from the agent, not from the session")

        try:
            if state.iterations == 0:
                messages = tuple(without_provider_data(m) for m in state.messages)
                started = SessionStartedPayload(
                    agent=self.agent,
                    parent_session_id=state.parent_session_id,
                    system_prompt=self.system_prompt or None,
                    messages=messages,
                )
                self._record(state, started)
            stop_reason = await self._run_turns(state)
        except asyncio.CancelledError:
            unanswered = answer_pending_calls(state, STOPPED_BY_CANCEL)
            state.finish("cancelled")
            self._record_end(state, "cancelled", None, unanswered)
            raise
        except Exception as error:
            unanswered = answer_pending_calls(state, STOPPED_BY_ERROR)
            state.finish("error")
            self._record_end(state, "error", error, unanswered)
            raise

        state.finish(stop_reason)
        self._record(
            state, SessionEndedPayload(stop_reason=stop_reason, iterations=state.iterations)
        )
        return stop_reason

    async def _run_turns(self, state: SessionState) -> StopReason:
        while state.iterations < self.limits.max_iterations:
            state.iterations += 1

            try:
                messages = fit_context(
                    self._history(state), self.tools.specs(), self.limits.context
                )
            except ContextExhaustedError as error:
                self._record(state, error_payload(error))
                return "context_exhausted"
            state.llm_calls += 1
            start = time.perf_counter()
            response = await self._complete(messages)
            reply = response.message
            self._record(
                state,
                LLMCallPayload(
                    model=response.model,
                    usage=response.usage,
                    duration_ms=(time.perf_counter() - start) * 1000,
                    reply=without_provider_data(reply),
                ),
            )
            state.usage += response.usage
            state.messages.append(reply)

            if reply.is_final:
                return "final_answer"

            budget_exhausted = False
            for call in reply.tool_calls:
                if state.tool_calls < self.limits.max_tool_calls:
                    state.tool_calls += 1
                    event = await self.tools.run(call)
                    observation = event.observation
                else:
                    budget_exhausted = True
                    observation = not_executed(call, "tool call budget exhausted")
                    event = ToolCallPayload(call=call, observation=observation, duration_ms=0)
                self._record(state, event)
                state.messages.append(ToolMessage(observation=observation))

            if budget_exhausted:
                return "call_budget_exhausted"

        return "max_iterations"

    async def _complete(self, messages: Sequence[Message]) -> LLMResponse:
        """One model call, stopped after `llm_timeout` with an `LLMTimeoutError`."""
        timeout = self.limits.llm_timeout
        scope = asyncio.timeout(timeout)
        try:
            async with scope:
                return await self.llm.complete(
                    messages,
                    self.tools.specs(),
                    max_output_tokens=self.limits.context.reserved_output_tokens,
                )
        except TimeoutError as error:
            if not scope.expired():
                raise  # raised by the adapter itself, not by this timeout
            raise LLMTimeoutError(f"The model did not answer within {timeout:g} seconds") from error

    def _history(self, state: SessionState) -> list[Message]:
        """The agent's system prompt followed by the session's messages."""
        if not self.system_prompt:
            return state.messages
        return [SystemMessage(content=self.system_prompt), *state.messages]

    def _record_end(
        self,
        state: SessionState,
        stop_reason: StopReason,
        error: Exception | None,
        unanswered: Sequence[ToolCallPayload],
    ) -> None:
        """Best effort: a trace that cannot be written must not hide why the run stopped."""
        try:
            if error is not None:
                self._record(state, error_payload(error))
            for event in unanswered:
                self._record(state, event)
            self._record(
                state, SessionEndedPayload(stop_reason=stop_reason, iterations=state.iterations)
            )
        except Exception as trace_error:
            logger.error(
                "Could not record the end of session %s: %s",
                state.id,
                type(trace_error).__name__,
            )

    def _record(self, state: SessionState, payload: EventPayload) -> None:
        self.trace.record(state.id, self.agent, payload)
