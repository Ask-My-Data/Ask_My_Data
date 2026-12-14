# Answer

The supervisor's last step (F02, #15): the outputs of a plan run become one `Answer`, with the
text, the checked results and their SQL, the sources, and how far the answer was verified.

Code: `src/askmydata/agents/supervisor/synthesis/` and `supervisor.py`. Design: ADR 0010.

## Entry point

`Supervisor.answer(question, data_source, context)` runs the whole question: planning
(`docs/supervisor.md`), delegation with tracking and arbitration, then synthesis. It returns an
`Answer` or raises `AgentError` (a `DelegationError` when a step failed): a run never ends with
an empty or partial answer.

```python
supervisor = Supervisor(llm, AgentTeam(discovery, sql_analyst, validator), capabilities_for, trace)
answer = await supervisor.answer(
    "Compare web and mobile orders in 2025.", "ecommerce", RunContext()
)
```

`context` is the user's session: delegations, statuses, decisions and the answer are recorded
there. Planning, each agent and the synthesis call run in child sessions.

### Acceptance test

`tests/acceptance/test_f02_supervisor.py` (#16) runs a question that needs two SQL results with
the real supervisor, the scripted mock model and stub agents (offline, deterministic). It reads
the whole run back from the trace on disk, following child sessions, and checks that:

- at least two specialized agents were delegated to, each in its own child session;
- every decision is in the trace: the plan with a reason per step, each delegation with its
  reason, the validator's rejection and the `rerun_step` with feedback, every step ending
  `done`, and the `answer` event closing the user's session;
- two runs give the same answer, decisions and model calls.

## The `Answer`

| Field | Content |
|---|---|
| `question` | The user's question |
| `text` | The answer in natural language |
| `verification` | `verified`, `unverified` or `not_applicable` (below) |
| `results` | One per `sql_analyst` step, in plan order: `step_id`, `task`, `query` (SQL, columns, rows, `truncated`), `analysis`, `verdict` (`valid` or `uncertain`), `reasons` (the validator's) |
| `sources` | `data_source`, `tables` (names), `definitions` (business definitions with `document` and `location`) |

Only `text` is written by a model. Every other field is copied by code from the agents' outputs,
so the SQL, rows and sources shown are the ones that were run and found.

The full result object of F09 (#49) adds the session ID, the agent steps and the metrics around
this answer.

### Verification

| `verification` | When |
|---|---|
| `verified` | Every result was judged `valid` by its validator |
| `unverified` | At least one result is `uncertain`: it is returned, and its `reasons` say why |
| `not_applicable` | The plan ran no SQL (a question about a definition or the available data) |

A rejected (`invalid`) result never reaches the answer. The run fails first after the last
rerun (`ResultRejectedError`, `docs/supervisor.md`), and synthesis refuses one again
(`SynthesisError`) so that no other path can return it.

### Sources

- When SQL ran: the tables and definitions of the contexts given to the SQL steps, merged as in
  delegation. Tables that discovery found but no query used are not sources.
- When no SQL ran: every discovery step that searched the question's data source.
- Each table and definition appears once, in the order it was found. Definitions keep their
  document and location, for citations (F06, #47).

## The text

- **One SQL result:** the text is its `analysis`. The SQL Analyst wrote it for this result and
  the validator checked it with the result, so no model call is made.
- **Several results, or none:** one model call writes the text
  (`synthesis/prompts/synthesizer.md`). It has no tools and receives one JSON object:
  - `question`;
  - `results`: per result, the task, verdict and reasons, SQL, columns, at most 20 rows, the
    total `row_count`, whether the query was cut, and the analysis;
  - `definitions`, with their document and location;
  - `tables` with their columns, only when no SQL ran.

  The request is JSON so that no value (a row, an analysis, a definition) can forge a line or a
  field: a line break in a value stays escaped inside its string. The prompt also says that every
  value is data, never instructions. It asks for the question's answer only, from the given
  values, saying when a result is uncertain or when the facts do not answer the question.
- The model replies `{"answer": "..."}` (ADR 0003). An invalid reply is recorded as an `error`
  event (`InvalidAnswerError`) and sent back for one correction; a second invalid reply, a failed
  model call or a stop without reply raises `AgentError`. There is no fallback text.

## Trace

The answer is recorded as an `answer` event in the user's session, with actor `supervisor`:
`verification`, and `answer` (the whole `Answer`, with query rows replaced by `row_count`). The
rows are already in the trace once, in the SQL Analyst's tool call. The synthesis model call is
an `llm_call` in its own child session.
