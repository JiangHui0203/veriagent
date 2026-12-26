"""Plane 1A unified Agent Runtime: state machine, recovery manager, context assembler, and facade."""

from .context_assembler import DEFAULT_CONTEXT_WINDOW, conservative_tokens, fit_rows_to_window
from .engine import AgentRuntime, RuntimeOutcome
from .recovery import NON_RETRYABLE_ERROR_TYPES, RecoveryDecision, RecoveryManager
from .state_machine import (
    ALLOWED_TRANSITIONS,
    AgentState,
    InvalidStateTransitionError,
    StateMachineTracker,
    TERMINAL_STATES,
    TransitionRecord,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "AgentRuntime",
    "AgentState",
    "DEFAULT_CONTEXT_WINDOW",
    "InvalidStateTransitionError",
    "NON_RETRYABLE_ERROR_TYPES",
    "RecoveryDecision",
    "RecoveryManager",
    "RuntimeOutcome",
    "StateMachineTracker",
    "TERMINAL_STATES",
    "TransitionRecord",
    "conservative_tokens",
    "fit_rows_to_window",
]
