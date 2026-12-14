"""The Validator agent (F03, #20): checks that a SQL result answers its task.

- `validator`: `Validator`, the agent: code checks, then one model call for the verdict;
- `checks`: the deterministic checks run by code before the model;
- `request`: the JSON message sent to the model.

See `docs/validator.md` and ADR 0011.
"""

from askmydata.agents.validator.checks import Finding, run_checks
from askmydata.agents.validator.validator import (
    InvalidVerdictError,
    Validator,
    ValidatorReply,
    combine,
)

__all__ = [
    "Finding",
    "InvalidVerdictError",
    "Validator",
    "ValidatorReply",
    "combine",
    "run_checks",
]
