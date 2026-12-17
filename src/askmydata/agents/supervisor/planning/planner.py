"""Request decomposition: the supervisor's model turns a question into a checked `Plan`.

The model answers with the plan as JSON in its final message (ADR 0003). An invalid plan is sent
back with the list of errors for one correction; if the correction is still invalid, planning
fails with `AgentError` (`structured`). Every step is in the trace: the model calls through the
loop, rejected plans as `error` events, and the accepted plan as a `plan` event.
"""

from __future__ import annotations

from importlib.resources import files

from askmydata.agents.base import RunContext
from askmydata.agents.supervisor.planning.plan import Plan
from askmydata.agents.supervisor.structured import InvalidReplyError, ask_json, read_json
from askmydata.harness.loop import AgentLoop, LoopLimits
from askmydata.harness.models import AssistantMessage
from askmydata.harness.tools import ToolRegistry
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter

AGENT_NAME = "supervisor"

PLANNER_LIMITS = LoopLimits(max_iterations=1, max_tool_calls=0)
"""Planning is one model reply per attempt; the planner has no tools."""


def planner_prompt() -> str:
    return (
        files("askmydata.agents.supervisor.planning")
        .joinpath("prompts/planner.md")
        .read_text("utf-8")
    )


class InvalidPlanError(InvalidReplyError):
    """The model's reply is not a valid plan. The message lists every problem."""

    code = "invalid_plan"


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
        plan = await ask_json(
            self.loop, self.trace, state, parse_plan, what="plan", activity="planning"
        )
        self.trace.record(state.id, AGENT_NAME, plan.to_payload())
        return plan


def parse_plan(reply: AssistantMessage) -> Plan:
    """Read the plan from the model's final message; a Markdown code fence is accepted."""
    return read_json(reply, Plan, InvalidPlanError)
