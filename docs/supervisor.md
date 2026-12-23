# Supervisor

The supervisor drives every run (F02): it plans the question, delegates the sub-tasks to the
specialized agents, tracks them and builds the answer. It never touches the data itself.

Code: `src/askmydata/agents/supervisor/`. This page covers planning (#12), delegation (#13),
and tracking and arbitration (#14). The answer and the `Supervisor` entry point (#15) are in
`docs/answer.md`.

Each agent run, the planner included, has its own session. A `RunContext` gives it its session
ID, the session that started it and its depth: the user's session has depth 0, and each
delegation is one level deeper. Every run records its parent in `session_started`, and every
delegation records the child session in `delegation_started`, so the whole question can be
followed through the trace.

## Planning

`Planner.plan(question)` returns a checked `Plan` (`planning/plan.py`), or raises `AgentError`.

```python
planner = Planner(llm, EventLog())
plan = await planner.plan("Compare the average order value of web and mobile orders in 2025.")
```

A plan is an ordered list of at most 8 sub-tasks:

| Field | Content |
|---|---|
| `id` | Short lowercase identifier, unique in the plan (`t1`) |
| `agent` | `discovery`, `sql_analyst` or `validator` |
| `task` | Instruction for the agent, understandable on its own |
| `reason` | Why the step is needed, shown in the trace |
| `depends_on` | Earlier steps whose outputs this step needs |

The plan holds no data: the outputs of earlier steps are passed between agents by code (#13),
never written by the model.

### Rules checked by code

The model chooses the agents; code refuses a plan that could not run safely or that skips a
check:

1. at most 8 steps, unique ids, known agents, no unknown fields;
2. a step only depends on steps listed before it, so a plan has no cycle;
3. a `sql_analyst` step depends on a `discovery` step: SQL is written from a discovered schema;
4. a `validator` step depends on exactly one `sql_analyst` step (one check per result, as
   `ValidatorInput` holds one query), and every `sql_analyst` step is checked by exactly one
   `validator` step: no result reaches the answer unchecked, and a rejected result is rerun by
   the one step that checks it (see [Arbitration](#arbitration)).

A plan with only `discovery` steps is valid: a question about a definition needs no SQL.
All broken rules are reported together, so one correction can fix them all.

### How a plan is obtained

1. The model receives the planner prompt (`planning/prompts/planner.md`, added by the loop on every call)
   and the question. It has no tools and one model call per attempt.
2. Its final message must be the plan as JSON (ADR 0003); a Markdown code fence is accepted.
3. An invalid plan is recorded as an `error` event (`InvalidPlanError`) and sent back to the
   model in the same session with the list of errors, for one correction.
4. If the correction is still invalid, or the model calls a tool, or the model call fails,
   planning raises `AgentError`. It never returns a partial plan.
5. The accepted plan is recorded as a `plan` event (`docs/traces.md`), with actor `supervisor`.

Each call to `plan` uses its own session, so one planner can plan several questions at once.

Not covered yet: follow-up questions are planned without the earlier conversation.

## Delegation

`Delegator.run(plan, question, data_source, context)` runs every step of a plan and returns their
outputs by step ID, or raises `DelegationError`. The output of a `sql_analyst` step is its last
one, the one its validator checked last; a validator output is `valid` or `uncertain`.
`data_source` is the source the user asked about. `context` is the supervisor's own context (the
user's session); delegation events are recorded in its session, with actor `supervisor`.

```python
delegator = Delegator(AgentTeam(discovery, sql_analyst, validator), capabilities_for, EventLog())
outputs = await delegator.run(plan, question, "ecommerce", RunContext(session_id=user_session_id))
```

The model chose the agents in the plan; delegation is code only, with no model call.

### Order

Each step starts as soon as the steps it depends on are done, so independent steps run at the
same time (at most `max_parallel` agents at once, 4 by default). A checked plan always lists
dependencies first, so it always runs to the end or fails.

### Inputs

| Agent | Input built from |
|---|---|
| `discovery` | `question` = the step's task |
| `sql_analyst` | the step's task; the `DataContext` of its discovery dependencies, merged; the `Capabilities` of that data source |
| `validator` | the user's question; the task, context, query and analysis of the `sql_analyst` step it checks |

A rerun of a rejected `sql_analyst` step gets the same input plus `feedback`: the validator's
reasons.

- Discovery contexts are merged when they come from the same data source (tables by name,
  columns and definitions without duplicates). Contexts from different sources cannot feed one
  query: the step fails.
- SQL only runs on the source the user asked about: if the discovery steps found another one,
  the step fails. Discovery chooses where to look, so code checks it rather than trusting it.
- `Capabilities` come from a `capabilities_for(data_source)` function given by the application,
  so the supervisor never depends on a connector. An unknown source fails the step.
- Dependencies on other agents only order the steps; they add nothing to the input.

The supervisor only handles contracts: agents reach data through their tools, never through the
supervisor, which imports no connector or driver (tested).

### Trace

| Event | Fields |
|---|---|
| `delegation_started` | `step_id`, `agent`, `reason` (from the plan), `child_session_id`, `depth`, `attempt`, `input` |
| `delegation_ended` | `step_id`, `status` (`done`, `failed`, `cancelled`), `attempt`, `duration_ms`, `output` or `error_type` |
| `step_status` | `step_id`, `status`, `attempt` (see [Tracking](#tracking)) |
| `arbitration` | `step_id`, `attempt`, `cause`, `error_type`, `reasons`, `decision`, `target_step_id`, `limit` (see [Arbitration](#arbitration)) |

Inputs and outputs are recorded as given, except query rows: they are replaced by `row_count`
(`columns` and `truncated` are kept). The rows are recorded once, in the SQL Analyst's tool call,
in the child session.

### Limits

- **Depth:** delegating from a context at `max_depth` (2 by default) raises
  `DelegationDepthError`, recorded as an `error` event. Agents do not delegate today (depth 1);
  the limit stops any future delegation loop.
- **Parallelism:** at most `max_parallel` agents at once (4 by default).
- **Retries:** see [Arbitration](#arbitration).

All limits are in `DelegationLimits`.

## Tracking

Every step has a status, recorded as a `step_status` event each time it changes:

| Status | Meaning |
|---|---|
| `pending` | Waiting for its dependencies, or (validator) for the rerun of the result it rejected |
| `running` | Its agent is running; a retry or rerun keeps it `running` with the next `attempt` |
| `done` | It has an output |
| `failed` | It failed and the arbiter decided to stop |
| `cancelled` | Stopped while running, or never started, because another step failed |

All steps are `pending` before the first one runs, and every run ends with each step `done`,
`failed` or `cancelled`: none is left `pending` or `running`. `attempt` counts the runs of a
step (0 before its first run); it is also in the delegation events, so each run can be told
apart.

A rerun of a `sql_analyst` step moves it from `done` back to `running`, then `done` again.

## Arbitration

When an agent fails or the validator rejects a result, a fixed policy in code decides what
happens next (no model call, ADR 0009). Each decision is recorded as an `arbitration` event.

| Cause (`cause`) | Decision |
|---|---|
| The agent raised `AgentError` (`agent_error`): model call failed, limit reached, invalid answer | `retry` the same step with the same input, up to `max_runs_per_input` runs in a row (2 by default); then `fail` |
| The agent raised `AgentError` whose root cause is not retryable (`agent_error`): `LLMConfigError`, `LLMOutputLimitError`, `ContextExhaustedError`… ([errors.md](errors.md)) | `fail` at once: a new run would fail the same way (#26) |
| The validator said `invalid` (`rejected_by_validator`) | `rerun_step`: run the checked `sql_analyst` step again with the validator's reasons as `feedback`, then check the new result, up to `max_validation_rounds` checks (2 by default); then `fail` |
| The step's input cannot be built (`input_error`): other data source, unknown source | `fail` at once: the same inputs would fail the same way |
| Any other exception (`unexpected_error`): a bug | `fail` at once and raise the exception as is: retrying would hide it |

The limits (`DelegationLimits`):

| Limit | Counts | Default |
|---|---|---|
| `max_runs_per_input` | Runs in a row of one step with the same input, after `AgentError`. A rerun has a new input (`feedback`) and starts a new count. | 2 (one retry) |
| `max_validation_rounds` | Verdicts of the validator on one SQL result, the first included. Only `invalid` starts a new round; a validator `AgentError` is retried within its round. | 2 (one rerun) |
| `max_retries` | Every `retry` and `rerun_step` of the plan, all steps together. Checked after the step's own limit, so a failure that fails anyway uses nothing. | 4 |

A plan of `n` steps runs at most `n + 2 × max_retries` agents (a rerun costs a SQL Analyst run
and a Validator run). The `attempt` field of the trace is different: it counts every run of a
step during the question, so it can exceed `max_runs_per_input`.
- **`limit`** names the limit that forced a `fail` (`max_runs_per_input`, `max_validation_rounds` or
  `max_retries`); it is empty when the cause allows no retry.
- **`error_type`** of an `agent_error` is the type of the root cause (the deepest of our errors
  in the `raise ... from` chain, `docs/errors.md`), such as `LLMConfigError`: it says why the
  step was retried or not. It is `AgentError` when the agent raised it with no cause of ours.
- **`uncertain`** is not rerun: the validator could not decide, and asking again would not
  help. The result is returned with its verdict, and the answer is flagged as unverified (#15).
- **Failure:** the first step that fails stops the run. Running steps are cancelled, steps
  waiting for it never start, and the run raises `StepFailedError` naming the step, recorded as
  an `error` event. A result still rejected after the last round raises `ResultRejectedError`
  (a `StepFailedError` of the validator step, with `checked_step_id` and the validator's
  `reasons`; the reasons are model text, so they are in the `arbitration` event, not in the
  error message). A run never returns partial outputs.

Example: the validator rejects the first result of `t2`, then accepts the revised one.

```text
step_status   t3 running   attempt 1
delegation_ended t3 done   (verdict: invalid)
arbitration   t3 rejected_by_validator → rerun_step t2
step_status   t3 pending   attempt 1
step_status   t2 running   attempt 2   (input with feedback)
step_status   t2 done      attempt 2
step_status   t3 running   attempt 2
step_status   t3 done      attempt 2   (verdict: valid)
```
