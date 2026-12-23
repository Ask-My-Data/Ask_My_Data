# Traces

Every run of an agent is recorded in a trace: what it was asked, each model call, each tool call
and its result, errors, and why it stopped. A trace can be read back after the session ends to
inspect or replay it.

Code: `src/askmydata/harness/trace.py` (`EventLog`) and `src/askmydata/redaction.py`.

## Format

One file per session, `<directory>/<session_id>.jsonl` (default directory: `traces/`), with one
JSON object per line, in order.
Every event has the same envelope (`Event` in `src/askmydata/harness/models/events.py`):

| Field | Content |
|---|---|
| `timestamp` | UTC time, ISO 8601 |
| `session_id` | Session the event belongs to |
| `actor` | Agent that produced the event (`AgentLoop.agent`) |
| `payload` | Event details; `payload.type` gives the event type |

Event types:

| `payload.type` | Recorded when | Main fields |
|---|---|---|
| `session_started` | A run starts: each question (turn) of the session, or an interrupted turn run again (not when an unfinished run continues) | `agent`, `parent_session_id` (the session that delegated this run, or null), `system_prompt` (the agent's prompt for this run, or null), `messages` (the history so far: earlier turns and the new question) |
| `llm_call` | The model replied | `model`, `usage` (tokens), `duration_ms`, `reply` (text and tool calls) |
| `tool_call` | A tool call was executed or refused | `call` (tool, arguments), `observation` (output or error), `duration_ms` |
| `error` | The run failed | `error_type`, `message`, `code` ([errors.md](errors.md); absent in older traces) |
| `retry` | A model or tool call failed with a retryable error and will run again ([errors.md](errors.md#retries)) | `target` (`llm`, `tool`), `tool_name`, `attempt` (the one that failed, from 1), `max_attempts`, `error_type`, `code`, `message` (as in `error`), `delay_ms` |
| `plan` | The supervisor accepted a plan (`docs/supervisor.md`) | `steps`: `id`, `agent`, `task`, `reason`, `depends_on` |
| `delegation_started` | The supervisor gave a step to an agent (`docs/supervisor.md`) | `step_id`, `agent`, `reason`, `child_session_id`, `depth`, `attempt`, `input` (query rows replaced by `row_count`) |
| `delegation_ended` | The step finished | `step_id`, `status` (`done`, `failed`, `cancelled`), `attempt`, `duration_ms`, `output` (query rows replaced by `row_count`), `error_type` |
| `step_status` | The status of a plan step changed | `step_id`, `status` (`pending`, `running`, `done`, `failed`, `cancelled`), `attempt` |
| `arbitration` | The supervisor decided what to do after a step failed or a result was rejected | `step_id`, `attempt`, `cause`, `error_type` (root cause of an `agent_error`), `reasons` (validator's), `decision` (`retry`, `rerun_step`, `fail`), `target_step_id`, `limit` |
| `answer` | The supervisor built the final answer (`docs/answer.md`) | `verification`, `answer` (text, results with query rows replaced by `row_count`, sources) |
| `failure` | The question ended without an answer (`ask`, [errors.md](errors.md)) | `code` and `error_type` of the root cause, `message` (what the user was told), `retryable` |
| `session_ended` | The run stopped | `stop_reason`, `iterations` |

A plan rejected by the supervisor is an `error` event (`InvalidPlanError`) recorded after the
model's run, followed by a new run for the correction.
A failed tool call has an `error` observation whose `error_code` types the failure (for example
`sql_refused` or `tool_output_too_large`, [errors.md](errors.md)); the code is not sent to the
model. A refused call (tool call budget exhausted) is a `tool_call` with an `error` observation
(`error_code: "not_executed"`) and a duration of 0. A failed run ends with `error`, then a `tool_call` with an `error` observation for
each call it left without an answer, then `session_ended` with `stop_reason: "error"`; a model call over `llm_timeout` ends this way,
with an `error` event of code `llm_timeout`. A run cancelled from outside (a caller's timeout)
records a `tool_call` with a `not_executed` observation for each call it left without an answer,
then `session_ended` with `stop_reason: "cancelled"`, and no `error` event. When the
history cannot fit the context window (ADR 0002), the run ends with an `error` event
(`ContextExhaustedError`), then `session_ended` with `stop_reason: "context_exhausted"`.
The user's session of a question ends with an `answer` or a `failure` event.
If the trace itself cannot be written while recording a failure (full disk, for example), the
original error is still raised and the session is still marked as failed; the trace error is only
logged by type.

Example (shortened):

```json
{"timestamp": "2026-12-02T15:00:00Z", "session_id": "s_1f…", "actor": "sql_analyst", "payload": {"type": "tool_call", "call": {"id": "c1", "name": "run_sql", "arguments": {"sql": "SELECT count(*) FROM ecommerce.orders"}}, "observation": {"call_id": "c1", "tool_name": "run_sql", "status": "ok", "output": {"rows": [[1532]]}, "error": null}, "duration_ms": 12.4}}
```

Reading a trace back:

```python
events = EventLog(Path("traces")).load(session_id)
```

## Sensitive data

A trace keeps what the model saw, including tool outputs (data rows), so it can explain an answer.
It must never contain secrets. Masking is a safety net, not a barrier: the real protection is that
the model and the tools never see secrets (API key sent in an HTTP header, database passwords only
in the connection settings, read-only accounts that cannot read them).

- Every payload is masked in one place (`EventLog.record`) before it is written. The envelope
  (timestamp, session id, actor) is never masked, so masking cannot corrupt it.
- Three kinds of masking (exact lists in `src/askmydata/redaction.py`):
  - known secrets: values of environment variables whose name looks like a secret (6 characters or
    more), read when the `EventLog` is created, masked wherever they appear;
  - credential-looking text: Google API keys, passwords in URLs, `NAME=value` or `"name": value`
    where the name contains a sensitive word (`DB_PASSWORD=…`, `x-goog-api-key: …`), `Bearer …`;
  - fields whose name contains a sensitive word (`password`, `db_password`, `api_key`…): their
    value is masked whatever its type. Known secrets are masked in field names too.
- Masked values are replaced by `[REDACTED]`. Masking errs on the side of hiding: `WHERE token =
  'abc'` or a data value equal to a secret is hidden too.
- If masking makes an event invalid (for example two tool call ids that become identical), the
  event is replaced by an `error` event with `error_type: "RedactionError"` and no content.
- Secrets that are encoded (base64, hexadecimal…) or split are not detected.
- `error` events keep the message only for LLM adapter errors (`LLMError`), cut to 200 characters,
  and for `ContextExhaustedError`, whose message only holds token counts.
  The Gemini adapter never quotes a raw response body or the content of a malformed response, only
  the API's own error message or the location of the problem. For any other exception only its type
  is kept: its message may quote data or driver messages.
- Application logs (for example unexpected tool errors logged by the registry) are never copied
  into traces.
- Gemini thought signatures (`provider_data`) are not recorded: they are opaque and useless to read.

## File safety

- Session ids are limited to letters, digits, `_` and `-` (128 characters), so a session id cannot
  point to another file.
- The trace directory is set to mode `700` and files to mode `600` on every write, even if they
  already existed with wider permissions. A symbolic link in place of a trace file is refused.
- `traces/` is ignored by Git and by the Docker build context. A trace file must never be served
  directly (it contains data rows): read it through `EventLog.load`.
- Each event is appended with a single write, so agents running in parallel on the same session do
  not mix their lines on a local disk.
