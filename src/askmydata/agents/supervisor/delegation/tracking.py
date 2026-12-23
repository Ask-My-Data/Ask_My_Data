"""What a plan run records: the status and attempts of each step, and its trace events.

Every event goes to the supervisor's own session (the user's session), with actor `supervisor`.
"""

from collections.abc import Sequence
from typing import Any, Literal

from pydantic import JsonValue

from askmydata.agents.contracts import Contract, SQLAnalystOutput, ValidatorInput
from askmydata.agents.supervisor.delegation.arbitration import Decision
from askmydata.agents.supervisor.delegation.errors import StepFailedError
from askmydata.agents.supervisor.planning.plan import SubTask
from askmydata.errors import error_code
from askmydata.harness.models import (
    ArbitrationCause,
    ArbitrationPayload,
    DelegationEndedPayload,
    DelegationStartedPayload,
    ErrorPayload,
    EventPayload,
    StepStatus,
    StepStatusPayload,
)
from askmydata.harness.trace import EventLog

AGENT_NAME = "supervisor"

FINISHED: frozenset[StepStatus] = frozenset({"done", "failed", "cancelled"})


class Tracker:
    """The status and attempt count of every step of one plan run, recorded as they change."""

    def __init__(self, trace: EventLog, session_id: str, steps: Sequence[SubTask]) -> None:
        self.trace = trace
        self.session_id = session_id
        self.statuses: dict[str, StepStatus] = {}
        self.attempts = {step.id: 0 for step in steps}
        for step in steps:
            self.set_status(step, "pending")

    def set_status(self, step: SubTask, status: StepStatus) -> None:
        self.statuses[step.id] = status
        self.record(
            StepStatusPayload(step_id=step.id, status=status, attempt=self.attempts[step.id])
        )

    def is_finished(self, step: SubTask) -> bool:
        return self.statuses[step.id] in FINISHED

    def cancel_if_unfinished(self, step: SubTask) -> None:
        """Mark a step stopped by another step's failure; a finished status is kept."""
        if not self.is_finished(step):
            self.set_status(step, "cancelled")

    def start_attempt(self, step: SubTask) -> int:
        """Count a new run of the step and mark it `running`."""
        self.attempts[step.id] += 1
        self.set_status(step, "running")
        return self.attempts[step.id]

    def delegation_started(
        self, step: SubTask, child_session_id: str, depth: int, request: Contract
    ) -> None:
        self.record(
            DelegationStartedPayload(
                step_id=step.id,
                agent=step.agent,
                reason=step.reason,
                child_session_id=child_session_id,
                depth=depth,
                attempt=self.attempts[step.id],
                input=traced(request),
            )
        )

    def delegation_ended(
        self,
        step: SubTask,
        status: Literal["done", "failed", "cancelled"],
        duration_ms: float,
        output: Contract | None = None,
        error_type: str | None = None,
    ) -> None:
        self.record(
            DelegationEndedPayload(
                step_id=step.id,
                status=status,
                attempt=self.attempts[step.id],
                duration_ms=duration_ms,
                output=traced(output) if output else None,
                error_type=error_type,
            )
        )

    def arbitration(
        self,
        step: SubTask,
        cause: ArbitrationCause,
        decision: Decision,
        *,
        error: BaseException | None = None,
        reasons: tuple[str, ...] = (),
        target: str | None = None,
    ) -> None:
        """Record a decision. `target` is the step run again, or the step whose result was
        rejected; it defaults to the step itself for a `retry`."""
        if target is None and decision.action == "retry":
            target = step.id
        self.record(
            ArbitrationPayload(
                step_id=step.id,
                attempt=max(self.attempts[step.id], 1),
                cause=cause,
                error_type=type(error).__name__ if error else None,
                reasons=reasons,
                decision=decision.action,
                target_step_id=target,
                limit=decision.limit,
            )
        )

    def failed(self, step: SubTask, failure: StepFailedError) -> None:
        """Mark the step failed and record why, before `failure` is raised."""
        self.set_status(step, "failed")
        self.record(error_event(failure))

    def record(self, payload: EventPayload) -> None:
        self.trace.record(self.session_id, AGENT_NAME, payload)


def traced(contract: Contract) -> dict[str, JsonValue]:
    """A contract as recorded in a delegation event, with the rows of a query replaced by their
    count. The rows are already in the trace once, in the SQL Analyst's tool call that ran the
    query, which the child session links to.
    """
    if not isinstance(contract, SQLAnalystOutput | ValidatorInput):
        return contract.model_dump(mode="json")
    dump: dict[str, Any] = contract.model_dump(mode="json", exclude={"query": {"result": {"rows"}}})
    dump["query"]["result"]["row_count"] = len(contract.query.result.rows)
    return dump


def error_event(error: Exception) -> ErrorPayload:
    """Messages here are written by the supervisor (step ids, source names), not by tools."""
    return ErrorPayload(error_type=type(error).__name__, message=str(error), code=error_code(error))
