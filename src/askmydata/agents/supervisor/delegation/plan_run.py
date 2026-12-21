"""One run of a plan: runs its steps in dependency order and applies the arbitration decisions."""

import asyncio
import time
from typing import assert_never

from askmydata.agents.base import Agent, AgentError, RunContext
from askmydata.agents.contracts import (
    Contract,
    DiscoveryInput,
    SQLAnalystInput,
    ValidatorOutput,
)
from askmydata.agents.supervisor.delegation.arbitration import RetryBudget, decide
from askmydata.agents.supervisor.delegation.errors import ResultRejectedError, StepFailedError
from askmydata.agents.supervisor.delegation.inputs import (
    StepInputError,
    checked_step,
    sql_analyst_input,
    validator_input,
)
from askmydata.agents.supervisor.delegation.models import (
    AgentTeam,
    CapabilitiesLookup,
    DelegationLimits,
    StepOutput,
)
from askmydata.agents.supervisor.delegation.tracking import Tracker
from askmydata.agents.supervisor.planning.plan import Plan, SubTask
from askmydata.errors import is_retryable, root_cause


class PlanRun:
    """The state of one plan run: step tasks, outputs, SQL inputs and the retry budget."""

    def __init__(
        self,
        agents: AgentTeam,
        capabilities_for: CapabilitiesLookup,
        limits: DelegationLimits,
        tracker: Tracker,
        plan: Plan,
        question: str,
        data_source: str,
        context: RunContext,
    ) -> None:
        self.agents = agents
        self.capabilities_for = capabilities_for
        self.limits = limits
        self.tracker = tracker
        self.plan = plan
        self.steps = {step.id: step for step in plan.steps}
        self.question = question
        self.data_source = data_source
        self.context = context
        self.tasks: dict[str, asyncio.Task[StepOutput]] = {}
        self.outputs: dict[str, StepOutput] = {}
        self.sql_inputs: dict[str, SQLAnalystInput] = {}
        self.budget = RetryBudget(limits.max_retries)
        self.slots = asyncio.Semaphore(limits.max_parallel)

    async def execute(self) -> dict[str, StepOutput]:
        try:
            async with asyncio.TaskGroup() as group:
                # Steps are in dependency order, so every task a step waits for already exists.
                for step in self.plan.steps:
                    self.tasks[step.id] = group.create_task(self._step(step))
        except ExceptionGroup as failures:
            # The first failure stopped the run; the others are its consequences or were
            # cancelled, and all of them are in the trace.
            raise failures.exceptions[0] from None
        return {step.id: self.outputs[step.id] for step in self.plan.steps}

    async def _step(self, step: SubTask) -> StepOutput:
        try:
            outputs = {dependency: await self.tasks[dependency] for dependency in step.depends_on}
            output = await self._run_step(step, outputs)
        except BaseException:
            # A dependency failed, or another step failed while this one waited or ran.
            self.tracker.cancel_if_unfinished(step)
            raise
        self.outputs[step.id] = output
        self.tracker.set_status(step, "done")
        return output

    async def _run_step(self, step: SubTask, outputs: dict[str, StepOutput]) -> StepOutput:
        try:
            match step.agent:
                case "discovery":
                    request = DiscoveryInput(question=step.task)
                    return await self._run_agent(step, self.agents.discovery, request)
                case "sql_analyst":
                    sql_input = sql_analyst_input(
                        step, outputs, self.data_source, self.capabilities_for
                    )
                    self.sql_inputs[step.id] = sql_input
                    return await self._run_agent(step, self.agents.sql_analyst, sql_input)
                case "validator":
                    return await self._validate(step, outputs)
                case _:
                    assert_never(step.agent)
        except StepInputError as error:
            self.tracker.arbitration(
                step, "input_error", decide("input_error", 0, self.limits, self.budget)
            )
            failure = StepFailedError(step.id, str(error))
            self.tracker.failed(step, failure)
            raise failure from None

    async def _run_agent[InputT: Contract, OutputT: Contract](
        self, step: SubTask, agent: Agent[InputT, OutputT], request: InputT
    ) -> OutputT:
        """Run the step until its agent returns an output, retrying `AgentError` within limits.

        The step stays `running` on success: the caller decides when it is done.
        """
        tries = 0
        while True:
            tries += 1
            self.tracker.start_attempt(step)
            try:
                return await self._delegate(step, agent, request)
            except AgentError as error:
                cause = root_cause(error)  # only a retryable cause can pass on a new run
                decision = decide(
                    "agent_error", tries, self.limits, self.budget, retryable=is_retryable(cause)
                )
                self.tracker.arbitration(step, "agent_error", decision, error=cause)
                if decision.action == "fail":
                    failure = StepFailedError(step.id, str(error))
                    self.tracker.failed(step, failure)
                    raise failure from error
            except Exception as error:
                decision = decide("unexpected_error", tries, self.limits, self.budget)
                self.tracker.arbitration(step, "unexpected_error", decision, error=error)
                self.tracker.set_status(step, "failed")
                raise

    async def _validate(self, step: SubTask, outputs: dict[str, StepOutput]) -> ValidatorOutput:
        """Check the result of the step's `sql_analyst` dependency, and have it rerun with the
        validator's reasons while it is rejected and the limits allow it."""
        checked_id, analysis = checked_step(outputs)
        checked = self.steps[checked_id]
        rounds = 0
        while True:
            rounds += 1
            check = validator_input(self.question, self.sql_inputs[checked_id], analysis)
            verdict = await self._run_agent(step, self.agents.validator, check)
            if verdict.verdict != "invalid":
                return verdict

            decision = decide("rejected_by_validator", rounds, self.limits, self.budget)
            self.tracker.arbitration(
                step,
                "rejected_by_validator",
                decision,
                reasons=verdict.reasons,
                target=checked_id,
            )
            if decision.action == "fail":
                failure = ResultRejectedError(step.id, checked_id, rounds, verdict.reasons)
                self.tracker.failed(step, failure)
                raise failure

            self.tracker.set_status(step, "pending")  # waits for the new result
            rerun = self.sql_inputs[checked_id].model_copy(update={"feedback": verdict.reasons})
            self.sql_inputs[checked_id] = rerun
            try:
                analysis = await self._run_agent(checked, self.agents.sql_analyst, rerun)
            except BaseException:
                # The checked step's own task has already returned: only this one can mark it.
                self.tracker.cancel_if_unfinished(checked)
                raise
            self.outputs[checked_id] = analysis
            self.tracker.set_status(checked, "done")

    async def _delegate[InputT: Contract, OutputT: Contract](
        self, step: SubTask, agent: Agent[InputT, OutputT], request: InputT
    ) -> OutputT:
        """One run of the step's agent in a child session, recorded before and after."""
        child = self.context.child()
        async with self.slots:
            self.tracker.delegation_started(step, child.session_id, child.depth, request)
            start = time.perf_counter()
            try:
                output: OutputT = await agent.run(request, child)
            except asyncio.CancelledError:
                self.tracker.delegation_ended(step, "cancelled", _since(start))
                raise
            except Exception as error:
                self.tracker.delegation_ended(
                    step, "failed", _since(start), error_type=type(error).__name__
                )
                raise
            self.tracker.delegation_ended(step, "done", _since(start), output=output)
            return output


def _since(start: float) -> float:
    return (time.perf_counter() - start) * 1000
