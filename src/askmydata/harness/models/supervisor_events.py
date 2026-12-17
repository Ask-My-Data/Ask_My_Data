"""Trace payloads recorded by the supervisor: plan, delegations, statuses, arbitration, outcome.

See `docs/supervisor.md` and `docs/traces.md`.
"""

from typing import Literal

from pydantic import Field, JsonValue

from askmydata.harness.models.base import NonEmptyStr, Record


class PlannedStep(Record):
    """A step of a supervisor plan, as recorded. The agent names are checked by the supervisor."""

    id: NonEmptyStr
    agent: NonEmptyStr
    task: NonEmptyStr
    reason: NonEmptyStr
    depends_on: tuple[NonEmptyStr, ...] = ()


class PlanPayload(Record):
    """The supervisor accepted a plan for the question."""

    type: Literal["plan"] = "plan"
    steps: tuple[PlannedStep, ...] = Field(min_length=1)


class DelegationStartedPayload(Record):
    """The supervisor gave a plan step to an agent, which runs in session `child_session_id`.

    `attempt` counts the runs of the step: retries and reruns after a rejection add one.
    """

    type: Literal["delegation_started"] = "delegation_started"
    step_id: NonEmptyStr
    agent: NonEmptyStr
    reason: NonEmptyStr
    child_session_id: NonEmptyStr
    depth: int = Field(ge=1)
    attempt: int = Field(default=1, ge=1)
    input: dict[str, JsonValue]


class DelegationEndedPayload(Record):
    """A delegated step finished. `output` is set when done, `error_type` when it failed."""

    type: Literal["delegation_ended"] = "delegation_ended"
    step_id: NonEmptyStr
    status: Literal["done", "failed", "cancelled"]
    attempt: int = Field(default=1, ge=1)
    duration_ms: float = Field(ge=0)
    output: dict[str, JsonValue] | None = None
    error_type: NonEmptyStr | None = None


StepStatus = Literal["pending", "running", "done", "failed", "cancelled"]
"""`pending`: waiting for its dependencies (or for a rerun of the step it checks); `cancelled`:
stopped, or never started, because another step failed."""


class StepStatusPayload(Record):
    """The status of a plan step changed. `attempt` is 0 until the step first runs."""

    type: Literal["step_status"] = "step_status"
    step_id: NonEmptyStr
    status: StepStatus
    attempt: int = Field(ge=0)


ArbitrationCause = Literal[
    "agent_error", "rejected_by_validator", "input_error", "unexpected_error"
]
ArbitrationDecision = Literal["retry", "rerun_step", "fail"]
ArbitrationLimit = Literal["max_runs_per_input", "max_validation_rounds", "max_retries"]


class ArbitrationPayload(Record):
    """What the supervisor decided after a step failed or its result was rejected.

    `target_step_id` is the step run again (`retry`: the step itself; `rerun_step`: the step whose
    result was rejected). `limit` names the limit that forced a `fail`, if any. `reasons` are the
    validator's, for a rejection.
    """

    type: Literal["arbitration"] = "arbitration"
    step_id: NonEmptyStr
    attempt: int = Field(ge=1)
    cause: ArbitrationCause
    error_type: NonEmptyStr | None = None
    reasons: tuple[NonEmptyStr, ...] = ()
    decision: ArbitrationDecision
    target_step_id: NonEmptyStr | None = None
    limit: ArbitrationLimit | None = None


class AnswerPayload(Record):
    """The supervisor's final answer (`docs/answer.md`), with query rows replaced by `row_count`.

    `verification` is repeated outside `answer` so a trace can be filtered without reading it.
    """

    type: Literal["answer"] = "answer"
    verification: Literal["verified", "unverified", "not_applicable"]
    answer: dict[str, JsonValue]


class FailurePayload(Record):
    """The question ended without an answer: what the user was told, and the error behind it.

    The counterpart of `answer`: a question's session ends with one or the other
    (`docs/errors.md`). `message` is the safe user message, never the exception's own text.
    """

    type: Literal["failure"] = "failure"
    code: NonEmptyStr
    error_type: NonEmptyStr
    message: NonEmptyStr
    retryable: bool
