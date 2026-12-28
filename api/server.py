"""FastAPI + SSE server exposing VeriAgent Workspaces, Profiling, Metrics, and Verifiable Analysis."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import hmac
import json
import os
import queue
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..core.contracts import BadCaseRecord, TaskContract
from ..core.ids import new_bad_case_id, new_eval_id, new_run_id, new_task_id, new_trace_id
from ..core.sql_sandbox import execute_readonly_query
from ..core.storage import atomic_write_json, atomic_write_text, file_lock
from ..data_agent.conversation import ConversationEngine, ConversationStore, detect_ambiguities
from ..data_agent.db import ALLOWED_TABLES, PROJECT_DIR, validate_table_name
from ..data_agent.diagnostics import DiagnosticWorkflow, PeriodSpec
from ..data_agent.llm.client import LLMClient, LLMConfig
from ..data_agent.runtime.engine import AgentRuntime
from ..data_agent.trace.events import json_safe
from ..data_agent.workspace import (
    SUPPORTED_EXTENSIONS,
    Workspace,
    WorkspaceManager,
    draft_metric_contracts,
    sanitize_identifier,
)
from ..governance.ast_diff_rca import diff_sql_ast
from ..governance.bad_case_store import BadCaseStore, ResolutionStatus
from ..governance.fix_router import FixRouter
from ..governance.taxonomy import lookup_taxonomy


MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB per file for local research workbench
MAX_TOTAL_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB combined upload cap per request
UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MB streaming read chunks
DEFAULT_LOCAL_CORS_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:8088",
    "http://localhost:8088",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]
DEFAULT_LOCAL_CORS_REGEX = r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$"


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


class MetricDraftRequest(BaseModel):
    max_metrics: int = Field(default=8, ge=1, le=20)
    auto_save: bool = False


class ClarifyRequest(BaseModel):
    question: str = Field(..., min_length=1)


class DiagnoseRequest(BaseModel):
    question: str = Field(..., min_length=1)
    metric_id: str | None = None
    base_start: str | None = None
    base_end: str | None = None
    comp_start: str | None = None
    comp_end: str | None = None
    dimensions: list[str] | None = None
    max_dimensions: int = Field(default=3, ge=1, le=6)
    polish_narrative: bool = False


class FeedbackRequest(BaseModel):
    verdict: Literal["thumbs_up", "thumbs_down"]
    question: str = Field(..., min_length=1)
    conversation_id: str | None = None
    turn_id: str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    receipt_id: str | None = None
    decision: str | None = None
    sql: str | None = None
    answer_text: str | None = None
    issue_type: Literal[
        "wrong_metric_or_scope",
        "wrong_time_window",
        "wrong_sql_or_join",
        "missed_or_false_refusal",
        "ungrounded_narrative",
        "other",
    ] = "wrong_metric_or_scope"
    user_comment: str = ""
    expected_answer: str = ""
    expected_sql: str = ""


class BadCaseStatusUpdateRequest(BaseModel):
    resolution_status: ResolutionStatus
    linked_experiment_id: str | None = None


class AnalyzeRequest(BaseModel):
    question: str = Field(..., min_length=1)
    n_samples: int = Field(default=3, ge=1, le=7)
    threshold: int | None = Field(default=None, ge=1, le=7)
    refusal_threshold: int | None = Field(default=None, ge=1, le=7)
    temperature: float = Field(default=0.3, ge=0.0, le=1.5)
    compare_baseline: bool = False
    enable_verifier_repair: bool = True


class ConversationCreateRequest(BaseModel):
    title: str = "New Analysis"


class ConversationTurnRequest(BaseModel):
    question: str = Field(..., min_length=1)
    n_samples: int = Field(default=3, ge=1, le=7)
    threshold: int | None = Field(default=None, ge=1, le=7)
    refusal_threshold: int | None = Field(default=None, ge=1, le=7)
    temperature: float = Field(default=0.3, ge=0.0, le=1.5)
    referenced_turn_id: str | None = None
    client_turn_id: str | None = None
    enable_verifier_repair: bool = True
    check_ambiguity: bool = True
    selected_option_id: str | None = None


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
    with file_lock(path):
        items = _load_history(ws, manager)
        items.insert(0, record)
        items = items[:50]
        atomic_write_json(path, json_safe(items), indent=2)


def _bad_cases_path(ws: Workspace, manager: WorkspaceManager) -> Path:
    if ws.is_olist():
        return manager.root_dir / "_olist_bad_cases.jsonl"
    return ws.root_dir / "bad_cases.jsonl"


def _feedback_log_path(ws: Workspace, manager: WorkspaceManager) -> Path:
    if ws.is_olist():
        return manager.root_dir / "_olist_feedback.jsonl"
    return ws.root_dir / "feedback.jsonl"


def _append_feedback_log(ws: Workspace, manager: WorkspaceManager, record: dict[str, Any]) -> None:
    path = _feedback_log_path(ws, manager)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with file_lock(lock_path):
        existing = path.read_text(encoding="utf-8") if path.is_file() else ""
        line = json.dumps(json_safe(record), ensure_ascii=False) + "\n"
        atomic_write_text(path, existing + line)


def _load_feedback_stats(ws: Workspace, manager: WorkspaceManager) -> dict[str, Any]:
    path = _feedback_log_path(ws, manager)
    if not path.is_file():
        return {"total": 0, "thumbs_up": 0, "thumbs_down": 0, "satisfaction_rate": None}
    thumbs_up = 0
    thumbs_down = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("verdict") == "thumbs_up":
            thumbs_up += 1
        elif row.get("verdict") == "thumbs_down":
            thumbs_down += 1
    total = thumbs_up + thumbs_down
    return {
        "total": total,
        "thumbs_up": thumbs_up,
        "thumbs_down": thumbs_down,
        "satisfaction_rate": round(thumbs_up / total, 4) if total else None,
    }


def _map_feedback_issue_to_subtype(req: FeedbackRequest) -> str:
    comment_low = (req.user_comment or "").lower()
    if req.issue_type == "wrong_time_window":
        return "time_boundary_mismatch"
    if req.issue_type == "wrong_sql_or_join":
        if any(tok in comment_low for tok in ("fanout", "fan-out", "放大", "重复", "多对多", "膨胀")):
            return "join_fanout"
        return "grain_aggregation_error"
    if req.issue_type == "missed_or_false_refusal":
        return "over_refusal" if req.decision == "STOP_WITH_DATA_GAP" else "missed_refusal"
    if req.issue_type == "ungrounded_narrative":
        return "answer_alias_or_value_mismatch"
    if req.issue_type == "wrong_metric_or_scope":
        if any(tok in comment_low for tok in ("状态", "delivered", "paid", "canceled", "void", "status")):
            return "missing_status_filter"
        return "filter_predicate_mismatch" if req.sql else "wrong_metric_selection"
    return "filter_predicate_mismatch"


def _format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(json_safe(data), ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


async def _sse_stream_generator(
    request: Request,
    event_queue: queue.Queue[tuple[str, dict[str, Any]] | None],
    *,
    poll_timeout: float = 1.0,
):
    """Yield SSE events while polling client disconnect every `poll_timeout` seconds."""
    loop = asyncio.get_running_loop()

    def _next_item() -> tuple[bool, tuple[str, dict[str, Any]] | None]:
        try:
            return True, event_queue.get(timeout=poll_timeout)
        except queue.Empty:
            return False, None

    while True:
        if await request.is_disconnected():
            break
        has_item, item = await loop.run_in_executor(None, _next_item)
        if not has_item:
            continue
        if item is None:
            break
        ev_name, payload = item
        yield _format_sse(ev_name, payload)


def create_app(
    *,
    workspaces_dir: Path | str | None = None,
    olist_database_path: Path | None = None,
    llm_client_factory: Callable[[float], Any] | None = None,
    frontend_dist_dir: Path | None = None,
    cors_origins: list[str] | None = None,
    api_token: str | None = None,
    max_sse_workers: int = 8,
) -> FastAPI:
    manager = WorkspaceManager(root_dir=workspaces_dir, olist_database_path=olist_database_path)
    conv_store = ConversationStore(manager)
    conv_engine = ConversationEngine(manager, conv_store)
    runtime = AgentRuntime(workspace_manager=manager)
    client_factory = llm_client_factory or _default_client_factory
    sse_pool = ThreadPoolExecutor(max_workers=max(1, max_sse_workers), thread_name_prefix="veriagent-sse")

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            yield
        finally:
            sse_pool.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(
        title="VeriAgent Studio API",
        description="Verifiable Data Agent Workbench for Heterogeneous Data Sources",
        version="0.2.0",
        lifespan=_lifespan,
    )

    if cors_origins is not None:
        resolved_origins = [origin.strip() for origin in cors_origins if origin.strip()]
        origin_regex = None
    else:
        env_origins = os.environ.get("VERIAGENT_CORS_ORIGINS", "").strip()
        if env_origins:
            resolved_origins = [o.strip() for o in env_origins.split(",") if o.strip()]
            origin_regex = None
        else:
            resolved_origins = list(DEFAULT_LOCAL_CORS_ORIGINS)
            origin_regex = DEFAULT_LOCAL_CORS_REGEX

    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_origins,
        allow_origin_regex=origin_regex,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    )

    configured_token = (
        api_token if api_token is not None else os.environ.get("VERIAGENT_API_TOKEN", "")
    ).strip()
    if configured_token:
        @app.middleware("http")
        async def _verify_api_token(request: Request, call_next):
            if request.method != "OPTIONS" and request.url.path.startswith("/api/") and request.url.path != "/api/health":
                auth = request.headers.get("authorization", "")
                bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                supplied = bearer or request.headers.get("x-api-key", "").strip()
                if not supplied or not hmac.compare_digest(supplied, configured_token):
                    return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
            return await call_next(request)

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
            total_bytes = 0
            for idx, upload in enumerate(files, start=1):
                fname = Path(upload.filename or "data.csv").name
                if not fname or fname in {".", ".."}:
                    raise HTTPException(status_code=400, detail="Invalid upload filename")
                ext = Path(fname).suffix.lower()
                if ext not in SUPPORTED_EXTENSIONS:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Unsupported file {fname!r}. Supported: {sorted(SUPPORTED_EXTENSIONS)}",
                    )
                dest = Path(tmp_dir) / fname
                if dest.exists():
                    dest = Path(tmp_dir) / f"{Path(fname).stem}_{idx}{ext}"
                file_bytes = 0
                with dest.open("wb") as handle:
                    while True:
                        chunk = await upload.read(UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        file_bytes += len(chunk)
                        total_bytes += len(chunk)
                        if file_bytes > MAX_UPLOAD_BYTES:
                            raise HTTPException(
                                status_code=413,
                                detail=f"File {fname!r} exceeds 100MB limit",
                            )
                        if total_bytes > MAX_TOTAL_UPLOAD_BYTES:
                            raise HTTPException(
                                status_code=413,
                                detail="Combined upload exceeds 200MB limit",
                            )
                        handle.write(chunk)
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
        count_res = execute_readonly_query(
            ws.database_path,
            f"SELECT COUNT(*) FROM {quoted}",
            max_rows=1,
            timeout_seconds=5.0,
            validate=False,
        )
        total_rows = int(count_res["rows"][0][0])
        preview_res = execute_readonly_query(
            ws.database_path,
            f"SELECT * FROM {quoted} LIMIT {bounded}",
            max_rows=bounded,
            timeout_seconds=5.0,
            validate=False,
        )
        columns = preview_res["columns"]
        rows = preview_res["rows"]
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

    @app.post("/api/workspaces/{workspace_id}/metrics/draft")
    def draft_metrics(workspace_id: str, req: MetricDraftRequest | None = None) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        opts = req or MetricDraftRequest()
        report = draft_metric_contracts(ws, max_metrics=opts.max_metrics)
        saved_ids: list[str] = []
        if opts.auto_save:
            if ws.is_olist():
                raise HTTPException(status_code=400, detail="Cannot auto_save drafted metrics into read-only Olist workspace")
            store = ws.metric_store()
            for item in report["drafts"]:
                if item.get("verified"):
                    mid = item["metric_id"]
                    store.upsert_metric(
                        mid,
                        {
                            k: item[k]
                            for k in (
                                "metric_id",
                                "display_name",
                                "definition",
                                "grain",
                                "time_field",
                                "default_scope",
                                "required_tables",
                                "critical_rules",
                                "aliases",
                                "formula_hint",
                                "is_count",
                            )
                            if k in item
                        },
                    )
                    saved_ids.append(mid)
        report["saved_metric_ids"] = saved_ids
        return json_safe(report)

    @app.post("/api/workspaces/{workspace_id}/clarify")
    def clarify_question(workspace_id: str, req: ClarifyRequest) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        report = detect_ambiguities(req.question, ws)
        return json_safe({"workspace_id": ws.workspace_id, **report.to_dict()})

    @app.post("/api/workspaces/{workspace_id}/diagnose")
    def diagnose_metric(workspace_id: str, req: DiagnoseRequest) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        explicit_bounds = [req.base_start, req.base_end, req.comp_start, req.comp_end]
        base_p: PeriodSpec | None = None
        comp_p: PeriodSpec | None = None
        if any(explicit_bounds):
            if not all(explicit_bounds):
                raise HTTPException(
                    status_code=400,
                    detail="Provide all four bounds (base_start, base_end, comp_start, comp_end) or omit all to parse from question.",
                )
            try:
                assert req.base_start and req.base_end and req.comp_start and req.comp_end
                date.fromisoformat(req.base_start)
                date.fromisoformat(req.base_end)
                date.fromisoformat(req.comp_start)
                date.fromisoformat(req.comp_end)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Invalid ISO date format: {exc}") from exc
            base_p = PeriodSpec(label=f"{req.base_start}..{req.base_end}", start=req.base_start, end=req.base_end)
            comp_p = PeriodSpec(label=f"{req.comp_start}..{req.comp_end}", start=req.comp_start, end=req.comp_end)

        wf = DiagnosticWorkflow()
        llm_client = client_factory(0.0) if req.polish_narrative else None
        try:
            report = wf.run(
                ws,
                req.question,
                metric_id=req.metric_id,
                base_period=base_p,
                comp_period=comp_p,
                dimensions=req.dimensions,
                max_dimensions=req.max_dimensions,
                client=llm_client,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return json_safe(report.to_dict())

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

    # ------------------------------------------------------------------
    # Online User Feedback -> Plane 3 BadCaseStore Governance Loop
    # ------------------------------------------------------------------

    @app.post("/api/workspaces/{workspace_id}/feedback")
    def submit_feedback(workspace_id: str, req: FeedbackRequest) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        store = BadCaseStore(_bad_cases_path(ws, manager))
        feedback_id = new_task_id("fb")
        created_at = datetime.now(timezone.utc).isoformat()

        bad_case_dict: dict[str, Any] | None = None
        bad_case_id: str | None = None
        fix_plan_dict: dict[str, Any] | None = None

        if req.verdict == "thumbs_down":
            ast_report = None
            sub_type = _map_feedback_issue_to_subtype(req)
            direct_cause = (
                req.user_comment.strip()
                or f"Studio user reported `{req.issue_type}` on question: {req.question[:120]}"
            )
            upstream_trigger: str | None = f"studio_online_feedback:{req.issue_type}"

            if req.sql and req.expected_sql.strip():
                ast_report = diff_sql_ast(req.sql, req.expected_sql.strip())
                if ast_report.parsed_both:
                    sub_type = ast_report.primary_sub_type
                    direct_cause = (
                        f"{ast_report.direct_cause} (user note: {req.user_comment.strip()})"
                        if req.user_comment.strip()
                        else ast_report.direct_cause
                    )
                    upstream_trigger = ast_report.upstream_trigger or upstream_trigger

            tax = lookup_taxonomy(sub_type)
            task_ref = req.turn_id or new_task_id("studio_fb")
            fix_plan = FixRouter().route(
                failure_sub_type=tax.sub_type,
                origin_stage=tax.origin_stage,
                task_id=task_ref,
                category=tax.category,
                ast_diff=ast_report,
            )
            fix_plan_dict = fix_plan.to_dict()
            bad_case_id = new_bad_case_id()
            record = BadCaseRecord(
                bad_case_id=bad_case_id,
                task_id=task_ref,
                run_id=req.run_id or new_run_id("studio_fb"),
                trace_id=req.trace_id or new_trace_id(),
                eval_id=new_eval_id(),
                receipt_id=req.receipt_id,
                origin_stage=tax.origin_stage,
                detected_stage="studio_user_feedback",
                failure_category=tax.category,
                failure_sub_type=tax.sub_type,
                direct_cause=direct_cause,
                upstream_trigger=upstream_trigger,
                ast_diff=ast_report.to_dict() if ast_report is not None else None,
                evidence_refs=(
                    {
                        "source": "studio_user_feedback",
                        "feedback_id": feedback_id,
                        "workspace_id": ws.workspace_id,
                        "conversation_id": req.conversation_id,
                        "turn_id": req.turn_id,
                        "decision": req.decision,
                        "question": req.question,
                        "issue_type": req.issue_type,
                        "user_comment": req.user_comment.strip(),
                        "expected_answer": req.expected_answer.strip(),
                        "expected_sql": req.expected_sql.strip(),
                        "generated_sql": req.sql or "",
                        "answer_text": (req.answer_text or "")[:500],
                    },
                ),
                fix_target=fix_plan.fix_target,
                verification_plan=fix_plan.verification_plan,
                resolution_status="OPEN",
            )
            store.upsert(record)
            bad_case_dict = record.to_dict()

        _append_feedback_log(
            ws,
            manager,
            {
                "feedback_id": feedback_id,
                "created_at": created_at,
                "workspace_id": ws.workspace_id,
                "verdict": req.verdict,
                "conversation_id": req.conversation_id,
                "turn_id": req.turn_id,
                "receipt_id": req.receipt_id,
                "issue_type": req.issue_type if req.verdict == "thumbs_down" else None,
                "bad_case_id": bad_case_id,
            },
        )
        return json_safe(
            {
                "feedback_id": feedback_id,
                "workspace_id": ws.workspace_id,
                "verdict": req.verdict,
                "bad_case_id": bad_case_id,
                "bad_case": bad_case_dict,
                "fix_plan": fix_plan_dict,
                "feedback_stats": _load_feedback_stats(ws, manager),
                "store_summary": store.summary(),
            }
        )

    @app.get("/api/workspaces/{workspace_id}/bad-cases")
    def list_bad_cases(
        workspace_id: str,
        status: str | None = None,
        category: str | None = None,
        fix_target: str | None = None,
    ) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        store = BadCaseStore(_bad_cases_path(ws, manager))
        items = store.query(status=status, category=category, fix_target=fix_target)
        items.sort(key=lambda r: r.created_at, reverse=True)
        return json_safe(
            {
                "workspace_id": ws.workspace_id,
                "feedback_stats": _load_feedback_stats(ws, manager),
                "summary": store.summary(),
                "items": [r.to_dict() for r in items],
            }
        )

    @app.patch("/api/workspaces/{workspace_id}/bad-cases/{bad_case_id}")
    def update_bad_case_status(
        workspace_id: str,
        bad_case_id: str,
        req: BadCaseStatusUpdateRequest,
    ) -> dict[str, Any]:
        ws = _get_workspace(workspace_id)
        store = BadCaseStore(_bad_cases_path(ws, manager))
        try:
            updated = store.update_status(
                bad_case_id,
                req.resolution_status,
                linked_experiment_id=req.linked_experiment_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return json_safe({"bad_case": updated.to_dict(), "summary": store.summary()})

    def _run_analysis(
        ws: Workspace,
        req: AnalyzeRequest,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        temp = 0.0 if req.n_samples == 1 else req.temperature
        client = client_factory(temp)
        contract = TaskContract(
            task_id=new_task_id("studio"),
            workspace_id=ws.workspace_id,
            question=req.question,
            execution_mode="voting_harness",
            profile="generic",
            n_samples=req.n_samples,
            vote_threshold=req.threshold,
        )
        effective_refusal_threshold = (
            req.refusal_threshold
            if req.refusal_threshold is not None
            else (req.n_samples // 2 + 1 if req.n_samples >= 3 else None)
        )
        outcome = runtime.execute(
            contract,
            client,
            workspace=ws,
            on_event=on_event,
            enable_verifier_repair=req.enable_verifier_repair,
            refusal_threshold=effective_refusal_threshold,
            write_trace=True,
        )
        result = outcome.raw_output
        if req.compare_baseline and req.n_samples > 1:
            if on_event:
                on_event({"type": "baseline_start"})
            baseline_client = client_factory(0.0)
            base_contract = TaskContract(
                task_id=new_task_id("studio_base"),
                workspace_id=ws.workspace_id,
                question=req.question,
                execution_mode="voting_harness",
                profile="generic",
                n_samples=1,
                vote_threshold=1,
            )
            baseline = runtime.execute(
                base_contract,
                baseline_client,
                workspace=ws,
                enable_l2_repair=True,
                write_trace=False,
            ).raw_output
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
    async def analyze_stream(workspace_id: str, req: AnalyzeRequest, request: Request) -> StreamingResponse:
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

        sse_pool.submit(worker)

        return StreamingResponse(
            _sse_stream_generator(request, event_queue),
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
        request: Request,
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
                    refusal_threshold=req.refusal_threshold,
                    temperature=req.temperature,
                    referenced_turn_id=req.referenced_turn_id,
                    client_turn_id=req.client_turn_id,
                    enable_verifier_repair=req.enable_verifier_repair,
                    enable_ambiguity_check=req.check_ambiguity,
                    selected_option_id=req.selected_option_id,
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

        sse_pool.submit(worker)

        return StreamingResponse(
            _sse_stream_generator(request, event_queue),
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
