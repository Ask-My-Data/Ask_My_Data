"""Delegation: run the steps of a plan with the specialized agents (#13), track them and arbitrate
their failures (#14).

Code, not the model, runs the plan: each step starts as soon as the steps it depends on are done,
gets an input built from their outputs, and runs in its own session, linked to the user's
session. SQL only runs on the data source the question is about. Each step has a status, and
when an agent fails or the validator rejects a result, a fixed policy decides between a retry, a
rerun of the rejected step or an explicit failure, within bounded limits. Every delegation,
status change and decision is in the trace. Rules and reasons: `docs/supervisor.md`, ADR 0009.

Modules:

- `delegator`: `Delegator`, the entry point;
- `models`: the agent team, limits and output types;
- `errors`: the errors a run can raise;
- `inputs`: how each agent's input is built from the outputs of its dependencies;
- `tracking`: step statuses, attempts and the trace events of a run;
- `arbitration`: the policy that decides what follows a failure;
- `plan_run`: one run of a plan.
"""

from askmydata.agents.supervisor.delegation.delegator import Delegator
from askmydata.agents.supervisor.delegation.errors import (
    DelegationDepthError,
    DelegationError,
    ResultRejectedError,
    StepFailedError,
)
from askmydata.agents.supervisor.delegation.inputs import merge_contexts
from askmydata.agents.supervisor.delegation.models import (
    AgentTeam,
    CapabilitiesLookup,
    DelegationLimits,
    StepOutput,
)

__all__ = [
    "AgentTeam",
    "CapabilitiesLookup",
    "DelegationDepthError",
    "DelegationError",
    "DelegationLimits",
    "Delegator",
    "ResultRejectedError",
    "StepFailedError",
    "StepOutput",
    "merge_contexts",
]
