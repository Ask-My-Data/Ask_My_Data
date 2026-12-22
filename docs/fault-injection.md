# Fault injection

Makes a model call, a query, a data source or an agent fail on purpose, the same way on every
run, to check that a failure ends in a controlled recovery or an explicit error (F04). Used by
the tests and by the robustness step of the benchmark (step 7 of
[benchmark-protocol.md](evaluation/benchmark-protocol.md)). Decision:
[ADR 0014](adr/0014-fault-injection.md).

Code: `src/askmydata/faults/`. Tests: `tests/faults/`.

## Fault kinds

| Kind | Wrapper | Target | What fails | Error raised (code) | Expected behaviour |
|---|---|---|---|---|---|
| `llm_timeout` | `FaultyLLM` | the name given to the wrapper (default `llm`) | `complete` | `InjectedLLMTimeoutError` (`llm_timeout`) | Retried within `LoopLimits.llm_retry`, then the run ends with an error |
| `sql_error` | `FaultyConnector` | the data source name | `execute` | `InjectedSQLError` (`source_error`) | Sent to the model as an observation, not retried: the model rewrites its query or gives up |
| `tool_unavailable` | `FaultyConnector` | the data source name | `schema` and `execute`, so every tool reading the source | `InjectedSourceUnavailableError` (`source_unavailable`) | Retried within `LoopLimits.tool_retry`, then sent to the model |
| `agent_failure` | `FaultyAgent` (`faulty_team`) | the agent name (`discovery`, `sql_analyst`, `validator`) | `run`, before the agent does anything | `InjectedAgentError` (`agent_failed`) | The supervisor reruns the step within its limits (ADR 0009), then ends with `step_failed` |

Each injected error subclasses the real one, so retries, observations and arbitration treat it
exactly like a real failure ([errors.md](errors.md#injected-faults-faultserrorspy)). Its message
starts with `Injected fault:` and its type name is in the trace (`error_type` of `retry` and
`error` events), so an injected failure is never mistaken for a real one.

An LLM timeout is raised at once rather than by waiting for `llm_timeout`: the scenario then
takes no time and does not depend on the speed of the machine. The timeout itself is tested by
#22.

## Enabling faults

A plan lists the faults of a run. Nothing is injected by default.

**Flag.** The variable `ASKMYDATA_FAULTS` (read by `FaultPlan.from_env()`) holds faults separated
by commas, each written `kind[@target][:times]`:

```sh
ASKMYDATA_FAULTS="llm_timeout"                                   # every model call times out
ASKMYDATA_FAULTS="tool_unavailable@ecommerce:1"                  # the first call to ecommerce fails
ASKMYDATA_FAULTS="sql_error@ecommerce:1,agent_failure@validator" # several faults
```

Without `@target`, the fault matches every target. Without `:times`, every matching call fails;
with it, the first `times` matching calls fail, then calls work again. A malformed flag raises
`ValueError` with the reason.

**Configuration.** The same plan as data, for example in a benchmark run configuration:

```python
FaultPlan.model_validate(
    {"faults": [{"kind": "tool_unavailable", "target": "ecommerce", "times": 1}]}
)
```

**Wiring.** One `FaultInjector(plan)` per run, shared by the wrappers, which go where the real
objects would:

```python
injector = FaultInjector(FaultPlan.from_env())
llm = FaultyLLM(llm, injector, "sql_analyst")
connector = FaultyConnector(connector, injector, "ecommerce")
team = faulty_team(team, injector)  # the team itself when the plan is empty
```

No agent, tool or supervisor code knows about faults: the wrappers implement the same
interfaces (`LLMAdapter`, `Connector`, `Agent`) as what they wrap.

## Reproducibility

Nothing is random. Each fault counts the calls it made fail, so the same plan and the same
calls fail the same way on every run; `tests/faults/` runs each scenario twice and compares the
outcome and the trace. Create a new injector for each run, since counts are not reset.

When a fault has no target and several agents run in parallel (independent steps of a plan),
which call is counted first follows the order the calls are made. With the scripted mock model
that order is fixed; with a real model, give the fault a target to keep a scenario exact.

## Benchmark scenarios

| Scenario (step 7) | Plan |
|---|---|
| LLM timeout | `llm_timeout` |
| Tool unavailable | `tool_unavailable@<source>` |
| Invalid SQL (the source refuses it) | `sql_error@<source>:1` |
| Failing agent | `agent_failure@sql_analyst` (explicit failure) or `agent_failure@sql_analyst:1` (recovery) |
