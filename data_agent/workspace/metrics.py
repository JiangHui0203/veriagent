"""Workspace-scoped business metric contracts and local hybrid retrieval."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from ..schemas import ToolResult
from ..tools.metric_search import (
    METRICS as OLIST_METRICS,
    search_metric_definition as olist_search_metric_definition,
    search_metric_knowledge as olist_search_metric_knowledge,
)


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower().replace("_", " ").replace("-", " "))


def _normalize_knowledge(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("_", " ")


def _terms(text: str):
    for token in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text):
        if token.isascii() or len(token) == 1:
            yield token
        else:
            yield from (token[i : i + 2] for i in range(len(token) - 1))


def _grams(text: str) -> Counter[str]:
    return Counter(text[i : i + 2] for i in range(len(text) - 1) if " " not in text[i : i + 2])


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

    def list_metrics(self) -> list[dict[str, Any]]:
        result = []
        for metric_id, spec in sorted(self._metrics.items()):
            result.append(
                {
                    "metric_id": metric_id,
                    "display_name": spec.get("display_name", metric_id),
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
            )
        return result

    def save(self) -> None:
        if self._is_olist:
            raise ValueError("Cannot overwrite frozen Olist metrics")
        if self.metrics_path is None:
            raise ValueError("metrics_path is not configured")
        self.metrics_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.metrics_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._metrics, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.metrics_path)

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
            return olist_search_metric_definition(query)
        if not isinstance(query, str) or not query.strip():
            return ToolResult(
                tool="search_metric_definition",
                ok=False,
                error_type="INVALID_ARGUMENT",
                error="query must be a non-empty string",
                retryable=False,
            )
        normalized_query = _normalize(query)
        candidates: list[tuple[int, str]] = []
        for metric_id, spec in self._metrics.items():
            aliases = [metric_id, spec.get("display_name", ""), *spec.get("aliases", [])]
            for alias in aliases:
                if not alias:
                    continue
                normalized_alias = _normalize(str(alias))
                if normalized_query == normalized_alias or (
                    f" {normalized_alias} " in f" {normalized_query} "
                ):
                    candidates.append((len(normalized_alias), metric_id))
        if not candidates:
            return ToolResult(
                tool="search_metric_definition",
                ok=False,
                result={"query": query, "supported": False},
                error_type="METRIC_NOT_FOUND",
                error="No workspace metric matched the query.",
                retryable=True,
            )
        metric_id = max(candidates)[1]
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
                "is_count": bool(spec.get("is_count", False)),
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
            return {"query": query, "hits": []}

        docs = self.list_metrics()
        index = []
        frequencies: Counter[str] = Counter()
        for doc in docs:
            aliases = [doc["metric_id"], doc["display_name"], *doc["aliases"]]
            names = _normalize_knowledge(" ".join(a for a in aliases if a))
            body = _normalize_knowledge(f"{doc['definition']} {doc['formula_hint']} {' '.join(doc['critical_rules'])}")
            terms = Counter(_terms(f"{names} {names} {body}"))
            grams = _grams(names)
            index.append((doc, terms, sum(terms.values()) or 1, grams, math.sqrt(sum(v * v for v in grams.values()))))
            frequencies.update(terms.keys())

        avg_len = sum(row[2] for row in index) / len(index)
        idf = {t: math.log1p((len(docs) - df + 0.5) / (df + 0.5)) for t, df in frequencies.items()}
        query_text = _normalize_knowledge(query.strip())
        tokens = sorted(set(_terms(query_text)))
        grams = _grams(query_text)
        norm = math.sqrt(sum(v * v for v in grams.values()))

        scores = []
        for doc, terms, length, name_grams, name_norm in index:
            factor = 1.2 * (0.25 + 0.75 * length / avg_len)
            bm25 = sum(idf[t] * terms[t] * 2.2 / (terms[t] + factor) for t in tokens if t in terms)
            cosine = (
                sum(v * name_grams[g] for g, v in grams.items()) / (norm * name_norm)
                if norm and name_norm
                else 0.0
            )
            exact = query_text == _normalize_knowledge(doc["metric_id"])
            scores.append((bm25, cosine, exact, doc))

        best = max(row[0] for row in scores) or 1.0
        ranked = [
            (0.65 * bm25 / best + 0.35 * cosine + int(exact), doc)
            for bm25, cosine, exact, doc in scores
        ]
        ranked.sort(key=lambda item: (-item[0], item[1]["metric_id"]))
        hits = [{**doc, "score": round(score, 4)} for score, doc in ranked[:top_k] if score > 0]
        return {"query": query, "hits": hits}
