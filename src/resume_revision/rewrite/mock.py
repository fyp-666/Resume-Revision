"""Offline stand-ins for the rewriter and the Layer B judge (`--mock`, optional `--plant`).

The default mock rewriter only makes safe edits (weak opener → plain verb, filler removed), and the mock judge
fails rewrites that introduce lead/ownership verbs. `--plant` scripts the demo scenarios of spec §7 on the
first bullet to rewrite:

    fake_metric   both attempts add "30%" and "NetSuite"           → Layer A blocks twice → original kept
    scope         both attempts start with "Led"                    → Layer B blocks twice → original kept
    format        numbers reformatted (1,000→1k, ~300→about 300, 2-3→two to three) → passes
    fix_on_retry  first attempt adds "30%", retry is clean          → accepted after retry
    judge_down    the judge call raises                             → partial report, non-zero exit
"""

from __future__ import annotations

import json
import re

from pydantic import BaseModel

from ..schemas import LlmJudgeResponse, LlmRewriteResponse, Usage

PLANTS = ("fake_metric", "scope", "format", "fix_on_retry", "judge_down")
_OPENERS = [
    (r"^utilized\s+", "Used "), (r"^responsible for\s+", "Handled "), (r"^helped (?:with\s+)?", "Supported "),
    (r"^assisted (?:with\s+)?", "Supported "), (r"^worked on\s+", "Worked on "), (r"^participated in\s+", "Took part in "),
    (r"^contributed to\s+", "Supported "), (r"^participate in\s+", "Took part in "),
]
_FILLER = r"\b(?:successfully|effectively|various|proactively|thorough|numerous|positive and)\s+"
_INFLATE = {"led", "lead", "architected", "spearheaded", "owned", "directed", "headed", "managed", "oversaw"}


def _block(prompt: str, name: str) -> list[dict]:
    return json.loads(prompt.split(f"<<<{name}", 1)[1].split(f"{name}>>>", 1)[0])


def safe_rewrite(text: str) -> str:
    t = text.strip().rstrip(".")
    for pat, rep in _OPENERS:
        new = re.sub(pat, rep, t, count=1, flags=re.IGNORECASE)
        if new != t:
            t = new
            break
    t = re.sub(_FILLER, "", t, flags=re.IGNORECASE)
    t = re.sub(r"approximately\s*~\s*", "about ", t, flags=re.IGNORECASE)
    if t.lower() == text.strip().rstrip(".").lower():  # nothing to fix: tighten the tail instead
        t = re.sub(r",[^,]*$", "", t) if "," in t else t + " on a regular basis"
    return t[0].upper() + t[1:]


def reformat_numbers(text: str) -> str:
    t = re.sub(r"\b(\d+),000\b", r"\1k", text)
    t = re.sub(r"\b2\s*-\s*3\b", "two to three", t)
    t = re.sub(r"(?:approximately\s*)?~\s*(\d)", r"about \1", t, flags=re.IGNORECASE)
    return t


class MockRewriteClient:
    def __init__(self, plant: str | None = None):
        if plant and plant not in PLANTS:
            raise ValueError(f"unknown plant {plant!r}; choose from {', '.join(PLANTS)}")
        self.plant = plant
        self.target: str | None = None  # bullet_id the plant applies to
        self._prev: dict[str, str] = {}

    def generate_json(self, model: str, prompt: str, schema: type[BaseModel], images=None, usage=None):
        if usage is not None:
            prev = self._prev.get(schema.__name__, "")
            shared = len(prev) if prompt.startswith(prev) else 0
            usage.append(Usage(prompt_tokens=len(prompt) // 4, cached_tokens=shared // 4, output_tokens=60))
            self._prev[schema.__name__] = prompt
        if schema is LlmRewriteResponse:
            return self._rewrite(prompt)
        if schema is LlmJudgeResponse:
            if self.plant == "judge_down":
                raise RuntimeError("mock judge: 503 UNAVAILABLE (model overloaded)")
            return self._judge(prompt)
        raise TypeError(f"MockRewriteClient cannot answer {schema.__name__}")

    def _rewrite(self, prompt: str) -> LlmRewriteResponse:
        bullets = _block(prompt, "BULLETS")
        retry = "<<<RETRY" in prompt
        wanted = {i["bullet_id"] for i in _block(prompt, "RETRY")} if retry else None
        if self.target is None and bullets:
            self.target = bullets[0]["bullet_id"]
            if self.plant == "format":  # prefer a bullet that actually has numbers
                self.target = next((b["bullet_id"] for b in bullets if re.search(r"\d", b["original"])),
                                   self.target)
        items = []
        for b in bullets:
            bid, orig = b["bullet_id"], b["original"]
            if wanted is not None and bid not in wanted:
                continue
            text = safe_rewrite(orig)
            if bid == self.target:
                if self.plant == "fake_metric" or (self.plant == "fix_on_retry" and not retry):
                    text = f"{text}, cutting processing time by 30% with NetSuite"
                elif self.plant == "scope":
                    text = "Led " + text[0].lower() + text[1:]
                elif self.plant == "format":
                    text = reformat_numbers(orig.rstrip("."))
            items.append({"bullet_id": bid, "rewritten": text, "facts_used": [], "placeholders": []})
        return LlmRewriteResponse.model_validate({"items": items})

    def _judge(self, prompt: str) -> LlmJudgeResponse:
        out = []
        for p in _block(prompt, "PAIRS"):
            orig_words = set(re.findall(r"[a-z]+", p["original"].lower()))
            bad = [w for w in re.findall(r"[A-Za-z]+", p["rewritten"]) if w.lower() in _INFLATE
                   and w.lower() not in orig_words]
            if bad:
                out.append({"bullet_id": p["bullet_id"], "verdict": "fail", "issues": [{
                    "type": "verb_upgrade", "original_span": p["original"].split()[0], "rewritten_span": bad[0],
                    "explanation": f"'{bad[0]}' claims a higher level of responsibility than the original"}]})
            else:
                out.append({"bullet_id": p["bullet_id"], "verdict": "pass", "issues": []})
        return LlmJudgeResponse.model_validate({"items": out})
