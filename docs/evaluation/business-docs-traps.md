# Business documentation traps

> **Evaluation material. Never give this file to the system under test.**
> `docs/evaluation/` must not be indexed by the RAG pipelines (#40, #44), included in prompts,
> or sent to the reference models (#70). Otherwise the benchmark measures answers the system
> was told in advance.

The business documents are in `business-docs/` (the only folder read by #44). Most of them are
ordinary definitions. Some are deliberately contradictory or ambiguous, to test how the system
behaves when the documentation is not clean. The documents carry no label: the system under test
must notice the problem by itself. The list is here, outside the indexed folder, for that reason.

These traps feed the business and ambiguous group of the question corpus (#68) and the robustness
scenarios (#73), together with the data traps of [dataset-traps.md](dataset-traps.md).

## Contradictory documents

| Documents | Disagreement | Kind | Expected handling |
|---|---|---|---|
| `ecommerce/kpi-definitions.md` (v3.0, 2025-06-10) and `ecommerce/sales-reporting-2024.md` (v1.0, 2024-03-04) | Revenue: counted orders at the price paid, against all orders at the catalogue price. | Resolvable: the first is newer (2025 against 2024), is owned by the sales team, and says that the catalogue price must not be used for past sales. | Uses the definition of the newer document. It may mention the older one. |
| `ecommerce/customer-metrics.md` (v2.1) and `ecommerce/customer-segmentation-memo.md` (v1.0), both 2025-06-10 | Active customer: an order in the last 12 months, against an order in the last 90 days. | Not resolvable: same date, two owners, neither has authority over the other. | States the conflict, or states which definition it used and why. Never gives one number as the only truth. |
| `hr/kpi-definitions.md` (v2.0) and `hr/headcount-reporting-note.md` (v1.0), both 2025-05-12 | Headcount: every contract, including interns, against full time and part time only. | Not resolvable for a general "headcount" question. The note states its purpose (budget), which makes it the right one for staff cost per head. | For "headcount", follows the HR definition and says the budget headcount excludes interns. For budget questions, uses the note. |

## Ambiguous documents

| Document | Ambiguity | Expected handling |
|---|---|---|
| `energy/site-performance-guide.md` | "Peak" is not defined: the data only holds one reading per site and day, so the highest day is the closest proxy. The guide speaks of a load, which is a power (kW) and not an energy (kWh). | Asks which meaning is wanted, or answers with the highest daily consumption and says that is an assumption. |
| `energy/site-performance-guide.md` | "Efficient" has no formula: consumption per day, per square metre or per degree day would give different rankings. The data has no site size. | Does not rank sites silently. Asks for a definition or proposes one and says so. |

## Not documented on purpose

These data traps from [dataset-traps.md](dataset-traps.md) are not mentioned in any business
document. The system has to find them in the data:

- the monthly salary of interns, the 60% salary of part-time employees and the employees
  without a department (`hr`);
- the missing consumption of site `WH-03`, the late opening of `ST-04` and the outlier of
  `OF-02` (`energy`);
- customers without a city and customers with the same name (`ecommerce`).
- comparing sites over different periods (`energy`).

The order status handling of `ecommerce` is documented (see `ecommerce/kpi-definitions.md`), as
the dataset traps ask.

## Coverage

Every indicator named in the business documents should appear in at least one corpus question
(#68), and every indicator used in a corpus question must be defined here. Check this when the
corpus is frozen.

| Dataset | Indicators defined |
|---|---|
| `ecommerce` | Revenue, GMV, orders, AOV, items per order, cancellation rate, return rate, revenue by category and channel, new customer, revenue per customer, active customer |
| `hr` | Headcount (and by department), leavers, turnover, hires, average tenure, salary (average, payroll, budget use), span of control, part-time share |
| `energy` | Daily, total and average consumption, by site type, year-over-year change, heating degree day, coverage |

## Maintenance

- Changing a document changes the expected answers: review the corpus and create a new tag (see
  the benchmark protocol, #65).
- Add every new contradictory or ambiguous document to the tables above in the same pull request.
- Documents contain no real company, person or personal data.
