# Tool registry

The tool registry declares the tools an agent can call, then validates and runs the calls the
model requests. It is in `src/askmydata/harness/tools.py`. The agent loop sends the tool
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
permission other than `read_data`, or models that are not `Record`. Register tools when the
registry is created: it is shared by every session that uses it.

Only tools that read data sources are allowed: no tool can write data or touch the file system,
git, the network or the host. The registry only checks the declared permission, so what a tool
actually does is checked in code review.

## Running a call

`ToolRegistry.run(call)` never raises. It returns a `ToolCallPayload`: the call, its
`Observation` and its duration. Every failure becomes an `error` observation, which the loop sends
back to the model so it can correct its call.

| Case | Observation error |
|---|---|
| Unknown tool | `Unknown tool 'x'. Available tools: a, b` |
| Invalid arguments (missing, wrong type, unknown field) | `Invalid arguments for 'x': <field>: <reason>`. The tool does not run. |
| The tool raises `ToolError` or `ConnectorError` | The exception message |
| The tool raises any other exception | `Tool 'x' failed because of an internal error`. The exception is logged. |
| The output does not match the `output` model or cannot become JSON | `Tool 'x' returned an invalid output`. The details are logged. |

Names and fields written by the model are cut to 64 characters when they are sent back, so a
call cannot flood the conversation.

On success, the output is validated again against the `output` model, even if the tool built it
already, and stored as JSON in the observation.

## What tools must do

- Raise `ToolError` for failures the model can fix, with a message that helps it: for example the
  known table names. Connectors raise `ConnectorError`, which is handled the same way. These
  messages are sent to the model and stored in the trace, so they must not contain secrets or
  connection settings.
- Treat every other exception as a bug: its message and the invalid outputs stay in the logs,
  which can therefore contain driver messages or data rows.
- Return the declared output model. Values must be JSON compatible: no `NaN` or infinity.

## Trace

The registry can be shared by several sessions at once, so it does not write to the event log
itself. The loop records the `ToolCallPayload` of each call in the event log
([traces.md](traces.md)). Calls refused because the tool call budget is exhausted never reach the
registry: the loop creates their observation and records it too.
