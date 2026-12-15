# ADR 0011: Validator verdict from code checks and one model call

- **Status:** Proposed
- **Date:** 2026-12-14
- **Issue:** #20

## Context

The Validator decides whether a SQL result answers its task. Its verdict controls the run: an
`invalid` result is rerun by the SQL Analyst with the reasons as feedback, and an `uncertain`
result makes the answer unverified (ADR 0009, ADR 0010). A model alone can accept a result that
is plainly wrong, and its verdict varies between runs. Some problems can be found by code with
certainty. #20 asks for at least one such check.

`ValidatorInput` carries the query, its result and the context, but not the source's dialect,
which code needs to parse the query.

## Decision

1. **Code checks run first**, without any model (`agents/validator/checks.py`). Each finding is
   `invalid` or `uncertain`.
2. **An `invalid` finding rejects the result without a model call.** The query reads a table
   that discovery did not find, is not a single read query, or reads no table at all: the
   result cannot be judged against the context, or does not come from the data, and a model
   call would be wasted.
3. **Otherwise one model call gives the verdict**, with no tools, as JSON with one correction
   (ADR 0003). It sees the findings.
4. **Code can make a verdict worse, never better.** An `uncertain` finding (empty result, only
   NULL values, result cut by a limit of the source) turns `valid` into `uncertain`. The
   findings' reasons are always added to the output.
5. **The dialect comes from the same capabilities lookup as the supervisor's**, given to the
   Validator when it is built, keyed by `context.data_source`. The contracts do not change.

## Consequences

- A result that code knows is unreliable can never be reported as verified, whatever the model
  says; the model is still needed for meaning (filters, periods, definitions).
- A query outside the discovered tables costs no model call, and its reason tells the SQL
  Analyst which table was refused.
- `uncertain` findings never trigger a rerun (only `invalid` does), so an empty but correct
  result does not loop: it ends as an unverified answer.
- The application must give the Validator the capabilities lookup, as it does for the
  supervisor.

## Alternatives considered

- **Model only:** simpler, but no deterministic guarantee, and the #20 Definition of Done asks
  for a check without a model.
- **Code findings as hints only, the model decides:** the model could still call a truncated
  or empty result `valid`.
- **Add the dialect to `ValidatorInput`:** a breaking contract change (version 2 for every
  contract) for a value the application already has.
