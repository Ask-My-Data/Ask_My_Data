"""Agentic loop: call the model, run the requested tools, send the results back, repeat.

The model is called through an LLM adapter (#6). The tool registry (#7) and event log (#10)
are not available yet; each `TODO(#n)` marks where one of them will be called.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import Field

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
from askmydata.llm import LLMAdapter


class LoopLimits(Record):
    """Limits for one run.

    An iteration is one model turn, which can request several tool calls.
    """

    max_iterations: int = Field(default=10, ge=1)
    max_tool_calls: int = Field(default=20, ge=0)


class AgentLoop:
    """Runs one agent until it gives a final answer or reaches a limit."""

    def __init__(self, agent: str, llm: LLMAdapter, limits: LoopLimits | None = None) -> None:
        # TODO(#7, #10): also receive the tool registry and event log.
        self.agent = agent  # identifies the agent in the trace
        self.llm = llm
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
            state.stop_reason = "error"
            # TODO(#10): record ErrorPayload, then SessionEndedPayload, here.
            raise

        state.stop_reason = stop_reason
        # TODO(#10): record SessionEndedPayload (stop reason and iterations) here.
        return stop_reason

    async def _run_turns(self, state: SessionState) -> StopReason:
        while state.iterations < self.limits.max_iterations:
            state.iterations += 1

            # 1. Ask the model what to do next.
            # TODO(#9): make the messages fit in the context window here.
            state.llm_calls += 1
            reply, usage = await self._call_model(state.messages)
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
                    # TODO(#7): the tool registry will be called here. It validates and runs
                    # the call, records ToolCallPayload (#10), and returns tool errors as data.
                    observation = await self._run_tool(call)
                else:
                    budget_exhausted = True
                    observation = Observation(
                        call_id=call.id,
                        tool_name=call.name,
                        status="error",
                        error="not executed: tool call budget exhausted",
                    )
                    # TODO(#10): record the refused call here, as it never reaches the registry.
                state.messages.append(ToolMessage(observation=observation))

            if budget_exhausted:
                return "call_budget_exhausted"

        return "max_iterations"

    async def _call_model(self, messages: Sequence[Message]) -> tuple[AssistantMessage, TokenUsage]:
        # TODO(#7): also send the tool definitions from the registry.
        response = await self.llm.complete(messages)
        return response.message, response.usage

    # --- Placeholder, overridden in tests until the tool registry is available ---

    async def _run_tool(self, call: ToolCall) -> Observation:
        """TODO(#7): replace with the tool registry."""
        raise NotImplementedError("the tool registry is not available yet (#7)")
