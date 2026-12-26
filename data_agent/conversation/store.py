"""Workspace-isolated persistent ConversationStore with locking and data/metric fingerprints."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from ...core.storage import atomic_write_json, file_lock
from ..trace.events import json_safe
from ..workspace import Workspace, WorkspaceManager
from .models import AnalysisContext, ConversationState, TurnRecord


_CONV_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_workspace_fingerprints(workspace: Workspace) -> tuple[str, str]:
    """Compute deterministic SHA-256 fingerprints for (database_state, metric_contracts)."""
    db_path = Path(workspace.database_path).resolve()
    stat = db_path.stat()
    profile = workspace.load_profile()
    data_payload = {
        "path": str(db_path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "tables": [
            {
                "table": t["table"],
                "row_count": t["row_count"],
                "columns": [(c["name"], c["type"]) for c in t.get("columns", [])],
            }
            for t in profile.get("tables", [])
        ],
    }
    data_fp = hashlib.sha256(
        json.dumps(data_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]

    metrics = workspace.metric_store().list_metrics()
    metric_fp = hashlib.sha256(
        json.dumps(metrics, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    return data_fp, metric_fp


class ConversationStore:
    """Lightweight file-based conversation persistence strictly isolated per workspace."""

    def __init__(self, manager: WorkspaceManager) -> None:
        self.manager = manager
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}

    def _lock_for(self, workspace_id: str, conversation_id: str) -> threading.RLock:
        key = f"{workspace_id}:{conversation_id}"
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._locks[key] = lock
            return lock

    @contextmanager
    def conversation_lock(self, workspace_id: str, conversation_id: str) -> Iterator[None]:
        lock = self._lock_for(workspace_id, conversation_id)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()

    def _conversations_dir(self, workspace: Workspace) -> Path:
        if workspace.is_olist():
            return self.manager.root_dir / "_olist_conversations"
        return workspace.root_dir / "conversations"

    def _conv_path(self, workspace: Workspace, conversation_id: str) -> Path:
        if (
            not isinstance(conversation_id, str)
            or not _CONV_ID_RE.fullmatch(conversation_id)
            or conversation_id in {".", ".."}
            or Path(conversation_id).name != conversation_id
        ):
            raise ValueError(f"Invalid conversation_id: {conversation_id!r}")
        return self._conversations_dir(workspace) / f"{conversation_id}.json"

    def create(
        self,
        workspace: Workspace,
        *,
        title: str = "New Analysis",
        conversation_id: str | None = None,
    ) -> ConversationState:
        cid = conversation_id or f"conv_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        data_fp, metric_fp = compute_workspace_fingerprints(workspace)
        state = ConversationState(
            conversation_id=cid,
            workspace_id=workspace.workspace_id,
            title=title.strip() or "New Analysis",
            created_at=now,
            updated_at=now,
            active_context=AnalysisContext(
                data_fingerprint=data_fp,
                metric_fingerprint=metric_fp,
            ),
            turns=[],
            summary="",
            data_fingerprint=data_fp,
            metric_fingerprint=metric_fp,
        )
        self.save(workspace, state)
        return state

    def save(self, workspace: Workspace, state: ConversationState) -> None:
        if state.workspace_id != workspace.workspace_id:
            raise ValueError("Cross-workspace write rejected")
        path = self._conv_path(workspace, state.conversation_id)
        with file_lock(path):
            state.updated_at = _utc_now()
            atomic_write_json(path, json_safe(state.to_dict()), indent=2)

    def get(self, workspace: Workspace, conversation_id: str) -> ConversationState:
        path = self._conv_path(workspace, conversation_id)
        if not path.is_file():
            raise KeyError(
                f"Conversation {conversation_id!r} not found in workspace {workspace.workspace_id!r}"
            )
        raw = json.loads(path.read_text(encoding="utf-8"))
        state = ConversationState.from_dict(raw)
        if state.workspace_id != workspace.workspace_id:
            raise KeyError("Cross-workspace conversation access denied")
        return state

    def list(self, workspace: Workspace) -> list[dict]:
        conv_dir = self._conversations_dir(workspace)
        if not conv_dir.is_dir():
            return []
        items: list[ConversationState] = []
        for path in conv_dir.glob("*.json"):
            try:
                state = ConversationState.from_dict(json.loads(path.read_text(encoding="utf-8")))
                if state.workspace_id == workspace.workspace_id:
                    items.append(state)
            except Exception:
                continue
        items.sort(key=lambda s: s.updated_at, reverse=True)
        return [s.to_summary() for s in items]

    def delete(self, workspace: Workspace, conversation_id: str) -> None:
        path = self._conv_path(workspace, conversation_id)
        if not path.is_file():
            raise KeyError(
                f"Conversation {conversation_id!r} not found in workspace {workspace.workspace_id!r}"
            )
        path.unlink()

    def find_turn(self, state: ConversationState, turn_id: str) -> TurnRecord | None:
        for turn in state.turns:
            if turn.turn_id == turn_id:
                return turn
        return None

    def find_by_client_turn_id(self, state: ConversationState, client_turn_id: str | None) -> TurnRecord | None:
        if not client_turn_id:
            return None
        for turn in state.turns:
            if turn.client_turn_id == client_turn_id:
                return turn
        return None
