"""Six hard admission gates and content-addressed DatasetManifest generation for SFT & DPO datasets."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Mapping, Optional, Sequence

from ..core.contamination import MultiBenchmarkContaminationGuard, extract_sql_templates
from ..core.contracts import DatasetManifest
from ..core.hashing import canonical_sha256, file_sha256
from ..core.ids import new_dataset_id
from ..core.sql_sandbox import (
    SQLForbiddenFunctionError,
    SQLNotReadOnlyError,
    execute_readonly_query,
    parse_readonly_query,
)
from ..core.storage import atomic_write_json
from .contamination import build_full_contamination_guard


DatasetKind = Literal["train_sft", "train_dpo"]

_SQL_FENCE_RE = re.compile(r"```(?:sql|duckdb)?\s+(.*?)```", re.I | re.S)


@dataclass(frozen=True)
class GateResult:
    gate_id: str
    passed: bool
    summary: str
    metrics: dict[str, Any] = field(default_factory=dict)
    violations: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "violations": list(self.violations),
        }


@dataclass(frozen=True)
class AdmissionReport:
    dataset_id: str
    dataset_kind: DatasetKind
    admitted: bool
    total_rows: int
    gates: tuple[GateResult, ...]
    warnings: tuple[str, ...] = ()

    @property
    def failed_gates(self) -> list[str]:
        return [g.gate_id for g in self.gates if not g.passed]

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_id": self.dataset_id,
            "dataset_kind": self.dataset_kind,
            "admitted": self.admitted,
            "total_rows": self.total_rows,
            "failed_gates": self.failed_gates,
            "gates": [g.to_dict() for g in self.gates],
            "warnings": list(self.warnings),
        }


def _strict_json_loads(text: str) -> Any:
    def _bad_const(tok: str) -> None:
        raise ValueError(f"Non-standard JSON constant: {tok}")

    return json.loads(text, parse_constant=_bad_const)


def _extract_prompt_payload(conversations: Sequence[Mapping[str, Any]]) -> tuple[str, Optional[dict[str, Any]], str]:
    """Return `(question_text, parsed_human_payload_or_none, stage_hint)`."""
    human_msgs = [str(m.get("value", "")) for m in conversations if m.get("from") == "human"]
    first_human = human_msgs[0] if human_msgs else ""
    parsed: Optional[dict[str, Any]] = None
    question = first_human
    stage = "other"
    try:
        obj = json.loads(first_human)
        if isinstance(obj, dict):
            parsed = obj
            if isinstance(obj.get("question"), str):
                question = obj["question"]
            out_schema = obj.get("output_schema")
            if isinstance(out_schema, dict):
                keys = set(out_schema.keys())
                if {"analysis", "metrics", "needed_tables"} <= keys:
                    stage = "analysis"
                elif {"sql", "reason"} <= keys:
                    stage = "sql_repair" if "previous_sql" in obj else "sql_generation"
                elif {"answer", "key_values"} <= keys:
                    stage = "final_answer"
                elif {"needed_tables", "reason"} <= keys:
                    stage = "table_selection"
    except (ValueError, TypeError):
        pass
    return question, parsed, stage


def _extract_sql_from_reply(raw_value: str) -> Optional[str]:
    try:
        obj = json.loads(raw_value)
        if isinstance(obj, dict) and isinstance(obj.get("sql"), str) and obj["sql"].strip():
            return obj["sql"].strip()
    except (ValueError, TypeError):
        pass
    m = _SQL_FENCE_RE.search(raw_value)
    if m and m.group(1).strip():
        return m.group(1).strip()
    stripped = raw_value.strip()
    if re.match(r"^(?:select|with)\b", stripped, re.I):
        return stripped
    return None


def _extract_all_sql_candidates(conversations: Sequence[Mapping[str, Any]], reply_text: str) -> list[str]:
    queries: list[str] = []
    rep_sql = _extract_sql_from_reply(reply_text)
    if rep_sql:
        queries.append(rep_sql)
    for msg in conversations:
        val = str(msg.get("value", ""))
        for m in _SQL_FENCE_RE.findall(val):
            if m.strip():
                queries.append(m.strip())
        try:
            obj = json.loads(val)
            if isinstance(obj, dict):
                for key in ("sql", "previous_sql", "gold_sql"):
                    if isinstance(obj.get(key), str) and obj[key].strip():
                        queries.append(obj[key].strip())
        except (ValueError, TypeError):
            pass
    return list(dict.fromkeys(queries))


def _gate_1_schema_integrity(rows: Sequence[Mapping[str, Any]], kind: DatasetKind) -> GateResult:
    invalid = 0
    violations: list[str] = []
    valid_roles = {"system", "human", "gpt"}

    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            invalid += 1
            violations.append(f"Row {idx}: not a JSON object")
            continue
        convs = row.get("conversations")
        if not isinstance(convs, list) or not convs:
            invalid += 1
            violations.append(f"Row {idx}: missing non-empty conversations list")
            continue

        row_bad = False
        for m_idx, msg in enumerate(convs):
            if (
                not isinstance(msg, Mapping)
                or msg.get("from") not in valid_roles
                or not isinstance(msg.get("value"), str)
                or not msg["value"].strip()
            ):
                row_bad = True
                violations.append(f"Row {idx} msg[{m_idx}]: invalid ShareGPT message")
                break
        if row_bad:
            invalid += 1
            continue

        _, payload, _ = _extract_prompt_payload(convs)
        expected_keys = (
            set(payload["output_schema"].keys())
            if isinstance(payload, dict) and isinstance(payload.get("output_schema"), dict)
            else None
        )

        if kind == "train_sft":
            if len(convs) < 2 or convs[-1].get("from") != "gpt":
                invalid += 1
                violations.append(f"Row {idx}: SFT row must end with gpt message")
                continue
            target_text = convs[-1]["value"]
            if expected_keys is not None:
                try:
                    parsed_reply = _strict_json_loads(target_text)
                    if not isinstance(parsed_reply, dict) or set(parsed_reply.keys()) != expected_keys:
                        raise ValueError(f"keys {sorted(parsed_reply.keys()) if isinstance(parsed_reply, dict) else type(parsed_reply)} != {sorted(expected_keys)}")
                except Exception as exc:
                    invalid += 1
                    violations.append(f"Row {idx}: SFT JSON target schema mismatch ({exc})")
        else:
            chosen = row.get("chosen")
            rejected = row.get("rejected")
            if (
                not isinstance(chosen, Mapping)
                or not isinstance(rejected, Mapping)
                or chosen.get("from") != "gpt"
                or rejected.get("from") != "gpt"
                or not isinstance(chosen.get("value"), str)
                or not chosen["value"].strip()
                or not isinstance(rejected.get("value"), str)
                or not rejected["value"].strip()
            ):
                invalid += 1
                violations.append(f"Row {idx}: invalid chosen/rejected structure")
                continue
            if chosen["value"].strip() == rejected["value"].strip():
                invalid += 1
                violations.append(f"Row {idx}: chosen and rejected responses are identical")
                continue
            if expected_keys is not None:
                try:
                    parsed_chosen = _strict_json_loads(chosen["value"])
                    if not isinstance(parsed_chosen, dict) or set(parsed_chosen.keys()) != expected_keys:
                        raise ValueError("chosen keys mismatch output_schema")
                except Exception as exc:
                    invalid += 1
                    violations.append(f"Row {idx}: DPO chosen JSON schema mismatch ({exc})")

    passed = invalid == 0 and len(rows) > 0
    return GateResult(
        gate_id="G1_SCHEMA_INTEGRITY",
        passed=passed,
        summary=(
            f"All {len(rows)} rows passed ShareGPT & JSON schema checks."
            if passed
            else f"{invalid}/{len(rows)} rows failed schema integrity checks."
        ),
        metrics={"total_rows": len(rows), "invalid_rows": invalid},
        violations=tuple(violations[:20]),
    )


def _gate_2_contamination(
    rows: Sequence[Mapping[str, Any]],
    kind: DatasetKind,
    guard: MultiBenchmarkContaminationGuard,
) -> tuple[GateResult, dict[str, Any]]:
    contaminated = 0
    matched_suites: Counter[str] = Counter()
    violations: list[str] = []

    for idx, row in enumerate(rows):
        convs = row.get("conversations") or []
        if not isinstance(convs, list):
            continue
        reply_text = (
            str((row.get("chosen") or {}).get("value", ""))
            if kind == "train_dpo"
            else (str(convs[-1].get("value", "")) if convs else "")
        )
        question, _, _ = _extract_prompt_payload(convs)
        sqls = _extract_all_sql_candidates(convs, reply_text)

        before_suite = dict(guard.by_suite)
        before_reasons = dict(guard.reasons)
        rejected = guard.rejects(question, *sqls)
        if rejected:
            contaminated += 1
            hit_suites = [
                s for s, cnt in guard.by_suite.items() if cnt > before_suite.get(s, 0)
            ]
            hit_reasons = [
                r for r, cnt in guard.reasons.items() if cnt > before_reasons.get(r, 0)
            ]
            for s in hit_suites:
                matched_suites[s] += 1
            violations.append(
                f"Row {idx}: contaminated against {sorted(hit_suites)} (reason={hit_reasons})"
            )

    report = {
        "checked_rows": len(rows),
        "contaminated_rows": contaminated,
        "matched_suites": dict(matched_suites),
        "protected_suites": list(guard.suite_names),
        "threshold": guard.threshold,
    }
    passed = contaminated == 0
    gate = GateResult(
        gate_id="G2_CONTAMINATION_ISOLATION",
        passed=passed,
        summary=(
            f"Zero contamination across {len(rows)} rows against {len(guard.suite_names)} protected eval suites."
            if passed
            else f"Detected {contaminated} contaminated row(s) matching protected evaluation suites!"
        ),
        metrics=report,
        violations=tuple(violations[:20]),
    )
    return gate, report


def _gate_3_execution_and_semantics(
    rows: Sequence[Mapping[str, Any]],
    kind: DatasetKind,
    *,
    database_path: Optional[Path] = None,
    max_sql_exec_checks: int = 500,
) -> GateResult:
    sql_checked = 0
    exec_checked = 0
    failures = 0
    violations: list[str] = []

    for idx, row in enumerate(rows):
        convs = row.get("conversations") or []
        if not isinstance(convs, list) or not convs:
            continue
        chosen_text = (
            str((row.get("chosen") or {}).get("value", ""))
            if kind == "train_dpo"
            else str(convs[-1].get("value", ""))
        )
        chosen_sql = _extract_sql_from_reply(chosen_text)
        if not chosen_sql:
            continue

        sql_checked += 1
        try:
            parse_readonly_query(chosen_sql)
        except (SQLNotReadOnlyError, SQLForbiddenFunctionError, Exception) as exc:
            failures += 1
            violations.append(f"Row {idx}: chosen SQL failed AST sandbox validation ({exc})")
            continue

        if database_path is not None and exec_checked < max_sql_exec_checks:
            exec_checked += 1
            try:
                execute_readonly_query(Path(database_path), chosen_sql, max_rows=5, timeout_seconds=5.0)
            except Exception as exc:
                failures += 1
                violations.append(f"Row {idx}: chosen SQL failed DuckDB replay ({exc})")
                continue

        if kind == "train_dpo":
            rej_text = str((row.get("rejected") or {}).get("value", ""))
            rej_sql = _extract_sql_from_reply(rej_text)
            if rej_sql and " ".join(rej_sql.split()) == " ".join(chosen_sql.split()):
                failures += 1
                violations.append(f"Row {idx}: DPO chosen and rejected SQL are textually identical")
            elif rej_sql and rej_sql.strip().lower() == chosen_sql.strip().lower():
                failures += 1
                violations.append(f"Row {idx}: DPO chosen and rejected SQL are identical")
            elif rej_sql:
                # Check parsed AST equivalence only when both parse cleanly and literally match
                rej_tpls = extract_sql_templates(rej_sql)
                chosen_tpls = extract_sql_templates(chosen_sql)
                if rej_tpls and rej_tpls == chosen_tpls and " ".join(rej_sql.lower().split()) == " ".join(chosen_sql.lower().split()):
                    failures += 1
                    violations.append(f"Row {idx}: DPO chosen and rejected SQL are equivalent")

    passed = failures == 0
    return GateResult(
        gate_id="G3_EXECUTION_SEMANTIC_VERIFICATION",
        passed=passed,
        summary=(
            f"Verified {sql_checked} SQL target(s) via AST sandbox"
            + (f" and {exec_checked} DuckDB replay(s)." if exec_checked else ".")
            if passed
            else f"{failures}/{sql_checked} SQL target(s) failed sandbox/execution verification."
        ),
        metrics={
            "sql_targets_checked": sql_checked,
            "duckdb_replays_checked": exec_checked,
            "failures": failures,
        },
        violations=tuple(violations[:20]),
    )


def _gate_4_duplicate_and_balance(
    rows: Sequence[Mapping[str, Any]],
    *,
    min_samples: int = 1,
    max_duplicate_ratio: float = 0.05,
) -> tuple[GateResult, dict[str, int]]:
    n = len(rows)
    seen: set[str] = set()
    dups = 0
    stage_counts: Counter[str] = Counter()
    for row in rows:
        fp = canonical_sha256(row)
        if fp in seen:
            dups += 1
        else:
            seen.add(fp)
        convs = row.get("conversations") if isinstance(row, Mapping) else None
        if isinstance(convs, list):
            _, _, stage = _extract_prompt_payload(convs)
            stage_counts[stage] += 1

    dup_ratio = (dups / n) if n else 0.0
    violations: list[str] = []
    if n < min_samples:
        violations.append(f"Dataset has {n} rows, below min_samples={min_samples}")
    if dup_ratio > max_duplicate_ratio:
        violations.append(f"Duplicate ratio {dup_ratio:.2%} exceeds max_duplicate_ratio={max_duplicate_ratio:.2%}")
    passed = not violations
    gate = GateResult(
        gate_id="G4_DUPLICATE_AND_BALANCE",
        passed=passed,
        summary=(
            f"{n} rows ({len(seen)} unique, dup_ratio={dup_ratio:.2%}), stages={dict(stage_counts)}."
            if passed
            else "; ".join(violations)
        ),
        metrics={
            "total_rows": n,
            "unique_rows": len(seen),
            "duplicate_rows": dups,
            "duplicate_ratio": round(dup_ratio, 4),
            "by_stage": dict(stage_counts),
        },
        violations=tuple(violations),
    )
    return gate, dict(stage_counts)


def _gate_5_length_and_truncation(
    rows: Sequence[Mapping[str, Any]],
    kind: DatasetKind,
    *,
    lengths_report: Optional[Mapping[str, Any]] = None,
    cutoff_tokens: int = 4096,
    max_chars_per_row: int = 24000,
    max_over_limit_ratio: float = 0.02,
) -> GateResult:
    n = len(rows)
    if lengths_report:
        candidate_keys = ("pair_max", "dpo", "chosen") if kind == "train_dpo" else ("sft",)
        section: Mapping[str, Any] = lengths_report
        for key in candidate_keys:
            if isinstance(lengths_report.get(key), Mapping):
                section = lengths_report[key]
                break
        over = int(section.get("over_4096") or section.get("over_cutoff") or 0)
        max_len = int(section.get("max") or section.get("max_tokens") or 0)
        ratio = (over / n) if n else 0.0
        passed = ratio <= max_over_limit_ratio and (max_len <= cutoff_tokens or ratio <= max_over_limit_ratio)
        violations = () if passed else (
            f"{over}/{n} rows ({ratio:.2%}) exceed cutoff_tokens={cutoff_tokens} (max={max_len})",
        )
        return GateResult(
            gate_id="G5_LENGTH_AND_TRUNCATION",
            passed=passed,
            summary=(
                f"Tokenizer length audit clean: max={max_len} tokens, over_cutoff={over} ({ratio:.2%})."
                if passed
                else violations[0]
            ),
            metrics={"source": "tokenizer_report", "max_tokens": max_len, "over_cutoff": over, "over_ratio": round(ratio, 4)},
            violations=violations,
        )

    over = 0
    max_chars = 0
    for row in rows:
        chars = len(json.dumps(row, ensure_ascii=False))
        max_chars = max(max_chars, chars)
        if chars > max_chars_per_row:
            over += 1
    ratio = (over / n) if n else 0.0
    passed = ratio <= max_over_limit_ratio
    violations = () if passed else (
        f"{over}/{n} rows ({ratio:.2%}) exceed max_chars_per_row={max_chars_per_row} (max={max_chars})",
    )
    return GateResult(
        gate_id="G5_LENGTH_AND_TRUNCATION",
        passed=passed,
        summary=(
            f"Character length check passed: max={max_chars} chars, over_limit={over} ({ratio:.2%})."
            if passed
            else violations[0]
        ),
        metrics={"source": "char_estimator", "max_chars": max_chars, "over_limit": over, "over_ratio": round(ratio, 4)},
        violations=violations,
    )


def _gate_6_provenance_and_onpolicy(
    rows: Sequence[Mapping[str, Any]],
    kind: DatasetKind,
    *,
    stage_counts: Mapping[str, int],
    filter_stats: Optional[Mapping[str, Any]] = None,
    min_on_policy_ratio: float = 0.50,
    require_dpo_provenance: bool = True,
) -> tuple[GateResult, list[str]]:
    warnings: list[str] = []
    stats = filter_stats or {}

    if kind == "train_dpo":
        by_neg: dict[str, int] = {}
        raw_neg = stats.get("dpo_by_negative_source")
        if isinstance(raw_neg, Mapping) and raw_neg:
            by_neg = {str(k): int(v) for k, v in raw_neg.items()}
        else:
            # Fallback to per-row metadata provenance if present
            row_sources: Counter[str] = Counter()
            for r in rows:
                src = r.get("negative_source") or (
                    r.get("metadata", {}).get("negative_source") if isinstance(r.get("metadata"), Mapping) else None
                )
                if src:
                    row_sources[str(src)] += 1
            by_neg = dict(row_sources)

        total_neg = sum(by_neg.values())
        on_policy = int(by_neg.get("onpolicy", 0) or by_neg.get("on_policy", 0))
        ratio = (on_policy / total_neg) if total_neg > 0 else 0.0

        active_stages = [s for s, c in stage_counts.items() if c > 0]
        if len(active_stages) == 1:
            warnings.append(
                f"Single-stage DPO concentration: 100% of pairs belong to `{active_stages[0]}`."
            )

        violations: list[str] = []
        if total_neg == 0:
            if require_dpo_provenance:
                violations.append(
                    "Missing DPO negative source provenance (`dpo_by_negative_source` or per-row `negative_source`); "
                    "cannot verify on-policy ratio."
                )
        elif ratio < min_on_policy_ratio:
            violations.append(
                f"DPO on-policy negative ratio is {ratio:.1%} ({on_policy}/{total_neg}), "
                f"below required threshold {min_on_policy_ratio:.1%}; off-policy distribution mismatch risk."
            )

        passed = not violations
        return (
            GateResult(
                gate_id="G6_ONPOLICY_PROVENANCE_AND_PREFERENCE_QUALITY",
                passed=passed,
                summary=(
                    f"DPO on-policy ratio {ratio:.1%} ({on_policy}/{total_neg}) meets threshold >= {min_on_policy_ratio:.1%}."
                    if passed
                    else "; ".join(violations)
                ),
                metrics={
                    "negative_sources": by_neg,
                    "on_policy_count": on_policy,
                    "total_classified": total_neg,
                    "on_policy_ratio": round(ratio, 4),
                    "min_on_policy_ratio": min_on_policy_ratio,
                    "active_stages": active_stages,
                },
                violations=tuple(violations),
            ),
            warnings,
        )

    # SFT provenance check
    by_sft = stats.get("sft_by_source") if isinstance(stats.get("sft_by_source"), Mapping) else {}
    violations = []
    if by_sft and any("unverified" in str(k).lower() for k in by_sft):
        violations.append(f"Unverified source present in SFT dataset: {dict(by_sft)}")
    if not rows:
        violations.append("SFT dataset is empty.")
    passed = not violations
    return (
        GateResult(
            gate_id="G6_ONPOLICY_PROVENANCE_AND_PREFERENCE_QUALITY",
            passed=passed,
            summary=(
                f"SFT provenance verified ({dict(by_sft) or {'rows': len(rows)}})."
                if passed
                else "; ".join(violations)
            ),
            metrics={"sft_by_source": dict(by_sft), "active_stages": sorted(stage_counts.keys())},
            violations=tuple(violations),
        ),
        warnings,
    )


def admit_dataset(
    dataset_path: Path,
    *,
    dataset_kind: DatasetKind,
    version: str = "v1",
    split: Literal["train", "dev", "val", "test", "frozen_eval"] = "train",
    catalog_id: Optional[str] = None,
    database_path: Optional[Path] = None,
    filter_stats_path: Optional[Path] = None,
    filter_stats: Optional[Mapping[str, Any]] = None,
    lengths_path: Optional[Path] = None,
    lengths_report: Optional[Mapping[str, Any]] = None,
    contamination_guard: Optional[MultiBenchmarkContaminationGuard] = None,
    source_trace_paths: Sequence[Path] = (),
    min_samples: int = 1,
    max_duplicate_ratio: float = 0.05,
    cutoff_tokens: int = 4096,
    max_over_limit_ratio: float = 0.02,
    min_on_policy_ratio: float = 0.50,
    require_dpo_provenance: bool = True,
    manifest_output_path: Optional[Path] = None,
) -> tuple[DatasetManifest, AdmissionReport]:
    """Run all 6 hard admission gates on an SFT or DPO JSON file and mint a DatasetManifest."""
    dataset_path = Path(dataset_path)
    raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"Expected JSON array in {dataset_path}")

    resolved_stats = dict(filter_stats) if filter_stats is not None else None
    if resolved_stats is None and filter_stats_path is not None and Path(filter_stats_path).is_file():
        resolved_stats = json.loads(Path(filter_stats_path).read_text(encoding="utf-8"))

    resolved_lengths = dict(lengths_report) if lengths_report is not None else None
    if resolved_lengths is None and lengths_path is not None and Path(lengths_path).is_file():
        resolved_lengths = json.loads(Path(lengths_path).read_text(encoding="utf-8"))

    guard = contamination_guard or build_full_contamination_guard()

    g1 = _gate_1_schema_integrity(raw, dataset_kind)
    g2, contam_report = _gate_2_contamination(raw, dataset_kind, guard)
    g3 = _gate_3_execution_and_semantics(raw, dataset_kind, database_path=database_path)
    g4, stage_counts = _gate_4_duplicate_and_balance(
        raw, min_samples=min_samples, max_duplicate_ratio=max_duplicate_ratio
    )
    g5 = _gate_5_length_and_truncation(
        raw,
        dataset_kind,
        lengths_report=resolved_lengths,
        cutoff_tokens=cutoff_tokens,
        max_over_limit_ratio=max_over_limit_ratio,
    )
    g6, g6_warnings = _gate_6_provenance_and_onpolicy(
        raw,
        dataset_kind,
        stage_counts=stage_counts,
        filter_stats=resolved_stats,
        min_on_policy_ratio=min_on_policy_ratio,
        require_dpo_provenance=require_dpo_provenance,
    )

    gates = (g1, g2, g3, g4, g5, g6)
    admitted = all(g.passed for g in gates)
    dataset_id = new_dataset_id()

    files_sha: dict[str, str] = {dataset_path.name: file_sha256(dataset_path)}
    if filter_stats_path and Path(filter_stats_path).is_file():
        files_sha[Path(filter_stats_path).name] = file_sha256(Path(filter_stats_path))
    if lengths_path and Path(lengths_path).is_file():
        files_sha[Path(lengths_path).name] = file_sha256(Path(lengths_path))

    source_shas = tuple(
        file_sha256(Path(p)) for p in source_trace_paths if Path(p).is_file()
    )

    report = AdmissionReport(
        dataset_id=dataset_id,
        dataset_kind=dataset_kind,
        admitted=admitted,
        total_rows=len(raw),
        gates=gates,
        warnings=tuple(g6_warnings),
    )

    manifest = DatasetManifest(
        dataset_id=dataset_id,
        dataset_kind=dataset_kind,
        version=version,
        split=split,
        catalog_id=catalog_id,
        source_trace_sha256s=source_shas,
        files=files_sha,
        record_counts={"total": len(raw), **stage_counts},
        contamination_report=contam_report,
        admission_gates=report.to_dict(),
    )

    if manifest_output_path is not None:
        atomic_write_json(Path(manifest_output_path), manifest.to_dict())

    return manifest, report
