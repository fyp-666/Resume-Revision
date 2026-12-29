"""Masked page rendering + optional multimodal layout review.

Privacy: scrubbing the *text* is not enough — the page image still shows the
name, email, phone, photo, QR codes... Before sending an image out we:
  1. black-box every PII string we found in the text (located by coordinates),
     wherever it sits: header, sidebar or footer,
  2. black-box every link annotation rect,
  3. black-box every picture (headshot, QR code, contact details in an image)
     and dense vector artwork (vector QR codes, text converted to outlines),
  4. optionally black-box a top header band (--mask-header) as a safety net.
Boxes are painted on the rendered pixels, so nothing underneath survives; form
fields and comments are not rendered at all. If something we know about cannot
be located, the image is not sent. The masked PNG is saved locally to check.

Quota: free multimodal tiers can be ~20 requests/day, so vision is opt-in
(--vision) and degrades to status="skipped"/"failed" instead of crashing.
"""

from __future__ import annotations

import re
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


class MaskingError(Exception):
    """Known PII could not be covered, so the page image must not be sent."""


DENSE_ART_ITEMS = 60  # path segments in one cluster: QR modules or outlined letters, not a rule or an icon
MAX_PICTURE_SHARE = 0.6


def _text_boxes(page: pymupdf.Page, s: str) -> list[pymupdf.Rect]:
    hits = page.search_for(s)
    if hits:
        return hits
    # Same characters with other spacing or line breaks: match on words without whitespace.
    key = re.sub(r"\s", "", s).lower()
    words = page.get_text("words")
    joined, owner = "", []
    for i, w in enumerate(words):
        joined += w[4].lower()
        owner += [i] * (len(joined) - len(owner))
    out: list[pymupdf.Rect] = []
    at = joined.find(key) if len(key) >= 5 else -1
    while at >= 0:
        out += [pymupdf.Rect(words[i][:4]) for i in sorted(set(owner[at : at + len(key)]))]
        at = joined.find(key, at + len(key))
    return out


def _dense_art_boxes(page: pymupdf.Page) -> list[pymupdf.Rect]:
    limit = abs(page.rect) * 0.1  # skip column backgrounds and page frames
    art = [d for d in page.get_drawings() if abs(d["rect"]) < limit and d["items"]]
    if sum(len(d["items"]) for d in art) < DENSE_ART_ITEMS:
        return []
    words = [pymupdf.Rect(w[:4]) for w in page.get_text("words")]
    out = []
    for box in page.cluster_drawings(drawings=art, x_tolerance=4, y_tolerance=4):
        n = sum(len(d["items"]) for d in art if d["rect"] in box)
        text_area = sum(abs(w & box) for w in words if w.intersects(box))
        if n >= DENSE_ART_ITEMS and text_area < 0.2 * abs(box):
            out.append(box)
    return out


def render_masked_pages(
    pdf_path: Path,
    pii_strings: list[str],
    out_dir: Path | None,
    mask_header: float = 0.0,
    zoom: float = 1.5,
    file_stem: str = "resume",
    mask_pictures: bool = True,
) -> tuple[list[bytes], list[str]]:
    doc = pymupdf.open(pdf_path)
    images: list[bytes] = []
    saved: list[str] = []
    try:
        boxes: list[list[pymupdf.Rect]] = []
        located: set[str] = set()
        for page in doc:
            if page.rotation:
                page.remove_rotation()  # same look, but text and pixel coordinates now agree
            found = {s: _text_boxes(page, s) for s in pii_strings}
            located |= {s for s, rects in found.items() if rects}
            boxes.append([r for rects in found.values() for r in rects])
        missing = len(set(pii_strings) - located)
        if missing:
            raise MaskingError(f"{missing} personal detail(s) in the text could not be located on the page")

        for page, rects in list(zip(doc, boxes))[:MAX_PAGES]:
            rects = rects + [ln["from"] for ln in page.get_links() if ln.get("uri")]
            if mask_pictures:
                pictures = [pymupdf.Rect(i["bbox"]) & page.rect for i in page.get_image_info()]
                if any(abs(p) > MAX_PICTURE_SHARE * abs(page.rect) for p in pictures if not p.is_empty):
                    raise MaskingError(f"page {page.number + 1} is mostly a picture, so nothing useful is left after masking")
                rects += pictures + _dense_art_boxes(page)
            if mask_header > 0:
                r = page.rect
                rects.append(pymupdf.Rect(r.x0, r.y0, r.x1, r.y0 + r.height * mask_header))
            matrix = pymupdf.Matrix(zoom, zoom)
            pix = page.get_pixmap(matrix=matrix, alpha=False, annots=False)
            for r in rects:
                area = ((r + (-1, -1, 1, 1)) * matrix).irect & pix.irect
                if not area.is_empty:
                    pix.set_rect(area, (0, 0, 0))
            png = pix.tobytes("png")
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
