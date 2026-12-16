"""Public exports for the Stage 2B.2 Contradiction & Tolerance Engine."""
from app.intelligence.reasoning.contradictions import detect_contradictions
from app.intelligence.reasoning.tolerances import TOLERANCE_REGISTRY, get_tolerance

__all__ = [
    "TOLERANCE_REGISTRY",
    "detect_contradictions",
    "get_tolerance",
]
