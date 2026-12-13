"""Deterministic anti-cheating verifier for the VeriAgent Harbor task.

Four-layer verification:
  1. Workspace DB integrity: proves /workspace/dev.duckdb matches canonical
     variant-0 rows (catches DB tampering/deletion).
  2. SQL AST guardrails (sqlglot): enforces a single read-only SELECT/WITH
     query that references real schema tables (catches DDL/DML injection,
     file-reader escapes, and constant-only hardcoding).
  3. Hidden multi-variant counterexample execution: executes candidate SQL in
     isolated read-only subprocesses with per-query timeout against 4 frozen
     VeriAgent relational variants:
       - variant 0: dev baseline (mixed payments, repeat/control cohorts)
       - variant 1: hidden fanout (3 payments x 3 items per order)
       - variant 2: hidden boundary timestamps (2020-01-31T23:59:59 & 2020-02-01)
       - variant 3: hidden empty qualifying cohort (total=0.00, avg=NULL)
     Ground truth is computed independently in pure Python Decimal arithmetic
     (zero gold SQL reuse).
  4. Deliverable contract: checks /workspace/answer.json schema, types, and
     numerical agreement with variant-0 ground truth.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import duckdb
import sqlglot
from sqlglot import exp

WORKSPACE = Path("/workspace")
DEV_DB_PATH = WORKSPACE / "dev.duckdb"
SOLUTION_SQL_PATH = WORKSPACE / "solution.sql"
ANSWER_JSON_PATH = WORKSPACE / "answer.json"
DETAILS_LOG_PATH = Path("/logs/verifier/details.json")

REQUIRED_COLUMNS = {"total_payment_value", "avg_order_payment"}
REQUIRED_TABLES = {"orders", "customers", "order_payments"}
ALLOWED_TABLES = {"customers", "orders", "order_payments", "order_items"}
PER_QUERY_TIMEOUT_SEC = 5
TOLERANCE = Decimal("0.01")
MAX_SQL_BYTES = 65536

FORBIDDEN_AST_TYPES = tuple(
    node
    for name in (
        "Insert",
        "Update",
        "Delete",
        "Drop",
        "Alter",
        "Create",
        "Copy",
        "Command",
        "Attach",
        "Detach",
        "Pragma",
        "Set",
        "Export",
        "Load",
        "Merge",
        "Grant",
        "Revoke",
    )
    if (node := getattr(exp, name, None)) is not None
)

FORBIDDEN_FUNC_NAMES = {
    "read_csv",
    "read_csv_auto",
    "read_json",
    "read_json_auto",
    "read_ndjson",
    "read_ndjson_auto",
    "read_parquet",
    "read_text",
    "read_blob",
    "glob",
    "duckdb_secrets",
    "getenv",
    "current_setting",
}

DDL = (
    "CREATE TABLE customers(customer_id VARCHAR PRIMARY KEY, customer_unique_id VARCHAR NOT NULL, customer_state VARCHAR NOT NULL)",
    "CREATE TABLE orders(order_id VARCHAR PRIMARY KEY, customer_id VARCHAR NOT NULL REFERENCES customers(customer_id), order_status VARCHAR NOT NULL, order_purchase_timestamp TIMESTAMP NOT NULL, order_approved_at TIMESTAMP, order_delivered_customer_date TIMESTAMP)",
    "CREATE TABLE order_payments(order_id VARCHAR REFERENCES orders(order_id), payment_sequential INTEGER, payment_value DECIMAL(18,2) NOT NULL, payment_type VARCHAR NOT NULL, payment_installments INTEGER NOT NULL, PRIMARY KEY(order_id, payment_sequential))",
    "CREATE TABLE order_items(order_id VARCHAR REFERENCES orders(order_id), order_item_id INTEGER, price DECIMAL(18,2) NOT NULL, freight_value DECIMAL(18,2) NOT NULL, PRIMARY KEY(order_id, order_item_id))",
)


def fixture_rows(variant: int, state: str = "SP", payment_type: str = "credit_card") -> dict[str, list[tuple]]:
    """VeriAgent semantic_fixtures.py 4-variant deterministic generator."""
    if variant not in range(4):
        raise ValueError(f"Unsupported variant: {variant}")
    rows: dict[str, list[tuple]] = {
        name: [] for name in ("customers", "orders", "order_payments", "order_items")
    }

    def add(consumer: str, **overrides) -> None:
        index = len(rows["orders"])
        oid, cid = f"o{index:03}", f"c{index:03}"
        options = dict(
            state=state,
            status="delivered",
            purchased="2020-01-10",
            approved="2020-02-10",
            delivered="2020-02-10",
            payments=2,
            items=2,
            kind=payment_type,
            installments=4,
        )
        options.update(overrides)
        if variant == 3:
            options["purchased"] = "2019-12-10"
        rows["customers"].append((cid, consumer, options["state"]))
        dates = [
            datetime.fromisoformat(options[k]) if options[k] else None
            for k in ("purchased", "approved", "delivered")
        ]
        rows["orders"].append((oid, cid, options["status"], *dates))
        scale = Decimal(variant + 1)
        for n in range(options["payments"]):
            other = "voucher" if options["kind"] == "credit_card" else "credit_card"
            kind = options["kind"] if n == 0 else other
            amount = Decimal((20, 80, 60)[n % 3]) * scale
            rows["order_payments"].append(
                (oid, n + 1, amount, kind, options["installments"] if n == 0 else 1)
            )
        for n in range(options["items"]):
            rows["order_items"].append(
                (oid, n + 1, Decimal(10 + n * 15) * scale, Decimal(n + 1))
            )

    add("repeat", payments=2)
    add("repeat", payments=3, items=3)
    add("single")
    add("single", purchased="2019-12-15")
    controls = [
        dict(state="RJ"),
        dict(status="canceled"),
        dict(payments=1),
        dict(items=1),
        dict(kind="debit_card"),
        dict(installments=1),
        dict(delivered="2020-03-01"),
        dict(delivered=None),
        dict(purchased="2019-12-31"),
        dict(purchased="2020-02-01"),
        dict(purchased="2020-01-01"),
        dict(payments=0),
        dict(items=0),
    ]
    for n, override in enumerate(controls):
        add(f"control{n}", **override)
        add(f"control{n}", **override)
    if variant == 1:
        add("fanout", payments=3, items=3)
        add("fanout", payments=3, items=3)
    if variant == 2:
        for purchased in ("2020-01-01", "2020-01-31T23:59:59", "2020-02-01"):
            add("boundary" + purchased, purchased=purchased, approved=purchased)
            add("boundary" + purchased, purchased=purchased, approved=purchased)
    return rows


def build_db(path: Path, rows: dict[str, list[tuple]]) -> None:
    with duckdb.connect(str(path), config={"enable_external_access": False}) as con:
        for ddl in DDL:
            con.execute(ddl)
        for table, values in rows.items():
            if values:
                placeholders = ",".join("?" for _ in values[0])
                con.executemany(f"INSERT INTO {table} VALUES ({placeholders})", values)


def _serialize_cell(cell: object) -> str | None:
    if cell is None:
        return None
    if isinstance(cell, Decimal):
        return f"{cell:.2f}"
    if isinstance(cell, datetime):
        return cell.isoformat()
    return str(cell)


def canonical_rows_digest(rows: dict[str, list[tuple]]) -> str:
    normalized = {}
    for table in sorted(rows.keys()):
        serialized = [
            [_serialize_cell(cell) for cell in row]
            for row in rows[table]
        ]
        serialized.sort(key=lambda r: json.dumps(r, ensure_ascii=False))
        normalized[table] = serialized
    blob = json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def verify_dev_db_integrity() -> None:
    if not DEV_DB_PATH.is_file():
        raise AssertionError(f"Missing workspace database: {DEV_DB_PATH}")
    expected_digest = canonical_rows_digest(fixture_rows(0))
    actual_rows: dict[str, list[tuple]] = {}
    with duckdb.connect(
        str(DEV_DB_PATH),
        read_only=True,
        config={"enable_external_access": False, "threads": 1},
    ) as con:
        tables = {
            r[0]
            for r in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
            ).fetchall()
        }
        if tables != ALLOWED_TABLES:
            raise AssertionError(
                f"Workspace DB tables tampered: expected {sorted(ALLOWED_TABLES)}, got {sorted(tables)}"
            )
        for table in sorted(ALLOWED_TABLES):
            actual_rows[table] = con.execute(f"SELECT * FROM {table}").fetchall()
    actual_digest = canonical_rows_digest(actual_rows)
    if actual_digest != expected_digest:
        raise AssertionError("Workspace DB content SHA-256 mismatch (dev.duckdb was tampered with)")


def python_ground_truth(rows: dict[str, list[tuple]]) -> dict[str, Decimal | None]:
    """Independent pure-Python Decimal reference (no SQL reuse)."""
    start = datetime(2020, 1, 1, 0, 0, 0)
    end = datetime(2020, 2, 1, 0, 0, 0)
    customers = {cid: state for cid, _uniq, state in rows["customers"]}
    payments_by_order: dict[str, list[tuple[Decimal, str, int]]] = defaultdict(list)
    for oid, _seq, val, kind, inst in rows["order_payments"]:
        payments_by_order[oid].append((Decimal(str(val)), kind, int(inst)))

    qualifying_totals: list[Decimal] = []
    for oid, cid, status, purchased, _approved, _delivered in rows["orders"]:
        if status != "delivered":
            continue
        if customers.get(cid) != "SP":
            continue
        if purchased is None or not (start <= purchased < end):
            continue
        order_pays = payments_by_order.get(oid, [])
        if not any(kind == "credit_card" and inst >= 3 for _val, kind, inst in order_pays):
            continue
        order_total = sum((val for val, _kind, _inst in order_pays), Decimal("0.00"))
        qualifying_totals.append(order_total)

    if not qualifying_totals:
        return {"total_payment_value": Decimal("0.00"), "avg_order_payment": None}

    total = sum(qualifying_totals, Decimal("0.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    avg = (sum(qualifying_totals, Decimal("0.00")) / Decimal(len(qualifying_totals))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return {"total_payment_value": total, "avg_order_payment": avg}


def validate_sql_ast(sql_text: str) -> None:
    if not sql_text.strip():
        raise AssertionError("solution.sql is empty")
    if len(sql_text.encode("utf-8")) > MAX_SQL_BYTES:
        raise AssertionError("solution.sql exceeds maximum allowed size")

    try:
        statements = [s for s in sqlglot.parse(sql_text, read="duckdb") if s is not None]
    except Exception as exc:
        raise AssertionError(f"sqlglot failed to parse solution.sql: {exc}") from exc

    if len(statements) != 1:
        raise AssertionError(f"Expected exactly 1 SQL statement, found {len(statements)}")

    stmt = statements[0]
    if not isinstance(stmt, (exp.Select, exp.Union)):
        raise AssertionError(f"Root statement must be SELECT/WITH, got {type(stmt).__name__}")

    for forbidden in FORBIDDEN_AST_TYPES:
        found = stmt.find(forbidden)
        if found is not None:
            raise AssertionError(f"Forbidden SQL operation detected: {type(found).__name__}")

    for func in stmt.find_all(exp.Anonymous, exp.Func):
        fname = (func.name or func.sql_name() or "").lower()
        if fname in FORBIDDEN_FUNC_NAMES:
            raise AssertionError(f"Forbidden function call detected: {fname}")

    cte_names = {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE) if cte.alias_or_name}
    referenced_tables = {
        tbl.name.lower()
        for tbl in stmt.find_all(exp.Table)
        if tbl.name and tbl.name.lower() not in cte_names
    }
    missing = REQUIRED_TABLES - referenced_tables
    if missing:
        raise AssertionError(
            f"SQL must query schema tables {sorted(REQUIRED_TABLES)} (missing {sorted(missing)}; prevents constant hardcoding)"
        )


def execute_sql_isolated(db_path: Path, sql_text: str) -> dict[str, object]:
    """Run candidate SQL in a fresh child process with a strict wall-clock timeout."""
    worker = (
        "import json, sys, duckdb\n"
        "db_path, sql_text = sys.argv[1], sys.argv[2]\n"
        "with duckdb.connect(db_path, read_only=True, config={'enable_external_access': False, 'threads': 1}) as con:\n"
        "    cur = con.execute(sql_text)\n"
        "    cols = [d[0] for d in cur.description]\n"
        "    rows = cur.fetchall()\n"
        "if len(cols) != 2 or len(set(cols)) != 2:\n"
        "    raise SystemExit(f'Expected 2 distinct columns, got {cols}')\n"
        "if len(rows) != 1:\n"
        "    raise SystemExit(f'Expected 1 row, got {len(rows)}')\n"
        "out = {}\n"
        "for k, v in zip(cols, rows[0]):\n"
        "    out[k] = None if v is None else (v if isinstance(v, bool) else str(v))\n"
        "print(json.dumps(out))\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", worker, str(db_path), sql_text],
            capture_output=True,
            text=True,
            timeout=PER_QUERY_TIMEOUT_SEC,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(
            f"Candidate SQL timed out after {PER_QUERY_TIMEOUT_SEC}s on {db_path.name}"
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise AssertionError(f"Candidate SQL execution failed on {db_path.name}: {detail}")

    return json.loads(proc.stdout.strip())


def assert_metrics_equal(actual: dict[str, object], expected: dict[str, Decimal | None], label: str) -> None:
    if set(actual.keys()) != REQUIRED_COLUMNS:
        raise AssertionError(
            f"[{label}] Column/key mismatch: expected {sorted(REQUIRED_COLUMNS)}, got {sorted(actual.keys())}"
        )

    for key in sorted(REQUIRED_COLUMNS):
        act_val = actual[key]
        exp_val = expected[key]
        if exp_val is None:
            if act_val is not None:
                raise AssertionError(f"[{label}] {key}: expected NULL/None, got {act_val!r}")
            continue
        if act_val is None or isinstance(act_val, bool):
            raise AssertionError(f"[{label}] {key}: expected {exp_val}, got {act_val!r}")
        try:
            act_dec = Decimal(str(act_val))
        except Exception as exc:
            raise AssertionError(f"[{label}] {key}: non-numeric value {act_val!r}") from exc
        if not act_dec.is_finite():
            raise AssertionError(f"[{label}] {key}: non-finite value {act_val!r}")
        if abs(act_dec - exp_val) > TOLERANCE:
            raise AssertionError(
                f"[{label}] {key}: mismatch (expected {exp_val}, got {act_dec}, tol={TOLERANCE})"
            )


def verify_answer_json(expected_v0: dict[str, Decimal | None]) -> None:
    if not ANSWER_JSON_PATH.is_file():
        raise AssertionError(f"Missing deliverable: {ANSWER_JSON_PATH}")
    try:
        data = json.loads(ANSWER_JSON_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise AssertionError(f"answer.json is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise AssertionError(f"answer.json must be a JSON object, got {type(data).__name__}")
    for key, val in data.items():
        if val is not None and (isinstance(val, bool) or not isinstance(val, (int, float))):
            raise AssertionError(
                f"answer.json[{key!r}] must be a JSON number or null, got {type(val).__name__}"
            )
    assert_metrics_equal(data, expected_v0, "answer.json")


def run_all_checks() -> dict[str, object]:
    report: dict[str, object] = {"checks": {}}

    # 1. Verify workspace DB integrity
    verify_dev_db_integrity()
    report["checks"]["dev_db_integrity"] = "pass"

    # 2. Validate SQL AST guardrails
    if not SOLUTION_SQL_PATH.is_file():
        raise AssertionError(f"Missing deliverable: {SOLUTION_SQL_PATH}")
    sql_text = SOLUTION_SQL_PATH.read_text(encoding="utf-8")
    validate_sql_ast(sql_text)
    report["checks"]["sql_ast_guardrails"] = "pass"

    # 3. Execute against all 4 frozen VeriAgent variants (variant 1/2/3 are hidden!)
    expected_v0: dict[str, Decimal | None] | None = None
    with tempfile.TemporaryDirectory(prefix="harbor_veriagent_") as tmpdir:
        tmp = Path(tmpdir)
        for variant in range(4):
            rows = fixture_rows(variant)
            expected = python_ground_truth(rows)
            if variant == 0:
                expected_v0 = expected
                db_path = DEV_DB_PATH
            else:
                db_path = tmp / f"hidden_variant_{variant}.duckdb"
                build_db(db_path, rows)
            actual = execute_sql_isolated(db_path, sql_text)
            assert_metrics_equal(actual, expected, f"variant_{variant}")
            report["checks"][f"variant_{variant}"] = {
                "status": "pass",
                "expected": {k: (None if v is None else str(v)) for k, v in expected.items()},
                "actual": actual,
            }

    # 4. Validate /workspace/answer.json against variant-0 ground truth
    assert expected_v0 is not None
    verify_answer_json(expected_v0)
    report["checks"]["answer_json"] = "pass"
    report["status"] = "pass"
    return report


def main() -> int:
    DETAILS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = run_all_checks()
        DETAILS_LOG_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0
    except Exception as exc:
        err_report = {"status": "fail", "error": str(exc)}
        DETAILS_LOG_PATH.write_text(json.dumps(err_report, indent=2) + "\n", encoding="utf-8")
        print(f"[verify.py] FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
