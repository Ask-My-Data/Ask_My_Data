"""Core data models of the harness.

Provider SDKs are translated into these types by the LLM adapters, so the rest of the
harness (loop, tools, sessions, trace) never depends on a specific provider.

Every model is importable from `askmydata.harness.models`. Modules:

- `base`: `Record`, `NonEmptyStr`, session ids;
- `messages`: messages, tool calls and observations;
- `usage`: token usage and stop reasons;
- `events`: the trace envelope (`Event`) and the payloads of the agentic loop;
- `supervisor_events`: the payloads of the supervisor;
- `session`: the mutable state of a session.
"""

from askmydata.harness.models.base import NonEmptyStr, Record, new_session_id, utc_now
from askmydata.harness.models.events import (
    ErrorPayload,
    Event,
    EventPayload,
    LLMCallPayload,
    RetryPayload,
    SessionEndedPayload,
    SessionStartedPayload,
    ToolCallPayload,
)
from askmydata.harness.models.messages import (
    AssistantMessage,
    Message,
    Observation,
    ProviderData,
    SystemMessage,
    ToolCall,
    ToolMessage,
    ToolSpec,
    UserMessage,
)
from askmydata.harness.models.session import SessionState, SessionStateError
from askmydata.harness.models.supervisor_events import (
    AnswerPayload,
    ArbitrationCause,
    ArbitrationDecision,
    ArbitrationLimit,
    ArbitrationPayload,
    DelegationEndedPayload,
    DelegationStartedPayload,
    FailurePayload,
    PlannedStep,
    PlanPayload,
    StepStatus,
    StepStatusPayload,
)
from askmydata.harness.models.usage import StopReason, TokenUsage

__all__ = [
    "AnswerPayload",
    "FailurePayload",
    "ArbitrationCause",
    "ArbitrationDecision",
    "ArbitrationLimit",
    "ArbitrationPayload",
    "AssistantMessage",
    "DelegationEndedPayload",
    "DelegationStartedPayload",
    "ErrorPayload",
    "Event",
    "EventPayload",
    "LLMCallPayload",
    "Message",
    "NonEmptyStr",
    "Observation",
    "PlanPayload",
    "RetryPayload",
    "PlannedStep",
    "ProviderData",
    "Record",
    "SessionEndedPayload",
    "SessionStartedPayload",
    "SessionState",
    "SessionStateError",
    "StepStatus",
    "StepStatusPayload",
    "StopReason",
    "SystemMessage",
    "TokenUsage",
    "ToolCall",
    "ToolCallPayload",
    "ToolMessage",
    "ToolSpec",
    "UserMessage",
    "new_session_id",
    "utc_now",
]
