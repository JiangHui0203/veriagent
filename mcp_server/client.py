"""Open an initialized MCP session for tool discovery and calls over stdio."""

import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@asynccontextmanager
async def connect_stdio(database_path: Path | None = None, *, enable_rag: bool = False) -> AsyncIterator[ClientSession]:
    """Launch the local server and yield its list_tools / call_tool session."""
    args = ["-m", "veriagent.mcp_server"]
    if enable_rag:
        args.append("--enable-rag")
    if database_path is not None:
        args.extend(["--database", str(Path(database_path).resolve())])
    server = StdioServerParameters(command=sys.executable, args=args, cwd=Path(__file__).resolve().parents[2])
    async with stdio_client(server) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            yield session
