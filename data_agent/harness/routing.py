"""Execution voting, independent of references and presentation order (delegates to ConsensusRouter)."""
from __future__ import annotations

from ..verification.consensus_router import (
    ConsensusRouter,
    GREEN,
    RED,
    YELLOW,
    normalize_strict as normalized,
)

_STRICT_ROUTER = ConsensusRouter(mode="strict")


def clusters(candidates, *, executed=False):
    return _STRICT_ROUTER.clusters(candidates, executed=executed)


def decide(candidates, threshold, *, refusal_threshold=None):
    return _STRICT_ROUTER.decide(candidates, threshold, refusal_threshold=refusal_threshold)


__all__ = ["GREEN", "RED", "YELLOW", "clusters", "decide", "normalized"]
