# ADR 0012: One error model with stable codes, and a typed failure for the user

- **Status:** Proposed
- **Date:** 2026-12-15
- **Issue:** #24

## Context

F04 requires that every failure ends in a controlled recovery or an explicit error, never a hang
or a silent empty answer. By #24 the project had about twenty exception classes, each deriving
directly from `Exception`: nothing said which failures can be retried (needed by the retry
policy, #23, and the timeouts, #22), nothing turned an exception into a message for the user
(needed by the API and the CLI, #53 and #54), and the benchmark could only tell failures apart by
parsing messages. Exception messages cannot be shown as they are: they can quote SQL, data
values or driver text.

Tool outputs were also capped only for SQL results (`max_result_chars`, #36), while `fit_context`
never trims the latest tool results (ADR 0002): one large output from any other tool could
exhaust the context window.

## Decision

1. **One base, `AskMyDataError`**, for every error raised on purpose. Each class declares a
   stable `code`, whether it is `retryable`, and a `user_message`. Existing classes keep their
   names and gain the base, so callers do not change. Exceptions that are not ours are
   `internal_error`: bugs, never retried, never quoted.
2. **Retryable is a property of the type, set where the cause is known.** `LLMError` is split by
   cause (configuration, unavailable, unusable reply) from the HTTP status in the adapter;
   connectors raise `SourceUnavailableError` and `QueryTimeoutError`.
3. **The user message belongs to the class, not the instance**, so no data can reach the user
   through it. Details stay in the trace, reached through the session id.
4. **`ask` is the single entry point** of the API and the CLI. It returns `Answer | Failure` and
   never raises for a failed question (cancellation is still raised). It sits in
   `askmydata/ask.py`, not in the harness, because it uses the supervisor and agents already
   depend on the harness.
5. **A failure is described by its root cause**, the deepest `AskMyDataError` in the
   `raise ... from` chain: a missing API key, wrapped in an `AgentError` and a `StepFailedError`,
   is still reported as `llm_config` with "check the API key".
6. **Codes are recorded everywhere a failure is**: a `failure` event ends the user's session
   (the counterpart of `answer`), `error` events get a `code`, and failed tool observations get
   an `error_code`. Both new fields are optional, so older traces still load.
7. **Every tool output has a size cap** (`Tool.max_output_chars`, default 32,000 characters),
   checked by the registry. An output over it is refused with `ToolOutputTooLargeError`, never
   truncated.

## Consequences

- #22 and #23 can raise and read typed errors: a timeout error is placed under the right parent,
  and a retry policy reads `retryable`, without parsing messages.
- The API and the CLI only call `ask` and show `Failure.message`; tests check that no exception
  message reaches it.
- The benchmark can count failures by code, from the trace alone.
- Supervisor arbitration (ADR 0009) is unchanged: it decides on its own causes. `AgentError` is
  `retryable`, which matches its `retry` decision.
- A new error class needs a code, a user message and a line in `docs/errors.md`; a test checks
  every error class of the package.
- The `retryable` flag says whether a new attempt can succeed, not how many: limits stay in the
  retry policy.

## Alternatives considered

- **Map exception types to codes in one table at the edge**: the table drifts from the classes,
  and wrapped errors lose their cause.
- **Show the exception message to the user**: simpler, but leaks SQL, data and driver text.
- **Truncate large tool outputs**: keeps the call useful, but silently drops rows, which can
  turn a correct query into a wrong answer.
