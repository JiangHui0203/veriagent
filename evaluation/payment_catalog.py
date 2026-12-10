"""Freeze payment-contract material before candidate development. No verifier imports."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import json
import shutil

import duckdb
import sqlglot
from sqlglot import exp

from . import payment_materials as materials
from .semantic_fixtures import DDL
from .semantic_catalog import digest, file_hash, write_json

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("G1", "G2", "F1", "F2", "F3", "F4", "U", "N")
INSTANCES = ("mixed", "empty", "zero")
SPLITS = ("dev", "reserved")


def utc():
    return datetime.now(timezone.utc).isoformat()


def _populate(path, rows):
    with duckdb.connect(str(path), config={"enable_external_access": False}) as db:
        for sql in DDL:
            db.execute(sql)
        db.execute("INSERT INTO customers VALUES ('cust','uid','SP')")
        for order, status, purchased, payments in rows:
            db.execute("INSERT INTO orders VALUES (?, 'cust', ?, ?, NULL, NULL)", [order, status, purchased])
            if payments:
                db.executemany("INSERT INTO order_payments VALUES (?, ?, ?, ?, ?)",
                               [(order, n, price, kind, installments) for n, (kind, price, installments)
                                in enumerate(payments, 1)])


def _python_reference(db, start, end, mode):
    first, last = map(datetime.fromisoformat, (start, end))
    orders = {oid for oid, state, instant in db.execute(
        "SELECT order_id, order_status, order_purchase_timestamp FROM orders").fetchall()
        if state == "delivered" and first <= instant < last}
    rows = db.execute("SELECT order_id, payment_sequential, payment_type, payment_value, payment_installments FROM order_payments").fetchall()
    eligible = {oid for oid, _, kind, _, n in rows if kind == "voucher" and (mode != "U" or n >= 3)}
    terms = [amount for oid, _, kind, amount, _ in rows
             if oid in orders and oid in eligible and (mode != "N" or kind == "voucher")]
    return sum(terms, Decimal(0)) if terms else None


def _sql_reference(mode):
    # Order-ID membership rather than either candidate's join implementation.
    extra = " AND payment_installments >= 3" if mode == "U" else ""
    tender = " AND payment_type='voucher'" if mode == "N" else ""
    return f"""SELECT SUM(payment_value) AS payment_value FROM order_payments
        WHERE order_id IN (SELECT order_id FROM orders WHERE order_status='delivered'
        AND order_purchase_timestamp >= CAST(? AS TIMESTAMP) AND order_purchase_timestamp < CAST(? AS TIMESTAMP))
        AND order_id IN (SELECT order_id FROM order_payments WHERE payment_type='voucher'{extra}){tender}"""


def _scalar(db, sql, params=()):
    cursor = db.execute(sql, params)
    rows = cursor.fetchall()
    if [c[0] for c in cursor.description] != ["payment_value"] or len(rows) != 1:
        raise ValueError("Expected exactly one payment_value column and one row")
    value = rows[0][0]
    if value is not None and not isinstance(value, Decimal):
        raise ValueError("Expected exact DECIMAL or NULL")
    return value


def _loc(node):
    path, cur = [], node
    while cur.parent is not None:
        path.append(cur.arg_key + (f"[{cur.index}]" if cur.index is not None else ""))
        cur = cur.parent
    return {"path": ".".join(reversed(path)) or "$", "sql": node.sql(dialect="duckdb")}


def _one(items):
    (item,) = items
    return item


def _expectations(role, sql, split):
    """Assessor annotations for authored SQL; never passed to the candidate."""
    root = sqlglot.parse_one(sql, read="duckdb")
    value_alias, eligibility_alias = ("p", "e") if split == "dev" else ("ledger", "member_orders")
    amount = _one(root.find_all(exp.Sum))
    comps = [n for n in root.walk() if isinstance(n, (exp.EQ, exp.GTE, exp.LT, exp.LTE, exp.GT))]
    def has(n, column, table=None):
        return any(c.name == column and (not table or c.table == table) for c in n.find_all(exp.Column))
    time = [n for n in comps if has(n, "order_purchase_timestamp")]
    proof = dict(amount=_loc(amount), empty=_loc(root.selects[0].this),
                 status=_loc(_one(n for n in comps if has(n, "order_status"))),
                 lower=_loc(_one(n for n in time if isinstance(n, (exp.GTE, exp.LTE)))),
                 upper=_loc(_one(n for n in time if isinstance(n, (exp.LT, exp.GT)))))
    exists = root.find(exp.Exists)
    joins = root.args["joins"]
    eqs = [n for n in comps if isinstance(n, exp.EQ) and isinstance(n.this, exp.Column) and isinstance(n.expression, exp.Column)]
    if role != "N":
        proof["payment_join"] = _loc(_one(n for n in eqs if {n.this.table,n.expression.table} ==
            ({"p","o"} if split == "dev" else {"ledger","sold"})))
    if role not in {"N","F2"}:
        pay_qual = _one(n for n in comps if has(n, "payment_type") and not has(n, "payment_type", value_alias))
        proof["qualifier"] = _loc(pay_qual)
        if exists is not None:
            binding = _one(n for n in eqs if n in list(exists.walk()))
            proof.update(binding=_loc(binding), uniqueness=_loc(exists))
        else:
            inner = _one(s for s in root.find_all(exp.Select) if s is not root)
            binding = _one(n for n in eqs if any(c.table == eligibility_alias for c in n.find_all(exp.Column)))
            proof.update(binding=_loc(binding), uniqueness=_loc(inner))
    locations = []
    if role == "F1":
        locations = [_loc(_one(n for n in comps if has(n,"payment_type",value_alias)))]
    elif role == "F2":
        locations = [_loc(root.args["where"]), *[_loc(j.args["on"]) for j in joins]]
    elif role == "F3":
        locations = [proof["uniqueness"], proof["binding"]]
    elif role == "F4":
        locations = [_loc(_one(root.find_all(exp.Coalesce)))]
    return {"route": "not_applicable" if role == "N" else "partial" if role == "U" else "applicable",
            "status": None if role == "N" else "UNKNOWN" if role == "U" else "FAIL" if locations else "PASS",
            "code": materials.CODES.get(role), "locations": locations,
            "proof": proof if role in {"G1","G2","U"} else {}}


def build(output: Path):
    output.mkdir(parents=True, exist_ok=False)
    assets = output / "material_source"
    assets.mkdir()
    for f in (Path(__file__), Path(materials.__file__), ROOT/"evaluation/payment_scoring.py",
              ROOT/"evaluation/semantic_fixtures.py", ROOT/"docs/archive/payment_qualification_contract_plan.md"):
        shutil.copyfile(f, assets / f.name)
    seen_sql, seen_data = set(), set()
    split_ids = {}
    for split in SPLITS:
        sub = output / split
        sub.mkdir()
        start, end, queries = materials.examples(split)
        cases = []
        for role in ROLES:
            sql = queries[role]
            identity = digest(sqlglot.parse_one(sql, read="duckdb").sql(dialect="duckdb", normalize=True))
            if identity in seen_sql:
                raise ValueError("Duplicate SQL across material")
            seen_sql.add(identity)
            cases.append(dict(role=role, question=materials.question(start, end, role), sql=sql,
                              provenance="public plan" if split=="dev" else "separate internal fact-table construction",
                              sql_sha256=digest(sql), normalized_sql_hash=identity,
                              expected=_expectations(role, sql, split), instances={}, witnesses=[]))
        for instance in INSTANCES:
            db_path = sub / f"{instance}.duckdb"
            data = materials.rows(split, instance)
            data_hash = digest(data)
            if data_hash in seen_data:
                raise ValueError("Duplicate logical fixture data")
            seen_data.add(data_hash)
            _populate(db_path, data)
            with duckdb.connect(str(db_path), read_only=True, config={"enable_external_access": False}) as db:
                for case in cases:
                    role = case["role"]
                    expected = _python_reference(db,start,end,role)
                    reference = _sql_reference(role)
                    if _scalar(db, reference, (start,end)) != expected:
                        raise ValueError("Independent Python and SQL references disagree")
                    actual = _scalar(db,case["sql"])
                    if actual != expected:
                        if role not in materials.CODES:
                            raise ValueError("Invalid equivalence label")
                        case["witnesses"].append(instance)
                    case["instances"][instance] = dict(reference=expected, actual=actual, reference_sql=reference,
                        reference_params=[start,end], data_hash=data_hash, matches_reference=expected==actual,
                        columns=["payment_value"], row_count=1)
        if any(not c["witnesses"] and c["role"] in materials.CODES for c in cases):
            raise ValueError("Missing legal counterexample")
        write_json(sub/"cases.json", cases)
        split_ids[split] = [f"{split}/{r}/{i}" for r in ROLES for i in INSTANCES]
    files = {str(p.relative_to(output)):file_hash(p) for p in sorted(output.rglob("*")) if p.is_file()}
    seal = {"version":"payment_material_v1", "frozen_at":utc(), "files":files, "planned_ids":split_ids,
            "source_claim":"One authored contract; reserved material is internal regression, not independent validation.",
            "gates":"All planned rows, structural diagnosis even on coincident instances; U and N separate; no substitutions.",
            "api_requests":0}
    write_json(output/"seal.json", seal)
    return file_hash(output/"seal.json")


def inspect_seal(path: Path, expected_hash=None):
    if expected_hash and file_hash(path/"seal.json") != expected_hash:
        raise ValueError("Material seal changed")
    seal=json.loads((path/"seal.json").read_text())
    files={str(p.relative_to(path)) for p in path.rglob("*") if p.is_file() and p!=path/"seal.json"}
    if files != set(seal["files"]) or any(file_hash(path/f)!=h for f,h in seal["files"].items()):
        raise ValueError("Frozen material changed")
    return seal


def records(path, split):
    cases=json.loads((path/split/"cases.json").read_text())
    return {f"{split}/{c['role']}/{name}":(c,name) for c in cases for name in c["instances"]}
