"""Workspace-scoped business metric contracts backed by Kernel L0 HybridMetricRetriever."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ...core.contracts import MetricContract
from ...core.metric_contract import HybridMetricRetriever, match_metric_alias
from ...core.storage import atomic_write_json, file_lock
from ..schemas import ToolResult
from ..tools.metric_rules import machine_rules
from ..tools.metric_search import (
    METRICS as OLIST_METRICS,
    search_metric_definition as olist_search_metric_definition,
    search_metric_knowledge as olist_search_metric_knowledge,
)


# Sidecar count classification for frozen Olist metrics without mutating OLIST_METRICS hashes.
OLIST_COUNT_METRICS = frozenset({"order_count", "unique_customers"})


class WorkspaceMetricStore:
    """Manages optional metric contracts for a workspace (or wraps frozen Olist contracts)."""

    def __init__(
        self,
        metrics: dict[str, dict[str, Any]] | None = None,
        *,
        metrics_path: Path | None = None,
        is_olist: bool = False,
    ) -> None:
        self._is_olist = is_olist
        self.metrics_path = Path(metrics_path) if metrics_path is not None else None
        self._metrics: dict[str, dict[str, Any]] = dict(metrics or {})

    @classmethod
    def for_olist(cls) -> "WorkspaceMetricStore":
        return cls(metrics=dict(OLIST_METRICS), is_olist=True)

    @classmethod
    def from_file(cls, path: Path) -> "WorkspaceMetricStore":
        path = Path(path)
        if not path.is_file():
            return cls(metrics={}, metrics_path=path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            loaded = {item["metric_id"]: item for item in raw if isinstance(item, dict) and item.get("metric_id")}
        elif isinstance(raw, dict):
            loaded = {k: {**v, "metric_id": v.get("metric_id", k)} for k, v in raw.items() if isinstance(v, dict)}
        else:
            loaded = {}
        return cls(metrics=loaded, metrics_path=path)

    @property
    def is_empty(self) -> bool:
        return len(self._metrics) == 0

    def _is_count_metric(self, metric_id: str, spec: dict[str, Any]) -> bool:
        if "is_count" in spec:
            return bool(spec["is_count"])
        return self._is_olist and metric_id in OLIST_COUNT_METRICS

    def list_metrics(self) -> list[dict[str, Any]]:
        result = []
        for metric_id, spec in sorted(self._metrics.items()):
            result.append(
                {
                    "metric_id": metric_id,
                    "display_name": spec.get("display_name", metric_id),
                    "definition": spec.get("definition") or spec.get("description", ""),
                    "grain": spec.get("grain", ""),
                    "time_field": spec.get("time_field"),
                    "default_scope": spec.get("default_scope", ""),
                    "required_tables": list(spec.get("required_tables", [])),
                    "critical_rules": list(spec.get("critical_rules") or spec.get("caveats") or []),
                    "aliases": list(spec.get("aliases", [])),
                    "formula_hint": spec.get("formula_hint") or spec.get("formula", ""),
                    "is_count": self._is_count_metric(metric_id, spec),
                }
            )
        return result

    def as_contracts(self) -> list[MetricContract]:
        """Return typed Kernel L0 MetricContract objects for all metrics in this workspace."""
        contracts: list[MetricContract] = []
        for entry in self.list_metrics():
            rules = machine_rules(entry["metric_id"]) if self._is_olist else ()
            contracts.append(MetricContract.from_dict({**entry, "machine_rules": rules}))
        return contracts

    def save(self) -> None:
        if self._is_olist:
            raise ValueError("Cannot overwrite frozen Olist metrics")
        if self.metrics_path is None:
            raise ValueError("metrics_path is not configured")
        with file_lock(self.metrics_path):
            atomic_write_json(self.metrics_path, self._metrics, indent=2)

    def upsert_metric(self, metric_id: str, spec: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        if self._is_olist:
            raise ValueError("Cannot mutate frozen Olist metrics")
        if not isinstance(metric_id, str) or not metric_id.strip():
            raise ValueError("metric_id must be a non-empty string")
        clean_id = metric_id.strip()
        entry = {
            "metric_id": clean_id,
            "display_name": spec.get("display_name", clean_id),
            "definition": spec.get("definition", ""),
            "grain": spec.get("grain", ""),
            "time_field": spec.get("time_field"),
            "default_scope": spec.get("default_scope", ""),
            "required_tables": list(spec.get("required_tables", [])),
            "critical_rules": list(spec.get("critical_rules", [])),
            "aliases": list(spec.get("aliases", [])),
            "formula_hint": spec.get("formula_hint", ""),
            "is_count": bool(spec.get("is_count", False)),
        }
        self._metrics[clean_id] = entry
        if persist and self.metrics_path is not None:
            self.save()
        return entry

    def delete_metric(self, metric_id: str, *, persist: bool = True) -> bool:
        if self._is_olist:
            raise ValueError("Cannot mutate frozen Olist metrics")
        existed = metric_id in self._metrics
        self._metrics.pop(metric_id, None)
        if existed and persist and self.metrics_path is not None:
            self.save()
        return existed

    def lookup(self, query: str) -> ToolResult:
        if self._is_olist:
            outcome = olist_search_metric_definition(query)
            if outcome.ok and isinstance(outcome.result, dict):
                mid = outcome.result.get("metric_id", "")
                outcome = ToolResult(
                    tool=outcome.tool,
                    ok=True,
                    result={**outcome.result, "is_count": mid in OLIST_COUNT_METRICS},
                )
            return outcome
        if not isinstance(query, str) or not query.strip():
            return ToolResult(
                tool="search_metric_definition",
                ok=False,
                error_type="INVALID_ARGUMENT",
                error="query must be a non-empty string",
                retryable=False,
            )
        metric_id = match_metric_alias(
            query,
            (
                (mid, [mid, spec.get("display_name", ""), *spec.get("aliases", [])])
                for mid, spec in self._metrics.items()
            ),
        )
        if metric_id is None:
            return ToolResult(
                tool="search_metric_definition",
                ok=False,
                result={"query": query, "supported": False},
                error_type="METRIC_NOT_FOUND",
                error="No workspace metric matched the query.",
                retryable=True,
            )
        spec = self._metrics[metric_id]
        return ToolResult(
            tool="search_metric_definition",
            ok=True,
            result={
                "metric_id": metric_id,
                "display_name": spec.get("display_name", metric_id),
                "definition": spec.get("definition", ""),
                "grain": spec.get("grain", ""),
                "time_field": spec.get("time_field"),
                "default_scope": spec.get("default_scope", ""),
                "required_tables": list(spec.get("required_tables", [])),
                "critical_rules": list(spec.get("critical_rules", [])),
                "formula_hint": spec.get("formula_hint", ""),
                "is_count": self._is_count_metric(metric_id, spec),
                "supported": True,
            },
        )

    def search_knowledge(self, query: str, top_k: int = 5) -> dict[str, Any]:
        if self._is_olist:
            return olist_search_metric_knowledge(query, top_k=top_k)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        if not self._metrics:
            return {"query": query, "top_k": top_k, "retrieved_metric_ids": [], "hits": []}

        docs = self.list_metrics()
        entries = [
            (
                doc,
                [doc["metric_id"], doc["display_name"], *doc["aliases"]],
                f"{doc['definition']} {doc['formula_hint']} {' '.join(doc['critical_rules'])}",
            )
            for doc in docs
        ]
        ranked = HybridMetricRetriever(entries).search(query, top_k=top_k, score_digits=4)
        hits = [{**doc, "score": score} for score, doc in ranked if score > 0]
        return {
            "query": query,
            "top_k": top_k,
            "retrieved_metric_ids": [h["metric_id"] for h in hits],
            "hits": hits,
        }
