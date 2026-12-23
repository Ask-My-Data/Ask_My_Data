# Errors

Every failure ends in an explicit error: a question returns an answer or a `Failure` that says
why there is none, never an exception, a hang or an empty answer. This page lists the error
types, their codes and what the user is told. Decision: [ADR 0012](adr/0012-error-model.md).

Code: `src/askmydata/errors.py` (base), `src/askmydata/ask.py` (`ask`, `Failure`).

## The model

Every error the project raises on purpose derives from `AskMyDataError`. Each error class
declares, for its whole type:

| Attribute | Meaning |
|---|---|
| `code` | Stable identifier (`snake_case`), written in traces, tool observations and failures. Never rename one: benchmark reports count failures by code. |
| `retryable` | Running the same operation again can succeed (the provider was overloaded, the source was busy). Read by the retry policies ([Retries](#retries)). `False` when the input must change first, or when the same call would most likely fail the same way. |
| `user_message` | What the user is told, a full sentence. It never quotes the exception's own message, which can contain SQL, data values or driver text. |

The exception's own message is for the model (tool errors) and for the trace. Any exception
that is not an `AskMyDataError` is a bug: its code is `internal_error`, it is never retried, and
its message is never shown or traced (it is logged, like every unexpected exception).

## From an exception to the user

`ask(supervisor, question, data_source, context)` is the entry point of the API and the CLI. It
returns the supervisor's `Answer`, or a `Failure`:

| Field | Content |
|---|---|
| `code` | Code of the root cause |
| `message` | `user_message` of the root cause |
| `retryable` | Whether asking again later can help |
| `session_id` | The user's session: its trace holds the details |

The **root cause** is the deepest `AskMyDataError` in the `raise ... from` chain: agents wrap
the errors they cannot handle (`AgentError(...) from LLMConfigError`), and the deepest one says
best what went wrong. A cause that is not ours is not followed, and `raise ... from None` ends
the chain.

`ask` records a `failure` event in the user's session (`docs/traces.md`), the counterpart of the
`answer` event. A trace that cannot be written is logged by type and does not hide the failure.
A cancelled question (`CancelledError`, the client went away) is not a failure: it is raised.

## Where codes appear

- `Failure.code`, returned to the API and the CLI;
- the `failure` event of the user's session, and the `code` of every `error` event;
- `Observation.error_code` of a failed tool call. Only `error` is sent to the model: the code is
  for the trace and the benchmark.

## Error types

### Language model (`llm/base.py`)

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `LLMError` | `llm_error` | no | Base of model call failures; also a request the provider refused for another reason (HTTP 400) |
| `LLMConfigError` | `llm_config` | no | The API key is missing or invalid, or the provider refuses the key or the model (HTTP 401, 403, 404) |
| `LLMUnavailableError` | `llm_unavailable` | yes | Network error, or the provider is overloaded or failing (HTTP 429, 5xx) |
| `LLMResponseError` | `llm_bad_response` | yes | The reply is malformed, unfinished, or has neither text nor tool call |
| `LLMOutputLimitError` | `llm_output_limit` | no | The reply was cut off (status `incomplete`), most likely at the output token limit: the same call would be cut off again (ADR 0013). A subclass of `LLMResponseError` |
| `LLMTimeoutError` | `llm_timeout` | yes | The model did not answer within the loop's `llm_timeout` ([Timeouts](#timeouts)). Raised by the loop, not by an adapter |

Adapter messages are written by our code (the provider's body is never quoted), so they are the
only exception messages kept in `error` events, shortened.

### Data sources (`connectors/base.py`)

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `ConnectorError` | `source_error` | no | The source cannot answer: SQL error, result over `max_rows` or `max_result_chars`, schema problem. The model can often fix its query |
| `SourceUnavailableError` | `source_unavailable` | yes | The source cannot be reached, or no connection was free in time |
| `QueryTimeoutError` | `query_timeout` | no | The query ran longer than `query_timeout`: it must be made more selective |

### Source configuration (`connectors/registry.py`)

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `SourceConfigError` | `source_config` | no | The source configuration file cannot be read, or an entry has an unknown type or invalid fields (`docs/connectors.md`) |

### SQL validation (`sql/validation.py`)

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `SQLValidationError` | `sql_refused` | no | The query is not a single read query over the allowed tables, or cannot be parsed. It was refused before execution and must be rewritten: running it again cannot succeed (`docs/sql-validation.md`) |

### Tools (`harness/tools/errors.py`)

A tool call never raises: each failure becomes an `error` observation sent to the model, with
the error's message and code (`docs/tool-registry.md`).

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `ToolError` | `tool_error` | no | A tool's expected failure, with a message that helps the model fix its call |
| `UnknownToolError` | `unknown_tool` | no | The model called a tool that is not registered |
| `InvalidArgumentsError` | `invalid_arguments` | no | The arguments do not match the tool's `params` model |
| `ToolOutputTooLargeError` | `tool_output_too_large` | no | The output is over the tool's `max_output_chars`: the model must ask for less data |
| `ToolTimeoutError` | `tool_timeout` | no | The call ran longer than the tool's `timeout` and was cancelled ([Timeouts](#timeouts)). Not retried: the model is asked for less work instead (ADR 0013) |
| `ToolInternalError` | `internal_error` | no | A bug in the tool: an unexpected exception or an output that breaks its model. Details are only logged |

Tool errors from connectors and SQL validation keep their own codes (`source_error`,
`query_timeout`, `sql_refused`…). A call the loop did not run (tool call budget exhausted, or the
run failed or was cancelled first) has the code `not_executed`.

### Harness (`harness/`)

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `ContextExhaustedError` | `context_exhausted` | no | The messages that must be kept do not fit the context window (ADR 0002). The run stops with `stop_reason: "context_exhausted"` |
| `SessionError` | `session_error` | no | Base of session management errors |
| `SessionNotFoundError` | `session_not_found` | no | No saved session has this id |
| `SessionBusyError` | `session_busy` | yes | Another operation is already running on the session |
| `SessionStateError` | `session_state` | no | The session cannot make this transition (for example, run a closed session) |
| `InvalidHistoryError` | `invalid_history` | no | A saved history breaks a rule providers rely on |

### Agents and supervisor (`agents/`)

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `AgentError` | `agent_failed` | yes | An agent cannot return a valid output: a limit was reached, its model call failed, or its reply stayed invalid. A new run can succeed (ADR 0009), unless its root cause is not retryable: the supervisor then fails the step at once |
| `InvalidReplyError` | `invalid_reply` | yes | The model's reply does not follow the expected JSON format. The model gets one correction attempt; the error then becomes the cause of an `AgentError` |
| `InvalidDiscoveryError` | `invalid_reply` | yes | Discovery's reply selects a source, table or column that its run did not describe (`docs/discovery.md`) |
| `InvalidAnalysisError` | `invalid_reply` | yes | The SQL Analyst's reply does not point to a complete query of its run (`docs/sql-analyst.md`) |
| `InvalidVerdictError` | `invalid_reply` | yes | The Validator's reply is not a valid verdict (`docs/validator.md`) |
| `InvalidPlanError` | `invalid_plan` | yes | The reply is not a valid plan (`docs/supervisor.md`) |
| `InvalidAnswerError` | `invalid_answer` | yes | The reply is not a valid answer (`docs/answer.md`) |
| `StepInputError` | `step_input` | no | The input of a step cannot be built from its dependencies (for example, discovery found another data source) |
| `DelegationError` | `delegation_failed` | no | Base of plan run failures. Retries already happened inside the run (ADR 0009) |
| `DelegationDepthError` | `delegation_too_deep` | no | Delegating would exceed `DelegationLimits.max_depth` |
| `StepFailedError` | `step_failed` | no | A step failed after the allowed retries; the run stopped |
| `ResultRejectedError` | `result_rejected` | no | The validator still rejected a result after the last rerun: no answer is given |
| `SynthesisError` | `synthesis_failed` | no | The outputs of the plan cannot be turned into an answer |

### Business documentation (`rag/`)

| Type | Code | Retryable | Raised when |
|---|---|---|---|
| `DocumentError` | `document_unreadable` | no | A file of `business-docs/` cannot be read. It is reported for that file in the `IngestionReport` and the other files are still read (`docs/rag.md`) |
| `PdfError` | `document_unreadable` | no | A PDF cannot be parsed, is protected by a password, or has more than 200 pages. It becomes a `DocumentError` for its file |
| `BusinessDocsMissingError` | `business_docs_missing` | no | `business-docs/` is not a folder of the project given to `index_business_docs`: the index is left as it is (`askmydata reindex` run from another folder) |

### Injected faults (`faults/errors.py`)

Raised only when a fault is injected on purpose ([fault-injection.md](fault-injection.md)). Each
one subclasses the error it imitates and keeps its code and `retryable` flag, so it is handled
exactly like the real one; only its `error_type` in the trace shows that it was injected.

| Type | Code | Retryable | Imitates |
|---|---|---|---|
| `InjectedLLMTimeoutError` | `llm_timeout` | yes | `LLMTimeoutError` (fault `llm_timeout`) |
| `InjectedSQLError` | `source_error` | no | `ConnectorError` (fault `sql_error`) |
| `InjectedSourceUnavailableError` | `source_unavailable` | yes | `SourceUnavailableError` (fault `tool_unavailable`) |
| `InjectedAgentError` | `agent_failed` | yes | `AgentError` (fault `agent_failure`) |

### Base and internal errors

| Type | Code | Retryable | Meaning |
|---|---|---|---|
| `AskMyDataError` | `error` | no | Base of every error above; not raised directly |
| any other exception | `internal_error` | no | A bug. User message: "The question could not be answered because of an internal error." |

## Timeouts

Every model call and every tool call has a timeout, so a slow provider or tool cannot hold a run
forever.

| Call | Setting | Default | On timeout |
|---|---|---|---|
| Model call | `LoopLimits.llm_timeout` | 60 s | The loop raises `LLMTimeoutError`: an `error` event, then `session_ended` with `stop_reason: "error"` |
| Tool call | `Tool.timeout`, per tool | 30 s (`DEFAULT_TOOL_TIMEOUT`) | The call is cancelled and the model gets a `tool_timeout` observation; the run goes on |
| `run_sql` | `execute_timeout` of the connector + 5 s | 50 s on PostgreSQL | As for any tool |
| Query | `ConnectorLimits.query_timeout` | 30 s | `QueryTimeoutError`, sent to the model (`docs/connectors.md`) |

`run_sql` waits longer than its connector can take (`Capabilities.execute_timeout`: waiting for a
connection, the query and the server's grace), so a slow query normally ends with the connector's
"ran longer than N seconds" message, which tells the model what to change. If the tool timeout
fires anyway, cancelling the call still stops the query: psycopg sends a cancel to the server, and
DuckDB is interrupted.

The Gemini adapter's own HTTP timeout (75 s) is only a backstop for a stuck connection; the loop's
timeout is the one that normally fires. The loop also sends `ContextLimits.reserved_output_tokens`
as the model's output limit (`max_output_tokens`), so a reply cannot be longer than the space the
context window keeps for it. The limit counts thinking tokens too: a reply cut off by it comes
back with the status `incomplete` and fails with `LLMOutputLimitError` (`llm_output_limit`), whose
message points to the output token limit.

A run cancelled from outside (a caller's `asyncio.timeout`, a client that went away) answers every
call it left without an answer (`not_executed`), ends with `stop_reason: "cancelled"`, and raises
the cancellation again. The session does not stay in a turn that nothing runs: the next question
can be asked.

## Retries

A model call or a tool call that fails with a `retryable` error runs again, within a
`RetryPolicy` (`harness/retry.py`, ADR 0013). Any other error is raised, or sent to the model, at
the first failure: a refused query is never run again, and a bug is never hidden.

| Call | Setting | Default | After the last attempt |
|---|---|---|---|
| Model call | `LoopLimits.llm_retry` | 3 attempts, waits of 1 s then 2 s | The error is raised and ends the run (`stop_reason: "error"`) |
| Tool call | `LoopLimits.tool_retry` | 2 attempts, a wait of 0.5 s | The last error is sent to the model as an observation; the run goes on |

`max_attempts` counts the first call (1 means no retry, at most 10). The wait after attempt *n*
is `initial_delay × multiplier^(n-1)`, at most `max_delay`, with no random part, so runs are
reproducible. Each failed attempt that will be retried is a `retry` event in the trace
([traces.md](traces.md)); every attempt counts in the session's `llm_calls`, and a retried tool
call counts once against `max_tool_calls`.

| Retried | Never retried |
|---|---|
| `LLMUnavailableError`, `LLMTimeoutError`, `LLMResponseError` | `LLMConfigError`, `LLMOutputLimitError` |
| `SourceUnavailableError` | `SQLValidationError`, `QueryTimeoutError`, `ConnectorError`, every other tool error |
| | Any exception that is not an `AskMyDataError` (`internal_error`) |

These retries are per call. The supervisor's retries of a whole step (ADR 0009) come on top,
when an agent run still fails and the root cause of its `AgentError` is retryable. The
acceptance test `tests/acceptance/test_f04_failure_handling.py` (#26) checks both levels: a tool
that keeps failing is tried exactly `max_attempts` times per call, and the question ends with an
explicit failure.

## Tool output size cap

Every tool output has a size cap, checked by the registry after the output is validated:
`Tool.max_output_chars`, the length of the output as JSON (default `DEFAULT_MAX_OUTPUT_CHARS` =
32,000 characters, about 8,000 tokens). An output over the cap is refused with
`ToolOutputTooLargeError`, never truncated: a truncated result would silently lose rows and
lead to a wrong answer. The model is told the size and the limit, and asked for less data.

Why: `fit_context` never trims the latest group of messages (the last model reply and its tool
results, ADR 0002), so one huge output could exhaust the context window. With the cap, one
output uses at most about a quarter of the default budget. SQL results are capped earlier, by
the connector (`max_result_chars`, `docs/connectors.md`); the registry cap covers every tool.

## Adding an error type

1. Derive it from the closest existing type, or from `AskMyDataError`.
2. Set `code` (new, `snake_case`), `retryable` if it differs from its parent, and
   `user_message` (a full sentence that quotes nothing from the exception).
3. Add it to the table above. `tests/test_errors.py` fails for an error class without the
   common base, with a malformed code or message, or missing from this page.
