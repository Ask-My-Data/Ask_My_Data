# ADR 0009: Supervisor error arbitration as a bounded code policy

- **Status:** Proposed
- **Date:** 2026-12-09
- **Issue:** #14

## Context

Until #14, the first failing step stopped the whole plan (#13), and a result the validator
rejected (`invalid`) was treated like any other output and could reach the answer. The supervisor
must instead track every sub-task and decide, when an agent fails, between a retry, another
agent or an explicit failure, never failing silently (F02). Every run must also terminate
(bounded retries), and the benchmark compares runs, so the behaviour must be reproducible and
explainable. Tests must run with scripted agents and no real model.

The three agents have distinct roles: no other agent can do the job of a failed one. A rejected
result can only be fixed by the agent that produced it, with the reasons for the rejection.

## Decision

1. **The arbiter is code, not a model.** A fixed policy maps the cause of a failure to a
   decision. Causes: `agent_error` (`AgentError`), `rejected_by_validator` (`invalid` verdict),
   `input_error` (the step's input cannot be built) and `unexpected_error` (any other
   exception). Decisions: `retry`, `rerun_step`, `fail`.
2. **What is retried:**
   - `agent_error`: the same step with the same input, up to `max_runs_per_input` runs (2). Model
     answers vary, so a second run often succeeds. *Amended by #26:* only when the root cause
     of the `AgentError` is retryable (ADR 0012); a step that fails because of `LLMConfigError`
     or `LLMOutputLimitError`, for example, fails at once, since a new run would fail the same
     way. The `arbitration` event then records the root cause's type as `error_type`.
   - `rejected_by_validator`: the "alternative" is to go back to the `sql_analyst` step that
     produced the result, with the validator's reasons in a new optional `feedback` field of
     `SQLAnalystInput`, then check the new result, up to `max_validation_rounds` checks (2).
   - `input_error` and `unexpected_error` are never retried: the first fails the same way
     again, the second is a bug that a retry would hide.
   - `uncertain` is not rerun; it is returned with the result, and #15 flags the answer as
     unverified.
3. **One budget per plan:** each `retry` and `rerun_step` uses one unit of `max_retries` (4),
   so the cost of a plan is bounded whatever its size.
4. **A result still rejected after the last round fails the run** (`ResultRejectedError`). An
   answer the validator rejected is never returned, even flagged.
5. **One validator per result:** a plan rule now refuses a `sql_analyst` step checked by
   several validator steps, so one step owns the rerun and no verdict can be about a result
   that another rerun replaced.
6. **Everything is in the trace:** a `step_status` event for each status change (`pending`,
   `running`, `done`, `failed`, `cancelled`), an `arbitration` event for each decision (cause,
   decision, target step, limit reached, validator reasons), and an `attempt` number on the
   delegation events.

## Consequences

- Runs are deterministic for given agent outputs, cheap to arbitrate (no model call), and easy
  to test and explain; the trace shows why each retry happened or why the run stopped.
- Worst case for a plan of `n` steps: `n + 2 × max_retries` agent runs (a rerun costs a SQL
  Analyst run and a Validator run).
- A rerun is a fresh agent run: the SQL Analyst does not see its previous attempt, only the
  validator's reasons. The SQL Analyst (#19) must use `feedback` in its prompt.
- Adding `feedback` is backward compatible (optional, empty by default), so `contract_version`
  stays 1.
- Discovery is not rerun when the SQL step's input cannot be built (wrong data source). This
  could be added later as another `rerun_step` target, if the benchmark shows it is needed.

## Alternatives considered

- **Let the supervisor's model decide** after each failure: more flexible, but adds model calls
  and non-determinism to the error path, and needs its own limits and validation.
- **Return a rejected result flagged as unverified** after the last round: the user still gets
  something, but a result we know is wrong would be presented as an answer; the benchmark
  counts only correct answers, and an explicit failure is safer.
- **Retry with exponential backoff inside the LLM adapter only:** covers transient API errors
  but not invalid answers or rejected results.
