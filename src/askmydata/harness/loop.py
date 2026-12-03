"""Agentic loop: call the model, run the requested tools, send the results back, repeat.

The model is called through an LLM adapter (#6), tools through the tool registry (#7), and
every step is recorded in the event log (#10).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence

from pydantic import Field

from askmydata.harness.context import ContextExhaustedError, ContextLimits, fit_context
from askmydata.harness.history import pending_calls
from askmydata.harness.models import (
    AssistantMessage,
    ErrorPayload,
    EventPayload,
    LLMCallPayload,
    Message,
    Observation,
    Record,
    SessionEndedPayload,
    SessionStartedPayload,
    SessionState,
    StopReason,
    ToolCall,
    ToolCallPayload,
    ToolMessage,
)
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog, error_payload
from askmydata.llm import LLMAdapter

logger = logging.getLogger(__name__)

DEFAULT_MAX_ITERATIONS = 10
"""Default number of model calls allowed to answer one question."""

DEFAULT_MAX_TOOL_CALLS = 20
"""Default number of tool calls allowed to answer one question."""


class LoopLimits(Record):
    """Limits for one turn.

    An iteration is one model turn, which can request several tool calls.
    """

    max_iterations: int = Field(default=DEFAULT_MAX_ITERATIONS, ge=1)
    max_tool_calls: int = Field(default=DEFAULT_MAX_TOOL_CALLS, ge=0)
    context: ContextLimits = Field(default_factory=ContextLimits)


class AgentLoop:
    """Runs one agent until it gives a final answer or reaches a limit."""

    def __init__(
        self,
        agent: str,
        llm: LLMAdapter,
        tools: ToolRegistry,
        trace: EventLog,
        limits: LoopLimits | None = None,
    ) -> None:
        self.agent = agent  # identifies the agent in the trace
        self.llm = llm
        self.tools = tools
        self.trace = trace
        self.limits = limits or LoopLimits()

    async def run(self, state: SessionState) -> StopReason:
        """Run until a stop condition is met, updating `state` along the way.

        Limits apply to the counters in `state`, so continuing an unfinished run does not
        reset them. Unexpected exceptions set the stop reason to "error" and are re-raised.
        """
        if state.status == "closed" or state.stop_reason is not None:
            raise ValueError("cannot run a session that is closed or already finished")

        try:
            if state.iterations == 0:
                messages = tuple(_without_provider_data(m) for m in state.messages)
                self._record(state, SessionStartedPayload(agent=self.agent, messages=messages))
            stop_reason = await self._run_turns(state)
        except Exception as error:
            # Keep the history valid for a follow-up question: every call gets an answer.
            unanswered = [
                ToolCallPayload(
                    call=call,
                    observation=_not_executed(call, "the run stopped because of an error"),
                    duration_ms=0,
                )
                for call in pending_calls(state.messages)
            ]
            for event in unanswered:
                state.messages.append(ToolMessage(observation=event.observation))
            state.finish("error")
            self._record_failure(state, error, unanswered)
            raise

        state.finish(stop_reason)
        self._record(
            state, SessionEndedPayload(stop_reason=stop_reason, iterations=state.iterations)
        )
        return stop_reason

    async def _run_turns(self, state: SessionState) -> StopReason:
        while state.iterations < self.limits.max_iterations:
            state.iterations += 1

            # 1. Ask the model what to do next, with a history that fits the context window.
            try:
                messages = fit_context(state.messages, self.tools.specs(), self.limits.context)
            except ContextExhaustedError as error:
                # The message only holds token counts, so it is safe to keep in the trace.
                payload = ErrorPayload(error_type=type(error).__name__, message=str(error))
                self._record(state, payload)
                return "context_exhausted"
            state.llm_calls += 1
            start = time.perf_counter()
            response = await self.llm.complete(messages, self.tools.specs())
            reply = response.message
            self._record(
                state,
                LLMCallPayload(
                    model=response.model,
                    usage=response.usage,
                    duration_ms=(time.perf_counter() - start) * 1000,
                    reply=_without_provider_data(reply),
                ),
            )
            state.usage += response.usage
            state.messages.append(reply)

            # 2. No tool calls: this is the final answer.
            if reply.is_final:
                return "final_answer"

            # 3. Add one observation for every call, even those over the budget: a call
            #    without a result would leave the conversation incomplete.
            budget_exhausted = False
            for call in reply.tool_calls:
                if state.tool_calls < self.limits.max_tool_calls:
                    state.tool_calls += 1
                    event = await self.tools.run(call)
                    observation = event.observation
                else:
                    budget_exhausted = True
                    observation = _not_executed(call, "tool call budget exhausted")
                    event = ToolCallPayload(call=call, observation=observation, duration_ms=0)
                self._record(state, event)
                state.messages.append(ToolMessage(observation=observation))

            if budget_exhausted:
                return "call_budget_exhausted"

        return "max_iterations"

    def _record_failure(
        self, state: SessionState, error: Exception, unanswered: Sequence[ToolCallPayload]
    ) -> None:
        """Best effort: a trace that cannot be written must not hide the original error."""
        try:
            self._record(state, error_payload(error))
            for event in unanswered:
                self._record(state, event)
            self._record(
                state, SessionEndedPayload(stop_reason="error", iterations=state.iterations)
            )
        except Exception as trace_error:
            logger.error(
                "Could not record the failure of session %s: %s",
                state.id,
                type(trace_error).__name__,
            )

    def _record(self, state: SessionState, payload: EventPayload) -> None:
        self.trace.record(state.id, self.agent, payload)


def _not_executed(call: ToolCall, reason: str) -> Observation:
    """The answer to a call the loop did not run."""
    return Observation(
        call_id=call.id, tool_name=call.name, status="error", error=f"not executed: {reason}"
    )


def _without_provider_data(message: Message) -> Message:
    """Provider data is opaque and useless in a trace."""
    if isinstance(message, AssistantMessage):
        return message.model_copy(update={"provider_data": None})
    return message
