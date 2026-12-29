"""Offline stand-in for the LLM panel (no API key, no quota).

Used by tests and by `--mock` demos. It answers the rubric with crude
keyword rules and sleeps to simulate network latency, which lets us prove
concurrency (wall ≈ max, not sum) without spending real requests.
The two mock "models" are deliberately biased differently, so they
sometimes disagree, like a real panel.
"""

from __future__ import annotations

import json
import re
import time

from pydantic import BaseModel

from ..schemas import LlmBulletGrade, LlmGradingResponse, RubricAnswers, VerifiedFacts

WEAK_STARTS = ("responsible for", "helped", "worked on", "participated", "did ", "assisted")
TOOLS = ["Python", "SQL", "FastAPI", "Redis", "PyTorch", "Airflow", "Docker", "Git", "Go", "gRPC",
         "Kubernetes", "PostgreSQL", "Terraform", "DistilBERT", "Streamlit", "PyMuPDF"]
IMPACT = re.compile(r"reduc|cut|rais|improv|increas|sav|faster|handling|flags", re.I)


class MockClient:
    def __init__(self, delay_s: float = 0.0, strict: bool = False, fail: bool = False):
        self.delay_s, self.strict, self.fail = delay_s, strict, fail

    def generate_json(self, model: str, prompt: str, schema: type[BaseModel], images=None, usage=None):
        time.sleep(self.delay_s)
        if self.fail:
            raise TimeoutError(f"mock {model} timed out")
        if schema is not LlmGradingResponse:
            return schema.model_validate({"summary": "mock layout review", "issues": []})
        bullets = json.loads(prompt.split("<<<BULLETS", 1)[1].split("BULLETS>>>", 1)[0])
        resume = prompt.split("<<<RESUME", 1)[1].split("RESUME>>>", 1)[0]
        grades = []
        for b in bullets:
            t = b["text"]
            low = t.lower()
            has_tool = any(re.search(rf"(?<!\w){re.escape(x)}(?!\w)", t) for x in TOOLS)
            ans = RubricAnswers(
                action_verb=not low.startswith(WEAK_STARTS),
                quantified=bool(re.search(r"\d", t)),
                specific_detail=has_tool,
                clear_impact=bool(IMPACT.search(t)) if self.strict else bool(IMPACT.search(t)) or has_tool,
                concise=len(t.split()) <= (20 if self.strict else 28) and "various" not in low,
            )
            grades.append(LlmBulletGrade(bullet_id=b["bullet_id"], answers=ans))
        tools = [x for x in TOOLS if re.search(rf"(?<!\w){re.escape(x)}(?!\w)", resume)]
        metrics = re.findall(r"[^.,;\n]*?\d+[%kx]?[^.,;\n]{0,25}", resume)
        metrics = [m.strip() for m in metrics if re.search(r"\d+(%|k\b| ms|,\d{3})", m)][:8]
        if not self.strict:
            tools.append("Kafka")  # a planted hallucination: must be dropped by ground_facts()
        return LlmGradingResponse(grades=grades, facts=VerifiedFacts(tools=tools, metrics=metrics))
