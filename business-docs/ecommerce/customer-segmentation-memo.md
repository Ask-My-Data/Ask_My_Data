# Customer segmentation memo

- **Owner:** CRM and Marketing
- **Version:** 1.0
- **Date:** 2025-06-10

This memo describes the segments used for email campaigns.

## Segments

| Segment | Rule |
|---|---|
| New | First counted order in the last 30 days |
| Active | At least one counted order in the last 90 days |
| Lapsed | No counted order in the last 90 days, but at least one before |
| Prospect | Signed up and never ordered |

A counted order is an order with the status `delivered` or `shipped`.

## Reporting

Marketing reports the number of **active customers** at the start of each campaign, using the
rule above. Campaign results are compared with this number.
