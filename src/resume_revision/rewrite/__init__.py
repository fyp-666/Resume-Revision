"""[C5] Phase 3: batch rewrite + two-layer fact gate (Python Layer A + independent LLM Layer B) + bounded retry."""
from .pipeline import ModelRole, rewrite_resume

__all__ = ["ModelRole", "rewrite_resume"]
