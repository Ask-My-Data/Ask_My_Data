# Dataset traps

> **Evaluation material. Never give this file to the system under test.**
> `docs/evaluation/` must not be indexed by the RAG pipelines (#40, #44), included in prompts,
> or sent to the reference models (#70). Otherwise the benchmark measures answers the system
> was told in advance.

The synthetic datasets ([datasets.md](../datasets.md)) contain deliberate traps. They feed the
business and ambiguous questions of the corpus (#68) and the robustness tests. A correct answer
must handle them without being told where they are. The generator code
(`src/askmydata/datasets/`) is the reference: these figures change if it changes.

## `ecommerce`

| Trap | Detail | Correct handling |
|---|---|---|
| Price history | Prices rose by 8% on 2025-01-01. `products.unit_price` is the current price; `order_items.unit_price` is the price paid. | Revenue uses `order_items.quantity * order_items.unit_price`, never the catalog price. |
| Order status | 4,546 delivered, 65 shipped, 309 cancelled, 256 returned. | Revenue excludes cancelled and returned orders unless the question says otherwise; the business documentation (#67) defines it. |
| Missing city | 19 customers have no city. | Counts per city must not silently drop them; mention them. |
| Homonyms | 97 first name and last name pairs are shared by several customers. | Identify customers by `customer_id`, not by name. |

## `hr`

| Trap | Detail | Correct handling |
|---|---|---|
| Salary unit | The 24 interns have a monthly `salary` (1,200); all other salaries are annual. | Annualize or exclude interns before averaging. |
| Part time | The 31 part-time employees earn 60% of a full-time salary. | Say whether averages include them. |
| No department | The CEO (1) and employees 298, 299 and 300 have no `department_id`. | An inner join with `departments` drops them; head counts must say so. |
| Former employees | 47 employees have a `termination_date`. | Current head count excludes them. |

## `energy`

| Trap | Detail | Correct handling |
|---|---|---|
| Sensor outage | Site WH-03 has `NaN` consumption from 2025-02-10 to 2025-02-21 (12 days). | Exclude or flag the gap; do not treat it as zero. |
| Late opening | Site ST-04 has no rows before 2024-09-01. | Compare sites on the same period, or per day. |
| Outlier | Site OF-02 reports 8,302.3 kWh on 2024-11-05, about ten times its usual value. | Flag it as an anomaly before ranking peaks. |
