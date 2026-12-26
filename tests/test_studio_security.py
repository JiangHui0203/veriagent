"""Security and concurrency hardening tests for Studio API, ingestor, and conversation store."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
import pytest

from veriagent.api import server as api_server
from veriagent.api.server import _append_history, _load_history, create_app
from veriagent.data_agent.conversation.store import ConversationStore
from veriagent.data_agent.workspace import WorkspaceManager
from veriagent.data_agent.workspace.ingestor import _read_xlsx_sheets_stdlib


def test_cors_allows_localhost_and_blocks_arbitrary_origin(tmp_path: Path):
    app = create_app(workspaces_dir=tmp_path / "ws")
    client = TestClient(app)

    local_resp = client.options(
        "/api/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert local_resp.headers.get("access-control-allow-origin") == "http://localhost:5173"

    evil_resp = client.options(
        "/api/health",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in evil_resp.headers


def test_optional_api_token_protects_api_except_health(tmp_path: Path):
    app = create_app(workspaces_dir=tmp_path / "ws", api_token="secret-token-123")
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/workspaces").status_code == 401
    assert client.get("/api/workspaces", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/workspaces", headers={"Authorization": "Bearer secret-token-123"}).status_code == 200
    assert client.get("/api/workspaces", headers={"X-API-Key": "secret-token-123"}).status_code == 200


def test_streaming_upload_enforces_size_limit_and_deduplicates_basenames(tmp_path: Path, monkeypatch):
    app = create_app(workspaces_dir=tmp_path / "ws")
    client = TestClient(app)

    # Duplicate basenames in a single multi-file upload must not overwrite each other.
    csv_a = b"id,val\n1,10\n"
    csv_b = b"id,val\n2,20\n"
    resp = client.post(
        "/api/workspaces/upload",
        data={"workspace_id": "dup_ws"},
        files=[
            ("files", ("data.csv", csv_a, "text/csv")),
            ("files", ("data.csv", csv_b, "text/csv")),
        ],
    )
    assert resp.status_code == 200
    tables = [t["table"] for t in resp.json()["profile"]["tables"]]
    assert len(tables) == 2

    # Per-file size cap rejects oversized streaming uploads with 413.
    monkeypatch.setattr(api_server, "MAX_UPLOAD_BYTES", 32)
    oversized = client.post(
        "/api/workspaces/upload",
        data={"workspace_id": "big_ws"},
        files=[("files", ("big.csv", b"a,b\n" + b"1,2\n" * 20, "text/csv"))],
    )
    assert oversized.status_code == 413


def test_conversation_store_rejects_dot_and_traversal_ids(tmp_path: Path):
    manager = WorkspaceManager(root_dir=tmp_path / "ws")
    csv = tmp_path / "items.csv"
    csv.write_text("id,amount\n1,10\n", encoding="utf-8")
    ws, _ = manager.create_from_files("demo", [csv])
    store = ConversationStore(manager)

    for bad_id in (".", "..", "../escape", "a/b", "a\\b", "", "   "):
        with pytest.raises(ValueError, match="Invalid conversation_id"):
            store.get(ws, bad_id)


def test_xlsx_stdlib_reader_blocks_zip_bomb(tmp_path: Path, monkeypatch):
    from veriagent.data_agent.workspace import ingestor

    monkeypatch.setattr(ingestor, "MAX_XLSX_UNCOMPRESSED_BYTES", 1024)
    bomb = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", "<workbook/>")
        zf.writestr("xl/sharedStrings.xml", "<sst>" + ("A" * 5000) + "</sst>")

    with pytest.raises(ValueError, match="exceeds|exceeding"):
        _read_xlsx_sheets_stdlib(bomb)


def test_concurrent_history_appends_are_serialized_without_corruption(tmp_path: Path):
    manager = WorkspaceManager(root_dir=tmp_path / "ws")
    csv = tmp_path / "items.csv"
    csv.write_text("id,amount\n1,10\n", encoding="utf-8")
    ws, _ = manager.create_from_files("hist_ws", [csv])

    def write_one(i: int) -> None:
        _append_history(ws, manager, {"idx": i, "question": f"q{i}"})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write_one, range(25)))

    history = _load_history(ws, manager)
    assert len(history) == 25
    assert {item["idx"] for item in history} == set(range(25))
