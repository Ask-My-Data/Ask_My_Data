"""`Delegator`: the entry point that runs plans."""

from askmydata.agents.base import RunContext
from askmydata.agents.supervisor.delegation.errors import DelegationDepthError
from askmydata.agents.supervisor.delegation.models import (
    AgentTeam,
    CapabilitiesLookup,
    DelegationLimits,
    StepOutput,
)
from askmydata.agents.supervisor.delegation.plan_run import PlanRun
from askmydata.agents.supervisor.delegation.tracking import AGENT_NAME, Tracker, error_event
from askmydata.agents.supervisor.planning.plan import Plan
from askmydata.harness.trace import EventLog


class Delegator:
    """Runs plans. It keeps nothing between runs, so several questions can run at once."""

    def __init__(
        self,
        agents: AgentTeam,
        capabilities_for: CapabilitiesLookup,
        trace: EventLog,
        limits: DelegationLimits | None = None,
    ) -> None:
        self.agents = agents
        self.capabilities_for = capabilities_for
        self.trace = trace
        self.limits = limits or DelegationLimits()

    async def run(
        self, plan: Plan, question: str, data_source: str, context: RunContext
    ) -> dict[str, StepOutput]:
        """Run every step and return their outputs by step id, or raise `DelegationError`.

        `data_source` is the source the user asked about: a SQL step fails if its discovery steps
        found another one. `context` is the supervisor's own context: its session receives the
        delegation events, and each step runs in a child context.

        The output of a `sql_analyst` step is its last one, the one its validator checked last.
        A validator output is `valid` or `uncertain`: a result still `invalid` after the last
        rerun raises `ResultRejectedError`.
        """
        if context.depth + 1 > self.limits.max_depth:
            error = DelegationDepthError(
                f"delegating from depth {context.depth} would exceed the limit "
                f"of {self.limits.max_depth}"
            )
            self.trace.record(context.session_id, AGENT_NAME, error_event(error))
            raise error
        tracker = Tracker(self.trace, context.session_id, plan.steps)
        run = PlanRun(
            self.agents,
            self.capabilities_for,
            self.limits,
            tracker,
            plan,
            question,
            data_source,
            context,
        )
        return await run.execute()
