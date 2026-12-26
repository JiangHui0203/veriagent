"""Core LLM Judge engine: Pointwise + Pairwise + Position-Bias calibration.

Architecture
------------
LLMJudge wraps the existing LLMClient (OpenAI-compatible) and handles:
  - Pointwise scoring (1-5 per dimension) with CoT-before-JSON extraction
  - Pairwise comparison with automatic A/B position swap
  - Position-bias statistics (consistency rate, bias rate, primacy/recency)
  - Calibrated pairwise verdict ("一致才判胜": both orderings must agree on the
    winner identity; any disagreement or shift calibrates to "tie")

All results are dataclasses; callers write them to JSONL/JSON/Markdown.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from ..data_agent.llm.client import LLMClient, RequestBudget
from .prompts import pairwise_messages, pointwise_messages
from .rubric import RubricScore, RubricSpec


# ---------------------------------------------------------------------------
# Result dataclasses
# ---------------------------------------------------------------------------

@dataclass
class PointwiseResult:
    task_id: str
    model_judged: str           # model whose output was judged
    judge_model: str
    score: RubricScore
    cot_text: str               # full CoT before JSON
    raw_response: str           # full raw LLM response
    brief_verdict: str = ""
    confidence: Optional[float] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    parse_ok: bool = True
    parse_error: Optional[str] = None

    def to_dict(self) -> dict:
        score_dict = self.score.to_dict()
        # Avoid duplicating CoT text inside both `score.cot_reasoning` and top-level `cot_text`.
        score_dict.pop("cot_reasoning", None)
        payload = {
            "task_id": self.task_id,
            "model_judged": self.model_judged,
            "judge_model": self.judge_model,
            "score": score_dict,
            "brief_verdict": self.brief_verdict,
            "cot_text": self.cot_text,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "latency_ms": self.latency_ms,
            "parse_ok": self.parse_ok,
            "parse_error": self.parse_error,
        }
        if self.confidence is not None:
            payload["confidence"] = round(float(self.confidence), 4)
        return payload


@dataclass
class PairwiseRound:
    """One round of pairwise comparison (one presentation ordering)."""
    label_a: str          # logical identity placed in Position A
    label_b: str          # logical identity placed in Position B
    winner_position: str  # "A" | "B" | "tie" (presentation position)
    winner_identity: str  # logical model name winning, or "tie"
    margin: str
    cot_text: str
    raw_response: str
    brief_verdict: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    parse_ok: bool = True
    parse_error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PairwiseResult:
    task_id: str
    model_a: str                # logical name of model A
    model_b: str                # logical name of model B
    judge_model: str
    round_1: PairwiseRound      # forward order: model_a first, model_b second
    round_2: PairwiseRound      # swapped order: model_b first, model_a second
    # Calibrated verdict: consistent win across both orderings, else "tie"
    calibrated_winner: str      # model_a | model_b | "tie"
    calibrated_margin: str
    is_consistent: bool         # True iff round_1.winner_identity == round_2.winner_identity
    is_hard_reversal: bool = False  # True iff A->B or B->A complete reversal
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "model_a": self.model_a,
            "model_b": self.model_b,
            "judge_model": self.judge_model,
            "round_1": self.round_1.to_dict(),
            "round_2": self.round_2.to_dict(),
            "calibrated_winner": self.calibrated_winner,
            "calibrated_margin": self.calibrated_margin,
            "is_consistent": self.is_consistent,
            "is_hard_reversal": self.is_hard_reversal,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_completion_tokens": self.total_completion_tokens,
        }


@dataclass
class PositionBiasStats:
    """Aggregate position-bias and stability statistics over PairwiseResults."""
    total_pairs: int
    consistent_pairs: int           # round_1 == round_2 (including both tie)
    biased_pairs: int               # round_1 != round_2 (order changed verdict)
    tie_pairs: int                  # calibrated_winner == "tie"
    a_wins_calibrated: int
    b_wins_calibrated: int
    position_consistency_rate: float  # consistent_pairs / total_pairs
    position_bias_rate: float         # biased_pairs / total_pairs
    # Pre-calibration (forward round_1 vs swapped round_2)
    naive_a_wins: int = 0
    naive_b_wins: int = 0
    naive_ties: int = 0
    swapped_a_wins: int = 0
    swapped_b_wins: int = 0
    swapped_ties: int = 0
    # Fine-grained breakdown
    consistent_decisive_pairs: int = 0
    consistent_tie_pairs: int = 0
    hard_reversal_pairs: int = 0
    soft_shift_pairs: int = 0
    hard_reversal_rate: float = 0.0
    first_pos_wins: int = 0         # across 2*N rounds, Position A chosen
    second_pos_wins: int = 0        # across 2*N rounds, Position B chosen
    round_ties: int = 0
    # Before vs. after calibration stability metrics
    uncalibrated_win_rate_swing: float = 0.0  # max |fwd - swap| win rate delta
    calibrated_win_rate_swing: float = 0.0    # 0.0 (order-invariant after swap+agree)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# CoT & JSON extraction helpers
# ---------------------------------------------------------------------------

_FENCE_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _find_json_span(text: str) -> tuple[int, dict]:
    """Locate the last valid JSON object block and return (start_idx, parsed_dict)."""
    fenced_matches = list(_FENCE_BLOCK.finditer(text))
    if fenced_matches:
        for match in reversed(fenced_matches):
            try:
                obj = json.loads(match.group(1).strip())
                if isinstance(obj, dict):
                    return match.start(), obj
            except json.JSONDecodeError:
                continue

    decoder = json.JSONDecoder()
    candidates: list[tuple[int, dict]] = []
    idx = 0
    n = len(text)
    while idx < n:
        pos = text.find("{", idx)
        if pos == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
            if isinstance(obj, dict):
                candidates.append((pos, obj))
                idx = end
                continue
        except json.JSONDecodeError:
            pass
        idx = pos + 1

    if not candidates:
        raise ValueError("No valid JSON object found in response")
    return candidates[-1]


def _extract_json(text: str) -> dict:
    """Extract the last JSON dict from a response string."""
    _, obj = _find_json_span(text)
    return obj


def _extract_cot(text: str) -> str:
    """Return CoT reasoning text preceding the final JSON block."""
    try:
        start_idx, _ = _find_json_span(text)
        return text[:start_idx].strip()
    except ValueError:
        idx = text.lower().find("```json")
        if idx == -1:
            idx = text.rfind("{")
        return text[:idx].strip() if idx > 0 else text.strip()


def _parse_int_field(obj: dict, key: str) -> int:
    val = obj.get(key)
    if isinstance(val, bool) or val is None:
        raise ValueError(f"Invalid score for '{key}': {val!r}")
    try:
        v = int(str(val).strip())
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid score for '{key}': {val!r}") from exc
    if not 1 <= v <= 5:
        raise ValueError(f"Score {v} out of range 1-5")
    return v


def _parse_confidence(obj: dict) -> Optional[float]:
    val = obj.get("confidence")
    if val is None or isinstance(val, bool):
        return None
    try:
        conf = float(str(val).strip())
    except (ValueError, TypeError):
        return None
    if not (0.0 <= conf <= 1.0):
        return None
    return conf


def _preview_gold_result(gold_entry: Any) -> Optional[str]:
    """Normalize gold reference payload into a short display string or None."""
    if gold_entry is None:
        return None
    if isinstance(gold_entry, dict):
        if "gold_result" in gold_entry or "is_answerable" in gold_entry:
            if gold_entry.get("is_answerable") is False:
                reason = gold_entry.get("expected_refusal_reason")
                return f"(unanswerable: {reason})" if reason else "(unanswerable)"
            inner = gold_entry.get("gold_result")
            if not inner:
                return None
            gold_entry = inner
        if isinstance(gold_entry, dict):
            if not gold_entry:
                return None
            return ", ".join(f"{k}={v}" for k, v in gold_entry.items())
    text = str(gold_entry).strip()
    return text or None


# ---------------------------------------------------------------------------
# LLM Judge
# ---------------------------------------------------------------------------

class LLMJudge:
    """LLM-as-Judge with Pointwise, Pairwise, and position-bias calibration."""

    def __init__(
        self,
        llm_client: Any,
        *,
        max_tokens: int = 2048,
        request_interval: float = 0.3,
        rubric_spec: Optional[RubricSpec] = None,
        include_confidence: bool = False,
    ) -> None:
        self.client = llm_client
        self.judge_model: str = str(
            getattr(getattr(llm_client, "config", None), "model", None)
            or getattr(llm_client, "model", "unknown")
        )
        self.max_tokens = max_tokens
        self.request_interval = request_interval
        self.rubric_spec = rubric_spec
        self.include_confidence = include_confidence

    # ------------------------------------------------------------------
    # Internal LLM call (CoT-compatible: no forced response_format=json)
    # ------------------------------------------------------------------

    def _call(self, messages: list[dict[str, str]]) -> tuple[str, int, int, float]:
        """Call OpenAI-compatible client in text mode so CoT precedes JSON.

        Prefers public `LLMClient.generate_text()` (Phase 2) instead of reaching
        into private `_transport`. Returns (raw_text, prompt_tokens, completion_tokens, latency_ms).
        """
        t0 = time.perf_counter()

        if hasattr(self.client, "complete"):
            result = self.client.complete(messages=messages)
            raw = getattr(result, "raw_text", None) or getattr(result, "content", "") or ""
            pt = int(getattr(result, "prompt_tokens", 0) or 0)
            ct = int(getattr(result, "completion_tokens", 0) or 0)
        elif hasattr(self.client, "generate_text"):
            cfg = getattr(self.client, "config", None)
            effective_max_tokens = self.max_tokens or (getattr(cfg, "max_tokens", None) if cfg else None)
            result = self.client.generate_text(messages, max_tokens=effective_max_tokens)
            if not result.ok:
                raise RuntimeError(f"Judge LLM API error: {result.error}")
            raw = result.raw_text or ""
            pt = int(result.prompt_tokens or 0)
            ct = int(result.completion_tokens or 0)
        elif hasattr(self.client, "_transport") and hasattr(self.client, "config"):
            cfg = self.client.config
            payload: dict[str, Any] = {
                "model": cfg.model,
                "messages": messages,
                "temperature": cfg.temperature,
                "max_tokens": self.max_tokens or cfg.max_tokens,
            }
            if getattr(cfg, "thinking", None) is not None:
                payload["thinking"] = {"type": cfg.thinking}
            headers = {"Content-Type": "application/json"}
            if cfg.api_key:
                headers["Authorization"] = f"Bearer {cfg.api_key}"
            try:
                response = self.client._transport(
                    cfg.base_url.rstrip("/") + "/chat/completions",
                    payload,
                    headers,
                    cfg.timeout_seconds,
                )
            except Exception as exc:
                err_msg = str(exc)
                if cfg.api_key:
                    err_msg = err_msg.replace(cfg.api_key, "[REDACTED]")
                raise RuntimeError(f"Judge LLM API error: {err_msg}") from exc
            if not isinstance(response, dict):
                raise ValueError("LLM API response must be an object")
            usage = response.get("usage") or {}
            pt = int(usage.get("prompt_tokens", 0) or 0) if isinstance(usage, dict) else 0
            ct = int(usage.get("completion_tokens", 0) or 0) if isinstance(usage, dict) else 0
            choices = response.get("choices")
            if not isinstance(choices, list) or not choices:
                raise ValueError("LLM API response has no choices")
            message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
            content = message.get("content")
            if not isinstance(content, str):
                raise ValueError("LLM API response has no text content")
            raw = content
        elif hasattr(self.client, "generate_json"):
            result = self.client.generate_json(
                messages,
                request_budget=RequestBudget(limit=1),
                max_attempts=1,
            )
            if not result.ok and result.error_type == "LLM_API_ERROR":
                raise RuntimeError(f"Judge LLM API error: {result.error}")
            raw = result.raw_text or (
                json.dumps(result.data, ensure_ascii=False) if result.data else ""
            )
            pt = int(result.prompt_tokens or 0)
            ct = int(result.completion_tokens or 0)
        else:
            raise TypeError(f"Unsupported llm_client type: {type(self.client)!r}")

        latency = (time.perf_counter() - t0) * 1000
        if self.request_interval > 0:
            time.sleep(self.request_interval)
        return raw, pt, ct, latency

    # ------------------------------------------------------------------
    # Pointwise
    # ------------------------------------------------------------------

    def pointwise(
        self,
        *,
        task_id: str,
        model_judged: str,
        question: str,
        generated_sql: Optional[str],
        exec_status: str,
        exec_error: Optional[str] = None,
        exec_result_preview: Optional[str] = None,
        final_answer_text: Optional[str] = None,
        is_answerable: bool = True,
        gold_result_preview: Optional[str] = None,
        extra_context: Optional[dict] = None,
    ) -> PointwiseResult:
        """Score one agent response with 1-5 rubric on 3 dimensions."""
        messages = pointwise_messages(
            question=question,
            generated_sql=generated_sql,
            exec_status=exec_status,
            exec_error=exec_error,
            exec_result_preview=exec_result_preview,
            final_answer_text=final_answer_text,
            is_answerable=is_answerable,
            gold_result_preview=gold_result_preview,
            extra_context=extra_context,
            rubric_spec=self.rubric_spec,
            include_confidence=self.include_confidence,
        )

        raw, pt, ct, lat = self._call(messages)
        cot = _extract_cot(raw)

        try:
            obj = _extract_json(raw)
            ar = _parse_int_field(obj, "analysis_reasoning")
            sc = _parse_int_field(obj, "sql_correctness")
            cq = _parse_int_field(obj, "conclusion_quality")
            verdict = str(obj.get("brief_verdict", "")).strip()
            confidence = _parse_confidence(obj)
            rubric_score = RubricScore(
                task_id=task_id,
                analysis_reasoning=ar,
                sql_correctness=sc,
                conclusion_quality=cq,
                cot_reasoning=cot,
                raw_json=obj,
            )
            rubric_score._recompute(self.rubric_spec)
            return PointwiseResult(
                task_id=task_id,
                model_judged=model_judged,
                judge_model=self.judge_model,
                score=rubric_score,
                cot_text=cot,
                raw_response=raw,
                brief_verdict=verdict,
                confidence=confidence,
                prompt_tokens=pt,
                completion_tokens=ct,
                latency_ms=lat,
                parse_ok=True,
            )
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            fallback = RubricScore(task_id=task_id, cot_reasoning=cot)
            return PointwiseResult(
                task_id=task_id,
                model_judged=model_judged,
                judge_model=self.judge_model,
                score=fallback,
                cot_text=cot,
                raw_response=raw,
                prompt_tokens=pt,
                completion_tokens=ct,
                latency_ms=lat,
                parse_ok=False,
                parse_error=str(exc),
            )

    # ------------------------------------------------------------------
    # Single pairwise round (one ordering)
    # ------------------------------------------------------------------

    def _pairwise_round(
        self,
        *,
        question: str,
        is_answerable: bool,
        response_first: dict,     # goes into position A in this round
        response_second: dict,    # goes into position B in this round
        identity_first: str,      # logical name of response_first
        identity_second: str,     # logical name of response_second
        gold_result_preview: Optional[str] = None,
    ) -> PairwiseRound:
        messages = pairwise_messages(
            question=question,
            is_answerable=is_answerable,
            response_a=response_first,
            response_b=response_second,
            gold_result_preview=gold_result_preview,
            label_a="A",
            label_b="B",
            rubric_spec=self.rubric_spec,
        )
        raw, pt, ct, lat = self._call(messages)
        cot = _extract_cot(raw)

        try:
            obj = _extract_json(raw)
            winner_pos = str(obj.get("winner", "tie")).strip().upper()
            if winner_pos not in {"A", "B", "TIE"}:
                raise ValueError(f"Invalid winner value: {winner_pos!r}")
            winner_pos = winner_pos if winner_pos != "TIE" else "tie"
            margin = str(obj.get("margin", "negligible")).strip().lower()
            if margin not in {"clear", "slight", "negligible"}:
                margin = "negligible"
            verdict = str(obj.get("brief_verdict", "")).strip()

            if winner_pos == "A":
                winner_identity = identity_first
            elif winner_pos == "B":
                winner_identity = identity_second
            else:
                winner_identity = "tie"

            return PairwiseRound(
                label_a=identity_first,
                label_b=identity_second,
                winner_position=winner_pos,
                winner_identity=winner_identity,
                margin=margin,
                cot_text=cot,
                raw_response=raw,
                brief_verdict=verdict,
                prompt_tokens=pt,
                completion_tokens=ct,
                latency_ms=lat,
                parse_ok=True,
            )
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            return PairwiseRound(
                label_a=identity_first,
                label_b=identity_second,
                winner_position="tie",
                winner_identity="tie",
                margin="negligible",
                cot_text=cot,
                raw_response=raw,
                prompt_tokens=pt,
                completion_tokens=ct,
                latency_ms=lat,
                parse_ok=False,
                parse_error=str(exc),
            )

    # ------------------------------------------------------------------
    # Pairwise with position-swap calibration ("一致才判胜")
    # ------------------------------------------------------------------

    def pairwise(
        self,
        *,
        task_id: str,
        model_a: str,
        model_b: str,
        question: str,
        is_answerable: bool,
        response_a: dict,    # {sql, exec_status, exec_error, exec_result_preview, final_answer}
        response_b: dict,
        gold_result_preview: Optional[str] = None,
    ) -> PairwiseResult:
        """Compare two responses across both A/B orderings for position-bias mitigation.

        Round 1: model_a in Position A, model_b in Position B.
        Round 2: model_b in Position A, model_a in Position B.

        Calibration strategy ("CoT + 位置互换一致才判胜"):
          - Both rounds agree on exact winner_identity (model_a, model_b, or tie)
            -> is_consistent=True, calibrated_winner = agreed verdict.
          - Any disagreement (including A<->B hard reversal OR win<->tie shift)
            -> position bias detected (order affected decision),
               is_consistent=False, calibrated_winner="tie".
        """
        if model_a == model_b:
            raise ValueError(f"model_a and model_b must be distinct (got {model_a!r})")
        if model_a.lower() == "tie" or model_b.lower() == "tie":
            raise ValueError("Model names cannot be 'tie'")

        round_1 = self._pairwise_round(
            question=question,
            is_answerable=is_answerable,
            response_first=response_a,
            response_second=response_b,
            identity_first=model_a,
            identity_second=model_b,
            gold_result_preview=gold_result_preview,
        )
        round_2 = self._pairwise_round(
            question=question,
            is_answerable=is_answerable,
            response_first=response_b,
            response_second=response_a,
            identity_first=model_b,
            identity_second=model_a,
            gold_result_preview=gold_result_preview,
        )

        w1 = round_1.winner_identity
        w2 = round_2.winner_identity

        if round_1.parse_ok and round_2.parse_ok and w1 == w2:
            calibrated_winner = w1
            is_consistent = True
            is_hard_reversal = False
            if w1 == "tie":
                calibrated_margin = "negligible"
            elif round_1.margin == round_2.margin:
                calibrated_margin = round_1.margin
            else:
                calibrated_margin = "slight"
        elif not (round_1.parse_ok and round_2.parse_ok):
            calibrated_winner = "tie"
            is_consistent = False
            is_hard_reversal = False
            calibrated_margin = "negligible"
        else:
            calibrated_winner = "tie"
            is_consistent = False
            is_hard_reversal = (w1 != "tie" and w2 != "tie" and w1 != w2)
            calibrated_margin = "negligible"

        return PairwiseResult(
            task_id=task_id,
            model_a=model_a,
            model_b=model_b,
            judge_model=self.judge_model,
            round_1=round_1,
            round_2=round_2,
            calibrated_winner=calibrated_winner,
            calibrated_margin=calibrated_margin,
            is_consistent=is_consistent,
            is_hard_reversal=is_hard_reversal,
            total_prompt_tokens=round_1.prompt_tokens + round_2.prompt_tokens,
            total_completion_tokens=round_1.completion_tokens + round_2.completion_tokens,
        )

    # ------------------------------------------------------------------
    # Batch helpers
    # ------------------------------------------------------------------

    def batch_pointwise(
        self,
        samples: list[dict],
        *,
        model_judged: str,
        gold_results: Optional[dict[str, Any]] = None,
        verbose: bool = False,
    ) -> list[PointwiseResult]:
        """Score a list of sample dicts (from benchmark trace JSONL)."""
        results = []
        for s in samples:
            tid = s.get("task_id", "")
            if verbose:
                print(f"  [judge] pointwise {tid}...", end="", flush=True)
            gold_preview = _preview_gold_result(gold_results.get(tid)) if gold_results else None
            exec_ok = s.get("exec_ok")
            exec_status = "success" if exec_ok is True else ("error" if exec_ok is False else "not_attempted")
            final_ans = (
                s.get("final_answer_text")
                or s.get("agent_final_answer")
                or ("(Agent triggered safe refusal)" if s.get("refusal_triggered") else None)
            )
            res = self.pointwise(
                task_id=tid,
                model_judged=model_judged,
                question=s.get("question", ""),
                generated_sql=s.get("generated_sql"),
                exec_status=exec_status,
                exec_error=s.get("exec_error"),
                exec_result_preview=_format_exec_result(s.get("exec_result")),
                final_answer_text=final_ans,
                is_answerable=s.get("is_answerable", True),
                gold_result_preview=gold_preview,
                extra_context=s.get("extra_context"),
            )
            if verbose:
                stars = "OK" if res.parse_ok else "ERR"
                composite = f"{res.score.composite:.2f}" if res.parse_ok else "ERR"
                print(f" {stars} composite={composite}", flush=True)
            results.append(res)
        return results

    def batch_pairwise(
        self,
        pairs: list[dict],           # [{task_id, question, is_answerable, response_a, response_b}, ...]
        *,
        model_a: str,
        model_b: str,
        gold_results: Optional[dict[str, Any]] = None,
        verbose: bool = False,
    ) -> list[PairwiseResult]:
        """Compare two models across a list of tasks with position swap."""
        results = []
        for p in pairs:
            tid = p.get("task_id", "")
            if verbose:
                print(f"  [judge] pairwise {tid} ({model_a} vs {model_b})...", end="", flush=True)
            gold_preview = _preview_gold_result(gold_results.get(tid)) if gold_results else None
            res = self.pairwise(
                task_id=tid,
                model_a=model_a,
                model_b=model_b,
                question=p.get("question", ""),
                is_answerable=p.get("is_answerable", True),
                response_a=p["response_a"],
                response_b=p["response_b"],
                gold_result_preview=gold_preview,
            )
            if verbose:
                flag = "OK" if res.is_consistent else "BIAS"
                print(f" {flag} -> {res.calibrated_winner}", flush=True)
            results.append(res)
        return results


# ---------------------------------------------------------------------------
# Position-bias aggregate statistics
# ---------------------------------------------------------------------------

def compute_position_bias_stats(results: list[PairwiseResult]) -> PositionBiasStats:
    """Compute aggregate position-bias and stability statistics."""
    n = len(results)
    if n == 0:
        return PositionBiasStats(0, 0, 0, 0, 0, 0, 0.0, 0.0)

    consistent = sum(1 for r in results if r.is_consistent)
    biased = n - consistent
    consistent_decisive = sum(
        1 for r in results if r.is_consistent and r.calibrated_winner != "tie"
    )
    consistent_ties = sum(
        1 for r in results if r.is_consistent and r.calibrated_winner == "tie"
    )
    hard_reversals = sum(1 for r in results if r.is_hard_reversal)
    soft_shifts = biased - hard_reversals

    ties = sum(1 for r in results if r.calibrated_winner == "tie")
    a_wins = sum(1 for r in results if r.calibrated_winner == r.model_a)
    b_wins = sum(1 for r in results if r.calibrated_winner == r.model_b)

    # Pre-calibration: forward ordering (round_1) vs swapped ordering (round_2)
    naive_a = sum(1 for r in results if r.round_1.winner_identity == r.model_a)
    naive_b = sum(1 for r in results if r.round_1.winner_identity == r.model_b)
    naive_tie = sum(1 for r in results if r.round_1.winner_identity == "tie")

    swapped_a = sum(1 for r in results if r.round_2.winner_identity == r.model_a)
    swapped_b = sum(1 for r in results if r.round_2.winner_identity == r.model_b)
    swapped_tie = sum(1 for r in results if r.round_2.winner_identity == "tie")

    # Position slot preference across all 2*n rounds (Position A vs Position B)
    first_pos_wins = 0
    second_pos_wins = 0
    round_ties = 0
    for r in results:
        for rnd in (r.round_1, r.round_2):
            if rnd.winner_position == "A":
                first_pos_wins += 1
            elif rnd.winner_position == "B":
                second_pos_wins += 1
            else:
                round_ties += 1

    swing_a = abs(naive_a - swapped_a) / n
    swing_b = abs(naive_b - swapped_b) / n

    return PositionBiasStats(
        total_pairs=n,
        consistent_pairs=consistent,
        biased_pairs=biased,
        tie_pairs=ties,
        a_wins_calibrated=a_wins,
        b_wins_calibrated=b_wins,
        position_consistency_rate=round(consistent / n, 4),
        position_bias_rate=round(biased / n, 4),
        naive_a_wins=naive_a,
        naive_b_wins=naive_b,
        naive_ties=naive_tie,
        swapped_a_wins=swapped_a,
        swapped_b_wins=swapped_b,
        swapped_ties=swapped_tie,
        consistent_decisive_pairs=consistent_decisive,
        consistent_tie_pairs=consistent_ties,
        hard_reversal_pairs=hard_reversals,
        soft_shift_pairs=soft_shifts,
        hard_reversal_rate=round(hard_reversals / n, 4),
        first_pos_wins=first_pos_wins,
        second_pos_wins=second_pos_wins,
        round_ties=round_ties,
        uncalibrated_win_rate_swing=round(max(swing_a, swing_b), 4),
        calibrated_win_rate_swing=0.0,
    )


# ---------------------------------------------------------------------------
# Utility
# ---------------------------------------------------------------------------

def _format_exec_result(result: Optional[Any]) -> Optional[str]:
    """Format DuckDB exec result dict into a short preview string."""
    if not isinstance(result, dict):
        return None
    if "columns" in result and "rows" in result:
        cols = result.get("columns", [])
        rows = result.get("rows", [])
        if not rows or not cols:
            return None
        row = rows[0]
        return ", ".join(f"{c}={v}" for c, v in zip(cols, row))
    if not result:
        return None
    return ", ".join(f"{k}={v}" for k, v in result.items())
