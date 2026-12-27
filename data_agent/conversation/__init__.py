"""Multi-turn verifiable conversation layer for VeriAgent."""

from .ambiguity import (
    AmbiguityFinding,
    AmbiguityReport,
    ClarificationOption,
    apply_clarification_option,
    detect_ambiguities,
)
from .engine import ConversationEngine
from .models import (
    AnalysisContext,
    ConversationState,
    FAILURE_CATEGORIES,
    IntentRoute,
    TurnRecord,
    TurnTrace,
    VALID_EXECUTION_PATHS,
    VALID_INTENTS,
)
from .resolver import build_tiered_memory, resolve_context, select_base_context
from .router import can_answer_from_verified_table, enforce_execution_policy, route_followup
from .store import ConversationStore, compute_workspace_fingerprints

__all__ = [
    "AnalysisContext",
    "ConversationEngine",
    "ConversationState",
    "ConversationStore",
    "FAILURE_CATEGORIES",
    "IntentRoute",
    "TurnRecord",
    "TurnTrace",
    "VALID_EXECUTION_PATHS",
    "VALID_INTENTS",
    "build_tiered_memory",
    "can_answer_from_verified_table",
    "compute_workspace_fingerprints",
    "enforce_execution_policy",
    "resolve_context",
    "route_followup",
    "select_base_context",
]
