"""The supervisor: plans a question, delegates its sub-tasks and builds the answer (F02).

- `supervisor`: `Supervisor`, the entry point that chains the three stages;
- `planning`: the question becomes a checked plan (#12);
- `delegation`: the plan runs with the specialized agents, tracked and arbitrated (#13, #14);
- `synthesis`: the outputs become the final answer (#15);
- `structured`: JSON replies of the supervisor's model, shared by planning and synthesis.
"""

from askmydata.agents.supervisor.delegation import (
    AgentTeam,
    DelegationDepthError,
    DelegationError,
    DelegationLimits,
    Delegator,
    ResultRejectedError,
    StepFailedError,
    StepOutput,
)
from askmydata.agents.supervisor.planning import (
    MAX_STEPS,
    AgentName,
    InvalidPlanError,
    Plan,
    Planner,
    SubTask,
)
from askmydata.agents.supervisor.supervisor import Supervisor
from askmydata.agents.supervisor.synthesis import (
    Answer,
    AnswerResult,
    AnswerSources,
    InvalidAnswerError,
    SynthesisError,
    Synthesizer,
    Verification,
)

__all__ = [
    "MAX_STEPS",
    "AgentName",
    "AgentTeam",
    "Answer",
    "AnswerResult",
    "AnswerSources",
    "DelegationDepthError",
    "DelegationError",
    "DelegationLimits",
    "Delegator",
    "InvalidAnswerError",
    "InvalidPlanError",
    "Plan",
    "Planner",
    "ResultRejectedError",
    "StepFailedError",
    "StepOutput",
    "SubTask",
    "Supervisor",
    "SynthesisError",
    "Synthesizer",
    "Verification",
]
