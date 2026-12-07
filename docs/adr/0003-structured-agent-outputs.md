# ADR 0003: Structured outputs of agents as JSON in the final answer

- **Status:** Proposed
- **Date:** 2026-12-07
- **Issue:** #12

## Context

Agents need structured answers from their model: the supervisor's plan first (#12), then the
selections and verdicts of Discovery, the SQL Analyst and the Validator (#18 to #20). The agentic
loop (#8) stops when the model sends a message without tool calls, and the LLM adapter interface
(#6) has no way to request a response schema. Tests must run with the scripted mock adapter.

## Decision

1. **The model's final message is one JSON object**, described in the agent's prompt with an
   example. Code parses it with the agent's pydantic model (`extra="forbid"`), and accepts a
   Markdown code fence around it.
2. **Code checks the rules that the schema cannot express** (for a plan: dependencies, required
   agents, size) and reports every broken rule at once.
3. **One correction:** an invalid answer is recorded as an `error` event and sent back to the
   model in the same session, with the list of errors, as a new user message. A second invalid
   answer raises `AgentError` (`docs/agent-contracts.md`, rule 4).
4. The agent runs its model through `AgentLoop` like any other call, so model calls, usage and
   errors are in the trace with no special path.

## Consequences

- Works with any provider and needs no change to the loop or the adapters; the mock adapter
  scripts a plan as a plain message.
- The model can still produce invalid JSON; the correction and the explicit failure keep the
  run bounded, and the trace shows what was refused and why.
- The schema is given to the model in the prompt, not enforced by the provider: the prompt and
  the pydantic model must be kept in sync, which the tests with example answers check.

## Alternatives considered

- **A tool that submits the answer and ends the loop** (`submit_plan`): the provider receives
  the schema, but the loop needs a new kind of tool that stops the run, and an extra concept for
  every agent.
- **Provider structured output (response schema):** strongest guarantee, but specific to each
  provider and not available in the adapter interface or the mock adapter.
