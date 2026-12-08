"""Delegation: run the steps of a plan with the specialized agents (#13).

Code, not the model, runs the plan: each step starts as soon as the steps it depends on are done,
gets an input built from their outputs, and runs in its own session, linked to the user's
session. SQL only runs on the data source the question is about. Every delegation is recorded in
the trace before and after it runs. Rules and reasons: `docs/supervisor.md`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, assert_never

from pydantic import Field, JsonValue

from askmydata.agents.base import Agent, AgentError, RunContext
from askmydata.agents.contracts import (
    Contract,
    DataContext,
    DiscoveryInput,
    DiscoveryOutput,
    SQLAnalystInput,
    SQLAnalystOutput,
    ValidatorInput,
    ValidatorOutput,
)
from askmydata.agents.supervisor.plan import Plan, SubTask
from askmydata.connectors import Capabilities, Table
from askmydata.harness.models import (
    DelegationEndedPayload,
    DelegationStartedPayload,
    ErrorPayload,
    EventPayload,
    Record,
)
from askmydata.harness.trace import EventLog

AGENT_NAME = "supervisor"

DEFAULT_MAX_DEPTH = 2
"""Agents do not delegate today (depth 1); the limit stops any future delegation loop."""

DEFAULT_MAX_PARALLEL = 4
"""Agents running at once for one question, to bound concurrent model calls."""

StepOutput = DiscoveryOutput | SQLAnalystOutput | ValidatorOutput

CapabilitiesLookup = Callable[[str], Capabilities]
"""Returns the capabilities of a data source by name, or raises `LookupError`.

Given by the application (connector registry), so the supervisor never depends on a connector.
"""


class DelegationLimits(Record):
    max_depth: int = Field(default=DEFAULT_MAX_DEPTH, ge=1)
    max_parallel: int = Field(default=DEFAULT_MAX_PARALLEL, ge=1)


class DelegationError(AgentError):
    """The plan could not be run to the end."""


class DelegationDepthError(DelegationError):
    """Delegating would go deeper than `DelegationLimits.max_depth`."""


class StepFailedError(DelegationError):
    """A step of the plan failed; the run stopped."""

    def __init__(self, step_id: str, reason: str) -> None:
        super().__init__(f"step {step_id!r} failed: {reason}")
        self.step_id = step_id


@dataclass(frozen=True)
class AgentTeam:
    """The specialized agents the supervisor delegates to."""

    discovery: Agent[DiscoveryInput, DiscoveryOutput]
    sql_analyst: Agent[SQLAnalystInput, SQLAnalystOutput]
    validator: Agent[ValidatorInput, ValidatorOutput]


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
        """
        if context.depth + 1 > self.limits.max_depth:
            error = DelegationDepthError(
                f"delegating from depth {context.depth} would exceed the limit "
                f"of {self.limits.max_depth}"
            )
            self.trace.record(context.session_id, AGENT_NAME, _error(error))
            raise error
        return await _PlanRun(self, plan, question, data_source, context).execute()


class _PlanRun:
    """The state of one plan run: step tasks and the inputs given to the SQL Analyst."""

    def __init__(
        self,
        delegator: Delegator,
        plan: Plan,
        question: str,
        data_source: str,
        context: RunContext,
    ) -> None:
        self.delegator = delegator
        self.plan = plan
        self.question = question
        self.data_source = data_source
        self.context = context
        self.tasks: dict[str, asyncio.Task[StepOutput]] = {}
        self.sql_inputs: dict[str, SQLAnalystInput] = {}
        self.slots = asyncio.Semaphore(delegator.limits.max_parallel)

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
        return {step_id: task.result() for step_id, task in self.tasks.items()}

    async def _step(self, step: SubTask) -> StepOutput:
        outputs = {dependency: await self.tasks[dependency] for dependency in step.depends_on}
        try:
            match step.agent:
                case "discovery":
                    request = DiscoveryInput(question=step.task)
                    return await self._delegate(step, self.delegator.agents.discovery, request)
                case "sql_analyst":
                    sql_input = self._sql_analyst_input(step, outputs)
                    self.sql_inputs[step.id] = sql_input
                    return await self._delegate(step, self.delegator.agents.sql_analyst, sql_input)
                case "validator":
                    check = self._validator_input(outputs)
                    return await self._delegate(step, self.delegator.agents.validator, check)
                case _:
                    assert_never(step.agent)
        except _InputError as error:
            failure = StepFailedError(step.id, str(error))
            self._record(_error(failure))
            raise failure from None

    async def _delegate[InputT: Contract, OutputT: Contract](
        self, step: SubTask, agent: Agent[InputT, OutputT], request: InputT
    ) -> OutputT:
        child = self.context.child()
        async with self.slots:
            self._record(
                DelegationStartedPayload(
                    step_id=step.id,
                    agent=step.agent,
                    reason=step.reason,
                    child_session_id=child.session_id,
                    depth=child.depth,
                    input=_traced(request),
                )
            )
            start = time.perf_counter()
            try:
                output = await agent.run(request, child)
            except asyncio.CancelledError:
                self._ended(step, "cancelled", start)
                raise
            except AgentError as error:
                self._ended(step, "failed", start, error_type=type(error).__name__)
                raise StepFailedError(step.id, str(error)) from error
            except Exception as error:
                self._ended(step, "failed", start, error_type=type(error).__name__)
                raise
            self._ended(step, "done", start, output=output)
            return output

    def _sql_analyst_input(self, step: SubTask, outputs: dict[str, StepOutput]) -> SQLAnalystInput:
        found = [
            output.context for output in outputs.values() if isinstance(output, DiscoveryOutput)
        ]
        context = merge_contexts(found)
        if context.data_source != self.data_source:
            raise _InputError(
                f"its discovery steps found the data source {context.data_source!r}, "
                f"but the question is about {self.data_source!r}"
            )
        try:
            capabilities = self.delegator.capabilities_for(context.data_source)
        except LookupError:
            raise _InputError(f"unknown data source {context.data_source!r}") from None
        return SQLAnalystInput(task=step.task, context=context, capabilities=capabilities)

    def _validator_input(self, outputs: dict[str, StepOutput]) -> ValidatorInput:
        # The plan rules guarantee exactly one sql_analyst dependency.
        [(sql_step, analysis)] = [
            (step_id, output)
            for step_id, output in outputs.items()
            if isinstance(output, SQLAnalystOutput)
        ]
        sql_input = self.sql_inputs[sql_step]
        return ValidatorInput(
            question=self.question,
            task=sql_input.task,
            context=sql_input.context,
            query=analysis.query,
            analysis=analysis.analysis,
        )

    def _ended(
        self,
        step: SubTask,
        status: Literal["done", "failed", "cancelled"],
        start: float,
        output: Contract | None = None,
        error_type: str | None = None,
    ) -> None:
        self._record(
            DelegationEndedPayload(
                step_id=step.id,
                status=status,
                duration_ms=(time.perf_counter() - start) * 1000,
                output=_traced(output) if output else None,
                error_type=error_type,
            )
        )

    def _record(self, payload: EventPayload) -> None:
        self.delegator.trace.record(self.context.session_id, AGENT_NAME, payload)


class _InputError(Exception):
    """The input of a step cannot be built from the outputs of its dependencies."""


def merge_contexts(contexts: Sequence[DataContext]) -> DataContext:
    """One context from several discovery steps, which must have found the same data source."""
    sources = sorted({context.data_source for context in contexts})
    if len(sources) != 1:
        raise _InputError(f"its discovery steps found different data sources: {sources}")
    tables: dict[str, Table] = {}
    for context in contexts:
        for table in context.tables:
            tables[table.name] = _merge_tables(tables.get(table.name), table)
    definitions = tuple(dict.fromkeys(d for context in contexts for d in context.definitions))
    return DataContext(
        data_source=sources[0], tables=tuple(tables.values()), definitions=definitions
    )


def _merge_tables(known: Table | None, table: Table) -> Table:
    """The relevant columns found by every discovery step, in the order they were found."""
    if known is None:
        return table
    names = {column.name for column in known.columns}
    return known.model_copy(
        update={
            "columns": known.columns + tuple(c for c in table.columns if c.name not in names),
            "primary_key": known.primary_key or table.primary_key,
            "foreign_keys": tuple(dict.fromkeys(known.foreign_keys + table.foreign_keys)),
        }
    )


def _traced(contract: Contract) -> dict[str, JsonValue]:
    """A contract as recorded in a delegation event, with the rows of a query replaced by their
    count. The rows are already in the trace once, in the SQL Analyst's tool call that ran the
    query, which the child session links to.
    """
    if not isinstance(contract, SQLAnalystOutput | ValidatorInput):
        return contract.model_dump(mode="json")
    dump: dict[str, Any] = contract.model_dump(mode="json", exclude={"query": {"result": {"rows"}}})
    dump["query"]["result"]["row_count"] = len(contract.query.result.rows)
    return dump


def _error(error: Exception) -> ErrorPayload:
    """Messages here are written by the supervisor (step ids, source names), not by tools."""
    return ErrorPayload(error_type=type(error).__name__, message=str(error))
