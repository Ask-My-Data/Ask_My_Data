# Supervisor

The supervisor drives every run (F02): it plans the question, delegates the sub-tasks to the
specialized agents, tracks them and builds the answer. It never touches the data itself.

Code: `src/askmydata/agents/supervisor/`. This page covers planning (#12); delegation (#13),
tracking (#14) and synthesis (#15) will be added here.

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
4. a `validator` step depends on a `sql_analyst` step, and every `sql_analyst` step is checked
   by a `validator` step: no result reaches the answer unchecked.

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
