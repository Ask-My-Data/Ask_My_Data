# Validator

The Validator (F03, #20) checks that the SQL Analyst's result answers its task, and returns a
verdict: `valid`, `invalid` or `uncertain`, with reasons. The supervisor uses the verdict to
accept the result, rerun the SQL step with the reasons as feedback, or mark the answer as
unverified (`docs/supervisor.md`, Arbitration; `docs/answer.md`). Contracts: `ValidatorInput`
and `ValidatorOutput` in `docs/agent-contracts.md`. Design: ADR 0011.

Code: `src/askmydata/agents/validator/`.

```python
validator = Validator(llm, EventLog(), capabilities_for)
verdict = await validator.run(validator_input, context)
```

`capabilities_for` is the same lookup the supervisor receives (data source name → capabilities,
or `LookupError`). The Validator uses it for the dialect, to read the query as it ran. An unknown
data source raises `AgentError` before any model call.

## How a verdict is reached

1. **Code checks** (`checks.py`) run on the request, without any model.
2. If a check found the result `invalid`, the verdict is `invalid` with the checks' reasons. No
   model call is made.
3. Otherwise **one model call** judges the result (`prompts/validator.md`). The model has no
   tools: everything it needs is in the request.
4. The model's verdict is **capped by the code checks**: an `uncertain` finding turns `valid`
   into `uncertain`. Code can make a verdict worse, never better. The findings' reasons are
   added after the model's, so they reach the answer and, on a rejection, the SQL Analyst.

## Code checks

| Check | Severity | Finding |
|---|---|---|
| `tables` | `invalid` | The query is not one read query over the tables found by discovery (`validate_query`, `docs/sql-validation.md`): another table, a write, several statements, or a query that cannot be parsed |
| `no_table` | `invalid` | The query reads no table (`SELECT 123456`, a CTE or `VALUES` of literals): its result does not come from the data, for example after a prompt injection |
| `empty` | `uncertain` | The result has no rows. It is a valid result (contracts rule 5), but nothing in it confirms the analysis |
| `all_null` | `uncertain` | Every value is NULL, typically an aggregate over rows the filters did not match |
| `truncated` | `uncertain` | A limit of the source cut the result, on rows (`max_rows`) or size (`max_result_chars`, `docs/connectors.md`), so the analysis may not cover every row |

## The model call

The model receives one JSON object, so no value can forge a field (as for synthesis,
`docs/answer.md`). Non-ASCII characters are escaped (`\uXXXX`), so invisible ones (zero-width,
bidi, tags) stay visible:

| Field | Content |
|---|---|
| `question`, `task` | The user's question and the checked step's task |
| `tables` | Tables of the context, with their columns and types |
| `definitions` | Business terms and their definitions |
| `sql`, `columns` | The query that ran and its result columns |
| `rows`, `row_count` | At most 20 rows, and the total count |
| `rows_cut_by_query_limit` | Whether a limit of the source (rows or size) cut the result |
| `analysis` | The SQL Analyst's analysis |
| `code_checks` | The findings, with their severity |

It replies `{"verdict": "...", "reasons": ["..."]}`, with one to five reasons (ADR 0003). An
invalid reply is recorded as an `error` event (`InvalidVerdictError`) and sent back for one
correction. A second invalid reply, a failed model call or a stop without a reply raises
`AgentError`, which the supervisor retries within its limits.

## Trace

A run with a model call has its own child session (agent `validator`): `session_started` (with
the request), `llm_call`, and any rejected reply as an `error` event. A rejection by the code
checks makes no model call; its verdict and reasons are in the supervisor's `delegation_ended`
event, like every verdict.

## Not covered

The Validator does not run queries of its own (for example, to recount rows). That would need
the SQL tool of the SQL Analyst (#19) and is not required by #20.
