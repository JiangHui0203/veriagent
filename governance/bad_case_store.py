"""Concurrency-safe persistent BadCaseStore backed by Kernel L0 flock + atomic writes."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Literal, Optional

from ..core.contracts import BadCaseRecord
from ..core.storage import atomic_write_text, file_lock
from .trace_analyzer import summarize_bad_cases


ResolutionStatus = Literal["OPEN", "TRIAGED", "FIXED", "VERIFIED", "WONT_FIX"]


class BadCaseStore:
    """Persistent JSONL-backed repository of evidence-backed BadCaseRecords."""

    def __init__(self, store_path: Path) -> None:
        self.store_path = Path(store_path)
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path = self.store_path.with_suffix(self.store_path.suffix + ".lock")

    def _read_all_unlocked(self) -> dict[str, BadCaseRecord]:
        if not self.store_path.is_file():
            return {}
        out: dict[str, BadCaseRecord] = {}
        for line in self.store_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = BadCaseRecord.from_dict(json.loads(line))
            out[rec.bad_case_id] = rec
        return out

    def _write_all_unlocked(self, records: dict[str, BadCaseRecord]) -> None:
        body = "".join(
            json.dumps(rec.to_dict(), ensure_ascii=False) + "\n"
            for rec in records.values()
        )
        atomic_write_text(self.store_path, body)

    def upsert(self, record: BadCaseRecord) -> BadCaseRecord:
        with file_lock(self._lock_path):
            records = self._read_all_unlocked()
            records[record.bad_case_id] = record
            self._write_all_unlocked(records)
        return record

    def upsert_many(self, new_records: Iterable[BadCaseRecord]) -> int:
        batch = list(new_records)
        if not batch:
            return 0
        with file_lock(self._lock_path):
            records = self._read_all_unlocked()
            for rec in batch:
                records[rec.bad_case_id] = rec
            self._write_all_unlocked(records)
        return len(batch)

    def get(self, bad_case_id: str) -> Optional[BadCaseRecord]:
        with file_lock(self._lock_path):
            return self._read_all_unlocked().get(bad_case_id)

    def list_all(self) -> list[BadCaseRecord]:
        with file_lock(self._lock_path):
            return list(self._read_all_unlocked().values())

    def query(
        self,
        *,
        status: Optional[str] = None,
        category: Optional[str] = None,
        sub_type: Optional[str] = None,
        fix_target: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> list[BadCaseRecord]:
        items = self.list_all()
        out: list[BadCaseRecord] = []
        for r in items:
            if status is not None and r.resolution_status != status:
                continue
            if category is not None and r.failure_category != category:
                continue
            if sub_type is not None and r.failure_sub_type != sub_type:
                continue
            if fix_target is not None and r.fix_target != fix_target:
                continue
            if task_id is not None and r.task_id != task_id:
                continue
            out.append(r)
        return out

    def update_status(
        self,
        bad_case_id: str,
        status: ResolutionStatus,
        *,
        linked_experiment_id: Optional[str] = None,
    ) -> BadCaseRecord:
        with file_lock(self._lock_path):
            records = self._read_all_unlocked()
            if bad_case_id not in records:
                raise KeyError(f"Unknown bad_case_id: {bad_case_id!r}")
            current = records[bad_case_id]
            updated = replace(
                current,
                resolution_status=status,
                linked_experiment_id=(
                    linked_experiment_id
                    if linked_experiment_id is not None
                    else current.linked_experiment_id
                ),
            )
            records[bad_case_id] = updated
            self._write_all_unlocked(records)
            return updated

    def summary(self, *, only_open: bool = False) -> dict[str, Any]:
        records = self.list_all()
        if only_open:
            records = [r for r in records if r.resolution_status in {"OPEN", "TRIAGED"}]
        return summarize_bad_cases(records)

    def export_markdown_report(self, output_path: Path, *, title: str = "VeriAgent Bad Case 根因治理报告") -> str:
        records = self.list_all()
        stats = summarize_bad_cases(records)
        lines: list[str] = [
            f"# {title}",
            "",
            f"- **Bad Case 总数**: {stats['total_bad_cases']}",
            f"- **疑似评测金标缺陷**: {len(stats['eval_gold_suspect_tasks'])} "
            f"({', '.join(stats['eval_gold_suspect_tasks']) or '无'})",
            "",
            "## 1. 修复模块分流队列（By Fix Target）",
            "",
            "| Fix Target | 数量 |",
            "|------------|-----:|",
        ]
        for target, cnt in stats["by_fix_target"].items():
            lines.append(f"| `{target}` | {cnt} |")

        lines += [
            "",
            "## 2. 根因聚类（Root Cause Clusters）",
            "",
            "| Sub-Type | 粗分类 | 修复目标 | 数量 | 示例任务 | 直接原因 |",
            "|----------|--------|----------|-----:|----------|----------|",
        ]
        for cl in stats["clusters"]:
            sample_tids = ", ".join(cl["task_ids"][:5])
            if len(cl["task_ids"]) > 5:
                sample_tids += f" (+{len(cl['task_ids']) - 5})"
            cause = cl["sample_direct_cause"].replace("|", "/")[:90]
            lines.append(
                f"| `{cl['failure_sub_type']}` | `{cl['failure_category']}` | `{cl['fix_target']}` "
                f"| {cl['count']} | `{sample_tids}` | {cause} |"
            )
        lines.append("")
        content = "\n".join(lines)
        atomic_write_text(Path(output_path), content)
        return content
