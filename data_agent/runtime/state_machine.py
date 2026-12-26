"""Explicit finite-state machine for VeriAgent execution with traced transitions."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import time
from typing import Any, Optional

from ...core.trace import UnifiedTraceWriter


class AgentState(str, Enum):
    RECEIVED = "RECEIVED"
    CONTEXT_RESOLVED = "CONTEXT_RESOLVED"
    CLARIFICATION_NEEDED = "CLARIFICATION_NEEDED"
    EVIDENCE_REUSED = "EVIDENCE_REUSED"
    PLANNING = "PLANNING"
    SAFE_STOP_PENDING = "SAFE_STOP_PENDING"
    GENERATING = "GENERATING"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    RECOVERING = "RECOVERING"
    FINALIZING = "FINALIZING"
    ROUTING = "ROUTING"
    DELIVERED_GREEN = "DELIVERED_GREEN"
    DELIVERED_YELLOW = "DELIVERED_YELLOW"
    DELIVERED_RED = "DELIVERED_RED"
    FAILED = "FAILED"


TERMINAL_STATES: frozenset[AgentState] = frozenset(
    {
        AgentState.CLARIFICATION_NEEDED,
        AgentState.EVIDENCE_REUSED,
        AgentState.DELIVERED_GREEN,
        AgentState.DELIVERED_YELLOW,
        AgentState.DELIVERED_RED,
        AgentState.FAILED,
    }
)

ALLOWED_TRANSITIONS: dict[AgentState, frozenset[AgentState]] = {
    AgentState.RECEIVED: frozenset({AgentState.CONTEXT_RESOLVED, AgentState.PLANNING, AgentState.FAILED}),
    AgentState.CONTEXT_RESOLVED: frozenset(
        {
            AgentState.CLARIFICATION_NEEDED,
            AgentState.EVIDENCE_REUSED,
            AgentState.PLANNING,
            AgentState.FAILED,
        }
    ),
    AgentState.PLANNING: frozenset(
        {
            AgentState.SAFE_STOP_PENDING,
            AgentState.GENERATING,
            AgentState.RECOVERING,
            AgentState.FAILED,
        }
    ),
    AgentState.SAFE_STOP_PENDING: frozenset({AgentState.ROUTING, AgentState.DELIVERED_RED, AgentState.FAILED}),
    AgentState.GENERATING: frozenset({AgentState.EXECUTING, AgentState.RECOVERING, AgentState.ROUTING, AgentState.FAILED}),
    AgentState.EXECUTING: frozenset({AgentState.VERIFYING, AgentState.RECOVERING, AgentState.FAILED}),
    AgentState.VERIFYING: frozenset({AgentState.FINALIZING, AgentState.RECOVERING, AgentState.ROUTING, AgentState.FAILED}),
    AgentState.RECOVERING: frozenset({AgentState.PLANNING, AgentState.GENERATING, AgentState.FAILED}),
    AgentState.FINALIZING: frozenset({AgentState.ROUTING, AgentState.RECOVERING, AgentState.FAILED}),
    AgentState.ROUTING: frozenset(
        {
            AgentState.DELIVERED_GREEN,
            AgentState.DELIVERED_YELLOW,
            AgentState.DELIVERED_RED,
            AgentState.FAILED,
        }
    ),
    **{state: frozenset() for state in TERMINAL_STATES},
}


class InvalidStateTransitionError(RuntimeError):
    """Raised when an execution attempts an illegal state machine transition."""


@dataclass(frozen=True)
class TransitionRecord:
    from_state: str
    to_state: str
    trigger: str
    reason: str
    elapsed_ms: float
    error: Optional[str] = None


class StateMachineTracker:
    """Enforce legal state transitions and emit structured trace events on every step."""

    def __init__(
        self,
        *,
        initial: AgentState = AgentState.RECEIVED,
        trace_writer: Optional[UnifiedTraceWriter] = None,
    ) -> None:
        self._state = initial
        self._trace_writer = trace_writer
        self._step_started = time.monotonic()
        self._history: list[TransitionRecord] = []

    @property
    def state(self) -> AgentState:
        return self._state

    @property
    def is_terminal(self) -> bool:
        return self._state in TERMINAL_STATES

    @property
    def history(self) -> tuple[TransitionRecord, ...]:
        return tuple(self._history)

    def transition(
        self,
        target: AgentState,
        *,
        trigger: str,
        reason: str = "",
        error: Optional[str] = None,
        step: Optional[int] = None,
        extra: Optional[dict[str, Any]] = None,
    ) -> TransitionRecord:
        if target not in ALLOWED_TRANSITIONS[self._state]:
            raise InvalidStateTransitionError(
                f"Illegal transition {self._state.value} -> {target.value} (trigger={trigger!r})"
            )
        now = time.monotonic()
        elapsed_ms = round((now - self._step_started) * 1000.0, 2)
        self._step_started = now
        rec = TransitionRecord(
            from_state=self._state.value,
            to_state=target.value,
            trigger=trigger,
            reason=reason,
            elapsed_ms=elapsed_ms,
            error=error,
        )
        self._history.append(rec)
        self._state = target

        if self._trace_writer is not None:
            status = "error" if target == AgentState.FAILED or error else "info"
            self._trace_writer.emit(
                event_type="state_transition",
                step=step,
                status=status,
                summary=f"{rec.from_state} -> {rec.to_state} ({trigger})",
                data={
                    "from_state": rec.from_state,
                    "to_state": rec.to_state,
                    "trigger": rec.trigger,
                    "reason": rec.reason,
                    "elapsed_ms": rec.elapsed_ms,
                    **({"error": rec.error} if rec.error else {}),
                    **(extra or {}),
                },
            )
        return rec
