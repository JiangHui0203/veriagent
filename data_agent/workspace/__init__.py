"""Workspace abstraction for heterogeneous datasets in VeriAgent."""

from .ingestor import SUPPORTED_EXTENSIONS, ingest_files_to_duckdb, sanitize_identifier
from .manager import DEFAULT_WORKSPACES_DIR, Workspace, WorkspaceManager
from .metric_drafter import DraftedMetricContract, draft_metric_contracts
from .metrics import WorkspaceMetricStore
from .profiler import profile_database

__all__ = [
    "DEFAULT_WORKSPACES_DIR",
    "DraftedMetricContract",
    "SUPPORTED_EXTENSIONS",
    "Workspace",
    "WorkspaceManager",
    "WorkspaceMetricStore",
    "draft_metric_contracts",
    "ingest_files_to_duckdb",
    "profile_database",
    "sanitize_identifier",
]
