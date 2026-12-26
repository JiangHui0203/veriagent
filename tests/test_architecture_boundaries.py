"""Static architecture boundary tests enforcing acyclic Kernel -> Plane dependencies."""

from __future__ import annotations

import ast
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _imported_top_packages(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: set[str] = set()
    rel_parts = py_file.relative_to(REPO_ROOT).parts
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name.startswith("veriagent."):
                    found.add(name.split(".")[1])
                else:
                    found.add(name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                # Resolve relative import against repo root.
                base = list(rel_parts[:-1])
                up = node.level - 1
                if up <= len(base):
                    target_base = base[: len(base) - up]
                    if node.module:
                        target_base.extend(node.module.split("."))
                    if target_base:
                        found.add(target_base[0])
            elif node.module:
                if node.module.startswith("veriagent."):
                    found.add(node.module.split(".")[1])
                else:
                    found.add(node.module.split(".")[0])
    return found


def test_kernel_core_has_zero_upward_dependencies():
    forbidden = {
        "data_agent",
        "api",
        "evaluation",
        "governance",
        "llm_judge",
        "post_training",
        "mcp_server",
        "scripts",
    }
    core_dir = REPO_ROOT / "core"
    assert core_dir.is_dir()
    violations: list[str] = []
    for py_file in sorted(core_dir.rglob("*.py")):
        bad = _imported_top_packages(py_file) & forbidden
        if bad:
            violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {sorted(bad)}")
    assert not violations, "Kernel L0 boundary violation:\n" + "\n".join(violations)


def test_runtime_plane_does_not_import_post_training_or_api():
    forbidden = {"post_training", "governance", "api"}
    da_dir = REPO_ROOT / "data_agent"
    violations: list[str] = []
    for py_file in sorted(da_dir.rglob("*.py")):
        bad = _imported_top_packages(py_file) & forbidden
        if bad:
            violations.append(f"{py_file.relative_to(REPO_ROOT)} imports {sorted(bad)}")
    assert not violations, "Runtime plane boundary violation:\n" + "\n".join(violations)
