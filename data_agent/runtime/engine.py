"""Unified Plane 1A AgentRuntime entry point accepting Kernel L0 TaskContract."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
import tempfile
from typing import Any, Callable, Iterator, Optional

from ...core.contracts import TaskContract
from ...core.ids import new_run_id, new_trace_id
from ..harness.routing import GREEN, RED
from ..tools.registry import create_registry
from ..workspace import Workspace, WorkspaceManager
from .state_machine import AgentState, StateMachineTracker


@dataclass(frozen=True)
class RuntimeOutcome:
    task_id: str
    run_id: str
    trace_id: str
    execution_mode: str
    final_state: str
    decision: str
    answer: Optional[dict[str, Any]]
    receipt: Optional[dict[str, Any]]
    trace_path: Optional[Path]
    raw_output: dict[str, Any]
    receipt_id: Optional[str] = None
    state_transitions: tuple[dict[str, Any], ...] = ()


@contextmanager
def _trace_root_context(write_trace: bool, persistent_root: Path) -> Iterator[Path]:
    """Yield persistent trace root when enabled, or an ephemeral auto-cleaned directory."""
    if write_trace:
        yield persistent_root
        return
    with tempfile.TemporaryDirectory(prefix="veriagent_ephemeral_trace_") as tmp_dir:
        yield Path(tmp_dir)


def _complete_tracker_for_status(
    tracker: StateMachineTracker,
    status: str,
    answer: Optional[dict[str, Any]],
) -> None:
    if status == "SUCCESS":
        tracker.transition(AgentState.GENERATING, trigger="runner_sql_generation")
        tracker.transition(AgentState.EXECUTING, trigger="runner_sql_execution")
        tracker.transition(AgentState.VERIFYING, trigger="runner_verification")
        tracker.transition(AgentState.FINALIZING, trigger="runner_answer_finalized")
        tracker.transition(AgentState.ROUTING, trigger="runner_completed")
        tracker.transition(AgentState.DELIVERED_GREEN, trigger="runner_success")
    elif status == "STOP_WITH_DATA_GAP":
        tracker.transition(AgentState.SAFE_STOP_PENDING, trigger="data_gap_detected")
        tracker.transition(AgentState.DELIVERED_RED, trigger="runner_safe_stop")
    else:
        err = None
        if isinstance(answer, dict):
            err = answer.get("error") or answer.get("error_type")
        tracker.transition(
            AgentState.FAILED,
            trigger="runner_failed",
            reason=f"status={status}",
            error=str(err) if err else status,
        )


class AgentRuntime:
    """Single facade orchestrating fixed_stage, voting_harness, and tool_loop strategies."""

    def __init__(
        self,
        *,
        workspace_manager: Optional[WorkspaceManager] = None,
        trace_root: Optional[Path] = None,
    ) -> None:
        self.workspace_manager = workspace_manager or WorkspaceManager()
        self.trace_root = Path(trace_root) if trace_root is not None else None

    def _resolve_workspace(self, workspace_id: str, workspace: Optional[Workspace]) -> Workspace:
        if workspace is not None:
            return workspace
        return self.workspace_manager.get(workspace_id)

    def execute(
        self,
        contract: TaskContract,
        client: Any,
        *,
        workspace: Optional[Workspace] = None,
        escalate_client: Any = None,
        timeout: float = 5.0,
        enable_l2_repair: bool = True,
        enable_l3_repair: bool = True,
        enable_verifier_repair: Optional[bool] = None,
        refusal_threshold: Optional[int] = None,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
        run_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        write_trace: bool = True,
    ) -> RuntimeOutcome:
        ws = self._resolve_workspace(contract.workspace_id, workspace)
        effective_run_id = run_id or new_run_id()
        effective_trace_id = trace_id or new_trace_id()
        persistent_trace_root = self.trace_root or ws.traces_dir
        effective_trace_root = persistent_trace_root if write_trace else None

        if contract.execution_mode == "voting_harness":
            from ..harness.generic_runtime import analyze_question

            eff_l2 = enable_l2_repair if enable_verifier_repair is None else bool(enable_verifier_repair)
            eff_l3 = enable_l3_repair if enable_verifier_repair is None else bool(enable_verifier_repair)
            out = analyze_question(
                ws,
                client,
                contract.question,
                n_samples=contract.n_samples,
                threshold=contract.vote_threshold,
                refusal_threshold=refusal_threshold,
                escalate_client=escalate_client,
                timeout=timeout,
                on_event=on_event,
                run_id=effective_run_id,
                trace_id=effective_trace_id,
                task_id=contract.task_id,
                trace_root=effective_trace_root,
                conversation_id=contract.conversation_id,
                turn_id=contract.turn_id,
                versions=contract.versions.to_dict(),
                enable_l2_repair=eff_l2,
                enable_l3_repair=eff_l3,
            )
            decision = out["delivery"]["decision"]
            final_state = (
                AgentState.DELIVERED_GREEN.value
                if decision == GREEN
                else (AgentState.DELIVERED_RED.value if decision == RED else AgentState.DELIVERED_YELLOW.value)
            )
            final_receipt_id = out.get("final_receipt_id") or out.get("receipt_id")
            return RuntimeOutcome(
                task_id=contract.task_id,
                run_id=effective_run_id,
                trace_id=effective_trace_id,
                execution_mode=contract.execution_mode,
                final_state=final_state,
                decision=decision,
                answer=out.get("answer"),
                receipt=out.get("receipt"),
                trace_path=Path(out["trace_path"]) if out.get("trace_path") else None,
                raw_output=out,
                receipt_id=final_receipt_id,
                state_transitions=tuple(out.get("state_transitions") or ()),
            )

        if contract.execution_mode == "fixed_stage":
            from ..runner.minimal_runner import DataAgentRunner

            tracker = StateMachineTracker()
            tracker.transition(AgentState.PLANNING, trigger="runner_started", reason="mode=fixed_stage")
            profile = "v2" if contract.profile == "v2" else "baseline"
            with _trace_root_context(write_trace, persistent_trace_root) as run_trace_root:
                runner = DataAgentRunner(
                    llm_client=client,
                    tool_registry=create_registry(ws.database_path),
                    trace_root=run_trace_root,
                    max_model_requests=contract.max_model_requests,
                    optimization_profile=profile,
                    enable_rag=contract.enable_rag,
                )
                try:
                    res = runner.run(
                        run_id=effective_run_id,
                        task_id=contract.task_id,
                        question=contract.question,
                        trace_id=effective_trace_id,
                    )
                except Exception as exc:
                    tracker.transition(AgentState.FAILED, trigger="runner_exception", error=str(exc))
                    raise
            _complete_tracker_for_status(tracker, res.status, res.final_answer)
            decision = (
                GREEN
                if res.status == "SUCCESS"
                else (RED if res.status == "STOP_WITH_DATA_GAP" else "FAILED")
            )
            transitions = tuple(asdict(t) for t in tracker.history)
            return RuntimeOutcome(
                task_id=contract.task_id,
                run_id=res.run_id,
                trace_id=res.trace_id or effective_trace_id,
                execution_mode=contract.execution_mode,
                final_state=tracker.state.value,
                decision=decision,
                answer=res.final_answer,
                receipt=None,
                trace_path=res.trace_path if write_trace else None,
                raw_output={
                    "status": res.status,
                    "trace_id": res.trace_id or effective_trace_id,
                    "summary_path": str(res.summary_path) if write_trace else None,
                    "state_transitions": list(transitions),
                },
                receipt_id=None,
                state_transitions=transitions,
            )

        if contract.execution_mode == "tool_loop":
            from ..runner.tool_calling import ToolCallingRunner

            tracker = StateMachineTracker()
            tracker.transition(AgentState.PLANNING, trigger="runner_started", reason="mode=tool_loop")
            with _trace_root_context(write_trace, persistent_trace_root) as run_trace_root:
                runner = ToolCallingRunner(
                    llm_client=client,
                    database=ws.database_path,
                    trace_root=run_trace_root,
                    enable_rag=contract.enable_rag,
                )
                try:
                    res = runner.run(
                        run_id=effective_run_id,
                        task_id=contract.task_id,
                        question=contract.question,
                        trace_id=effective_trace_id,
                    )
                except Exception as exc:
                    tracker.transition(AgentState.FAILED, trigger="runner_exception", error=str(exc))
                    raise
            _complete_tracker_for_status(tracker, res.status, res.final_answer)
            decision = (
                GREEN
                if res.status == "SUCCESS"
                else (RED if res.status == "STOP_WITH_DATA_GAP" else "FAILED")
            )
            transitions = tuple(asdict(t) for t in tracker.history)
            return RuntimeOutcome(
                task_id=contract.task_id,
                run_id=res.run_id,
                trace_id=res.trace_id or effective_trace_id,
                execution_mode=contract.execution_mode,
                final_state=tracker.state.value,
                decision=decision,
                answer=res.final_answer,
                receipt=None,
                trace_path=res.trace_path if write_trace else None,
                raw_output={
                    "status": res.status,
                    "trace_id": res.trace_id or effective_trace_id,
                    "summary_path": str(res.summary_path) if write_trace else None,
                    "state_transitions": list(transitions),
                },
                receipt_id=None,
                state_transitions=transitions,
            )

        raise ValueError(f"Unsupported execution_mode: {contract.execution_mode!r}")
