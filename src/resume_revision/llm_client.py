"""[C8] starter: single-key LLM wrapper (~20 lines of logic).

Deliberately minimal for Phase 1–2: one key from .env, one provider, JSON out,
plus a small retry on transient 5xx (free-tier models often answer 503 "high demand").
Phase 4A upgrades this to key → model → provider failover; callers only use
`generate_json`, so that upgrade will not touch the reader or the grader.
"""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Protocol, TypeVar

from dotenv import load_dotenv
from pydantic import BaseModel

from .schemas import Usage

T = TypeVar("T", bound=BaseModel)
RETRY_CODES = {500, 503, 504}  # transient "high demand" / timeouts; 429 = quota, retrying will not help
RETRY_DELAYS_S = (2, 6)
log = logging.getLogger(__name__)
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


class LLMClient(Protocol):
    def generate_json(
        self, model: str, prompt: str, schema: type[T], images: list[bytes] | None = None,
        usage: list[Usage] | None = None,
    ) -> T: ...


class GeminiClient:
    def __init__(self, api_key: str | None = None, timeout_s: float | None = None):
        from google import genai
        from google.genai import errors, types

        load_dotenv()
        key = api_key or os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set (copy .env.example to .env)")
        timeout_ms = int(1000 * (timeout_s or float(os.getenv("LLM_TIMEOUT_S", "60"))))
        self._types, self._errors = types, errors
        self._client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=timeout_ms))

    def generate_json(
        self, model: str, prompt: str, schema: type[T], images: list[bytes] | None = None,
        usage: list[Usage] | None = None,
    ) -> T:
        """`usage`, when given, receives this call's token counts (incl. implicitly cached prompt tokens)."""
        t = self._types
        parts = [t.Part.from_bytes(data=img, mime_type="image/png") for img in images or []]
        config = t.GenerateContentConfig(
            temperature=0, response_mime_type="application/json", response_json_schema=schema.model_json_schema()
        )
        for attempt in range(len(RETRY_DELAYS_S) + 1):
            try:
                resp = self._client.models.generate_content(model=model, contents=[*parts, prompt], config=config)
                break
            except self._errors.APIError as e:
                if e.code not in RETRY_CODES or attempt == len(RETRY_DELAYS_S):
                    raise
                log.warning("%s returned %s, retry %d in %ss", model, e.code, attempt + 1, RETRY_DELAYS_S[attempt])
                time.sleep(RETRY_DELAYS_S[attempt])
        if usage is not None:
            um = getattr(resp, "usage_metadata", None)
            usage.append(Usage(
                prompt_tokens=getattr(um, "prompt_token_count", None),
                cached_tokens=getattr(um, "cached_content_token_count", None) or 0,
                output_tokens=getattr(um, "candidates_token_count", None),
            ))
        return schema.model_validate_json(_FENCE.sub("", resp.text or ""))
