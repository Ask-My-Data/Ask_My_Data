# ADR 0013: Bounded retries of single model and tool calls, below the supervisor's retries

- **Status:** Proposed
- **Date:** 2026-12-16
- **Issue:** #23

## Context

F04 requires bounded retries with backoff for model and tool calls, a clear split between
retryable and non-retryable errors, and every attempt in the trace. Before #23, the only retries
were the supervisor's (ADR 0009): when an agent fails, its whole step runs again. A single HTTP
503 from the model, or a PostgreSQL pool busy for a moment, therefore failed the agent run and
restarted it from the beginning, with all its earlier model calls. The error model (ADR 0012)
already says, for each error type, whether running the same operation again can succeed.

The benchmark needs reproducible runs, and #25 will inject faults that must behave the same way
on every run.

## Decision

1. **Retries happen per call, inside the harness**, below the supervisor's retries of whole
   steps. The loop retries a model call; the tool registry retries a tool call, because it still
   holds the exception, which the observation reduces to a code.
2. **Only errors marked `retryable` are retried**, read through `is_retryable` (ADR 0012).
   Everything else is raised, or sent to the model, at the first failure: a refused query
   (`SQLValidationError`) goes back to the model so it can rewrite it, and a bug is never hidden
   by a retry.
3. **Two errors are no longer retryable**, because the same call would fail the same way:
   - `ToolTimeoutError`: the call would likely take as long again, and its message already asks
     the model for less work. A retry would add a whole timeout (up to 50 s for `run_sql`).
   - A reply cut off at the output token limit is the new `LLMOutputLimitError`
     (`llm_output_limit`), a non-retryable subclass of `LLMResponseError`: the same messages with
     the same limit would be cut off again.
4. **One `RetryPolicy` per kind of call**, in `LoopLimits`: `max_attempts` (the first call
   included, at most 10), `initial_delay`, `multiplier` and `max_delay`. Defaults: model calls
   3 attempts with waits of 1 s then 2 s; tool calls 2 attempts with a wait of 0.5 s.
5. **Delays have no random part**, so a run with the same inputs makes the same calls and waits
   the same time. Jitter, which spreads the retries of many clients, matters little for one user
   asking one question at a time.
6. **Each failed attempt that will be retried is a `retry` event**, recorded before the wait:
   target (`llm` or `tool`), tool name, attempt, maximum, error type and code, and delay. The
   message is kept only when our own code wrote it, as for `error` events. The last failure is
   recorded as before (`error` event or tool observation), so a run that ends in an error shows
   every attempt.
7. **Every attempt counts in `llm_calls`**, since each one is paid for; a retried tool call
   counts once against `max_tool_calls`, whose purpose is to bound the model's requests.

## Consequences

- One unavailable model call no longer restarts an agent run, and a busy source no longer costs
  the model a turn.
- The worst case stays bounded: at most 3 attempts per model call, within `max_iterations` model
  turns, within `max_runs_per_input` runs per step and the plan's `max_retries` (ADR 0009).
  A run can therefore make up to three times as many model calls as before when the provider
  keeps failing, and waits at most 3 s per model call between attempts by default.
- A model call can now take up to 3 × `llm_timeout` plus the waits. A caller that needs a total
  deadline must set its own (`asyncio.timeout`); the run then ends as `cancelled`.
- Tests never wait for real: the default wait (`retry.wait`) is replaced in `tests/conftest.py`,
  and tests of the delays pass their own `sleep`.
- #25 (fault injection) and #26 (acceptance test) can count attempts exactly from the trace.

## Alternatives considered

- **Retry only at the supervisor level**: no new code, but a transient error repeats every
  earlier call of the run and makes the step's limit count provider failures.
- **Retry in the LLM adapter**: hides attempts from the trace and would be written again in each
  adapter.
- **Retry tool timeouts and cut-off replies**: simpler rule (follow every `retryable` flag as set
  by #22), but both would most likely fail again and multiply the time and cost of a run.
- **Honour `Retry-After` on HTTP 429**: useful against rate limits; left for later, since the
  adapter does not read the header yet.
