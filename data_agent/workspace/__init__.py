"""Workspace abstraction for heterogeneous datasets in VeriAgent."""

from .ingestor import SUPPORTED_EXTENSIONS, ingest_files_to_duckdb, sanitize_identifier
from .manager import DEFAULT_WORKSPACES_DIR, Workspace, WorkspaceManager
from .metrics import WorkspaceMetricStore
from .profiler import profile_database

__all__ = [
    "DEFAULT_WORKSPACES_DIR",
    "SUPPORTED_EXTENSIONS",
    "Workspace",
    "WorkspaceManager",
    "WorkspaceMetricStore",
    "ingest_files_to_duckdb",
    "profile_database",
    "sanitize_identifier",
]
