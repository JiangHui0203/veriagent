"""Post-training contamination guard backed by Kernel L0 ContaminationFilter & full-suite loader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from veriagent.core.contamination import (
    ContaminationFilter as _CoreContaminationFilter,
    MultiBenchmarkContaminationGuard,
    canonicalize_sql_template as _sql_template,
    extract_question_features as _features,
    extract_sql_templates as _templates,
)
from veriagent.data_agent.db import PROJECT_DIR
from veriagent.evaluation.extended_catalog import load_extended_references, load_extended_tasks


FROZEN_CATALOG = PROJECT_DIR / "results" / "extended_catalog_v1"
FROZEN_CATALOG_V2 = PROJECT_DIR / "results" / "extended_catalog_v2"


def load_test_tasks(catalog: Path = FROZEN_CATALOG) -> list[dict]:
    """Verify both frozen files and join reference SQL to prompts by task ID."""
    catalog = Path(catalog)
    if catalog.name == "tasks.jsonl":
        catalog = catalog.parent
    _, tasks = load_extended_tasks(catalog, verify_db=False)
    references = load_extended_references(catalog)
    ids = {task["task_id"] for task in tasks}
    if len(tasks) != 88 or len(ids) != 88 or ids != references.keys():
        raise ValueError("Expected 88 distinct frozen tasks with matching references")
    joined = []
    for task in tasks:
        sql = references[task["task_id"]]["gold_sql"]
        if task["is_answerable"] and not sql:
            raise ValueError(f"Missing frozen SQL for {task['task_id']}")
        joined.append({**task, "gold_sql": sql})
    return joined


class ContaminationFilter(_CoreContaminationFilter):
    """Backward-compatible Olist-aware contamination filter backed by Kernel L0."""

    def __init__(self, test_tasks: Iterable[dict[str, Any]], threshold: float = 0.65) -> None:
        super().__init__(
            test_tasks,
            threshold=threshold,
            sql_fallback_loader=lambda: {t["task_id"]: t for t in load_test_tasks()},
        )


def is_contaminated(question, sql, test_tasks, threshold=0.65) -> bool:
    """Return whether either the question or SQL matches a held-out task."""
    return ContaminationFilter(test_tasks, threshold).rejects(question, sql)


def build_full_contamination_guard(
    *,
    threshold: float = 0.65,
    include_frozen_v1: bool = True,
    include_frozen_v2: bool = True,
    include_extended_in_memory: bool = True,
    include_challenge: bool = True,
    include_memory_suites: bool = True,
    include_multi_turn: bool = True,
    include_v0_tasks: bool = True,
) -> MultiBenchmarkContaminationGuard:
    """Build a multi-suite contamination guard covering ALL protected VeriAgent evaluation sets."""
    guard = MultiBenchmarkContaminationGuard(threshold=threshold)

    if include_frozen_v1 and (FROZEN_CATALOG / "manifest.json").is_file():
        guard.register_suite("olist_extended_v1", load_test_tasks(FROZEN_CATALOG))
    elif include_extended_in_memory:
        from veriagent.evaluation.extended_tasks import EXTENDED_TASKS

        guard.register_suite(
            "olist_extended_v1_code",
            [
                {
                    "task_id": t.task_id,
                    "question": t.question,
                    "is_answerable": t.is_answerable,
                    "gold_sql": t.gold_sql,
                }
                for t in EXTENDED_TASKS
            ],
        )

    if include_frozen_v2 and (FROZEN_CATALOG_V2 / "manifest.json").is_file():
        guard.register_suite("olist_extended_v2", load_test_tasks(FROZEN_CATALOG_V2))
    elif include_extended_in_memory:
        from veriagent.evaluation.extended_tasks_v2 import EXTENDED_TASKS_V2

        guard.register_suite(
            "olist_extended_v2_code",
            [
                {
                    "task_id": t.task_id,
                    "question": t.question,
                    "is_answerable": t.is_answerable,
                    "gold_sql": t.gold_sql,
                }
                for t in EXTENDED_TASKS_V2
            ],
        )

    if include_challenge:
        from veriagent.evaluation.challenge_reference import reference_sql
        from veriagent.evaluation.challenge_tasks import SCENARIOS

        guard.register_suite(
            "challenge_test",
            [
                {
                    "task_id": s.task_id,
                    "question": s.question,
                    "is_answerable": True,
                    "gold_sql": reference_sql(s),
                }
                for s in SCENARIOS
                if s.split == "test"
            ],
        )

    if include_memory_suites:
        from veriagent.evaluation.memory_tasks import MEMORY_TASK_SUITES

        mem_tasks = []
        for suite_name, tasks in MEMORY_TASK_SUITES.items():
            for t in tasks:
                mem_tasks.append(
                    {
                        "task_id": f"mem_{suite_name}_{t['task_id']}",
                        "question": t["question"],
                        "is_answerable": False,
                    }
                )
        if mem_tasks:
            guard.register_suite("memory_suites", mem_tasks)

    if include_multi_turn:
        from veriagent.evaluation.multi_turn_tasks import MULTI_TURN_BENCHMARK

        mt_tasks = []
        for dialog in MULTI_TURN_BENCHMARK:
            for idx, turn in enumerate(dialog.get("turns", []), start=1):
                mt_tasks.append(
                    {
                        "task_id": f"{dialog['dialog_id']}_T{idx}",
                        "question": turn["question"],
                        "is_answerable": False,
                    }
                )
        if mt_tasks:
            guard.register_suite("multi_turn_v1", mt_tasks)

    v0_path = PROJECT_DIR / "datasets" / "olistbr" / "tasks" / "v0" / "tasks_v0.jsonl"
    if include_v0_tasks and v0_path.is_file():
        v0_rows = [
            json.loads(line)
            for line in v0_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        guard.register_suite(
            "olist_v0",
            [
                {"task_id": r["task_id"], "question": r["question"], "is_answerable": False}
                for r in v0_rows
            ],
        )

    saas_path = PROJECT_DIR / "datasets" / "saas_revops" / "tasks_v1.jsonl"
    if saas_path.is_file():
        saas_rows = [
            json.loads(line)
            for line in saas_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        guard.register_suite(
            "saas_revops_v1",
            [
                {"task_id": r["task_id"], "question": r["question"], "is_answerable": False}
                for r in saas_rows
            ],
        )

    return guard


__all__ = [
    "ContaminationFilter",
    "FROZEN_CATALOG",
    "FROZEN_CATALOG_V2",
    "MultiBenchmarkContaminationGuard",
    "_features",
    "_sql_template",
    "_templates",
    "build_full_contamination_guard",
    "is_contaminated",
    "load_test_tasks",
]
