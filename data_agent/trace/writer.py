"""Append-only JSONL trace writer (backed by Kernel L0 UnifiedTraceWriter)."""

from __future__ import annotations

from ...core.ids import READABLE_ID_RE as READABLE_ID
from ...core.trace import UnifiedTraceWriter as TraceWriter

__all__ = ["READABLE_ID", "TraceWriter"]
