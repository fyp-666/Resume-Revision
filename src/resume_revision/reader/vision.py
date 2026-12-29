"""Masked page rendering + optional multimodal layout review.

Privacy: scrubbing the *text* is not enough — the page image still shows the
name, email, phone, photo, QR codes... Before sending an image out we:
  1. black-box every PII string we found in the text (located by coordinates),
  2. black-box every personal link annotation rect,
  3. optionally black-box a top header band (--mask-header) as a safety net,
and we save the masked PNG locally so you can eyeball it before trusting it.

Quota: free multimodal tiers can be ~20 requests/day, so vision is opt-in
(--vision) and degrades to status="skipped"/"failed" instead of crashing.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

from ..llm_client import LLMClient
from ..schemas import LayoutNotes, Usage, VisionLayoutResponse

MAX_PAGES = 2  # one request with ≤2 images keeps quota use at 1 RPD per resume

VISION_PROMPT = """You are an experienced technical recruiter reviewing the visual layout of a resume.
Contact details have been blacked out on purpose; ignore the black boxes.
Judge only layout and readability: margins, white space, visual density, alignment,
font consistency, section hierarchy, page breaks, and how easy it is to skim in 6 seconds.
Do not comment on the content of the experience itself.
Return JSON with a short `summary` (2-3 sentences) and up to 6 concrete `issues`."""


def render_masked_pages(
    pdf_path: Path,
    pii_strings: list[str],
    out_dir: Path | None,
    mask_header: float = 0.0,
    zoom: float = 1.5,
    file_stem: str = "resume",
) -> tuple[list[bytes], list[str]]:
    doc = pymupdf.open(pdf_path)
    images: list[bytes] = []
    saved: list[str] = []
    try:
        for page in list(doc)[:MAX_PAGES]:
            for s in pii_strings:
                for rect in page.search_for(s):
                    page.add_redact_annot(rect, fill=(0, 0, 0))
            for ln in page.get_links():
                if ln.get("uri"):
                    page.add_redact_annot(ln["from"], fill=(0, 0, 0))
            if mask_header > 0:
                r = page.rect
                page.add_redact_annot(pymupdf.Rect(r.x0, r.y0, r.x1, r.y0 + r.height * mask_header), fill=(0, 0, 0))
            # Keep embedded pictures except where a box covers them (e.g. a photo in the header band).
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
            png = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
            images.append(png)
            if out_dir:
                out_dir.mkdir(parents=True, exist_ok=True)
                p = out_dir / f"{file_stem}_masked_p{page.number + 1}.png"
                p.write_bytes(png)
                saved.append(str(p))
    finally:
        doc.close()
    return images, saved


def review_layout(
    client: LLMClient | None,
    model: str,
    images: list[bytes],
    saved_paths: list[str],
) -> LayoutNotes:
    if client is None:
        return LayoutNotes(status="skipped", reason="no LLM client / API key", masked_image_paths=saved_paths)
    usage: list[Usage] = []
    try:
        resp = client.generate_json(model, VISION_PROMPT, VisionLayoutResponse, images=images, usage=usage)
    except Exception as e:  # quota (429), timeout, bad JSON... never block the text pipeline
        return LayoutNotes(
            status="failed", reason=f"{type(e).__name__}: {str(e)[:200]}", model=model, masked_image_paths=saved_paths
        )
    return LayoutNotes(
        status="ok", model=(usage[0].model_used if usage else None) or model, summary=resp.summary, issues=resp.issues[:6], masked_image_paths=saved_paths
    )
