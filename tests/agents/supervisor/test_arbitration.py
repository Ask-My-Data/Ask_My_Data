import pytest

from askmydata.agents.supervisor.delegation.arbitration import Decision, RetryBudget, decide
from askmydata.agents.supervisor.delegation.models import DelegationLimits
from askmydata.harness.models import ArbitrationCause

LIMITS = DelegationLimits(max_runs_per_input=2, max_validation_rounds=3, max_retries=4)


@pytest.mark.parametrize("cause", ["input_error", "unexpected_error"])
def test_causes_that_allow_no_retry_fail_at_once(cause: ArbitrationCause) -> None:
    budget = RetryBudget(4)

    assert decide(cause, 1, LIMITS, budget) == Decision("fail")
    assert budget.left == 4  # nothing used


def test_an_agent_error_is_retried_until_max_runs_per_input() -> None:
    budget = RetryBudget(4)

    assert decide("agent_error", 1, LIMITS, budget) == Decision("retry")
    assert decide("agent_error", 2, LIMITS, budget) == Decision("fail", "max_runs_per_input")
    assert budget.left == 3


def test_a_rejected_result_is_rerun_until_max_validation_rounds() -> None:
    budget = RetryBudget(4)

    assert decide("rejected_by_validator", 1, LIMITS, budget) == Decision("rerun_step")
    assert decide("rejected_by_validator", 2, LIMITS, budget) == Decision("rerun_step")
    assert decide("rejected_by_validator", 3, LIMITS, budget) == Decision(
        "fail", "max_validation_rounds"
    )
    assert budget.left == 2


@pytest.mark.parametrize("cause", ["agent_error", "rejected_by_validator"])
def test_an_empty_budget_forces_a_failure(cause: ArbitrationCause) -> None:
    assert decide(cause, 1, LIMITS, RetryBudget(0)) == Decision("fail", "max_retries")


def test_the_step_limit_is_checked_before_the_budget() -> None:
    # A failure that would fail anyway does not use the budget.
    budget = RetryBudget(1)

    assert decide("agent_error", 2, LIMITS, budget) == Decision("fail", "max_runs_per_input")
    assert budget.left == 1


def test_an_agent_error_whose_cause_is_not_retryable_fails_at_once() -> None:
    budget = RetryBudget(4)

    assert decide("agent_error", 1, LIMITS, budget, retryable=False) == Decision("fail")
    assert budget.left == 4  # nothing used
