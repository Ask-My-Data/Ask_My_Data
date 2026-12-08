# E-commerce glossary

- **Owner:** Sales Analytics
- **Version:** 1.2
- **Date:** 2025-06-10

| Term | Meaning |
|---|---|
| Order | A purchase by one customer on one date. One row of `orders`. |
| Order line | One product in an order, with a quantity and the price paid. One row of `order_items`. |
| Basket | The set of order lines of one order. |
| Counted order | An order with the status `delivered` or `shipped`. |
| Delivered | The customer received the order. |
| Shipped | The order is on its way and has not been delivered yet. |
| Cancelled | The order was stopped before delivery. It brings no revenue. |
| Returned | The goods came back and the customer was refunded. It brings no revenue. |
| Channel | Where the order was placed: `web`, `mobile` or `store`. |
| Category | The product family: Electronics, Home, Books, Sports or Beauty. |
| Catalogue price | The current price of a product (`products.unit_price`). |
| Price paid | The price on the order line (`order_items.unit_price`). |
| Revenue | Value of counted orders at the price paid. |
| GMV | Value of all orders at the price paid, whatever their status. |
| AOV | Average order value: revenue divided by the number of orders. |
| New customer | A customer placing their first counted order. |
| Cohort | The customers who share the same first counted order month. |
