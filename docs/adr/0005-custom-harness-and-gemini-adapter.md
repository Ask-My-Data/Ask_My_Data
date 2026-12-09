# ADR 0005: Custom harness and Gemini through a replaceable adapter

- **Status:** Proposed
- **Date:** 2026-12-07
- **Issue:** #4 (decision taken in #6, #8)

## Context

The agents need a loop that calls a model, runs the tools it asks for and feeds the results
back, with limits, sessions, a context window and a trace of every step. The specification
requires it: the agentic loop and the supervisor are written in Python by the team, "without
LangChain or LangGraph for the orchestration" (sections B and C). LLM APIs and specialised
libraries are allowed, and calls to models go through a replaceable adaptation layer (section G).
The first project proposal had planned LangChain, and the specification replaced it. The tests
must run without network access or API cost.

The first provider is Gemini. The benchmark (F12) compares the system with reference models, so
more providers are expected later (#70).

## Decision

1. **Write the harness ourselves** (`harness/`), as the specification requires, instead of using
   LangChain or another agent framework. The loop, tool registry, sessions, context window and trace are small, and
   owning them lets us control every limit, record every event in our own format, and test
   each part with a scripted model.
2. **One provider-neutral interface**, `LLMAdapter.complete(messages, tools)`, which returns
   an `AssistantMessage`, its `TokenUsage` and the model name. It uses our models from
   [ADR 0001](0001-harness-data-models.md). Provider-specific code stays inside the adapter.
3. **Gemini is the first provider.** The adapter calls the Gemini HTTP API directly with
   `httpx.AsyncClient`, without the `google-genai` SDK, and the default model is
   `gemini-3.5-flash-lite` (configurable with `GEMINI_MODEL`). The adapter is async because the
   loop is async.
4. **A deterministic mock adapter** replays a scripted sequence of answers. Unit and acceptance
   tests use it, so they need neither network nor API key.
5. **Provider data stays opaque.** What Gemini needs to receive back unchanged (thought steps)
   is kept in `AssistantMessage.provider_data` and only read by the Gemini adapter.
6. **The API key is read from the environment** (`GEMINI_API_KEY`) and checked before use. The
   adapter does not let a bad key appear in an error message.
7. **Other providers (OpenAI, Anthropic) are not built now.** They would be added as adapters
   for the benchmark baselines, not as part of the agent path.

## Consequences

- No dependency on a framework that changes quickly, and a smaller dependency surface to audit.
- We write and maintain code that a framework would provide: tool-call parsing, retries,
  context management, tracing. The ADRs 0001 and 0002 and the tests are the price of this.
- We do not get ready-made LangChain integrations (retrievers, loaders). The RAG layer must be
  written too, see [ADR 0006](0006-pgvector-as-vector-store.md).
- Changing the provider means writing one adapter and nothing else, as long as the new provider
  supports tool calling.
- Depending on the HTTP API directly means we follow its changes ourselves. The Gemini
  Interactions API we use is stateless and requires thought steps to be sent back exactly as
  received, otherwise it answers with HTTP 400.
- Gemini is a hosted service: questions, schemas and the rows the model sees leave the machine.
  The limits on rows shown to the model (#19, #36) also limit this exposure.
- Tests never measure real model quality. Only the benchmark does.

## Alternatives considered

- **LangChain or LangGraph:** planned in the first proposal and excluded by the specification for
  orchestration. They would give tools and retrievers quickly, but hide the loop and limits we
  need to control, and add a large dependency tree.
- **The `google-genai` SDK:** shorter code, but ties the harness to Google types and to its
  release cycle.
- **A local model:** no data leaves the machine, but quality and tool calling are weaker for
  SQL generation, and it needs hardware the team cannot assume.
- **Several providers from the start:** costs time that the agent core needs, with no benefit
  until the benchmark.
