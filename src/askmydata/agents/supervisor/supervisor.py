"""`Supervisor`: answers a question from start to end (F02).

Plans the question (#12), runs the plan with the specialized agents (#13, #14) and builds the
answer (#15). Every failure is raised as an `AgentError` (or `DelegationError`): a run never ends
with an empty or partial answer. See `docs/supervisor.md` and `docs/answer.md`.
"""

from askmydata.agents.base import RunContext
from askmydata.agents.supervisor.delegation import (
    AgentTeam,
    CapabilitiesLookup,
    DelegationLimits,
    Delegator,
)
from askmydata.agents.supervisor.planning import Planner
from askmydata.agents.supervisor.synthesis import Answer, Synthesizer
from askmydata.harness.trace import EventLog
from askmydata.llm import LLMAdapter


class Supervisor:
    """Answers questions. It keeps nothing between questions, so several can run at once."""

    def __init__(
        self,
        llm: LLMAdapter,
        agents: AgentTeam,
        capabilities_for: CapabilitiesLookup,
        trace: EventLog,
        limits: DelegationLimits | None = None,
    ) -> None:
        self.trace = trace
        self.planner = Planner(llm, trace)
        self.delegator = Delegator(agents, capabilities_for, trace, limits)
        self.synthesizer = Synthesizer(llm, trace)

    async def answer(self, question: str, data_source: str, context: RunContext) -> Answer:
        """Answer `question` about `data_source`, or raise `AgentError`.

        `context` is the user's session: delegations, statuses, decisions and the answer are
        recorded there; planning, each agent and the synthesis call run in child sessions.
        """
        plan = await self.planner.plan(question, context.child())
        outputs = await self.delegator.run(plan, question, data_source, context)
        return await self.synthesizer.synthesize(question, data_source, plan, outputs, context)
