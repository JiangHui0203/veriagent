"""Open an initialized MCP session for tool discovery and calls over stdio."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
import sys
from typing import AsyncIterator

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@asynccontextmanager
async def connect_stdio(
    database_path: Path | None = None,
    *,
    enable_rag: bool = False,
    workspace_id: str | None = None,
    workspaces_dir: Path | None = None,
) -> AsyncIterator[ClientSession]:
    """Launch the local MCP server (Olist or workspace-scoped) and yield its session."""
    args = ["-m", "veriagent.mcp_server"]
    if enable_rag:
        args.append("--enable-rag")
    if database_path is not None:
        args.extend(["--database", str(Path(database_path).resolve())])
    if workspace_id is not None:
        args.extend(["--workspace-id", workspace_id])
    if workspaces_dir is not None:
        args.extend(["--workspaces-dir", str(Path(workspaces_dir).resolve())])
    server = StdioServerParameters(
        command=sys.executable,
        args=args,
        cwd=Path(__file__).resolve().parents[2],
    )
    async with stdio_client(server) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            yield session
