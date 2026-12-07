"""Request decomposition: the supervisor's model turns a question into a checked `Plan`.

The model answers with the plan as JSON in its final message (ADR 0003). An invalid plan is sent
back with the list of errors for one correction; if the correction is still invalid, planning
fails with `AgentError`. Every step is in the trace: the model calls through the loop, rejected
plans as `error` events, and the accepted plan as a `plan` event.
"""

from __future__ import annotations

import re
from importlib.resources import files

from pydantic import ValidationError

from askmydata.agents.base import AgentError, RunContext
from askmydata.agents.supervisor.plan import Plan
from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import AssistantMessage, ErrorPayload, SessionState
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter, LLMError

AGENT_NAME = "supervisor"

MAX_CORRECTIONS = 1
"""Correction attempts after an invalid plan, as for every agent (docs/agent-contracts.md)."""

MAX_ERROR_MESSAGE = 500
"""Plan errors quote step ids written by the model: keep them short in the trace."""

PLANNER_LIMITS = LoopLimits(max_iterations=1, max_tool_calls=0)
"""Planning is one model reply per attempt; the planner has no tools."""

FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def planner_prompt() -> str:
    return files("askmydata.agents.supervisor").joinpath("prompts/planner.md").read_text("utf-8")


class InvalidPlanError(ValueError):
    """The model's reply is not a valid plan. The message lists every problem."""


class Planner:
    """Turns a question into a `Plan`. It keeps nothing between requests."""

    def __init__(self, llm: LLMAdapter, trace: EventLog) -> None:
        self.trace = trace
        self.loop = AgentLoop(
            AGENT_NAME, llm, ToolRegistry(), trace, PLANNER_LIMITS, system_prompt=planner_prompt()
        )

    async def plan(self, question: str, context: RunContext) -> Plan:
        """Return a checked plan for `question`, or raise `AgentError`.

        `context` is the planning run's own context, a child of the user's session.
        """
        state = context.new_session()
        state.start_turn(question)
        corrections = 0
        while True:
            reply = await self._reply(state)
            try:
                plan = parse_plan(reply)
            except InvalidPlanError as error:
                message = str(error)[:MAX_ERROR_MESSAGE]
                rejected = ErrorPayload(error_type=type(error).__name__, message=message)
                self.trace.record(state.id, AGENT_NAME, rejected)
                if corrections == MAX_CORRECTIONS:
                    raise AgentError(f"no valid plan after correction: {message}") from error
                corrections += 1
                state.start_turn(correction_request(message))
                continue
            self.trace.record(state.id, AGENT_NAME, plan.to_payload())
            return plan

    async def _reply(self, state: SessionState) -> AssistantMessage:
        try:
            stop_reason = await self.loop.run(state)
        except LLMError as error:
            raise AgentError(f"the planning model call failed: {error}") from error
        reply = state.messages[-1]
        if stop_reason != "final_answer" or not isinstance(reply, AssistantMessage):
            raise AgentError(f"planning stopped without a plan ({stop_reason})")
        return reply


def parse_plan(reply: AssistantMessage) -> Plan:
    """Read the plan from the model's final message; a Markdown code fence is accepted."""
    text = (reply.content or "").strip()
    fenced = FENCE.match(text)
    if fenced:
        text = fenced.group(1)
    try:
        return Plan.model_validate_json(text)
    except ValidationError as error:
        raise InvalidPlanError(_describe(error)) from None


def correction_request(errors: str) -> str:
    return (
        f"Your plan is invalid: {errors}\n"
        "Reply with the corrected plan only, as one JSON object that follows the rules."
    )


def _describe(error: ValidationError) -> str:
    problems = []
    for item in error.errors(include_url=False):
        location = ".".join(str(part) for part in item["loc"])
        message = item["msg"].removeprefix("Value error, ")
        problems.append(f"{location}: {message}" if location else message)
    return "; ".join(problems)
