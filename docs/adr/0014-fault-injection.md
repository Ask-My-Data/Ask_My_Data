# ADR 0014: Fault injection by wrapping the model adapter, the connectors and the agents

- **Status:** Proposed
- **Date:** 2026-12-21
- **Issue:** #25

## Context

F04 asks for reproducible injection of an LLM timeout, a SQL error, an unavailable tool and a
failing agent, enabled by configuration or a flag, and used by the robustness step of the
benchmark (#73). The injected failures must go through the same paths as real ones (retries of
ADR 0013, observations, arbitration of ADR 0009), or the scenarios would test something else.
Agents build their tool registries themselves, from the model adapter and the connectors they
are given, and there is no composition root yet (the API and CLI wiring come later).

## Decision

1. **Faults are injected by wrappers** around what the agents and the supervisor receive:
   `FaultyLLM` (an `LLMAdapter`), `FaultyConnector` (a `Connector`) and `FaultyAgent` (an
   `Agent`, applied to a whole team by `faulty_team`). No agent, tool, loop or supervisor code
   changes, and an empty plan leaves every call untouched.
2. **An unavailable tool is an unavailable source.** Every tool that reads data goes through a
   connector, so failing `schema` and `execute` makes every such tool fail with the error a real
   outage raises, with no hook inside the agents.
3. **Each injected error subclasses the real one** (`InjectedLLMTimeoutError` of
   `LLMTimeoutError`…): same code, same `retryable` flag, same handling. The type name, recorded
   as `error_type` in the trace, and the `Injected fault:` message tell it apart from a real one.
4. **An LLM timeout is raised at once**, without waiting for `llm_timeout`, so a scenario takes
   no time and its outcome does not depend on the machine.
5. **Triggers are counts, not probabilities**: a fault fails every matching call, or the first
   `times` of them. One `FaultInjector` per run holds the counts.
6. **A plan is a pydantic model** (`FaultPlan`), loaded from a configuration or from the
   `ASKMYDATA_FAULTS` flag (`kind[@target][:times]`, separated by commas).

## Consequences

- The four scenarios of step 7 run offline in the tests, end to end through the real loop,
  SQL Analyst, DuckDB source, supervisor and `ask`, and give the same outcome on every run.
- The composition root (API, CLI, benchmark runner) must apply the wrappers when it builds the
  objects of a run; until it exists, the benchmark step uses the wrappers directly.
- The real timeout mechanism is not exercised by the `llm_timeout` fault: #22 tests it.
- A fault without a target, with agents running in parallel against a real model, depends on
  the order of the calls; scenarios meant to be exact give a target.

## Alternatives considered

- **Hooks inside the loop and the tool registry**: finer control (any tool by name), but puts
  test code in the harness and runs on every call.
- **Random failures with a seed**: closer to real outages, but a change in the order of calls
  changes which call fails, so scenarios are harder to read and to keep stable.
- **Waiting for the real `llm_timeout`**: tests the timeout too, but slows every scenario and
  makes it depend on the machine.
