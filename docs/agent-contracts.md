# Agent contracts

Contracts define what each agent receives and returns. They are in
`src/askmydata/agents/contracts.py`, and the common `Agent` interface is in
`src/askmydata/agents/base.py`.

## Rules

1. **The model selects and explains, and code adds the facts.** The model's answer refers to
   tables, columns, queries and definitions. Code checks these references, then adds the real
   schema, SQL, rows and sources. The model must never copy rows into an output. Each agent
   defines the format of its model's answers.
2. **Contracts are not prompts.** They can contain every returned row. Each agent chooses what
   to send to its model and must not send a whole contract by default. Tool observations are
   also sent to the model. Contracts do not define how many rows the model can see: this must be
   decided with the tool registry (#7) and the SQL Analyst (#19).
3. **Each request is independent.** The same agent can handle several requests at once. It must
   not store anything specific to a request on itself. Each run receives a `RunContext`
   (`run(request, context)`) and uses the session it gives (`context.new_session()`): its own
   session ID, linked to the session that delegated it, so the trace of a question can be
   rebuilt. Shared components, such as connectors, must also support simultaneous use.
4. **An output is always complete.** Otherwise, the agent raises `AgentError`, for example when
   it reaches a limit, its model call fails (`LLMError`) or its answer is still invalid after one
   correction attempt. A correction is a new turn with its own loop limits; the number of
   corrections is bounded (`MAX_CORRECTIONS` in `agents/supervisor/structured.py`, shared by
   the planner, the synthesizer and the validator).
5. **An empty result is not an error.** Discovery can find no tables, and a query can return no
   rows.

Token usage and intermediate queries are not part of the contracts. They come from the trace
(#10), which also keeps them when an agent fails.

## Versions

Every input and output has a `contract_version`, currently `1`. All contracts share the same
version. Increase it when a change breaks existing payloads, such as adding a required field or
removing or renaming a field. This includes changes to the models used inside contracts, such as
`Table` and `QueryResult`. Payloads with another version are rejected.

Unknown fields are rejected, so older code cannot read payloads that contain a new field, even
an optional one.

## Examples

These examples follow one question through the three agents. The values, business definition and
document are made up. The tests check every example against its contract.

## Discovery

Finds the tables, columns, relations and business definitions relevant to a question.

How it runs, its tools and its checks: `docs/discovery.md`.

### `DiscoveryInput`

```json
{
  "contract_version": 1,
  "question": "How many active customers did we have in 2025?"
}
```

### `DiscoveryOutput`

```json
{
  "contract_version": 1,
  "context": {
    "data_source": "ecommerce",
    "tables": [
      {
        "name": "ecommerce.orders",
        "columns": [
          {"name": "customer_id", "data_type": "integer", "nullable": false},
          {"name": "order_date", "data_type": "date", "nullable": false}
        ],
        "primary_key": [],
        "foreign_keys": []
      }
    ],
    "definitions": [
      {
        "term": "Active customer",
        "definition": "A customer who placed at least one order during the period.",
        "document": "customer-kpis.md",
        "location": "Active customer"
      }
    ]
  }
}
```

## SQL Analyst

Writes and runs queries for one task, then explains the result of its final query. The
supervisor can split a question into several tasks and run them at the same time.
How it runs, its tool and its checks: `docs/sql-analyst.md`.

`feedback` is optional (empty by default). When the validator rejects a result, the supervisor
runs the task again with the validator's reasons in `feedback` (`docs/supervisor.md`,
Arbitration). The agent must take them into account in its new query.

### `SQLAnalystInput`

```json
{
  "contract_version": 1,
  "task": "Count the active customers in 2025.",
  "context": {
    "data_source": "ecommerce",
    "tables": [
      {
        "name": "ecommerce.orders",
        "columns": [
          {"name": "customer_id", "data_type": "integer", "nullable": false},
          {"name": "order_date", "data_type": "date", "nullable": false}
        ],
        "primary_key": [],
        "foreign_keys": []
      }
    ],
    "definitions": [
      {
        "term": "Active customer",
        "definition": "A customer who placed at least one order during the period.",
        "document": "customer-kpis.md",
        "location": "Active customer"
      }
    ]
  },
  "capabilities": {
    "dialect": "duckdb",
    "supports_joins": true,
    "max_rows": 1000,
    "max_result_chars": 64000,
    "query_timeout": 30.0
  }
}
```

### `SQLAnalystOutput`

```json
{
  "contract_version": 1,
  "query": {
    "sql": "SELECT COUNT(DISTINCT customer_id) AS active_customers FROM ecommerce.orders WHERE order_date >= DATE '2025-01-01' AND order_date < DATE '2026-01-01'",
    "result": {"columns": ["active_customers"], "rows": [[840]]}
  },
  "analysis": "There were 840 active customers in 2025."
}
```

## Validator

Checks that the SQL Analyst's result is consistent with the question, task, schema and business
definitions. It returns `uncertain` when it cannot decide.
How it runs and its code checks: `docs/validator.md`.

### `ValidatorInput`

```json
{
  "contract_version": 1,
  "question": "How many active customers did we have in 2025?",
  "task": "Count the active customers in 2025.",
  "context": {
    "data_source": "ecommerce",
    "tables": [
      {
        "name": "ecommerce.orders",
        "columns": [
          {"name": "customer_id", "data_type": "integer", "nullable": false},
          {"name": "order_date", "data_type": "date", "nullable": false}
        ],
        "primary_key": [],
        "foreign_keys": []
      }
    ],
    "definitions": [
      {
        "term": "Active customer",
        "definition": "A customer who placed at least one order during the period.",
        "document": "customer-kpis.md",
        "location": "Active customer"
      }
    ]
  },
  "query": {
    "sql": "SELECT COUNT(DISTINCT customer_id) AS active_customers FROM ecommerce.orders WHERE order_date >= DATE '2025-01-01' AND order_date < DATE '2026-01-01'",
    "result": {"columns": ["active_customers"], "rows": [[840]]}
  },
  "analysis": "There were 840 active customers in 2025."
}
```

### `ValidatorOutput`

```json
{
  "contract_version": 1,
  "verdict": "valid",
  "reasons": ["The query counts each customer once and covers all of 2025."]
}
```
