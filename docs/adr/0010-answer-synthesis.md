# ADR 0010: Answer synthesis: facts by code, text by the model only when needed

- **Status:** Proposed
- **Date:** 2026-12-09
- **Issue:** #15

## Context

After delegation (#13) and arbitration (#14), a plan run gives the outputs of every step:
discovery contexts, SQL results with their analysis, and validator verdicts. The supervisor must
turn them into one answer with the text, the validated result, the SQL and the sources, and must
not return a rejected result unless it is flagged as unverified (F02). Only a final answer that
matches the ground truth counts in the benchmark, and every model call adds cost, latency and a
chance of error.

## Decision

1. **Code builds every fact** of the `Answer`: results (SQL, rows, analysis, verdict, reasons)
   and sources (data source, tables given to the SQL steps, business definitions with their
   document and location). The model writes only the text, as for the agent contracts.
2. **One SQL result: no model call.** The text is the result's `analysis`, written by the SQL
   Analyst for this result and checked by the validator with it.
3. **Several results, or none: one synthesis model call** with no tools. It receives one JSON
   object with the question, each result with a sample of at most 20 rows, the definitions and,
   without SQL, the tables found. JSON keeps values from the data, the agents or the documents
   from forging lines of the request, and the prompt treats every value as data, never as
   instructions. It replies `{"answer": "..."}` with one correction (ADR 0003); the parsing and
   correction logic is shared with the planner (`agents/supervisor/structured.py`).
4. **Verification status:** `verified` when every result is `valid`, `unverified` when one is
   `uncertain` (returned, with the validator's reasons), `not_applicable` without SQL. A
   rejected result fails the run in #14 and is refused again by synthesis.
5. **Failure is explicit:** if the synthesis call fails after its correction, the question fails
   with `AgentError`. There is no fallback text.
6. **`Supervisor.answer()`** chains planning, delegation and synthesis, and the answer is
   recorded as an `answer` event in the user's session, with rows replaced by their count.

## Consequences

- Most simple questions cost no extra model call, and their text is the one the validator
  checked.
- The text of a combined answer is not checked by the validator. The prompt restricts it to
  the given values, and the facts next to it (SQL, rows) let a reader check it.
- The model sees at most 20 rows per result: a question whose answer needs more rows must be
  answered by a query that aggregates them.
- Sources list every definition in the contexts used, not only those the text relies on; F06
  (#47) can narrow them.
- The F09 result model (#49) wraps the `Answer` with the session ID, steps and metrics.

## Alternatives considered

- **Always call the model**, even for one result: one code path, but an extra call and a new
  chance of error for most questions, and a text that the validator did not see.
- **No model, concatenate the analyses:** cheap, but it cannot compare or combine results, or
  answer a definition question.
- **Fall back to the raw analyses, flagged unverified, when synthesis fails:** the user gets
  something, but a second path to an answer that nobody wrote for the question.
- **Let the model cite the steps and definitions it used:** finer sources, but more ways for a
  reply to be invalid; left to #47 if needed.
