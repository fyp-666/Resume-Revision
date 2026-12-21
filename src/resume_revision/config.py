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


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        grader_model_a=os.getenv("GRADER_MODEL_A", "gemini-3.5-flash-lite"),
        grader_model_b=os.getenv("GRADER_MODEL_B", "gemini-4-hydrogen"),
        vision_model=os.getenv("VISION_MODEL", "gemini-3.5-flash-lite"),
        rewriter_model=os.getenv("REWRITER_MODEL", "gemini-3.5-flash-lite"),
        judge_model=os.getenv("JUDGE_MODEL", "gemini-4-hydrogen"),
        has_api_key=bool(os.getenv("GEMINI_API_KEY")),
    )
