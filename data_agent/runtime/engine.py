"""Unified Plane 1A AgentRuntime entry point accepting Kernel L0 TaskContract."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from ...core.contracts import TaskContract
from ...core.ids import new_run_id, new_trace_id
from ..harness.routing import GREEN, RED
from ..tools.registry import create_registry
from ..workspace import Workspace, WorkspaceManager
from .state_machine import AgentState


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
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
        run_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        write_trace: bool = True,
    ) -> RuntimeOutcome:
        ws = self._resolve_workspace(contract.workspace_id, workspace)
        effective_run_id = run_id or new_run_id()
        effective_trace_id = trace_id or new_trace_id()
        effective_trace_root = (self.trace_root or ws.traces_dir) if write_trace else None

        if contract.execution_mode == "voting_harness":
            from ..harness.generic_runtime import analyze_question

            out = analyze_question(
                ws,
                client,
                contract.question,
                n_samples=contract.n_samples,
                threshold=contract.vote_threshold,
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
                enable_l2_repair=enable_l2_repair,
            )
            decision = out["delivery"]["decision"]
            final_state = (
                AgentState.DELIVERED_GREEN.value
                if decision == GREEN
                else (AgentState.DELIVERED_RED.value if decision == RED else AgentState.DELIVERED_YELLOW.value)
            )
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
            )

        if contract.execution_mode == "fixed_stage":
            from ..runner.minimal_runner import DataAgentRunner

            profile = "v2" if contract.profile == "v2" else "baseline"
            runner = DataAgentRunner(
                llm_client=client,
                tool_registry=create_registry(ws.database_path),
                trace_root=effective_trace_root or ws.traces_dir,
                max_model_requests=contract.max_model_requests,
                optimization_profile=profile,
                enable_rag=contract.enable_rag,
            )
            res = runner.run(
                run_id=effective_run_id,
                task_id=contract.task_id,
                question=contract.question,
            )
            decision = (
                GREEN
                if res.status == "SUCCESS"
                else (RED if res.status == "STOP_WITH_DATA_GAP" else "FAILED")
            )
            final_state = (
                AgentState.DELIVERED_GREEN.value
                if res.status == "SUCCESS"
                else (AgentState.DELIVERED_RED.value if res.status == "STOP_WITH_DATA_GAP" else AgentState.FAILED.value)
            )
            return RuntimeOutcome(
                task_id=contract.task_id,
                run_id=res.run_id,
                trace_id=effective_trace_id,
                execution_mode=contract.execution_mode,
                final_state=final_state,
                decision=decision,
                answer=res.final_answer,
                receipt=None,
                trace_path=res.trace_path,
                raw_output={"status": res.status, "summary_path": str(res.summary_path)},
            )

        if contract.execution_mode == "tool_loop":
            from ..runner.tool_calling import ToolCallingRunner

            runner = ToolCallingRunner(
                llm_client=client,
                database=ws.database_path,
                trace_root=effective_trace_root or ws.traces_dir,
                enable_rag=contract.enable_rag,
            )
            res = runner.run(
                run_id=effective_run_id,
                task_id=contract.task_id,
                question=contract.question,
            )
            decision = (
                GREEN
                if res.status == "SUCCESS"
                else (RED if res.status == "STOP_WITH_DATA_GAP" else "FAILED")
            )
            final_state = (
                AgentState.DELIVERED_GREEN.value
                if res.status == "SUCCESS"
                else (AgentState.DELIVERED_RED.value if res.status == "STOP_WITH_DATA_GAP" else AgentState.FAILED.value)
            )
            return RuntimeOutcome(
                task_id=contract.task_id,
                run_id=res.run_id,
                trace_id=effective_trace_id,
                execution_mode=contract.execution_mode,
                final_state=final_state,
                decision=decision,
                answer=res.final_answer,
                receipt=None,
                trace_path=res.trace_path,
                raw_output={"status": res.status, "summary_path": str(res.summary_path)},
            )

        raise ValueError(f"Unsupported execution_mode: {contract.execution_mode!r}")
