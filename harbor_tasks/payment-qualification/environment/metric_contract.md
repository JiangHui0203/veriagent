# Metric Contract & Database Schema

## Tables

- `customers(customer_id VARCHAR PRIMARY KEY, customer_unique_id VARCHAR NOT NULL, customer_state VARCHAR NOT NULL)`
- `orders(order_id VARCHAR PRIMARY KEY, customer_id VARCHAR NOT NULL REFERENCES customers(customer_id), order_status VARCHAR NOT NULL, order_purchase_timestamp TIMESTAMP NOT NULL, order_approved_at TIMESTAMP, order_delivered_customer_date TIMESTAMP)`
- `order_payments(order_id VARCHAR REFERENCES orders(order_id), payment_sequential INTEGER, payment_value DECIMAL(18,2) NOT NULL, payment_type VARCHAR NOT NULL, payment_installments INTEGER NOT NULL, PRIMARY KEY(order_id, payment_sequential))`
- `order_items(order_id VARCHAR REFERENCES orders(order_id), order_item_id INTEGER, price DECIMAL(18,2) NOT NULL, freight_value DECIMAL(18,2) NOT NULL, PRIMARY KEY(order_id, order_item_id))`

## Key Business Rules

1. **Order-Level Payment Qualification (`payment_qualification`)**:
   - An order qualifies if it has *at least one* payment record matching `payment_type = 'credit_card' AND payment_installments >= 3`.
   - Once an order qualifies, **every** payment record for that `order_id` contributes to the order's total payment amount (e.g., an order paid partially by a 4-installment credit card and partially by a voucher has its total payment counted as `credit_card + voucher`).
2. **Order-Grain Aggregation (`order_average` / `join_grain`)**:
   - One order can have multiple rows in `order_payments` and multiple rows in `order_items`.
   - Always aggregate `order_payments` to `order_id` grain before computing order-level averages or joining with other child tables.
3. **Half-Open Time Windows (`time_scope`)**:
   - "January 2020" is defined as `[2020-01-01 00:00:00, 2020-02-01 00:00:00)` on `orders.order_purchase_timestamp`.
   - Using `<= TIMESTAMP '2020-01-31'` is a bug because it drops timestamps on Jan 31 after midnight (`00:00:00`).
4. **Empty Cohort Semantics (`empty_relation`)**:
   - Always return 1 summary row: `total_payment_value = 0.00`, `avg_order_payment = NULL`.
