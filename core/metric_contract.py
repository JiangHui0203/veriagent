"""Shared hybrid BM25 + character-bigram metric retriever and contract helpers."""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any, Iterable, Sequence
import unicodedata


def normalize_alias(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower().replace("_", " ").replace("-", " "))


def normalize_knowledge_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("_", " ")


def tokenize_terms(text: str):
    for token in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text):
        if token.isascii() or len(token) == 1:
            yield token
        else:
            yield from (token[i : i + 2] for i in range(len(token) - 1))


def char_bigrams(text: str) -> Counter[str]:
    return Counter(text[i : i + 2] for i in range(len(text) - 1) if " " not in text[i : i + 2])


class HybridMetricRetriever:
    """Single shared BM25 (65%) + char-bigram cosine (35%) + exact-ID (+1.0) retriever."""

    def __init__(self, entries: Sequence[tuple[dict[str, Any], Sequence[str], str]]) -> None:
        """Build an in-memory index from `(doc, alias_list, body_text)` tuples."""
        self._index: list[tuple[dict[str, Any], Counter[str], int, Counter[str], float]] = []
        frequencies: Counter[str] = Counter()
        for doc, aliases, body in entries:
            names = normalize_knowledge_text(" ".join(str(a) for a in aliases if a))
            norm_body = normalize_knowledge_text(body or "")
            terms = Counter(tokenize_terms(f"{names} {names} {norm_body}"))
            grams = char_bigrams(names)
            length = sum(terms.values()) or 1
            norm = math.sqrt(sum(v * v for v in grams.values()))
            self._index.append((doc, terms, length, grams, norm))
            frequencies.update(terms.keys())

        n_docs = len(self._index)
        self._avg_len = (sum(row[2] for row in self._index) / n_docs) if n_docs else 1.0
        self._idf = {
            t: math.log1p((n_docs - df + 0.5) / (df + 0.5))
            for t, df in frequencies.items()
        }

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        score_digits: int = 6,
    ) -> list[tuple[float, dict[str, Any]]]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        if not self._index:
            return []

        query_text = normalize_knowledge_text(query.strip())
        tokens = sorted(set(tokenize_terms(query_text)))
        grams = char_bigrams(query_text)
        norm = math.sqrt(sum(v * v for v in grams.values()))

        scores: list[tuple[float, float, bool, dict[str, Any]]] = []
        for doc, terms, length, name_grams, name_norm in self._index:
            factor = 1.2 * (0.25 + 0.75 * length / self._avg_len)
            bm25 = sum(
                self._idf[t] * terms[t] * 2.2 / (terms[t] + factor)
                for t in tokens
                if t in terms
            )
            cosine = (
                sum(v * name_grams[g] for g, v in grams.items()) / (norm * name_norm)
                if norm and name_norm
                else 0.0
            )
            exact = query_text == normalize_knowledge_text(str(doc["metric_id"]))
            scores.append((bm25, cosine, exact, doc))

        best = max(row[0] for row in scores) or 1.0
        ranked = [
            (round(0.65 * bm25 / best + 0.35 * cosine + int(exact), score_digits), doc)
            for bm25, cosine, exact, doc in scores
            if bm25 or cosine or exact
        ]
        ranked.sort(key=lambda row: (-row[0], str(row[1]["metric_id"])))
        return ranked[:top_k]


def match_metric_alias(query: str, metric_aliases: Iterable[tuple[str, Sequence[str]]]) -> str | None:
    """Find the longest exact or space-delimited alias match for `query`."""
    normalized_query = normalize_alias(query)
    candidates: list[tuple[int, str]] = []
    for metric_id, aliases in metric_aliases:
        for alias in aliases:
            if not alias:
                continue
            normalized_alias = normalize_alias(str(alias))
            if not normalized_alias:
                continue
            if normalized_query == normalized_alias or (
                f" {normalized_alias} " in f" {normalized_query} "
            ):
                candidates.append((len(normalized_alias), metric_id))
    return max(candidates)[1] if candidates else None
