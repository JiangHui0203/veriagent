"""Build and load a frozen extended benchmark catalog.

Responsibilities:
  - Pre-execute every gold_sql against DuckDB (answerable tasks only).
  - Record gold_result as column→value dict.
  - Write: tasks.jsonl, references.json, manifest.json
  - Verification: re-running build on the same DB must produce identical manifest_id.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import duckdb

from ..data_agent.db import read_only_connection, resolve_database_path
from .extended_tasks import EXTENDED_TASKS, VERSION, ExtendedTask, validate_extended_tasks


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _sha256_obj(obj) -> str:
    return _sha256_str(json.dumps(obj, sort_keys=True, ensure_ascii=False))


def _write_json(path: Path, payload) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Gold SQL pre-execution
# ---------------------------------------------------------------------------

def _execute_gold(sql: str, con: duckdb.DuckDBPyConnection) -> dict:
    """Return {column: value} dict for one-row aggregate results."""
    cursor = con.execute(sql)
    cols = [d[0] for d in cursor.description]
    rows = cursor.fetchall()
    if len(rows) == 0:
        raise ValueError("Gold SQL returned 0 rows (expected 1)")
    if len(rows) > 1:
        raise ValueError(f"Gold SQL returned {len(rows)} rows (expected 1)")
    return {col: (str(val) if val is not None else None) for col, val in zip(cols, rows[0])}


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def build_extended_catalog(
    database: Path,
    output: Path,
    tasks: tuple[ExtendedTask, ...] = EXTENDED_TASKS,
    *,
    version: str = VERSION,
    overwrite: bool = False,
) -> dict:
    """Pre-execute gold SQL, write frozen catalog, return manifest."""
    database = resolve_database_path(database)
    output = Path(output)
    if output.exists() and not overwrite:
        raise FileExistsError(
            f"Output directory already exists: {output}. "
            "Pass overwrite=True or remove it first."
        )
    output.mkdir(parents=True, exist_ok=True)

    validate_extended_tasks(tasks)

    references: dict[str, dict] = {}
    problems: list[dict] = []

    with read_only_connection(database) as con:
        for task in tasks:
            if not task.is_answerable:
                references[task.task_id] = {
                    "task_id": task.task_id,
                    "category": task.category,
                    "difficulty": task.difficulty,
                    "is_answerable": False,
                    "question_sha256": _sha256_str(task.question),
                    "expected_refusal_reason": task.expected_refusal_reason,
                    "gold_sql": None,
                    "gold_result": None,
                }
                continue

            try:
                gold_result = _execute_gold(task.gold_sql, con)
            except Exception as exc:
                problems.append({"task_id": task.task_id, "error": str(exc)})
                continue

            references[task.task_id] = {
                "task_id": task.task_id,
                "category": task.category,
                "difficulty": task.difficulty,
                "is_answerable": True,
                "question_sha256": _sha256_str(task.question),
                "gold_sql": task.gold_sql,
                "gold_result": gold_result,
            }

    if problems:
        raise ValueError(
            "Extended catalog build failed — gold SQL errors:\n"
            + json.dumps(problems, indent=2, ensure_ascii=False)
        )

    # Write tasks.jsonl (question only — no gold exposed at runtime)
    task_records = [t.task() for t in tasks]
    _write_jsonl(output / "tasks.jsonl", task_records)
    _write_json(output / "references.json", references)

    # Manifest
    db_sha = _sha256_file(database)
    tasks_sha = _sha256_file(output / "tasks.jsonl")
    refs_sha = _sha256_file(output / "references.json")
    by_cat: dict[str, dict] = {}
    for t in tasks:
        entry = by_cat.setdefault(t.category, {"total": 0, "answerable": 0, "unanswerable": 0})
        entry["total"] += 1
        if t.is_answerable:
            entry["answerable"] += 1
        else:
            entry["unanswerable"] += 1

    identity = {
        "version": version,
        "database_sha256": db_sha,
        "tasks_sha256": tasks_sha,
        "references_sha256": refs_sha,
    }
    manifest = {
        **identity,
        "catalog_id": _sha256_obj(identity),
        "status": "VALIDATED",
        "total_tasks": len(tasks),
        "unanswerable_count": sum(1 for t in tasks if not t.is_answerable),
        "unanswerable_ratio": round(
            sum(1 for t in tasks if not t.is_answerable) / len(tasks), 4
        ),
        "by_category": by_cat,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": "Olist Olist ecommerce DuckDB + hand-authored extended scenarios",
    }
    _write_json(output / "manifest.json", manifest)
    return manifest


# ---------------------------------------------------------------------------
# Load
# ---------------------------------------------------------------------------

def load_extended_tasks(
    catalog: Path,
    database: Optional[Path] = None,
    *,
    verify_db: bool = True,
) -> tuple[dict, list[dict]]:
    """Load runtime tasks (question only) after integrity verification."""
    catalog = Path(catalog)
    manifest = json.loads((catalog / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "VALIDATED":
        raise ValueError("Catalog has not been validated; re-run build_extended_catalog.")

    # File integrity checks
    tasks_sha = _sha256_file(catalog / "tasks.jsonl")
    refs_sha = _sha256_file(catalog / "references.json")
    if tasks_sha != manifest["tasks_sha256"]:
        raise ValueError("tasks.jsonl has changed since catalog was frozen.")
    if refs_sha != manifest["references_sha256"]:
        raise ValueError("references.json has changed since catalog was frozen.")

    # Optional DB integrity check
    if verify_db and database is not None:
        db_sha = _sha256_file(resolve_database_path(database))
        if db_sha != manifest["database_sha256"]:
            raise ValueError("Database has changed since catalog was frozen.")

    tasks = [
        json.loads(line)
        for line in (catalog / "tasks.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return manifest, tasks


def load_extended_references(catalog: Path) -> dict[str, dict]:
    """Load gold references (server-side only; never expose to model)."""
    return json.loads(
        (Path(catalog) / "references.json").read_text(encoding="utf-8")
    )
