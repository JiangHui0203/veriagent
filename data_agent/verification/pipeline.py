"""Independent VerificationPipeline separating L1 Exec, L2 Logic, L3 Semantic, and L4 Delivery."""

from __future__ import annotations

from typing import Any, Iterable, Literal, Optional

from ...core.contracts import VerificationCheck
from ...core.ids import new_receipt_id
from ..harness.audit_receipt import build_receipt, inspect_ast, render_markdown
from ..harness.database import EvidenceDB, parse_query
from ..runner.answer_validation import check_prose_numeric_grounding
from .consensus_router import ConsensusRouter, GREEN, RED, YELLOW
from .l2_structural import run_l2_structural_checks
from .l3_semantic import run_l3_contract_checks


class VerificationPipeline:
    """Deterministic verification orchestrator strictly independent of Agent LLM prose."""

    def __init__(
        self,
        db: EvidenceDB,
        *,
        mode: Literal["strict", "generic"] = "generic",
        detail_tables: Optional[Iterable[str]] = None,
        unique_parent_tables: Optional[dict[str, set[str]]] = None,
    ) -> None:
        self.db = db
        self.router = ConsensusRouter(mode=mode)
        self.detail_tables = list(detail_tables or ())
        self.unique_parent_tables = unique_parent_tables

    def verify_sql_candidate(
        self,
        sql: str,
        result: Optional[dict[str, Any]],
        *,
        metric_ids: Iterable[str] = (),
        resolved_metrics: Optional[Iterable[dict[str, Any]]] = None,
        question: Optional[str] = None,
    ) -> list[VerificationCheck]:
        """Run L1 + L2 + L3 checks on one executed SQL candidate."""
        checks: list[VerificationCheck] = []
        try:
            tree = parse_query(sql)
            checks.append(
                VerificationCheck(
                    level="L1_EXEC",
                    check_id="sql_readonly_ast",
                    status="PASS",
                    message="Query passed read-only DuckDB AST safety verification.",
                )
            )
        except Exception as exc:
            return [
                VerificationCheck(
                    level="L1_EXEC",
                    check_id="sql_readonly_ast",
                    status="FAIL",
                    message=str(exc),
                )
            ]

        if result is None:
            checks.append(
                VerificationCheck(
                    level="L1_EXEC",
                    check_id="sql_execution",
                    status="FAIL",
                    message="SQL execution produced no result.",
                )
            )
            return checks

        checks.append(
            VerificationCheck(
                level="L1_EXEC",
                check_id="sql_execution",
                status="WARN" if result.get("truncated") else "PASS",
                message=(
                    f"Executed cleanly ({result.get('returned_rows', 0)} rows"
                    + (", truncated at row cap)." if result.get("truncated") else ").")
                ),
                evidence={
                    "returned_rows": result.get("returned_rows"),
                    "truncated": bool(result.get("truncated")),
                },
            )
        )

        ast_scope = inspect_ast(
            tree,
            self.db,
            list(metric_ids),
            detail_tables=self.detail_tables or None,
        )
        checks.extend(
            run_l2_structural_checks(
                sql,
                self.db,
                result=result,
                metric_ids=metric_ids,
                detail_tables=self.detail_tables,
                unique_parent_tables=self.unique_parent_tables,
                ast_scope=ast_scope,
            )
        )
        checks.extend(
            run_l3_contract_checks(
                ast_scope,
                resolved_metrics=resolved_metrics,
                result=result,
                question=question,
                sql=sql,
                db=self.db,
            )
        )
        return checks

    def verify_answer_prose(
        self,
        answer_text: str,
        sql_result: Optional[dict[str, Any]],
    ) -> VerificationCheck:
        if not answer_text or not sql_result:
            return VerificationCheck(
                level="L4_DELIVERY",
                check_id="answer_prose_grounding",
                status="SKIPPED",
                message="No prose or SQL result to cross-check.",
            )
        ungrounded = check_prose_numeric_grounding(answer_text, sql_result)
        if ungrounded:
            return VerificationCheck(
                level="L4_DELIVERY",
                check_id="answer_prose_grounding",
                status="WARN",
                message=f"Prose contains numeric tokens not directly observed in SQL result: {ungrounded}",
                evidence={"ungrounded_numbers": ungrounded},
            )
        return VerificationCheck(
            level="L4_DELIVERY",
            check_id="answer_prose_grounding",
            status="PASS",
            message="All prose numbers are grounded in SQL output.",
        )

    def finalize_delivery(
        self,
        candidates: list[dict[str, Any]],
        *,
        threshold: int,
        refusal_threshold: Optional[int] = None,
        resolved_metrics: Optional[Iterable[dict[str, Any]]] = None,
        question: Optional[str] = None,
        run_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        task_id: Optional[str] = None,
        versions: Optional[dict[str, Any]] = None,
        candidates_summary: Optional[list[dict[str, Any]]] = None,
    ) -> tuple[dict[str, Any], dict[str, Any], str, list[VerificationCheck]]:
        """Run L4 consensus voting + full L1-L4 checks and issue an immutable AuditReceipt."""
        route = self.router.decide(candidates, threshold, refusal_threshold=refusal_threshold)
        by_id = {c["sample"]: c for c in candidates}
        top = [by_id[i] for i in route["top2"]]
        primary = by_id[route["winner"]] if route["winner"] else (top or candidates)[0]

        checks: list[VerificationCheck] = []
        if primary.get("sql"):
            checks.extend(
                self.verify_sql_candidate(
                    primary["sql"],
                    primary.get("result"),
                    metric_ids=primary.get("metric_ids") or (),
                    resolved_metrics=resolved_metrics,
                    question=question,
                )
            )
        if primary.get("answer") and isinstance(primary["answer"], dict):
            prose = primary["answer"].get("answer", "")
            if prose:
                checks.append(self.verify_answer_prose(prose, primary.get("result")))

        # Any L2/L3 FAIL check prevents blind GREEN auto-delivery!
        blocking_fails = [c for c in checks if c.status == "FAIL"]
        if blocking_fails and route["decision"] == GREEN:
            route = {**route, "decision": YELLOW, "downgraded_by": [c.check_id for c in blocking_fails]}

        checks.append(
            VerificationCheck(
                level="L4_DELIVERY",
                check_id="consensus_triage",
                status="PASS" if route["decision"] in {GREEN, RED} else "WARN",
                message=(
                    f"Triage decision={route['decision']} ({route['votes']}/{route['total']} votes, "
                    f"threshold={threshold}, refusal_threshold={route['refusal_threshold']})."
                ),
                evidence={
                    "decision": route["decision"],
                    "votes": route["votes"],
                    "total": route["total"],
                    "threshold": threshold,
                    "refusal_threshold": route["refusal_threshold"],
                    "gap_votes": route.get("gap_votes", 0),
                },
            )
        )

        receipt_id = new_receipt_id()
        receipt = build_receipt(
            primary,
            self.db,
            decision=route["decision"],
            votes=route["votes"],
            total=len(candidates),
            alternatives=top if route["decision"] == YELLOW else [],
            detail_tables=self.detail_tables or None,
            receipt_id=receipt_id,
            run_id=run_id,
            trace_id=trace_id,
            task_id=task_id,
            versions=versions,
            candidates_summary=candidates_summary,
            checks=[c.to_dict() for c in checks],
        )
        return route, receipt, render_markdown(receipt), checks
