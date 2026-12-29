"""Human-readable rewrite report (Markdown) and output file naming (spec §5.3, §7)."""

from __future__ import annotations

from pathlib import Path

from ..schemas import RewriteReport

_STATUS = {
    "accepted": "accepted",
    "accepted_after_retry": "accepted after 1 retry",
    "fallback_original": "kept original (rewrite failed the checks twice)",
    "not_finished": "kept original (NOT FINISHED: run stopped before this bullet was checked)",
}


def output_paths(json_path: str | Path, completed: bool) -> tuple[Path, Path]:
    """x.phase3.json → (x.phase3.json, x.phase3.md); partial → x.phase3.partial.json / .md."""
    p = Path(json_path)
    stem = p.name[: -len(p.suffix)] if p.suffix else p.name
    if not completed:
        stem += ".partial"
    return p.with_name(stem + ".json"), p.with_name(stem + ".md")


def _who(c) -> str:
    """The model that answered, and which one it stood in for."""
    return f"{c.model_used} (fallback for {c.model}, {c.key_slot} key)" if c.fallback_triggered else c.model


def render_markdown(r: RewriteReport) -> str:
    s = r.stats
    out: list[str] = []
    if not r.completed and r.failure:
        f = r.failure
        out += [
            f"> **INCOMPLETE — the run stopped at step `{f.failed_step}`"
            f" (model `{f.model or 'local Layer A'}`).**",
            f"> Error: {f.error}",
            f"> {s.to_rewrite - s.not_finished} of {s.to_rewrite} bullets finished; "
            f"{s.not_finished} not finished ({', '.join(f.bullet_ids)}) and kept their original text.",
            f"> Next step: {f.hint}",
            "",
        ]
    out += [
        f"# Rewrite report — {r.resume_id}",
        "",
        f"Rewriter `{r.rewriter_model}` · Judge (Layer B) `{r.judge_model}` · JD provided: {r.jd_provided}",
        "",
        f"- Bullets sent for rewriting: {s.to_rewrite} (not rewritten: {len(r.skipped)})",
        f"- Accepted first time: {s.accepted} · after retry: {s.accepted_after_retry} · "
        f"kept original: {s.fallback_original}" + (f" · not finished: {s.not_finished}" if s.not_finished else ""),
        f"- Blocked attempts: Layer A {s.layer_a_blocks} · Layer B {s.layer_b_blocks}",
        f"- Placeholders for you to fill in: {s.placeholders}",
        "",
    ]
    for b in r.bullets:
        out += [f"## {b.bullet_id} — {_STATUS[b.status]}", "", f"- **Original:** {b.original}",
                f"- **Final:** {b.final}"]
        for p in b.placeholders:
            out.append(f"- **Please fill in:** `{p.token}` → {p.hint}")
        for a in b.attempts:
            if a.adopted:
                continue
            label = "retry" if a.n == 2 else "first attempt"
            out.append(f"- NOT ADOPTED ({label}): {a.rewritten if a.rewritten is not None else '(no output)'}")
            for v in a.violations:
                out.append(f"  - Layer {v.layer} · {v.kind}: {v.detail}")
            if not a.violations and a.layer_b_passed is None and b.status == "not_finished":
                out.append("  - not checked: the run stopped first")
        out.append("")
    if r.calls:
        out += ["", "## Model calls", "", "| step | model | ok | prompt tokens | cached tokens | shared prefix chars |",
                "|---|---|---|---|---|---|"]
        for c in r.calls:
            out.append(f"| {c.purpose} | {_who(c)} | {'yes' if c.ok else 'NO'} | {c.prompt_tokens} | "
                       f"{c.cached_tokens} | {c.shared_prefix_chars if c.shared_prefix_chars is not None else '-'} |")
    return "\n".join(out) + "\n"


def summary_table(r: RewriteReport) -> str:
    """Short before/after table for the terminal (demo)."""
    lines = []
    for b in r.bullets:
        lines.append(f"[{b.status}] {b.bullet_id}")
        lines.append(f"   before: {b.original}")
        lines.append(f"   after:  {b.final}")
        for a in b.attempts:
            for v in a.violations:
                lines.append(f"   blocked (try {a.n}, Layer {v.layer}): {v.detail}")
    if r.failure:
        lines.append(f"!! INCOMPLETE at step '{r.failure.failed_step}' ({r.failure.model or 'local'}): "
                     f"{r.failure.error}")
    return "\n".join(lines)
