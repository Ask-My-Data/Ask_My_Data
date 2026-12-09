# Supervisor

The supervisor drives every run (F02): it plans the question, delegates the sub-tasks to the
specialized agents, tracks them and builds the answer. It never touches the data itself.

Code: `src/askmydata/agents/supervisor/`. This page covers planning (#12) and delegation (#13);
tracking (#14) and synthesis (#15) will be added here.

Each agent run, the planner included, has its own session. A `RunContext` gives it its session
ID, the session that started it and its depth: the user's session has depth 0, and each
delegation is one level deeper. Every run records its parent in `session_started`, and every
delegation records the child session in `delegation_started`, so the whole question can be
followed through the trace.

## Planning

`Planner.plan(question)` returns a checked `Plan` (`plan.py`), or raises `AgentError`.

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
   `ValidatorInput` holds one query), and every `sql_analyst` step is checked by a `validator`
   step: no result reaches the answer unchecked.

A plan with only `discovery` steps is valid: a question about a definition needs no SQL.
All broken rules are reported together, so one correction can fix them all.

### How a plan is obtained

1. The model receives the planner prompt (`prompts/planner.md`, added by the loop on every call)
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
outputs by step ID, or raises `DelegationError`. `data_source` is the source the user asked
about. `context` is the supervisor's own context (the user's session); delegation events are
recorded in its session, with actor `supervisor`.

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
| `delegation_started` | `step_id`, `agent`, `reason` (from the plan), `child_session_id`, `depth`, `input` |
| `delegation_ended` | `step_id`, `status` (`done`, `failed`, `cancelled`), `duration_ms`, `output` or `error_type` |

Inputs and outputs are recorded as given, except query rows: they are replaced by `row_count`
(`columns` and `truncated` are kept). The rows are recorded once, in the SQL Analyst's tool call,
in the child session.

### Limits and failures

- **Depth:** delegating from a context at `max_depth` (2 by default) raises
  `DelegationDepthError`, recorded as an `error` event. Agents do not delegate today (depth 1);
  the limit stops any future delegation loop.
- **Failure** (until #14 adds retries and alternatives): the first failing step stops the run.
  Running steps are cancelled (`cancelled`), steps waiting for it never start, and the run
  raises `StepFailedError` naming the step. An `AgentError` is recorded as `failed`; an
  unexpected exception is recorded as `failed` and raised as is. A run never returns partial
  outputs.
