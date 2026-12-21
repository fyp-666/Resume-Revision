"""Merge both models' fact lists and keep only facts grounded in the resume text.

"verified" means verified *against the source text by Python*, not "an LLM
said so". Phase 3's fact gate trusts this list, so a hallucinated fact here
would let a hallucinated rewrite pass later.
"""

from __future__ import annotations

import re

from ..rewrite.normalize import extract_quantities
from ..schemas import DroppedFact, VerifiedFacts

# Spelled-out quantities count as metrics too ("ten schools", "twice a week", "six months early").
_NUM_WORDS = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|fifty|"
    r"hundred|thousand|million|billion|dozen|twice|double[ds]?|tripled?|half)\b",
    re.IGNORECASE,
)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower()).strip()


def _numbers(s: str) -> set[str]:
    """Numbers as canonical values, shared with the Phase 3 fact gate: "1,000" == "1k" == "one thousand"."""
    vals = {v for q in extract_quantities(s) for v in (q.low, q.high)}
    return {format(v.normalize(), "f") for v in vals}


def _dedupe(values: list[str]) -> list[str]:
    seen: dict[str, str] = {}
    for v in values:
        v = v.strip()
        if v and _norm(v) not in seen:
            seen[_norm(v)] = v
    return list(seen.values())


def ground_facts(candidates: list[VerifiedFacts], source_text: str) -> tuple[VerifiedFacts, list[DroppedFact]]:
    text = _norm(source_text)
    text_numbers = _numbers(source_text)
    out = VerifiedFacts()
    dropped: list[DroppedFact] = []

    for cat in ("tools", "projects"):
        for v in _dedupe([x for c in candidates for x in getattr(c, cat)]):
            if "[" in v and "]" in v:
                dropped.append(DroppedFact(category=cat, value=v, reason="placeholder / PII"))
            elif re.search(rf"(?<!\w){re.escape(_norm(v))}(?!\w)", text):
                getattr(out, cat).append(v)
            else:
                dropped.append(DroppedFact(category=cat, value=v, reason="not found in resume text"))

    for v in _dedupe([x for c in candidates for x in c.metrics]):
        nums = _numbers(v)
        words = {w.lower() for w in _NUM_WORDS.findall(v)}
        if not nums and not words:
            dropped.append(DroppedFact(category="metrics", value=v, reason="metric has no number"))
        elif not nums:  # spelled-out quantity: each number word must appear in the text
            missing_w = sorted(w for w in words if not re.search(rf"\b{w}\b", text))
            if missing_w:
                dropped.append(DroppedFact(category="metrics", value=v, reason=f"quantity not in resume: {', '.join(missing_w)}"))
            else:
                out.metrics.append(v)
        elif not nums <= text_numbers:
            missing = ", ".join(sorted(nums - text_numbers))
            dropped.append(DroppedFact(category="metrics", value=v, reason=f"number(s) not in resume: {missing}"))
        else:
            out.metrics.append(v)

    # Keep metrics meaningful: "40%" or "1" alone carries no context for Phase 3,
    # and "40%" is redundant next to "reducing API latency by 40%".
    kept: list[str] = []
    for v in out.metrics:
        bare = not re.search(r"[A-Za-z\u4e00-\u9fff]", v.replace("k", "").replace("x", ""))
        inside = any(_norm(v) != _norm(o) and _norm(v) in _norm(o) for o in out.metrics)
        if bare or inside:
            dropped.append(DroppedFact(category="metrics", value=v,
                                       reason="bare number, no context" if bare else "contained in a longer metric"))
        else:
            kept.append(v)
    out.metrics = kept
    return out, dropped
