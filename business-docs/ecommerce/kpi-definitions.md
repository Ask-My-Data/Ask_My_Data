# E-commerce KPI definitions

- **Owner:** Sales Analytics
- **Version:** 3.0
- **Date:** 2025-06-10
- **Scope:** online and store sales, January 2024 to December 2025

This document defines the sales indicators of the `ecommerce` data (tables `customers`,
`products`, `orders` and `order_items`). Amounts are in euros as stored in the data. The data holds
no tax, shipping cost or discount.

## Order statuses

| Status | Meaning | Counted as a sale |
|---|---|---|
| `delivered` | The customer received the order | Yes |
| `shipped` | The order left the warehouse and is on its way | Yes |
| `cancelled` | The order was cancelled before delivery | No |
| `returned` | The customer sent the goods back and was refunded | No |

Unless a question says otherwise, every indicator below counts only orders with the status
`delivered` or `shipped`. These are called **counted orders**.

## Time

- An order belongs to the period of its `order_date`.
- Reports use calendar months, quarters and years.
- Growth between two periods is `(later - earlier) / earlier`, shown as a percentage.

## Indicators

### Revenue

The sum, over the lines of counted orders, of `quantity` times the `unit_price` of the order line
(`order_items.unit_price`).

The price of the order line is the price the customer paid. The price in the product catalogue
(`products.unit_price`) is the current price and must not be used for past sales: prices change over
time.

### Gross merchandise value (GMV)

Same calculation as revenue, but for orders of every status, including cancelled and returned. GMV
shows the demand before cancellations and returns. It is never called revenue.

### Number of orders

The number of distinct `order_id` among counted orders.

### Average order value (AOV)

Revenue divided by the number of orders, for the same period and the same filters.

### Items per order

The sum of `quantity` of counted orders, divided by the number of counted orders.

### Cancellation rate

Cancelled orders divided by all orders of the period.

### Return rate

Returned orders divided by the sum of delivered and returned orders. Shipped orders are left out
because their outcome is not known yet.

### Revenue by category

Revenue grouped by `products.category`, which links to the order line through `product_id`.

### Revenue by channel

Revenue grouped by `orders.channel` (`web`, `mobile` or `store`). The share of a channel is its
revenue divided by the total revenue of the period.

### New customer

A customer whose first counted order falls in the period. This is not the account creation date
(`customers.signup_date`): a customer can sign up and never order.

### Revenue per customer

Revenue divided by the number of distinct customers who have at least one counted order in the
period.

### Active customer

See the customer metrics document of the Customer Insights team.

## Customers

A customer is identified by `customer_id`. Names are not unique: two customers can have the same
first and last name.
