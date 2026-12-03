"""Agentic loop: call the model, run the requested tools, send the results back, repeat.

The model is called through an LLM adapter (#6) and tools through the tool registry (#7). The
event log (#10) is not available yet; each `TODO(#10)` marks where it will be called.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import Field

from askmydata.harness.context import ContextExhaustedError, ContextLimits, fit_context
from askmydata.harness.history import pending_calls
from askmydata.harness.models import (
    AssistantMessage,
    Message,
    Observation,
    Record,
    SessionState,
    StopReason,
    TokenUsage,
    ToolCall,
    ToolMessage,
)
from askmydata.harness.tools import ToolRegistry
from askmydata.llm import LLMAdapter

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
        self, agent: str, llm: LLMAdapter, tools: ToolRegistry, limits: LoopLimits | None = None
    ) -> None:
        # TODO(#10): also receive the event log.
        self.agent = agent  # identifies the agent in the trace
        self.llm = llm
        self.tools = tools
        self.limits = limits or LoopLimits()

    async def run(self, state: SessionState) -> StopReason:
        """Run until a stop condition is met, updating `state` along the way.

        Limits apply to the counters in `state`, so continuing an unfinished run does not
        reset them. Unexpected exceptions set the stop reason to "error" and are re-raised.
        """
        if state.status == "closed" or state.stop_reason is not None:
            raise ValueError("cannot run a session that is closed or already finished")

        # TODO(#10): record SessionStartedPayload (with self.agent) here, only for a new run.
        try:
            stop_reason = await self._run_turns(state)
        except Exception:
            # Keep the history valid for a follow-up question: every call gets an answer.
            for call in pending_calls(state.messages):
                state.messages.append(_not_executed(call, "the run stopped because of an error"))
            state.finish("error")
            # TODO(#10): record ErrorPayload, then SessionEndedPayload, here.
            raise

        state.finish(stop_reason)
        # TODO(#10): record SessionEndedPayload (stop reason and iterations) here.
        return stop_reason

    async def _run_turns(self, state: SessionState) -> StopReason:
        while state.iterations < self.limits.max_iterations:
            state.iterations += 1

            # 1. Ask the model what to do next, with a history that fits the context window.
            try:
                messages = fit_context(state.messages, self.tools.specs(), self.limits.context)
            except ContextExhaustedError:
                # TODO(#10): record the error message here.
                return "context_exhausted"
            state.llm_calls += 1
            reply, usage = await self._call_model(messages)
            # TODO(#10): record LLMCallPayload (model, usage, duration) here.
            state.usage += usage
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
                    # TODO(#10): record `event` (ToolCallPayload) in the event log here.
                    state.messages.append(ToolMessage(observation=event.observation))
                else:
                    budget_exhausted = True
                    state.messages.append(_not_executed(call, "tool call budget exhausted"))
                    # TODO(#10): record the refused call here, as it never reaches the registry.

            if budget_exhausted:
                return "call_budget_exhausted"

        return "max_iterations"

    async def _call_model(self, messages: Sequence[Message]) -> tuple[AssistantMessage, TokenUsage]:
        response = await self.llm.complete(messages, self.tools.specs())
        return response.message, response.usage


def _not_executed(call: ToolCall, reason: str) -> ToolMessage:
    """The answer to a call the loop did not run."""
    observation = Observation(
        call_id=call.id, tool_name=call.name, status="error", error=f"not executed: {reason}"
    )
    return ToolMessage(observation=observation)
