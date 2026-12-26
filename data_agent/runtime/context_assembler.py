"""Unified context window budgeting and prompt assembly helpers."""

from __future__ import annotations

from typing import Any, Callable


DEFAULT_CONTEXT_WINDOW = 8192


def conservative_tokens(messages: list[dict[str, str]]) -> int:
    """Upper-bound token estimate for byte-level BPE plus chat template framing."""
    return 128 + sum(len(m["content"].encode("utf-8")) + 32 for m in messages)


def fit_rows_to_window(
    build_messages: Callable[[dict[str, Any]], list[dict[str, str]]],
    sql_result: dict[str, Any],
    *,
    count_tokens: Callable[[list[dict[str, str]]], int] = conservative_tokens,
    window: int = DEFAULT_CONTEXT_WINDOW,
    max_preview_rows: int = 20,
    reserve_completion: int = 256,
    allow_zero_rows: bool = False,
) -> list[dict[str, str]]:
    """Progressively halve preview rows until messages fit inside `window - reserve_completion`."""
    rows = sql_result.get("rows") or []
    size = min(max_preview_rows, len(rows))
    while True:
        preview = {
            **sql_result,
            "rows": rows[:size],
            "truncated": bool(sql_result.get("truncated")) or size < len(rows),
        }
        messages = build_messages(preview)
        if count_tokens(messages) + 32 + reserve_completion <= window:
            return messages
        if size == 0:
            raise ValueError("Prompt contract alone exceeds context window")
        if size == 1 and not allow_zero_rows:
            return messages
        size //= 2
