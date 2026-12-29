"""[C8] The only place that talks to a model provider. Callers only use `generate_json`.

GeminiClient     one key, one model: JSON out, small retry on transient 5xx.
OpenAIClient     the same for OpenAI's Responses API, used as Layer 3.
FailoverClient   Phase 4A: primary → Layer 1 (backup key) → Layer 2 (backup model) → Layer 3 (another provider).
build_clients()  one FailoverClient per role, with chains that can never make two independent roles share a model.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import time
from typing import Any, Protocol, TypeVar

import httpx2
from dotenv import load_dotenv
from pydantic import BaseModel

from .config import Settings
from .schemas import Usage

T = TypeVar("T", bound=BaseModel)
RETRY_CODES = {500, 503, 504}  # transient "high demand" / timeouts; 429 = quota, retrying will not help
RETRY_DELAYS_S = (2, 6)
QUICK_ERROR_S = 10  # FailoverClient: a 500/503 this fast is worth one immediate retry on the same model
SECOND_ROUND_WITHIN_S = 30  # FailoverClient: only go round again if the first round failed this quickly
log = logging.getLogger(__name__)
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


class LLMClient(Protocol):
    def generate_json(
        self, model: str, prompt: str, schema: type[T], images: list[bytes] | None = None,
        usage: list[Usage] | None = None,
    ) -> T: ...


class GeminiClient:
    provider = "gemini"

    def __init__(self, api_key: str | None = None, timeout_s: float | None = None,
                 retry_delays: tuple[float, ...] | None = None):
        """`retry_delays=()` gives up on the first error, for when a backup is waiting."""
        from google import genai
        from google.genai import errors, types

        load_dotenv()
        key = api_key or os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set (copy .env.example to .env)")
        timeout_ms = int(1000 * (timeout_s or float(os.getenv("LLM_TIMEOUT_S", "60"))))
        self._types, self._errors = types, errors
        self._delays = RETRY_DELAYS_S if retry_delays is None else retry_delays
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
        for attempt in range(len(self._delays) + 1):
            try:
                resp = self._client.models.generate_content(model=model, contents=[*parts, prompt], config=config)
                break
            except self._errors.APIError as e:
                if e.code not in RETRY_CODES or attempt == len(self._delays):
                    raise
                log.warning("%s returned %s, retry %d in %ss", model, e.code, attempt + 1, self._delays[attempt])
                time.sleep(self._delays[attempt])
        if usage is not None:
            um = getattr(resp, "usage_metadata", None)
            usage.append(Usage(
                prompt_tokens=getattr(um, "prompt_token_count", None),
                cached_tokens=getattr(um, "cached_content_token_count", None) or 0,
                output_tokens=getattr(um, "candidates_token_count", None),
            ))
        return schema.model_validate_json(_FENCE.sub("", resp.text or ""))


class OpenAIError(RuntimeError):
    def __init__(self, code: int, message: str):
        super().__init__(f"{code} {re.sub(r'sk-[^ ,]+', '[KEY]', message)}")  # a 401 quotes part of the key
        self.code = code


def strict_schema(node: Any) -> Any:
    """Pydantic's JSON schema in the form OpenAI's strict mode accepts: every field required, nothing extra."""
    if isinstance(node, list):
        return [strict_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return {"$ref": node["$ref"]}
    out = {k: ({name: strict_schema(sub) for name, sub in v.items()} if k in ("properties", "$defs") else strict_schema(v))
           for k, v in node.items() if k not in ("default", "title")}
    if "properties" in out:
        out |= {"required": list(out["properties"]), "additionalProperties": False}
    return out


class OpenAIClient:
    provider = "openai"

    def __init__(self, api_key: str, timeout_s: float = 30.0, transport: httpx2.BaseTransport | None = None):
        self._http = httpx2.Client(base_url="https://api.openai.com/v1", timeout=timeout_s, transport=transport,
                                   headers={"Authorization": f"Bearer {api_key}"})

    def generate_json(
        self, model: str, prompt: str, schema: type[T], images: list[bytes] | None = None,
        usage: list[Usage] | None = None,
    ) -> T:
        content = [{"type": "input_text", "text": prompt}]
        content += [{"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(i).decode()}
                    for i in images or []]
        r = self._http.post("/responses", json={
            "model": model, "input": [{"role": "user", "content": content}], "store": False,
            "reasoning": {"effort": "low"},
            "text": {"format": {"type": "json_schema", "name": schema.__name__, "strict": True,
                                "schema": strict_schema(schema.model_json_schema())}},
        })
        if r.is_error:
            try:
                message = r.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = "no error message"
            raise OpenAIError(r.status_code, message)
        data = r.json()
        parts = [p for item in data["output"] if item["type"] == "message" for p in item["content"]]
        if data["status"] != "completed" or any(p["type"] == "refusal" for p in parts):
            raise ValueError(f"OpenAI gave no complete answer (status {data['status']})")
        if usage is not None:
            u = data.get("usage") or {}
            usage.append(Usage(prompt_tokens=u.get("input_tokens"), output_tokens=u.get("output_tokens"),
                               cached_tokens=(u.get("input_tokens_details") or {}).get("cached_tokens") or 0))
        return schema.model_validate_json("".join(p["text"] for p in parts if p["type"] == "output_text"))


class AllLayersFailed(RuntimeError):
    pass


class FailoverClient:
    """Tries (model, key) pairs in order: primary, Layer 1 = same model on the backup key, Layer 2 = backup models,
    Layer 3 = `last_resort`, (model, key slot, client) of another provider.

    What is skipped depends on the error: a bad key rules out that key, 429 rules out that model on that key,
    anything else (overload, timeout, retired model, malformed JSON) rules out the model, since the other key
    would hit the same problem. Failures are remembered, so make one instance per role and per request: the
    second call of a request then goes straight to what worked, and the next request tries the primary again.

    Free-tier "high demand" errors (500/503) come back in ~2 s and are often gone on the next attempt, so a
    quick one is retried once on the same model before moving on, and once more if every layer failed quickly.
    """

    def __init__(self, keys: list[tuple[str, LLMClient]], backup_models: list[str] | None = None,
                 allow_fallback: bool = True, last_resort: tuple[str, str, LLMClient] | None = None):
        self.keys, self.backup_models, self.allow_fallback = keys, backup_models or [], allow_fallback
        self.last_resort = last_resort
        self._bad_keys: set[str] = set()
        self._bad_models: set[str] = set()
        self._no_quota: set[tuple[str, str]] = set()

    def _rule_out(self, model: str, slot: str, e: Exception) -> None:
        code = getattr(e, "code", None)
        if code in (401, 403) or "api key" in str(e).lower():
            self._bad_keys.add(slot)
        elif code == 429:
            self._no_quota.add((model, slot))
        else:
            self._bad_models.add(model)

    def generate_json(
        self, model: str, prompt: str, schema: type[T], images: list[bytes] | None = None,
        usage: list[Usage] | None = None,
    ) -> T:
        chain = [(m, slot, c) for m in [model, *self.backup_models] for slot, c in self.keys]
        if self.last_resort:
            chain.append(self.last_resort)
        if not self.allow_fallback:
            chain = chain[:1]
        errors: list[str] = []
        busy: set[str] = set()
        start = time.perf_counter()
        for second_round in (False, True):
            if second_round:
                if not (self.allow_fallback and busy) or time.perf_counter() - start > SECOND_ROUND_WITHIN_S:
                    break
                time.sleep(RETRY_DELAYS_S[0])
                self._bad_models -= busy
            for m, slot, client in chain:
                if self.allow_fallback and (
                    slot in self._bad_keys or m in self._bad_models or (m, slot) in self._no_quota
                ):
                    continue
                u: list[Usage] = []
                t0 = time.perf_counter()
                try:
                    try:
                        resp = client.generate_json(m, prompt, schema, images=images, usage=u)
                    except Exception as e:  # noqa: BLE001
                        quick = getattr(e, "code", None) in (500, 503) and time.perf_counter() - t0 < QUICK_ERROR_S
                        if not (quick and self.allow_fallback):
                            raise
                        log.warning("[llm] model=%s busy, one quick retry", m)
                        time.sleep(RETRY_DELAYS_S[0])
                        resp = client.generate_json(m, prompt, schema, images=images, usage=u)
                except Exception as e:  # noqa: BLE001 — every kind of failure moves on to the next layer
                    self._rule_out(m, slot, e)
                    if getattr(e, "code", None) in (500, 503):
                        busy.add(m)
                    errors.append(f"{m} ({slot} key): {type(e).__name__}: {str(e)[:200]}")
                    log.warning("[llm] failed model=%s key_slot=%s after %.1fs: %s: %s", m, slot,
                                time.perf_counter() - t0, type(e).__name__, str(e)[:120])
                    continue
                rec = u[0] if u else Usage()
                rec.provider_used, rec.model_used, rec.key_slot = getattr(client, "provider", "mock"), m, slot
                rec.fallback_triggered = (m, slot) != (model, self.keys[0][0])
                log.info("[llm] provider_used=%s model_used=%s key_slot=%s fallback_triggered=%s",
                         rec.provider_used, m, slot, rec.fallback_triggered)
                if usage is not None:
                    usage.append(rec)
                return resp
        raise AllLayersFailed(("No model answered. " if self.allow_fallback else "Fallback is off. ")
                              + ("; ".join(errors) or "Every model already failed earlier in this request."))


def build_clients(s: Settings, allow_fallback: bool = True) -> dict[str, FailoverClient]:
    """Fresh clients for one request, keyed by role. `allow_fallback=False` (Phase 5 benchmarks) uses only the
    primary key and model, with the patient timeout and retries instead."""
    chains = {
        "grader_a": [s.grader_model_a, *s.grader_a_backups], "grader_b": [s.grader_model_b, *s.grader_b_backups],
        "rewriter": [s.rewriter_model, *s.rewriter_backups], "judge": [s.judge_model, *s.judge_backups],
        "vision": [s.vision_model, *s.vision_backups],
    }
    load_dotenv()
    openai_key = os.getenv("OPENAI_API_KEY") if allow_fallback else None
    openai_models = {role: s.openai_model_b if role in ("grader_b", "judge") else s.openai_model
                     for role in chains} if openai_key else {}
    for a, b in (("grader_a", "grader_b"), ("rewriter", "judge")):
        shared = {*chains[a], openai_models.get(a)} & {*chains[b], openai_models.get(b)} - {None, ""}
        if shared:
            raise ValueError(f"{a} and {b} must stay independent but share {', '.join(sorted(shared))}: check .env")
    backup_key = os.getenv("GEMINI_API_KEY_BACKUP")
    has_backup = allow_fallback and (backup_key or any(openai_models.values()) or any(len(c) > 1 for c in chains.values()))
    fast = {"timeout_s": s.attempt_timeout_s, "retry_delays": ()} if has_backup else {}
    keys: list[tuple[str, LLMClient]] = [("primary", GeminiClient(**fast))]
    if backup_key and allow_fallback:
        keys.append(("backup", GeminiClient(api_key=backup_key, **fast)))
    openai = OpenAIClient(openai_key, s.attempt_timeout_s) if openai_key else None
    return {role: FailoverClient(keys, chain[1:], allow_fallback,
                                 (openai_models[role], "openai", openai) if openai and openai_models[role] else None)
            for role, chain in chains.items()}
