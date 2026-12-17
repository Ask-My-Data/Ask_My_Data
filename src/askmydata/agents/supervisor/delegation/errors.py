"""The errors a plan run can raise. All of them are `AgentError`s."""

from collections.abc import Sequence

from askmydata.agents.base import AgentError


class DelegationError(AgentError):
    """The plan could not be run to the end. Retries already happened inside the run."""

    code = "delegation_failed"
    retryable = False
    user_message = "The plan to answer the question could not be carried out."


class DelegationDepthError(DelegationError):
    """Delegating would go deeper than `DelegationLimits.max_depth`."""

    code = "delegation_too_deep"
    user_message = "The question needed more nested delegations than allowed."


class StepFailedError(DelegationError):
    """A step of the plan failed; the run stopped."""

    code = "step_failed"
    user_message = "A step of the plan failed after the allowed retries."

    def __init__(self, step_id: str, reason: str) -> None:
        super().__init__(f"step {step_id!r} failed: {reason}")
        self.step_id = step_id


class ResultRejectedError(StepFailedError):
    """The validator still rejected a result after the last allowed rerun.

    The validator's reasons are kept on the error but not in its message: they are written by a
    model and are already in the trace (`arbitration` and `delegation_ended` events).
    """

    code = "result_rejected"
    user_message = "The result could not be verified, so no answer is given."

    def __init__(self, step_id: str, checked_step_id: str, rounds: int, reasons: Sequence[str]):
        super().__init__(
            step_id,
            f"the validator rejected the result of step {checked_step_id!r} "
            f"after {rounds} round(s)",
        )
        self.checked_step_id = checked_step_id
        self.reasons = tuple(reasons)
