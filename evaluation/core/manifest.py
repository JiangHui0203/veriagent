"""Unified catalog manifest integrity verification backed by Kernel L0 hashing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from ...core.hashing import file_sha256, text_sha256


def catalog_identity_sha256(identity: Any) -> str:
    """Compute frozen extended-catalog identity hash (preserves historical default JSON spacing)."""
    return text_sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False))


def verify_catalog_manifest(
    catalog_dir: Path,
    *,
    database: Optional[Path] = None,
    verify_db: bool = True,
) -> dict[str, Any]:
    """Verify frozen benchmark catalog manifest, tasks, references, and optional DB hashes."""
    catalog_dir = Path(catalog_dir)
    manifest = json.loads((catalog_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "VALIDATED":
        raise ValueError("Catalog has not been validated; re-run build_extended_catalog.")

    tasks_sha = file_sha256(catalog_dir / "tasks.jsonl")
    refs_sha = file_sha256(catalog_dir / "references.json")
    if tasks_sha != manifest["tasks_sha256"]:
        raise ValueError("tasks.jsonl has changed since catalog was frozen.")
    if refs_sha != manifest["references_sha256"]:
        raise ValueError("references.json has changed since catalog was frozen.")

    if "version" in manifest and "database_sha256" in manifest:
        expected_identity = {
            "version": manifest["version"],
            "database_sha256": manifest["database_sha256"],
            "tasks_sha256": tasks_sha,
            "references_sha256": refs_sha,
        }
        if manifest.get("catalog_id") != catalog_identity_sha256(expected_identity):
            raise ValueError("manifest.json catalog_id does not match catalog identity hashes.")

    if verify_db and database is not None:
        db_sha = file_sha256(Path(database))
        if db_sha != manifest["database_sha256"]:
            raise ValueError("Database has changed since catalog was frozen.")

    return manifest
