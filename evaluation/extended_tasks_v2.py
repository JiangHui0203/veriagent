"""Extended 88-task benchmark v2 (fixes 11 TW* inclusive end-date midnight truncations).

`olist_extended_v1` (in `extended_tasks.py` and `results/extended_catalog_v1/`) is
kept permanently frozen and unchanged for historical baseline comparability
(DeepSeek 56.8% -> 85.2%, Qwen3-8B 31.8% -> 50.0%, Judge kappa=0.726).

`olist_extended_v2` preserves identical task questions, categories, difficulties,
and task IDs, while replacing `<= TIMESTAMP 'YYYY-MM-DD'` (which dropped the final
day's orders after 00:00:00) with `< TIMESTAMP '<YYYY-MM-DD + 1 day>'` on the 11
affected inclusive-range `time_window` gold queries.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
import re

from .extended_tasks import EXTENDED_TASKS, ExtendedTask, validate_extended_tasks


VERSION_V2 = "olist_extended_v2"

_INCLUSIVE_MIDNIGHT_RE = re.compile(
    r"<=\s*TIMESTAMP\s+'(20\d{2}-\d{2}-\d{2})'",
    re.IGNORECASE,
)

V2_FIXED_TASK_IDS: tuple[str, ...] = (
    "TW01",
    "TW02",
    "TW03",
    "TW09",
    "TW11",
    "TW13",
    "TW15",
    "TW16",
    "TW20",
    "TW24",
    "TW25",
)


def fix_inclusive_date_upper_bounds(sql: str) -> str:
    """Convert `<= TIMESTAMP 'YYYY-MM-DD'` to half-open `< TIMESTAMP '<next_day>'`."""
    def _replace(match: re.Match[str]) -> str:
        next_day = date.fromisoformat(match.group(1)) + timedelta(days=1)
        return f"< TIMESTAMP '{next_day.isoformat()}'"

    return _INCLUSIVE_MIDNIGHT_RE.sub(_replace, sql)


def _build_v2_tasks() -> tuple[ExtendedTask, ...]:
    fixed_ids: list[str] = []
    out: list[ExtendedTask] = []
    for task in EXTENDED_TASKS:
        if task.is_answerable and task.gold_sql:
            updated = fix_inclusive_date_upper_bounds(task.gold_sql)
            if updated != task.gold_sql:
                fixed_ids.append(task.task_id)
                out.append(replace(task, gold_sql=updated))
                continue
        out.append(task)
    if tuple(fixed_ids) != V2_FIXED_TASK_IDS:
        raise RuntimeError(
            f"Expected V2 fixed tasks {V2_FIXED_TASK_IDS}, got {tuple(fixed_ids)}"
        )
    tasks = tuple(out)
    validate_extended_tasks(tasks)
    return tasks


EXTENDED_TASKS_V2: tuple[ExtendedTask, ...] = _build_v2_tasks()
