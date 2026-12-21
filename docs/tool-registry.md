# Tool registry

The tool registry declares the tools an agent can call, then validates and runs the calls the
model requests. It is in `src/askmydata/harness/tools/` (`registry.py`, and `errors.py` for its
error types). The agent loop sends the tool
declarations to the model on every turn and runs each requested call through the registry.

## Declaring a tool

A tool has:

| Field | Purpose |
|---|---|
| `name` | Name the model uses. Letters, digits and `_`, at most 64 characters, not starting with a digit. |
| `description` | Tells the model when to use the tool. Required. |
| `params` | `Record` model of the arguments. Its JSON schema is sent to the model, including `Field(description=...)` texts. Unknown arguments are refused. Values are converted when possible (`"10"` or `10.0` for an integer), because models do not always send exact JSON types. |
| `output` | `Record` model of the result. Fields it does not declare are refused. |
| `permission` | Only `read_data` exists. |
| `run` | Async function taking `params` and returning `output`. |
| `max_output_chars` | Size cap of the output as JSON. Optional: 32,000 characters (`DEFAULT_MAX_OUTPUT_CHARS`), about 8,000 tokens. |
| `timeout` | Seconds a call may run before it is cancelled. Optional: 30 s (`DEFAULT_TOOL_TIMEOUT`). A tool that waits on another timeout (a query) must set a longer one, so the model gets the more precise message ([errors.md](errors.md#timeouts)). |

```python
class CountParams(Record):
    table: str = Field(description="Qualified table name: schema.table")


class CountOutput(Record):
    table: str
    rows: int


async def count_rows(params: CountParams) -> CountOutput: ...


registry = ToolRegistry(
    [
        Tool(
            "count_rows",
            "Count the rows of a table.",
            CountParams,
            CountOutput,
            "read_data",
            count_rows,
        ),
    ]
)
```

Registration fails with `ValueError` for an invalid or duplicate name, an empty description, a
permission other than `read_data`, models that are not `Record`, a `max_output_chars` below 1, or a `timeout` that is not
positive. Register tools when the
registry is created: it is shared by every session that uses it.

Only tools that read data sources are allowed: no tool can write data or touch the file system,
git, the network or the host. The registry only checks the declared permission, so what a tool
actually does is checked in code review.

## Running a call

`ToolRegistry.run(call)` never raises. It returns a `ToolCallPayload`: the call, its
`Observation` and its duration. Every failure becomes an `error` observation, which the loop sends
back to the model so it can correct its call. The observation's `error_code` types the failure
for the trace and the benchmark; it is not sent to the model ([errors.md](errors.md)).

| Case | Observation error | `error_code` |
|---|---|---|
| Unknown tool | `Unknown tool 'x'. Available tools: a, b` | `unknown_tool` |
| Invalid arguments (missing, wrong type, unknown field) | `Invalid arguments for 'x': <field>: <reason>`. The tool does not run. | `invalid_arguments` |
| The tool raises `ToolError`, `ConnectorError` or `SQLValidationError` | The exception message | the error's code (`tool_error`, `source_error`, `query_timeout`, `sql_refused`…) |
| The call runs longer than `timeout` | `Tool 'x' did not finish within N seconds and was stopped: ask for less work (…)`. The call is cancelled. | `tool_timeout` |
| The tool raises any other exception, `TimeoutError` of its own included | `Tool 'x' failed because of an internal error`. The exception is logged. | `internal_error` |
| The output does not match the `output` model or cannot become JSON | `Tool 'x' returned an invalid output`. The details are logged. | `internal_error` |
| The output as JSON is longer than `max_output_chars` | `The output of 'x' has N characters, over the limit of M: ask for less data (…)`. Never truncated. | `tool_output_too_large` |

Names and fields written by the model are cut to 64 characters when they are sent back, so a
call cannot flood the conversation.

On success, the output is validated again against the `output` model, even if the tool built it
already, and stored as JSON in the observation.

## What tools must do

- Raise `ToolError` for failures the model can fix, with a message that helps it: for example the
  known table names. Connectors raise `ConnectorError` and SQL validation `SQLValidationError`,
  which are handled the same way.
- Keep outputs small: a result over `max_output_chars` is refused, because the latest tool
  results are never trimmed from the context (ADR 0002). Raise the cap for one tool only if its
  outputs are known to stay well inside the context budget. These
  messages are sent to the model and stored in the trace, so they must not contain secrets or
  connection settings.
- Treat every other exception as a bug: its message and the invalid outputs stay in the logs,
  which can therefore contain driver messages or data rows.
- Return the declared output model. Values must be JSON compatible: no `NaN` or infinity.

## Trace

The registry can be shared by several sessions at once, so it does not write to the event log
itself. `run(call, retry, on_retry, sleep)` runs a call again after a retryable failure, within
the `RetryPolicy` it is given (none by default); the loop passes `LoopLimits.tool_retry` and an
`on_retry` that records a `retry` event before each wait ([errors.md](errors.md#retries)). The
payload's duration covers every attempt, and its observation is the one of the last attempt. The loop records the `ToolCallPayload` of each call in the event log
([traces.md](traces.md)). Calls refused because the tool call budget is exhausted never reach the
registry: the loop creates their observation and records it too.
