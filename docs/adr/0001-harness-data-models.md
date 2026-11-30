# ADR 0001: Harness data models

- **Status:** Proposed
- **Date:** 2026-11-30
- **Issue:** #5

## Context

The agentic loop, LLM adapters, tool registry, sessions and trace all exchange the same data.
This data must be typed, reject invalid values, and survive a JSON round trip so that sessions
can be resumed and traces reloaded. It must not depend on a specific LLM provider.

## Decision

1. **Use pydantic.** It provides runtime validation and JSON serialization, which dataclasses
   do not. The pydantic mypy plugin is enabled so that static checks follow the model settings.
2. **Define our own models.** LLM adapters translate between them and each provider's format.
   The rest of the harness only uses our models.
3. **Use discriminated unions.** `Message` is selected by `role` and `EventPayload` by `type`.
   Each variant only has the fields that make sense for it.
4. **Treat tool errors as data.** A failed tool produces an `Observation` with
   `status="error"`, which is sent back to the model so it can correct itself.
5. **Store the event type only in the payload.** `Event.type` is a property that reads it, so
   the envelope and the payload cannot disagree.
6. **Keep provider-specific state opaque.** Some providers return data that must be sent back
   unchanged, such as Gemini thought signatures. The adapter stores it in
   `AssistantMessage.provider_data`. Only the adapter of the matching provider reads it.
7. **Separate history from state.** Messages and events cannot have their fields reassigned.
   `SessionState` is mutable and validates assignments.
8. **Reject unknown fields, NaN and infinity.** Pydantic would otherwise serialize NaN and
   infinity as `null`, which changes the data or makes it impossible to reload.

## Consequences

- Changing LLM provider only requires a new adapter.
- Adding an event type requires a new payload class and an entry in `EventPayload`.
- Rejecting unknown fields means that removing or renaming a field prevents older sessions and
  traces from loading, unless they are migrated.
- Tools and connectors must convert NaN and infinity (for example to `None`) before creating
  an `Observation`.
- Adapters must generate a tool call id when the provider does not return one.
- `provider_data` makes sessions larger and can duplicate message content. The context policy
  must keep it with any assistant message it keeps unchanged.
- `frozen` is shallow: nested dicts and lists can still be modified in place and must be
  treated as read-only.
- In-place changes to `SessionState.messages` are not validated, and consistency between
  `status` and `stop_reason` is not enforced. Session management must handle both.

## Alternatives considered

- **Dataclasses:** no runtime validation or JSON parsing without extra code.
- **Provider SDK types:** they would tie the harness and its traces to one provider.
- **`dict[str, Any]` event payloads:** simpler, but errors would only appear when a trace is
  read.
