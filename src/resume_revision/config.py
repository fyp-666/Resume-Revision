"""Settings read from .env (with safe defaults)."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    grader_model_a: str
    grader_model_b: str
    vision_model: str
    rewriter_model: str
    judge_model: str
    has_api_key: bool
    # Layer 2 backups, tried in order. Grader A/B and rewriter/judge must not share any model.
    grader_a_backups: tuple[str, ...] = ()
    grader_b_backups: tuple[str, ...] = ()
    rewriter_backups: tuple[str, ...] = ()
    judge_backups: tuple[str, ...] = ()
    vision_backups: tuple[str, ...] = ()
    attempt_timeout_s: float = 30.0
    # Layer 3 (OpenAI). Two models, because grader A/B and rewriter/judge must stay different here as well.
    openai_model: str = ""  # grader A, rewriter, vision
    openai_model_b: str = ""  # grader B, judge


def _models(name: str, default: str) -> tuple[str, ...]:
    """Comma-separated list; an empty value in .env means "no backup"."""
    return tuple(m.strip() for m in os.getenv(name, default).split(",") if m.strip())


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        grader_model_a=os.getenv("GRADER_MODEL_A", "gemini-3.5-flash-lite"),
        grader_model_b=os.getenv("GRADER_MODEL_B", "gemini-3.1-flash-lite"),
        vision_model=os.getenv("VISION_MODEL", "gemini-3.5-flash-lite"),
        rewriter_model=os.getenv("REWRITER_MODEL", "gemini-3.5-flash-lite"),
        judge_model=os.getenv("JUDGE_MODEL", "gemini-3.1-flash-lite"),
        has_api_key=bool(os.getenv("GEMINI_API_KEY")),
        grader_a_backups=_models("GRADER_MODEL_A_BACKUPS", "gemma-4-31b-it"),
        grader_b_backups=_models("GRADER_MODEL_B_BACKUPS", "gemma-4-26b-a4b-it"),
        rewriter_backups=_models("REWRITER_MODEL_BACKUPS", "gemma-4-31b-it"),
        judge_backups=_models("JUDGE_MODEL_BACKUPS", "gemma-4-26b-a4b-it"),
        vision_backups=_models("VISION_MODEL_BACKUPS", "gemini-3.1-flash-lite"),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-6-luna").strip(),
        openai_model_b=os.getenv("OPENAI_MODEL_B", "gpt-5.6-luna").strip(),
        attempt_timeout_s=float(os.getenv("LLM_ATTEMPT_TIMEOUT_S", "30")),
    )
