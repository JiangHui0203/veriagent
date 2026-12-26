"""Start the VeriAgent MCP server using stdio (Olist V0 or any Workspace)."""

from __future__ import annotations

import argparse
from pathlib import Path

from ..data_agent.workspace import WorkspaceManager
from .server import create_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, help="DuckDB file (defaults to the project Olist database)")
    parser.add_argument("--enable-rag", action="store_true", help="Expose local hybrid metric retrieval")
    parser.add_argument("--workspace-id", type=str, default=None, help="Expose tools scoped to a VeriAgent Workspace")
    parser.add_argument("--workspaces-dir", type=Path, default=None, help="Root directory for persisted Workspaces")
    args = parser.parse_args(argv)

    if args.workspace_id:
        manager = WorkspaceManager(root_dir=args.workspaces_dir, olist_database_path=args.database)
        ws = manager.get(args.workspace_id)
        create_server(enable_rag=args.enable_rag, workspace=ws).run(transport="stdio")
    else:
        create_server(args.database, enable_rag=args.enable_rag).run(transport="stdio")


if __name__ == "__main__":
    main()
