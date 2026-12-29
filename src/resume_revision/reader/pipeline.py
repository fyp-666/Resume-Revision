"""[C3] Phase 1 orchestration: raw PDF → PII-scrubbed ReaderReport."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import pymupdf

from ..llm_client import LLMClient
from ..schemas import LayoutNotes, ReaderReport, RedactionSummary
from .bullets import split_bullets
from .pdf_checks import MIN_CHARS_PER_PAGE, ats_check, extract_links, extract_pages, headlines, personal_uris
from .pii import display_variants, guess_name, scrub_text
from .vision import MaskingError, render_masked_pages, review_layout

log = logging.getLogger(__name__)


def anonymous_id(pdf_path: Path) -> str:
    """Same file → same ID, so reruns overwrite instead of piling up; no name leaks into outputs."""
    return "resume_" + hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:12]


def read_resume(
    pdf_path: str | Path,
    *,
    vision: bool = False,
    client: LLMClient | None = None,
    vision_model: str = "gemini-3.5-flash-lite",
    out_dir: str | Path | None = None,
    mask_header: float = 0.0,
) -> ReaderReport:
    pdf_path = Path(pdf_path)
    resume_id = anonymous_id(pdf_path)
    # The only place the real file name appears: the local terminal, so you can match ID ↔ file.
    log.info("%s → %s", pdf_path.name, resume_id)
    doc = pymupdf.open(pdf_path)
    try:
        # Step 1 — local deterministic checks on the RAW pdf (links before stripping!)
        page_count = doc.page_count
        links = extract_links(doc)
        link_targets = personal_uris(doc)
        pages = extract_pages(doc)
        author = (doc.metadata or {}).get("author")
        # Contact details live on the first page with real text (some PDFs start
        # with a cover/title page).
        first = next((p for p in pages if len(p.text.strip()) >= MIN_CHARS_PER_PAGE), pages[0] if pages else None)
        big_text = headlines(doc[first.number - 1]) if first else []
    finally:
        doc.close()
    ats = ats_check(pages, links)
    log.info("read %s: %d pages, %d links, ats=%s", resume_id, page_count, len(links), ats.status)

    # Step 2 — scrub PII from text. The name is guessed once and removed from every page.
    names = guess_name(first.text if first else "", author, big_text)
    literals = [v for uri in link_targets for v in display_variants(uri)]
    summary = RedactionSummary()
    found: list[str] = []
    fixed: list[tuple[int, str]] = []
    for p in pages:
        r = scrub_text(p.text, names, literals, header_lines=8 if p is first else 0, footer_lines=3)
        fixed.append((p.number, r.text))
        found.extend(x for x in r.found if x not in found)
        for k, v in r.summary.model_dump().items():
            setattr(summary, k, getattr(summary, k) + v)

    if not summary.names and ats.status != "image_only":
        log.warning("%s: no candidate name found, so a name may remain in the text", resume_id)

    # Step 3 — split bullets with stable IDs (Phase 2 contract)
    bullets = split_bullets(fixed)

    # Step 4 — optional masked-image layout review
    if not vision:
        layout = LayoutNotes(status="skipped", reason="vision disabled (run with --vision)")
    elif ats.status == "image_only" and not found:
        # Image-only PDF: we cannot locate PII by text coordinates, so we refuse to send it.
        layout = LayoutNotes(
            status="skipped",
            reason="image-only PDF: PII cannot be located for masking; use --mask-header or a dummy header",
        )
        if mask_header > 0:
            imgs, saved = render_masked_pages(pdf_path, [], Path(out_dir) if out_dir else None, mask_header, file_stem=resume_id, mask_pictures=False)
            layout = review_layout(client, vision_model, imgs, saved)
    elif not summary.names and mask_header <= 0:
        layout = LayoutNotes(
            status="skipped", reason="candidate name not found, so it cannot be masked; use --mask-header to cover the top of the page",
        )
    else:
        try:
            imgs, saved = render_masked_pages(pdf_path, found, Path(out_dir) if out_dir else None, mask_header, file_stem=resume_id)
            layout = review_layout(client, vision_model, imgs, saved)
        except MaskingError as e:
            layout = LayoutNotes(status="skipped", reason=f"page image not sent: {e}")

    return ReaderReport(
        resume_id=resume_id,
        page_count=page_count,
        links=links,
        ats=ats,
        redactions=summary,
        scrubbed_text="\n\n".join(t for _, t in fixed),
        bullets=bullets,
        layout=layout,
    )
