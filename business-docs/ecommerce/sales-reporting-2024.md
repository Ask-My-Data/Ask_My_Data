# Sales reporting guide

- **Owner:** Finance
- **Version:** 1.0
- **Date:** 2024-03-04
- **Scope:** monthly sales report

This guide explains how Finance builds the monthly sales report.

## Sales figure

The sales figure of a month is the total value of all orders placed during the month, whatever
their status. The value of an order is the sum of `quantity` times `unit_price` of its lines,
using the price of the product in the catalogue (`products.unit_price`).

Revenue and sales figure mean the same thing in this report.

## Presentation

- Show the sales figure per month, with the change against the previous month.
- Show the sales figure per product category.
- Round amounts to the nearest euro.

## Corrections

Cancelled and returned orders are not deducted. Finance records refunds in the accounts in the month
they are paid, outside this report.
