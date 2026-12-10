"""Package the immutable inputs needed on OpenPAI, with per-file and archive hashes."""

import tarfile
from shutil import copyfile

from veriagent.data_agent.db import DEFAULT_DATABASE_PATH, PROJECT_DIR
from veriagent.evaluation.extended_catalog import _sha256_file
from veriagent.post_training.pipeline_v2 import CAT, CONFIG, DATA, FROZEN, HANDOFF, OLD_BASE, PT, TEACHER, check_inputs


def build():
    check_inputs()
    root = PROJECT_DIR
    HANDOFF.mkdir(parents=True, exist_ok=True)
    copyfile(root / "post_training/openpai_v2.md", HANDOFF / "RUN.md")
    copyfile(CONFIG / "runtime_a100_v2.txt", HANDOFF / "runtime-constraints.txt")
    files = {root / s for s in ("__init__.py", "schemas.py", "requirements.txt", "scripts/__init__.py",
                                "scripts/data_agent/__init__.py", "configs/benchmark_models.yaml",
                                "knowledge/metric_definitions.md", "knowledge/metric_knowledge.json")}
    # These modules are imported when benchmark_runner and its optional backends are loaded.
    for module in ("data_agent", "evaluation", "mcp_server", "retrieval", "tools", "post_training"):
        files.update((root / module).rglob("*.py"))
    files.update(root / "scripts/data_agent" / s for s in ("serve_vllm.sh", "benchmark_runner.py",
                 "regression_report.py", "run_post_training_v2.sh", "run_openpai_post_training_v2.sh"))
    files.update(CONFIG / s for s in ("dataset_info.json", "runtime_a100_v2.txt",
                                      "qwen3_8b_lora_sft_a100_v2.yaml", "qwen3_8b_lora_dpo_a100_v2.yaml"))
    files.update((root / "post_training/openpai_v2.md", root / "post_training/README.md"))
    for folder in (FROZEN, PT / "catalog_300", CAT, CAT / "increment"):
        files.update(folder / s for s in ("manifest.json", "tasks.jsonl", "references.json"))
    files.update((CAT / "validation.json", TEACHER, OLD_BASE, DEFAULT_DATABASE_PATH, PT / "teacher_v2/summary.json"))
    files.update(DATA / name for name in ("dataset_info.json", "sft_train.json", "sft_filter_stats.json", "sft_lengths.json"))
    files.update(HANDOFF / name for name in ("RUN.md", "dry_run_600.json", "runtime-constraints.txt"))
    manifest = HANDOFF / "payload.sha256"
    paths = sorted(p.relative_to(root) for p in files)
    manifest.write_text("".join(f"{_sha256_file(root / p)}  {p.as_posix()}\n" for p in paths))
    archive = HANDOFF / "veriagent-v2.tar.gz"
    tmp = archive.with_suffix(".tmp")
    with tarfile.open(tmp, "w:gz", compresslevel=6) as tar:
        for p in [*paths, manifest.relative_to(root)]:
            tar.add(root / p, arcname="veriagent/" + p.as_posix(), recursive=False)
    tmp.replace(archive)
    (HANDOFF / "SHA256SUMS").write_text(f"{_sha256_file(archive)}  {archive.name}\n")
    print(f"{len(paths)} payload files, {archive.stat().st_size} bytes")


if __name__ == "__main__":
    build()
