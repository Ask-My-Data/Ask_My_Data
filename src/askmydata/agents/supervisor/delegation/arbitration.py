"""The arbitration policy: what follows a failed step or a rejected result (#14, ADR 0009).

A fixed rule in code, not a model call, so runs are reproducible and bounded. The run applies the
decision and records it (`tracking`).
"""

from dataclasses import dataclass
from typing import assert_never

from askmydata.agents.supervisor.delegation.models import DelegationLimits
from askmydata.harness.models import ArbitrationCause, ArbitrationDecision, ArbitrationLimit


@dataclass(frozen=True)
class Decision:
    """`limit` names the limit that forced a `fail`; it is empty when the cause allows no retry."""

    action: ArbitrationDecision
    limit: ArbitrationLimit | None = None


class RetryBudget:
    """The retries and reruns left for a whole plan (`DelegationLimits.max_retries`)."""

    def __init__(self, retries: int) -> None:
        self.left = retries

    def take(self) -> bool:
        """Use one retry, if any is left."""
        if self.left == 0:
            return False
        self.left -= 1
        return True


def decide(
    cause: ArbitrationCause,
    count: int,
    limits: DelegationLimits,
    budget: RetryBudget,
    *,
    retryable: bool = True,
) -> Decision:
    """Decide after a failure. Uses one unit of `budget` when the decision is not `fail`.

    `count` is what the cause's limit counts: the runs of the step in a row for `agent_error`,
    the checks of the result for `rejected_by_validator`. `retryable` says whether the root
    cause of an `agent_error` can pass on a new run (`askmydata.errors.is_retryable`).
    """
    match cause:
        case "input_error" | "unexpected_error":
            # The same inputs would fail the same way, and a bug must not be hidden by a retry.
            return Decision("fail")
        case "agent_error" if not retryable:
            # A missing API key or a reply cut off at the token limit fails the same way again.
            return Decision("fail")
        case "agent_error":
            action: ArbitrationDecision = "retry"
            limit: ArbitrationLimit = "max_runs_per_input"
            maximum = limits.max_runs_per_input
        case "rejected_by_validator":
            action = "rerun_step"
            limit = "max_validation_rounds"
            maximum = limits.max_validation_rounds
        case _:
            assert_never(cause)
    if count >= maximum:
        return Decision("fail", limit)
    if not budget.take():
        return Decision("fail", "max_retries")
    return Decision(action)
