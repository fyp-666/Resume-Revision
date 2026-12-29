"""[C4] Fixed 2-model panel: concurrent calls + Python-side aggregation."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from ..llm_client import LLMClient
from ..schemas import (
    Bullet,
    GradedBullet,
    LlmGradingResponse,
    ModelTiming,
    ModelVote,
    PanelTiming,
    Usage,
)
from .rubric import GAP_THRESHOLD, REWRITE_THRESHOLD

log = logging.getLogger(__name__)


@dataclass
class PanelMember:
    model: str
    client: LLMClient


@dataclass
class PanelResult:
    responses: dict[str, LlmGradingResponse]  # model -> response (failed models absent)
    timing: PanelTiming


async def _call(member: PanelMember, prompt: str, t0: float) -> tuple[LlmGradingResponse | None, ModelTiming]:
    start = time.perf_counter() - t0
    log.info("[panel] %-24s start  t=%.2fs", member.model, start)
    usage: list[Usage] = []
    try:
        # SDK call is synchronous → run it in a worker thread so both calls overlap.
        resp = await asyncio.to_thread(member.client.generate_json, member.model, prompt, LlmGradingResponse,
                                       usage=usage)
        err = None
    except Exception as e:  # one model failing must not kill the whole panel
        resp, err = None, f"{type(e).__name__}: {str(e)[:200]}"
    end = time.perf_counter() - t0
    log.info("[panel] %-24s %s t=%.2fs (took %.2fs)", member.model, "done " if resp else "FAIL ", end, end - start)
    return resp, ModelTiming(
        model=member.model, start_s=round(start, 3), end_s=round(end, 3),
        duration_s=round(end - start, 3), ok=resp is not None, error=err,
        **(usage[0].model_dump(include={"provider_used", "model_used", "key_slot", "fallback_triggered"}) if usage else {}),
    )


async def run_panel_async(members: list[PanelMember], prompt: str) -> PanelResult:
    t0 = time.perf_counter()
    results = await asyncio.gather(*(_call(m, prompt, t0) for m in members))
    wall = time.perf_counter() - t0
    calls = [t for _, t in results]
    total = sum(c.duration_s for c in calls)
    longest = max(c.duration_s for c in calls)
    timing = PanelTiming(
        wall_clock_s=round(wall, 3),
        sum_of_calls_s=round(total, 3),
        max_call_s=round(longest, 3),
        # Sequential would mean wall ≈ sum. Allow 25% overhead over max().
        concurrent=len(calls) < 2 or wall < min(total, longest * 1.25 + 0.05),
        calls=calls,
    )
    log.info("[panel] wall=%.2fs  max(call)=%.2fs  sum(calls)=%.2fs  concurrent=%s",
             wall, longest, total, timing.concurrent)
    return PanelResult(
        responses={m.model: r for m, (r, _) in zip(members, results) if r is not None},
        timing=timing,
    )


def run_panel(members: list[PanelMember], prompt: str) -> PanelResult:
    return asyncio.run(run_panel_async(members, prompt))


def aggregate(bullets: list[Bullet], responses: dict[str, LlmGradingResponse], panel: list[str],
              used: dict[str, str] | None = None) -> list[GradedBullet]:
    """Average in Python and apply the routing rule.

    A wide gap forces a rewrite even when the average looks fine: [3, 5] → 4.0
    would pass an average-only rule, but the disagreement means the bullet is
    ambiguous, and a rewrite is the cheap, safe default. `used` maps a panel slot to the model that really
    answered (a backup may have stepped in), so votes name the true grader.
    """
    by_model = {m: {g.bullet_id: g for g in r.grades} for m, r in responses.items()}
    out: list[GradedBullet] = []
    for b in bullets:
        votes = [
            ModelVote(model=(used or {}).get(m, m), score=by_model[m][b.bullet_id].answers.score(), answers=by_model[m][b.bullet_id].answers)
            for m in panel
            if m in by_model and b.bullet_id in by_model[m]
        ]
        scores = [v.score for v in votes]
        reasons: list[str] = []
        if not scores:
            out.append(GradedBullet(bullet_id=b.bullet_id, text=b.text, scores=[], avg_score=None, score_gap=None,
                                    needs_rewrite=False, reasons=["ungraded: no model returned this bullet"]))
            continue
        avg = round(sum(scores) / len(scores), 2)
        gap = max(scores) - min(scores)
        if avg < REWRITE_THRESHOLD:
            reasons.append(f"avg {avg} < {REWRITE_THRESHOLD}")
        if gap >= GAP_THRESHOLD:
            reasons.append(f"models disagree (gap {gap} >= {GAP_THRESHOLD})")
        if len(scores) < len(panel):
            reasons.append("single-model score (panel incomplete)")
        jd_flags = [by_model[m][b.bullet_id].jd_relevant for m in panel if b.bullet_id in by_model.get(m, {})]
        jd_flags = [f for f in jd_flags if f is not None]
        out.append(GradedBullet(
            bullet_id=b.bullet_id, text=b.text, scores=scores, avg_score=avg, score_gap=gap,
            needs_rewrite=avg < REWRITE_THRESHOLD or gap >= GAP_THRESHOLD,
            reasons=reasons, votes=votes,
            jd_relevant=None if not jd_flags else sum(jd_flags) * 2 >= len(jd_flags),
        ))
    return out
