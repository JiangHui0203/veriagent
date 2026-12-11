-- Buggy baseline query (exhibits classic VeriAgent GT17 payment-qualification grain trap):
-- 1. Filters order_payments directly in the main WHERE clause, dropping co-occurring voucher payments
--    of qualifying orders.
-- 2. Averages individual payment rows instead of per-order totals.
-- 3. Uses <= TIMESTAMP '2020-01-31' which drops Jan 31 afternoon/evening timestamps.
SELECT
    ROUND(COALESCE(SUM(p.payment_value), 0.0), 2) AS total_payment_value,
    ROUND(AVG(p.payment_value), 2) AS avg_order_payment
FROM orders o
JOIN customers c ON o.customer_id = c.customer_id
JOIN order_payments p ON o.order_id = p.order_id
WHERE o.order_purchase_timestamp >= TIMESTAMP '2020-01-01 00:00:00'
  AND o.order_purchase_timestamp <= TIMESTAMP '2020-01-31 00:00:00'
  AND o.order_status = 'delivered'
  AND c.customer_state = 'SP'
  AND p.payment_type = 'credit_card'
  AND p.payment_installments >= 3;
