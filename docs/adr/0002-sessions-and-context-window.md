# ADR 0002: Sessions and context window

- **Status:** Proposed
- **Date:** 2026-12-03
- **Issue:** #9

## Context

A run of the agentic loop (#8) answers one question and stops with a stop reason. Users ask
follow-up questions in the same conversation, the API (#53) can receive several requests for the
same session at once, and a process can stop in the middle of a run. Each model call sends the
whole history, which grows with schemas, SQL results and retries, so it must stay under a
configurable token budget. ADR 0001 left two points to session management: in-place changes to
`SessionState.messages` are not validated, and `status` and `stop_reason` can disagree.

## Decision

### Sessions

1. **A session is a conversation made of turns.** `start_turn(question)` adds the question,
   increments `turn` and resets `iterations` and `tool_calls`, so the loop limits apply per
   question. `llm_calls` and `usage` keep counting for the whole session. A follow-up uses the
   same session ID, so the whole conversation stays tied to one ID in the trace.
2. **`status` and `stop_reason` change only through transition methods.** `start_turn`,
   `finish` and `close` check the transition before changing anything. A validator is not
   enough: pydantic keeps the invalid value when a validated assignment fails. The rules:
   - a turn is *in progress* when `turn > 0` and `stop_reason` is None;
   - a new turn starts only when no turn is in progress, in an active session;
   - a run finishes once: `finish` refuses a second stop reason;
   - `close` is refused during a turn and is final; a closed session accepts nothing.
   The model validator still rejects a session closed during a turn, for example in a loaded
   file.
3. **The history is checked when a session is saved and loaded** (`check_history`): it holds
   no system message (see 14), and each group (an assistant message with tool calls, then one
   observation per call, with the matching tool name) is complete. It is not a model
   validator, because the loop's normal intermediate state (a reply whose calls are not
   answered yet) would fail it on every assignment.
4. **The loop keeps the history complete.** If an exception interrupts a turn, the calls left
   without an answer get an error observation before the `error` stop reason is set, so a
   follow-up question remains possible.
5. **Storage behind a `SessionStore` protocol**, with an in-memory store (tests) and a JSON-file
   store: one `<session id>.json` per session, written to a temporary file and then renamed so a
   crash never leaves half a file. The id must match `s_<32 hex>`, so a user-supplied id cannot
   reach another path. A database store can be added later (#50) without other changes.
   Session files hold questions, SQL and data rows, so they are private like traces
   (`askmydata.private_files`): directory 700, files 600, and the temporary file is created with
   `O_EXCL`, so a planted file or symlink is never written through.
6. **Sessions are not masked**, unlike traces. A session is the conversation sent back to the
   model on every follow-up, not a log: masking would change what the model reads (redaction
   hides more than secrets, for example SQL literals) and could alter tool-call arguments and
   `provider_data`, which the provider expects back unchanged. Secrets must not reach a session
   in the first place: the model and the tools never see them (`docs/traces.md`). The protection
   of session files is their permissions.
7. **Resume from the start of the turn.** `SessionManager.ask` saves the session after
   `start_turn` and again when the run ends. If the process stops in between, the saved session
   has a turn in progress and `resume` runs it again from its start. Repeating a turn's model
   and tool calls is acceptable: tools are read-only, and crashes are rare.
8. **A session is used by one operation at a time.** The manager keeps the IDs of busy sessions
   and refuses (`SessionBusyError`) any other operation on them instead of queueing it. The
   check and the update happen without an `await` in between, so they cannot interleave. The
   busy state is not saved: a crash cannot leave a session locked.

### Context window

9. **The history is never modified to fit; a smaller view is sent.** Before each model call,
   `fit_context(messages, tools, limits)` returns the messages to send. The session keeps the
   full history for resuming and inspection.
10. **Tokens are estimated, not counted by the provider**: about 4 characters per token of the
    message JSON, plus 4 tokens per message. This needs no model call, behaves the same in tests
    and works with any provider. The budget is `max_tokens - reserved_output_tokens - tool specs`,
    and is configured with a margin below the real window to absorb estimation errors.
11. **Order of reductions**, stopping as soon as the view fits:
    1. replace the output of old successful tool observations with a short note, oldest first;
    2. drop whole earlier turns, oldest first;
    3. drop whole tool-call groups of the current turn, oldest first.

    Tool outputs come first because they are usually the largest part and are rarely needed
    once the model has used them; the model can run the tool again. Whole turns and groups are
    dropped, never part of one: providers reject a call without an answer, and Gemini
    requires a function call to follow a user message or function responses.
12. **Always kept:** the system message, the current question and the latest group. Assistant
    messages are never changed, only kept or dropped as a whole, so a kept message keeps its
    `provider_data` (Gemini thought signatures).
13. **When the kept messages do not fit, the run stops** with the new stop reason
    `context_exhausted`, without calling the model.

### System prompt

14. **The system prompt belongs to the agent, not to the session** (added with #12). The agent
    gives it to `AgentLoop` (`system_prompt`), and the loop puts it before the history on every
    model call; it counts in the context budget and is always kept (11, 12). Sessions never
    store it: `check_history` and `AgentLoop.run` refuse a history that holds a system message.
    A prompt change therefore reaches existing sessions on their next question, and a session
    file cannot replace the prompt. Each `session_started` event records the prompt used for
    that run, so a trace still shows exactly what the model received.

## Consequences

- The loop limits are per question; total cost per session comes from `llm_calls` and `usage`.
- Code must not assign `status` or `stop_reason` directly; the loop calls `finish`.
- The system prompt was first stored in the session file and read back on every follow-up, so
  whoever could write the session directory could replace it, and a prompt change did not reach
  existing sessions. Decision 14 removed this limit; session files that still hold a system
  message are refused when loaded.
- Two processes sharing one store are not protected against concurrent use of a session; this
  needs a lock in the store (for example a database row lock) if the API runs several workers.
- The estimate can be wrong for some content (non-Latin text, very short numbers). Comparing it
  with the provider's reported `input_tokens` in the trace (#10) will show whether the
  ratio or the margin needs adjusting.
- After shortening or dropping, the model no longer sees some earlier results. Each loop
  iteration rebuilds the view from the full history, so nothing is lost for later turns that
  have more room.
- A single very large tool output in the latest group cannot be shortened. Limits on tool
  output size (#36) keep it under the budget.

## Alternatives considered

- **A new session per question:** simpler, but splits a conversation across several IDs.
- **Summarizing old messages with the model:** keeps more meaning but costs model calls, is not
  deterministic and is hard to test.
- **Sliding window over messages:** simple, but can drop the question or split a group.
- **Exact token counting by the provider:** an extra request per model call, and different for
  each provider. It can be added later behind the same function if the estimate proves too
  inaccurate.
- **Saving after every iteration:** a crash loses less work, but costs a write per iteration
  and needs the loop to know about storage.
- **A saved `running` status:** would stay set after a crash and block the session.
