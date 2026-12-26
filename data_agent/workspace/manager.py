"""Workspace lifecycle management for heterogeneous datasets + built-in Olist."""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ...core.storage import atomic_write_json, file_lock
from ..db import ALLOWED_TABLES, DEFAULT_DATABASE_PATH, PROJECT_DIR, TABLE_DESCRIPTIONS
from .ingestor import ingest_files_to_duckdb, sanitize_identifier
from .metrics import WorkspaceMetricStore
from .profiler import profile_database


DEFAULT_WORKSPACES_DIR = PROJECT_DIR / "workspaces"


@dataclass(frozen=True)
class Workspace:
    workspace_id: str
    name: str
    database_path: Path
    root_dir: Path
    mode: str = "open"  # "open" (free exploration) or "contracted" (strict metric contract, e.g. Olist)
    description: str = ""
    builtin: bool = False
    created_at: str = ""
    cache_dir: Path | None = None

    @property
    def profile_path(self) -> Path:
        if self.is_olist() and self.cache_dir is not None:
            return self.cache_dir / "_olist_profile.json"
        return self.root_dir / "profile.json"

    @property
    def traces_dir(self) -> Path:
        if self.is_olist() and self.cache_dir is not None:
            return self.cache_dir / "_olist_traces"
        return self.root_dir / "traces"

    @property
    def metrics_path(self) -> Path:
        return self.root_dir / "metrics.json"

    @property
    def meta_path(self) -> Path:
        return self.root_dir / "workspace.json"

    def is_olist(self) -> bool:
        return self.builtin and self.workspace_id == "olist"

    def _db_cache_key(self) -> dict[str, Any]:
        resolved = Path(self.database_path).resolve()
        st = resolved.stat()
        return {"path": str(resolved), "size": st.st_size, "mtime_ns": st.st_mtime_ns}

    def load_profile(self, *, refresh: bool = False) -> dict[str, Any]:
        cache_path = self.profile_path
        if not refresh and cache_path.is_file():
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                if self.is_olist():
                    if isinstance(cached, dict) and cached.get("_cache_meta") == self._db_cache_key():
                        return {k: v for k, v in cached.items() if k != "_cache_meta"}
                else:
                    return cached
            except Exception:
                pass
        allowed = ALLOWED_TABLES if self.is_olist() else None
        profile = profile_database(self.database_path, allowed_tables=allowed)
        if self.is_olist():
            for table in profile["tables"]:
                desc = TABLE_DESCRIPTIONS.get(table["table"])
                if desc:
                    table["description"] = desc
            if self.cache_dir is not None:
                payload = {**profile, "_cache_meta": self._db_cache_key()}
                with file_lock(cache_path):
                    atomic_write_json(cache_path, payload, indent=2)
        else:
            with file_lock(cache_path):
                atomic_write_json(cache_path, profile, indent=2)
        return profile

    def metric_store(self) -> WorkspaceMetricStore:
        if self.is_olist():
            return WorkspaceMetricStore.for_olist()
        return WorkspaceMetricStore.from_file(self.metrics_path)

    def table_catalog(self) -> list[dict[str, Any]]:
        profile = self.load_profile()
        catalog = []
        for tbl in profile["tables"]:
            entry: dict[str, Any] = {
                "table": tbl["table"],
                "row_count": tbl["row_count"],
                "columns": [c["name"] for c in tbl["columns"]],
            }
            if tbl.get("description"):
                entry["description"] = tbl["description"]
            catalog.append(entry)
        return catalog

    def to_summary(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "name": self.name,
            "database_path": str(self.database_path),
            "mode": self.mode,
            "description": self.description,
            "builtin": self.builtin,
            "created_at": self.created_at,
        }


class WorkspaceManager:
    """Create, list, load, and delete data workspaces."""

    def __init__(
        self,
        root_dir: Path | str | None = None,
        *,
        olist_database_path: Path | None = None,
    ) -> None:
        self.root_dir = Path(root_dir or DEFAULT_WORKSPACES_DIR).resolve()
        self._olist_database_path = Path(olist_database_path or DEFAULT_DATABASE_PATH).resolve()

    def _builtin_olist(self) -> Workspace | None:
        if not self._olist_database_path.is_file():
            return None
        return Workspace(
            workspace_id="olist",
            name="Olist E-Commerce (Frozen Benchmark)",
            database_path=self._olist_database_path,
            root_dir=self._olist_database_path.parent,
            mode="contracted",
            description="Built-in Olist 6-table benchmark workspace with frozen V0 metric contracts.",
            builtin=True,
            cache_dir=self.root_dir,
        )

    def _load_meta(self, ws_dir: Path) -> Workspace:
        meta = json.loads((ws_dir / "workspace.json").read_text(encoding="utf-8"))
        return Workspace(
            workspace_id=meta["workspace_id"],
            name=meta.get("name", meta["workspace_id"]),
            database_path=Path(meta["database_path"]).resolve(),
            root_dir=ws_dir.resolve(),
            mode=meta.get("mode", "open"),
            description=meta.get("description", ""),
            builtin=False,
            created_at=meta.get("created_at", ""),
        )

    def list_workspaces(self) -> list[Workspace]:
        items: list[Workspace] = []
        olist = self._builtin_olist()
        if olist is not None:
            items.append(olist)
        if self.root_dir.is_dir():
            for child in sorted(self.root_dir.iterdir()):
                if child.is_dir() and (child / "workspace.json").is_file():
                    items.append(self._load_meta(child))
        return items

    def get(self, workspace_id: str) -> Workspace:
        if workspace_id == "olist":
            olist = self._builtin_olist()
            if olist is None:
                raise FileNotFoundError(f"Built-in Olist database not found: {self._olist_database_path}")
            return olist
        ws_dir = (self.root_dir / workspace_id).resolve()
        if ws_dir.parent != self.root_dir or not (ws_dir / "workspace.json").is_file():
            raise KeyError(f"Workspace not found: {workspace_id!r}")
        return self._load_meta(ws_dir)

    def create_from_files(
        self,
        workspace_id: str,
        files: Iterable[Path | str],
        *,
        name: str | None = None,
        description: str = "",
        mode: str = "open",
        copy_raw: bool = True,
        overwrite: bool = False,
    ) -> tuple[Workspace, dict[str, Any]]:
        clean_id = sanitize_identifier(workspace_id, fallback="workspace")
        if clean_id == "olist":
            raise ValueError("Workspace ID 'olist' is reserved for the built-in benchmark")
        if mode not in {"open", "contracted"}:
            raise ValueError("mode must be 'open' or 'contracted'")

        ws_dir = (self.root_dir / clean_id).resolve()
        if ws_dir.exists():
            if not overwrite:
                raise FileExistsError(f"Workspace {clean_id!r} already exists")
            shutil.rmtree(ws_dir)
        ws_dir.mkdir(parents=True, exist_ok=True)

        db_path = ws_dir / "data.duckdb"
        raw_dir = (ws_dir / "raw") if copy_raw else None
        ingestion = ingest_files_to_duckdb(files, db_path, copy_raw_dir=raw_dir, overwrite=True)

        created_at = datetime.now(timezone.utc).isoformat()
        ws = Workspace(
            workspace_id=clean_id,
            name=name or clean_id,
            database_path=db_path.resolve(),
            root_dir=ws_dir,
            mode=mode,
            description=description,
            builtin=False,
            created_at=created_at,
        )
        meta = {
            **asdict(ws),
            "database_path": str(ws.database_path),
            "root_dir": str(ws.root_dir),
            "cache_dir": str(ws.cache_dir) if ws.cache_dir is not None else None,
            "ingestion": ingestion,
        }
        meta_path = ws_dir / "workspace.json"
        with file_lock(meta_path):
            atomic_write_json(meta_path, meta, indent=2)
        profile = ws.load_profile(refresh=True)
        return ws, {"ingestion": ingestion, "profile": profile}

    def delete(self, workspace_id: str) -> None:
        if workspace_id == "olist":
            raise ValueError("Cannot delete built-in Olist workspace")
        ws = self.get(workspace_id)
        shutil.rmtree(ws.root_dir)
