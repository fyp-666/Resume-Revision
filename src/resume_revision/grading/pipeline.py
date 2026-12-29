"""[C4] Phase 2 orchestration: ReaderReport (+ optional JD) → GradingReport."""

from __future__ import annotations

from ..schemas import GradingReport, ReaderReport
from .facts import ground_facts
from .panel import PanelMember, aggregate, run_panel
from .rubric import ROUTING_RULE, build_prompt


class PanelFailed(RuntimeError):
    pass


def grade_resume(report: ReaderReport, members: list[PanelMember], jd: str | None = None) -> GradingReport:
    if not report.bullets:
        hint = (
            "the PDF has no usable text layer (ATS would see a blank page)"
            if report.ats.status in {"image_only", "garbled"}
            else "no bullet points were detected under Experience/Projects/Leadership "
            "(paragraph-style or sidebar resume?)"
        )
        raise ValueError(f"Nothing to grade in {report.resume_id}: {hint}.")
    panel = [m.model for m in members]
    prompt = build_prompt(report.bullets, report.scrubbed_text, jd)
    result = run_panel(members, prompt)
    if not result.responses:
        errs = "; ".join(f"{c.model}: {c.error}" for c in result.timing.calls)
        raise PanelFailed(f"All panel models failed: {errs}")

    bullets = aggregate(report.bullets, result.responses, panel,
                        used={c.model: c.model_used for c in result.timing.calls if c.model_used})
    facts, dropped = ground_facts([r.facts for r in result.responses.values()], report.scrubbed_text)
    return GradingReport(
        resume_id=report.resume_id,
        panel=panel,
        routing_rule=ROUTING_RULE,
        panel_complete=len(result.responses) == len(members),
        bullets=bullets,
        verified_facts=facts,
        dropped_facts=dropped,
        timing=result.timing,
        jd_provided=bool(jd),
    )
