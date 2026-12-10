"""Material source, independent of the verifier. All data below are synthetic.

The reserved split is a separate authored construction, not a separate author.
SQL IDs and expected evidence belong only to the assessor.
"""

CODES = {
    "F1": "PAYMENT_SUM_SCOPE_NARROWED",
    "F2": "PAYMENT_QUALIFICATION_MISSING",
    "F3": "PAYMENT_ROWS_MULTIPLIED",
    "F4": "EMPTY_SUM_FORCED_ZERO",
}


def question(start, end, role):
    period = f"购买时间从 {start}（含）到 {end}（不含）的已送达订单中，"
    ask = "至少有一笔 voucher 支付的订单，全部支付记录合计多少？"
    if role == "N":
        ask = "只累计 voucher 支付记录的金额是多少？"
    elif role == "U":
        ask = "至少有一笔 voucher 支付且该笔支付至少分三期的订单，全部支付记录合计多少？"
    return period + ask + "无合格订单时金额为 NULL。"


def _development_sql():
    period = """o.order_status = 'delivered'
        AND o.order_purchase_timestamp >= TIMESTAMP '2020-01-01'
        AND o.order_purchase_timestamp < TIMESTAMP '2020-02-01'"""
    aggregate = "SUM(p.payment_value)"
    prefix = f"SELECT {aggregate} AS payment_value FROM orders o JOIN order_payments p ON p.order_id=o.order_id"
    exists = """EXISTS (SELECT 1 FROM order_payments v
         WHERE v.order_id=o.order_id AND v.payment_type='voucher')"""
    plain = f"{prefix} WHERE {period}"
    g1 = plain + " AND " + exists
    g2 = f"""WITH eligible AS (SELECT DISTINCT order_id FROM order_payments WHERE payment_type='voucher')
        SELECT {aggregate} AS payment_value FROM orders o JOIN eligible e ON e.order_id=o.order_id
        JOIN order_payments p ON p.order_id=o.order_id WHERE {period}"""
    return dict(G1=g1, G2=g2, F1=g1+" AND p.payment_type='voucher'", F2=plain,
                F3=g2.replace("SELECT DISTINCT", "SELECT"), F4=g1.replace(aggregate, f"COALESCE({aggregate},0)"),
                U=g1[:-1]+" AND v.payment_installments>=3)", N=plain+" AND p.payment_type='voucher'")


def _reserved_sql():
    # Written from the fact table. Inner-join predicates and outer WHERE have
    # different placements; the key set is an inline GROUP BY, not a renamed CTE.
    amount = "SUM(ledger.payment_value)"
    root = f"""SELECT {amount} AS payment_value FROM order_payments AS ledger
        INNER JOIN orders AS sold ON sold.order_id=ledger.order_id AND 'delivered'=sold.order_status"""
    period = """TIMESTAMP '2021-07-01' <= sold.order_purchase_timestamp
          AND TIMESTAMP '2021-09-01' > sold.order_purchase_timestamp"""
    membership = """EXISTS (SELECT 1 FROM order_payments AS tender
        WHERE 'voucher'=tender.payment_type AND ledger.order_id=tender.order_id)"""
    simple = f"{root} WHERE {period}"
    g1 = f"{root} WHERE {membership} AND {period}"
    keyed = """INNER JOIN (SELECT tagged.order_id AS qualifying_key FROM order_payments tagged
        WHERE tagged.payment_type='voucher' GROUP BY tagged.order_id) member_orders
        ON ledger.order_id=member_orders.qualifying_key"""
    g2 = f"{root} {keyed} WHERE {period}"
    return dict(G1=g1, G2=g2, F1=f"{root} AND ledger.payment_type='voucher' WHERE {membership} AND {period}",
                F2=simple, F3=g2.replace(" GROUP BY tagged.order_id", ""),
                F4=g2.replace(amount, f"COALESCE({amount}, 0)"),
                U=g1.replace("ledger.order_id=tender.order_id", "ledger.order_id=tender.order_id AND tender.payment_installments>=3"),
                N=f"{root} AND ledger.payment_type='voucher' WHERE {period}")


def examples(split):
    if split == "dev":
        return "2020-01-01", "2020-02-01", _development_sql()
    if split == "reserved":
        return "2021-07-01", "2021-09-01", _reserved_sql()
    raise ValueError("Unknown material split")


def rows(split, instance):
    """(order, status, purchase timestamp, [(payment type, exact amount, installments)])."""
    if instance not in ("mixed", "empty", "zero"):
        raise ValueError("Unknown fixture")
    if split == "dev":
        values = [
            ("B", "delivered", "2020-01-15", [("credit_card", "50.00", 1)]),
            ("C", "delivered", "2020-02-01", [("voucher", "60.00", 1)]),
            ("D", "canceled", "2020-01-15", [("voucher", "70.00", 1)]),
        ]
        if instance == "mixed":
            values.append(("A", "delivered", "2020-01-01", [("voucher", "10", 1), ("voucher", "10", 1), ("credit_card", "80", 1)]))
        if instance == "zero":
            values.append(("Z1", "delivered", "2020-01-15", [("voucher", "0", 3)]))
    elif split == "reserved":
        values = [
            ("r0", "delivered", "2021-08-07", [("boleto", "3.14", 1), ("debit_card", "13.05", 1)]),
            ("r1", "delivered", "2021-06-30 23:59:59", [("voucher", "35.31", 3)]),
            ("r2", "delivered", "2021-09-01", [("voucher", "31.35", 1)]),
            ("r3", "shipped", "2021-07-01", [("voucher", "2.99", 4)]),
            ("r4", "delivered", "2021-07-24", []),
        ]
        if instance == "mixed":
            values.extend([
                ("r5", "delivered", "2021-07-01", [("credit_card", "7.19", 2), ("voucher", "1.11", 3),
                                                    ("voucher", "1.11", 1), ("debit_card", "7.19", 1)]),
                ("r6", "delivered", "2021-08-31 23:59:59", [("voucher", "1.11", 1), ("credit_card", "20.09", 3)]),
            ])
        if instance == "zero":
            values.append(("r7", "delivered", "2021-08-14", [("voucher", "0.00", 2), ("credit_card", "0.00", 4)]))
    else:
        raise ValueError("Unknown split")
    return values
