"""FastAPI + SSE server exposing VeriAgent Workspaces, Profiling, Metrics, and Verifiable Analysis."""

from __future__ import annotations

import asyncio
import json
import queue
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..data_agent.conversation import ConversationEngine, ConversationStore
from ..data_agent.db import ALLOWED_TABLES, PROJECT_DIR, read_only_connection, validate_table_name
from ..data_agent.harness.generic_runtime import analyze_question
from ..data_agent.llm.client import LLMClient, LLMConfig
from ..data_agent.trace.events import json_safe
from ..data_agent.workspace import SUPPORTED_EXTENSIONS, Workspace, WorkspaceManager, sanitize_identifier


MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB per file for local research workbench


class MetricUpsertRequest(BaseModel):
    metric_id: str = Field(..., min_length=1)
    display_name: str = ""
    definition: str = ""
    grain: str = ""
    time_field: str | None = None
    default_scope: str = ""
    required_tables: list[str] = Field(default_factory=list)
    critical_rules: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    formula_hint: str = ""
    is_count: bool = False


class AnalyzeRequest(BaseModel):
    question: str = Field(..., min_length=1)
    n_samples: int = Field(default=3, ge=1, le=7)
    threshold: int | None = Field(default=None, ge=1, le=7)
    temperature: float = Field(default=0.3, ge=0.0, le=1.5)
    compare_baseline: bool = False


class ConversationCreateRequest(BaseModel):
    title: str = "New Analysis"


class ConversationTurnRequest(BaseModel):
    question: str = Field(..., min_length=1)
    n_samples: int = Field(default=3, ge=1, le=7)
    threshold: int | None = Field(default=None, ge=1, le=7)
    temperature: float = Field(default=0.3, ge=0.0, le=1.5)
    referenced_turn_id: str | None = None
    client_turn_id: str | None = None


def _default_client_factory(temperature: float) -> LLMClient:
    config = LLMConfig.from_env(temperature=temperature)
    return LLMClient(config)


def _history_path(ws: Workspace, manager: WorkspaceManager) -> Path:
    if ws.is_olist():
        return manager.root_dir / "_olist_history.json"
    return ws.root_dir / "history.json"


def _load_history(ws: Workspace, manager: WorkspaceManager) -> list[dict[str, Any]]:
    path = _history_path(ws, manager)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _append_history(ws: Workspace, manager: WorkspaceManager, record: dict[str, Any]) -> None:
    path = _history_path(ws, manager)
    path.parent.mkdir(parents=True, exist_ok=True)
    items = _load_history(ws, manager)
    items.insert(0, record)
    items = items[:50]
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(json_safe(items), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(json_safe(data), ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def create_app(
    *,
    workspaces_dir: Path | str | None = None,
    olist_database_path: Path | None = None,
    llm_client_factory: Callable[[float], Any] | None = None,
    frontend_dist_dir: Path | None = None,
) -> FastAPI:
    manager = WorkspaceManager(root_dir=workspaces_dir, olist_database_path=olist_database_path)
    conv_store = ConversationStore(manager)
    conv_engine = ConversationEngine(manager, conv_store)
    client_factory = llm_client_factory or _default_client_factory

    app = FastAPI(
        title="VeriAgent Studio API",
        description="Verifiable Data Agent Workbench for Heterogeneous Data Sources",
        version="0.2.0",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _get_workspace(workspace_id: str) -> Workspace:
        try:
            return manager.get(workspace_id)
        except (KeyError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        llm_ok = False
        model_name = None
        try:
            cfg = LLMConfig.from_env()
            llm_ok = True
            model_name = cfg.model
        except Exception:
            llm_ok = False
        return {
            "status": "ok",
            "llm_configured": llm_ok,
            "model": model_name,
            "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        }

    @app.get("/api/workspaces")
    def list_workspaces() -> dict[str, Any]:
        items = []
        for ws in manager.list_workspaces():
            summary = ws.to_summary()
            try:
                profile = ws.load_profile()
                summary["table_count"] = len(profile.get("tables", []))
                summary["tables"] = [t["table"] for t in profile.get("tables", [])]
                summary["relationship_count"] = len(profile.get("relationships", []))
            except Exception:
                summary["table_count"] = 0
                summary["tables"] = []
                summary["relationship_count"] = 0
            items.append(summary)
        return {"workspaces": items}

    @app.post("/api/workspaces/upload")
    async def upload_workspace(
        files: list[UploadFile] = File(...),
        workspace_id: str = Form(""),
        name: str = Form(""),
        description: str = Form(""),
        overwrite: bool = Form(False),
    ) -> dict[str, Any]:
        if not files:
            raise HTTPException(status_code=400, detail="At least one file is required")

        derived_id = workspace_id.strip() or sanitize_identifier(
            Path(files[0].filename or "dataset").stem, fallback="dataset"
        )
        with tempfile.TemporaryDirectory(prefix="veriagent_upload_") as tmp_dir:
            saved_paths: list[Path] = []
            for upload in files:
                fname = Path(upload.filename or "data.csv").name
                ext = Path(fname).suffix.lower()
                if ext not in SUPPORTED_EXTENSIONS:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unsupported file {fname!r}. Supported: {sorted(SUPPORTED_EXTENSIONS)}",
                    )
                content = await upload.read()
                if len(content) > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=f"File {fname!r} exceeds 100MB limit")
                dest = Path(tmp_dir) / fname
                dest.write_bytes(content)
                saved_paths.append(dest)

            try:
                ws, info = manager.create_from_files(
                    derived_id,
                    saved_paths,
                    name=name.strip() or derived_id,
                    description=description.strip(),
                    overwrite=overwrite,
                )
            except FileExistsError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {"workspace": ws.to_summary(), **info}

    @app.delete("/api/workspaces/{workspace_id}")
    def delete_workspace(workspace_id: str) -> dict[str, Any]:
        try:
            manager.delete(workspace_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (KeyError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"deleted": workspace_id}

    @app.get("/api/workspaces/{workspace_id}/profile")
    def get_profile(workspace_id: str, refresh: bool = False) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        return {"workspace": ws.to_summary(), "profile": ws.load_profile(refresh=refresh)}

    @app.get("/api/workspaces/{workspace_id}/tables/{table_name}/preview")
    def preview_table(workspace_id: str, table_name: str, limit: int = 25) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        bounded = max(1, min(limit, 200))
        allowed = ALLOWED_TABLES if ws.is_olist() else None
        try:
            clean_table = validate_table_name(table_name, allowed_tables=allowed, database_path=ws.database_path)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        quoted = '"' + clean_table.replace('"', '""') + '"'
        with read_only_connection(ws.database_path) as con:
            total_rows = int(con.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
            cur = con.execute(f"SELECT * FROM {quoted} LIMIT {bounded}")
            columns = [d[0] for d in cur.description]
            rows = cur.fetchall()
        return json_safe(
            {
                "table": clean_table,
                "columns": columns,
                "rows": [list(r) for r in rows],
                "total_rows": total_rows,
                "returned_rows": len(rows),
            }
        )

    @app.get("/api/workspaces/{workspace_id}/metrics")
    def list_metrics(workspace_id: str) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        return {
            "workspace_id": ws.workspace_id,
            "readonly": ws.is_olist(),
            "metrics": ws.metric_store().list_metrics(),
        }

    @app.post("/api/workspaces/{workspace_id}/metrics")
    def upsert_metric(workspace_id: str, req: MetricUpsertRequest) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        try:
            entry = ws.metric_store().upsert_metric(req.metric_id, req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"metric": entry}

    @app.delete("/api/workspaces/{workspace_id}/metrics/{metric_id}")
    def delete_metric(workspace_id: str, metric_id: str) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        try:
            existed = ws.metric_store().delete_metric(metric_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not existed:
            raise HTTPException(status_code=404, detail=f"Metric {metric_id!r} not found")
        return {"deleted": metric_id}

    @app.get("/api/workspaces/{workspace_id}/history")
    def get_history(workspace_id: str) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        return {"workspace_id": ws.workspace_id, "history": _load_history(ws, manager)}

    def _run_analysis(
        ws: Workspace,
        req: AnalyzeRequest,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        temp = 0.0 if req.n_samples == 1 else req.temperature
        client = client_factory(temp)
        result = analyze_question(
            ws,
            client,
            req.question,
            n_samples=req.n_samples,
            threshold=req.threshold,
            on_event=on_event,
        )
        if req.compare_baseline and req.n_samples > 1:
            if on_event:
                on_event({"type": "baseline_start"})
            baseline_client = client_factory(0.0)
            baseline = analyze_question(ws, baseline_client, req.question, n_samples=1, threshold=1)
            result["baseline_comparison"] = {
                "decision": baseline["delivery"]["decision"],
                "answer": baseline["answer"],
                "sql": baseline["receipt"]["reproduce"]["sql"],
                "receipt": baseline["receipt"],
            }
            if on_event:
                on_event({"type": "baseline_done", "decision": baseline["delivery"]["decision"]})

        elapsed_ms = round((time.monotonic() - started) * 1000, 1)
        result["elapsed_ms"] = elapsed_ms
        result["created_at"] = datetime.now(timezone.utc).isoformat()
        _append_history(
            ws,
            manager,
            {
                "created_at": result["created_at"],
                "question": req.question,
                "n_samples": req.n_samples,
                "decision": result["delivery"]["decision"],
                "votes": result["route"]["votes"],
                "total": result["route"]["total"],
                "elapsed_ms": elapsed_ms,
                "answer_text": (result["answer"] or {}).get("answer", ""),
                "result": result,
            },
        )
        return json_safe(result)

    @app.post("/api/workspaces/{workspace_id}/analyze")
    def analyze_sync(workspace_id: str, req: AnalyzeRequest) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        try:
            return _run_analysis(ws, req)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/workspaces/{workspace_id}/analyze/stream")
    async def analyze_stream(workspace_id: str, req: AnalyzeRequest) -> StreamingResponse:
        ws = _get_workspace(workspace_id)
        event_queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()

        def worker() -> None:
            try:
                output = _run_analysis(
                    ws,
                    req,
                    on_event=lambda ev: event_queue.put(("progress", ev)),
                )
                event_queue.put(("result", output))
            except Exception as exc:
                event_queue.put(("error", {"message": str(exc)}))
            finally:
                event_queue.put(None)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        async def generator():
            loop = asyncio.get_running_loop()
            while True:
                item = await loop.run_in_executor(None, event_queue.get)
                if item is None:
                    break
                ev_name, payload = item
                yield _format_sse(ev_name, payload)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ------------------------------------------------------------------
    # Multi-turn Conversation endpoints (workspace-isolated, persistent)
    # ------------------------------------------------------------------

    @app.post("/api/workspaces/{workspace_id}/conversations")
    def create_conversation(workspace_id: str, req: ConversationCreateRequest | None = None) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        title = (req.title if req else "New Analysis").strip() or "New Analysis"
        state = conv_store.create(ws, title=title)
        return json_safe({"conversation": state.to_dict()})

    @app.get("/api/workspaces/{workspace_id}/conversations")
    def list_conversations(workspace_id: str) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        return json_safe({"workspace_id": ws.workspace_id, "conversations": conv_store.list(ws)})

    @app.get("/api/workspaces/{workspace_id}/conversations/{conversation_id}")
    def get_conversation(workspace_id: str, conversation_id: str) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        try:
            state = conv_store.get(ws, conversation_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return json_safe({"conversation": state.to_dict()})

    @app.delete("/api/workspaces/{workspace_id}/conversations/{conversation_id}")
    def delete_conversation(workspace_id: str, conversation_id: str) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        try:
            conv_store.delete(ws, conversation_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"deleted": conversation_id}

    @app.post("/api/workspaces/{workspace_id}/conversations/{conversation_id}/turns/stream")
    async def stream_conversation_turn(
        workspace_id: str,
        conversation_id: str,
        req: ConversationTurnRequest,
    ) -> StreamingResponse:
        ws = _get_workspace(workspace_id)
        # Validate conversation exists in this workspace before starting SSE stream.
        try:
            conv_store.get(ws, conversation_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        event_queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()

        def worker() -> None:
            try:
                turn = conv_engine.submit_turn(
                    ws,
                    conversation_id,
                    req.question,
                    client_factory,
                    n_samples=req.n_samples,
                    threshold=req.threshold,
                    temperature=req.temperature,
                    referenced_turn_id=req.referenced_turn_id,
                    client_turn_id=req.client_turn_id,
                    on_event=lambda ev: event_queue.put(("progress", ev)),
                )
                updated_state = conv_store.get(ws, conversation_id)
                event_queue.put(
                    (
                        "result",
                        {
                            "turn": turn.to_dict(),
                            "conversation": updated_state.to_dict(),
                        },
                    )
                )
            except Exception as exc:
                event_queue.put(("error", {"message": str(exc)}))
            finally:
                event_queue.put(None)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        async def generator():
            loop = asyncio.get_running_loop()
            while True:
                item = await loop.run_in_executor(None, event_queue.get)
                if item is None:
                    break
                ev_name, payload = item
                yield _format_sse(ev_name, payload)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # Optionally serve built frontend static bundle if present.
    dist_dir = frontend_dist_dir or (PROJECT_DIR / "frontend" / "dist")
    if dist_dir.is_dir():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(
                dist_dir / "index.html",
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )

    return app
