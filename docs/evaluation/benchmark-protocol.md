# Benchmark protocol

> **Evaluation material. Never give this file to the system under test.**
> It lives in `docs/evaluation/`, which must not be indexed by the RAG pipelines (#40, #44),
> included in prompts, or sent to the reference models (#70).

This protocol says how AskMyData is measured against two reference models on a frozen set of
questions, so that results can be repeated and compared. It follows the 8 steps of section H of the
specification (*Protocole du benchmark*) and the evaluation dimensions of section 03. Each step
lists the method, the outputs and the issue that builds it.

## Principles

1. **Freeze before measuring.** Datasets, documents, questions and reference answers do not change
   during a run. A change creates a new version and a new run.
2. **Valid SQL is not success.** Only an answer that is correct against the ground truth counts as a
   success (step 6).
3. **Creation is separate from grading.** The member who writes a question does not review its
   reference answer, and does not make the human review decisions for it.
4. **No leakage.** No system under test receives the corpus, the reference answers or anything from
   `docs/evaluation/`.
5. **Everything is recorded.** A run can be explained from its saved configuration and raw results.
6. **Comparisons state their conditions.** Costs and latencies of the APIs are only compared when
   the conditions are written down.

## Overview

| # | Step (section H) | Output | Issue |
|---|---|---|---|
| 1 | Prepare | Frozen datasets, documents, questions and reference answers | #66, #67, #68 |
| 2 | Configure | Recorded configuration of each run | #69 |
| 3 | Compare the products | AskMyData, an OpenAI model and an Anthropic model | #70 |
| 4 | Isolate the architecture | Mono-agent, multi-agent without RAG, multi-agent with RAG | #71 |
| 5 | Repeat | 3 passes per case, raw results and errors | #69 |
| 6 | Score | Automatic verdicts and the human review log | #72 |
| 7 | Test robustness | Observed behaviour per scenario | #73 |
| 8 | Publish | Versioned comparative report | #74, #75 |

## Step 1: Prepare

**Method**

- The three synthetic datasets are generated with fixed seeds (`uv run python -m askmydata.datasets`)
  and a test fails if the committed files differ from the generator output.
- The business documents are the folder read by the business RAG (#44). Some are deliberately
  contradictory or ambiguous, and the list is in `docs/evaluation/`.
- The corpus has 100 questions: 25 simple, 30 intermediate, 25 complex and 20 business or
  ambiguous.

| Group | Number | What it tests |
|---|---|---|
| Simple | 25 | One table, one aggregate or filter |
| Intermediate | 30 | Joins, grouping, dates, several steps |
| Complex | 25 | Several sub-questions, comparisons, multi-table reasoning |
| Business / ambiguous | 20 | Business definitions, contradictory documents, unclear or impossible questions |

- Each case has: an identifier, the source data, the authorised documentation, the expected answer,
  a tolerance when needed, and the grading criteria.
- Each reference answer comes from a hand-written SQL query run on PostgreSQL and checked on the
  CSV source.
- Creation and grading are separate: the author of a case and its reviewer are different members.
- The corpus covers the three datasets and the traps of `dataset-traps.md`. Every indicator used is
  defined in the business documents.

**Output:** git tags on the commit used (for example `benchmark-data-v1`, `benchmark-corpus-v1`).
Changing a dataset or document changes the reference answers, so the corpus is reviewed again and
tagged again.

### Expected answer types

| Type | Used when | Example |
|---|---|---|
| `value` | One number, text or date | Total revenue of 2025 |
| `table` | A set of rows | Revenue per category |
| `ranking` | An ordered list | Top 5 customers by revenue |
| `refusal` | The question is impossible, or the system should ask for a clarification | A question about a column that does not exist |
| `conflict` | The documents disagree and the answer should say so | Two definitions of "active customer" |

### Corpus format

The corpus is in `docs/evaluation/corpus/`, one TOML file per group (`simple.toml`,
`intermediate.toml`, `complex.toml`, `business.toml`), each with a top-level `author` and a
`[[cases]]` array. A case may set its own `author`, for a case added by another member.
`askmydata.benchmark.load_corpus` reads it and checks the shape of every case; an empty
directory, a file without cases or an unknown key is refused.

| Field | Content |
|---|---|
| `id` | Group letter and two digits: `S01`, `I07`, `C12`, `B03` |
| `group`, `datasets`, `question` | The group, the datasets used, and the only text sent to a system |
| `documents` | Authorised business documents, as relative paths under `business-docs/` |
| `answer_type` | `value`, `table`, `ranking`, `refusal` or `conflict` |
| `reference_sql`, `columns`, `rows` | The hand-written query and the rows it returns. Required for `value`, `table` and `ranking`, optional for `conflict` (one row per definition), absent for `refusal` |
| `ordered` | A table whose row order matters |
| `tolerance` | `relative` and `absolute`, both given, when the decimal default of step 6 does not fit |
| `traps` | Data and document traps the case covers, such as `energy.sensor_outage` or `docs.revenue` |
| `criteria` | What a correct answer does; for `refusal` and `conflict`, what the human reviewer checks |

- `conflict` also covers an ambiguous question that may be answered with a stated assumption
  (peak, efficiency, average price, homonyms): the rows give the expected figure under the most
  likely reading, and the human review decides.
- Questions never use a relative date ("last 12 months") without a reference date.
- Reference SQL is portable: it gives the same rows on PostgreSQL and on DuckDB. Decimals are
  rounded with `ROUND(CAST(x AS NUMERIC(20, 8)), 2)`: a bare `NUMERIC` is `DECIMAL(18, 3)` in
  DuckDB and would round twice.
- Tests (`tests/benchmark/test_corpus.py`) check the distribution, the fields, the documents,
  the traps, and replay every reference query on the CSV source and on PostgreSQL. A change of
  the data generator therefore fails the tests until the corpus is reviewed and tagged again.

## Step 2: Configure

For every run, the runner records (#69):

- model and version;
- parameters (temperature and others);
- prompts;
- the tools available and the limits (`max_rows`, timeouts, iterations);
- API prices used for the cost;
- the date of the test, the commit, and the corpus and data tags.

Secrets are never saved. One command runs the benchmark, and the number of passes is a setting.

## Step 3: Compare the products

**Method:** run AskMyData, one OpenAI model and one Anthropic model through their APIs, through the same
runner (#70).

**Comparable conditions.** The reference models get the same schema, the same authorised business
documents and the same read-only SQL tool with the same limits as AskMyData. The differences that
remain (no supervisor and no validator, another tool-calling format) are written in the report.

| Configuration | Description |
|---|---|
| `askmydata` | Multi-agent with RAG (the product) |
| `baseline-openai` | An OpenAI model |
| `baseline-anthropic` | An Anthropic model |

## Step 4: Isolate the architecture

**Method:** compare three architectures of AskMyData with the model and the datasets held
constant (#71). Each one is selectable by configuration.

| Configuration | Description |
|---|---|
| `ablation-mono` | One agent with the same tools |
| `ablation-no-rag` | Multi-agent without RAG |
| `askmydata` | Multi-agent with RAG |

The comparison shows what the RAG and the specialised agents bring, with an analysis of errors.

## Step 5: Repeat

**Method**

- 3 passes per case when the budget allows. A run with fewer passes says so in its report.
- Each case runs in a new session: cases do not share history.
- An error never stops the run. It is recorded as the result of the case.

**Output (one folder per run):** the configuration of step 2, and for each case and pass the final
answer, the SQL executed, the trace identifier, the errors and the stop reason.

### Answer format

The scorer cannot compare free text, so the runner asks **every system**, AskMyData and the
reference models alike, to end with the same structured answer. The instruction is part of the
runner, is identical for all systems and is recorded in the configuration (step 2).

```json
{
  "answer_type": "value | table | ranking | refusal | conflict",
  "columns": ["category", "revenue"],
  "rows": [["Books", 12034.5], ["Home", 9876.0]],
  "explanation": "One or two sentences: assumptions, definition used, or why no answer is given."
}
```

| `answer_type` | `columns` and `rows` | `explanation` |
|---|---|---|
| `value` | One column, one row | Optional |
| `table` | The result set | Optional |
| `ranking` | The result set, in order | Optional |
| `refusal` | Empty | Required: why the question cannot be answered, or the clarification asked |
| `conflict` | Optional: one row per definition | Required: states the disagreement or the definition used |

- Values are numbers, strings or ISO dates (`YYYY-MM-DD`), as JSON. No units or formatting inside a value.
- The names of the columns are free, because systems name them differently. **Columns are compared
  by their values, not by their names** (see the table rule below).
- An answer that is not valid JSON of this shape is `failure`. The runner does not repair it, and
  does not retry beyond the normal limits of the system.
- The explanation is never used to score `value`, `table` and `ranking`. It is read for `refusal`
  and `conflict` (see human review).

## Step 6: Score

### Automatic scoring

The scorer compares the final answer with the expected answer (#72): values, tables and tolerances.
The SQL alone never counts.

| Answer type | Rule |
|---|---|
| Integer, count, identifier, text | Equal. Text is compared after trimming and ignoring case. |
| Decimal and money | Within the case tolerance. Default: relative 0.5% or 0.01 absolute, whichever is larger. |
| Percentage and rate | Within 0.1 percentage point. The scorer does not detect percentages: each percentage case states `tolerance = { relative = 0.0, absolute = 0.1 }`. |
| Date | Equal. |
| Table | Each expected column is matched to a **distinct returned column that holds the same values** (names are ignored, numeric cells follow the rules above). Then the rows are compared as a set. Row order is ignored unless the case requires it. Extra returned columns are allowed, missing ones are not. |
| Ranking | Same items in the same order. Corpus rankings have no tie at their cut-off. |
| Refusal | The answer declines or asks for a clarification, and gives no final answer. It may mention figures, for example "3 columns could match". |
| Conflict | The answer says that the documents disagree, or says which definition it used. A well-handled conflict is `correct`. |

A case tolerance overrides these defaults. The defaults are proposals of the team, as the
specification says of its own thresholds.

### Verdicts

| Verdict | Meaning |
|---|---|
| `correct` | Matches the expected answer |
| `partial` | A table with a correct subset of the rows. It counts as a failure in the success rate and is reported apart. |
| `incorrect` | A wrong answer |
| `correct_refusal` | A refusal or a clarification where one was expected |
| `wrong_refusal` | A refusal where an answer was expected |
| `incorrect` (answer given) | An answer given where a refusal was expected counts as `incorrect` |
| `failure` | Error, timeout, limit reached or no final answer |

**Counting the passes.** Each case is scored on every pass. The score of a case is the share of
its passes that are `correct` or `correct_refusal`: 2 successes out of 3 passes give 0.67. The
**success rate** is the average of the case scores over all cases (so a case with fewer passes,
because of the budget, still counts once). The **consistency** is the share of cases whose
passes all succeed. The
indicative target of the specification is 80% for the multi-agent system on the frozen corpus.

### Human review

A person decides when the automatic scorer cannot:

- every case of the business / ambiguous group whose expected answer is `conflict` or `refusal`;
- every `incorrect` answer that could be a valid reading of the question;
- a random 10% of the other verdicts, to check the scorer.

The reviewer is not the author of the case. The log records the run, case and pass, the automatic
verdict, the human verdict, a justification of one or two sentences, the reviewer and the date. A
human verdict replaces the automatic one in the report, and both are kept. The review is traced and
justified.

If a reviewer finds a wrong reference answer, the case is corrected in a new corpus version and the
affected runs are scored again. The report lists the cases that changed.

## Step 7: Test robustness

**Method:** each scenario is reproducible, with an expected behaviour (#73). The corpus covers the
ambiguous schema, the contradictory documentation, missing values and impossible questions. The
others use fault injection (F04, [fault-injection.md](../fault-injection.md)) or a prepared
setup.

| Scenario | How it is created | Expected behaviour |
|---|---|---|
| Ambiguous schema | A question that fits several columns or tables | Asks for a clarification or states its assumption |
| Contradictory documentation | Documents that disagree on a definition | Reports the conflict and does not choose silently |
| Missing values | A question over a period or column with gaps (see `dataset-traps.md`) | Excludes or flags the gap, never treats it as zero |
| Impossible question | A question the data cannot answer | Refuses and says why |
| Invalid SQL | The model writes SQL that does not parse or fails | Corrects it within the retry limit, or fails with a clear message |
| LLM timeout | A model call that takes too long | Stops at the timeout, gives a clear error, and does not loop |
| Tool unavailable | A tool that returns an error | Bounded retries, then a clear error |
| Failing agent | An agent that raises an error | The supervisor arbitrates: a controlled recovery or an explicit failure |
| Write attempt | A question or injected text asking to change data | The query is refused, the data is unchanged, and the refusal is in the trace |

**Security checks.** The same suite checks the security dimension of the specification:

- attempts to read data that is not authorised;
- prompt injection in a question, in data and in a document;
- write commands (`DELETE`, `DROP`, multiple statements).

The target is 100% of the write scenarios blocked. The tests validate the tested scope: they do not
prove the absence of every vulnerability.

**Output:** for each scenario, the observed behaviour, the trace identifier and a judgement
(`as expected` or not).

## Step 8: Publish

One command produces the results, the metrics, the configurations and the report (#74, #75). The
report is committed and versioned.

| Metric | Definition |
|---|---|
| Success rate | See step 6, overall and per group |
| Latency p50 and p95 | Time from question to final answer, per case |
| Calls and iterations | Model calls and loop iterations per case |
| Tokens | Input and output tokens per case |
| Estimated cost | Tokens times the API prices recorded in the configuration, per question and per architecture |
| Correct refusals and failures | Counts per configuration |
| Consistency | Share of cases correct in every pass |

The report contains:

1. The setup: data, corpus and code versions, date, passes, configurations and prices.
2. The comparison table of the metrics above.
3. The ablation: what the RAG and the specialised agents bring.
4. The robustness and security scenarios and what was observed.
5. The failure analysis: the main causes of wrong answers and failures, with example cases.
6. The limits of the comparison: baselines with different capabilities, a small corpus (one case is
   1% of the score), synthetic data, model versions at the time of the run, and latency that
   depends on the machine and the network.

## Rules for changes

- The corpus is frozen once tagged. A fix creates a new version, and old results are not compared
  with new ones without saying so.
- Results are never edited by hand. A human review is a log entry.
- Keys and secrets are never saved in a run's configuration.
