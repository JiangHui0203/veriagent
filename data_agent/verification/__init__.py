"""Plane 1B independent verification pipeline (L1 Safety, L2 Structure, L3 Contract, L4 Consensus)."""

from .consensus_router import ConsensusRouter, GREEN, RED, YELLOW, normalize_generic, normalize_strict
from .l2_structural import run_l2_structural_checks
from .l3_semantic import run_l3_contract_checks
from .pipeline import VerificationPipeline

__all__ = [
    "ConsensusRouter",
    "GREEN",
    "RED",
    "VerificationPipeline",
    "YELLOW",
    "normalize_generic",
    "normalize_strict",
    "run_l2_structural_checks",
    "run_l3_contract_checks",
]
