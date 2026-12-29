"""Deterministic local PDF checks with PyMuPDF (no network, $0, exact).

Order inside Phase 1 is important:
  1. read links from the *raw* PDF (so we can still tell whether they are
     clickable and well-formed),
  2. only then classify + strip personal links / scrub text.
If we stripped first, the link check would always report "no links".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

import pymupdf

from ..schemas import AtsCheck, LinkInfo
from .pii import EMAIL_RE, URL_RE, classify_uri

MIN_CHARS_PER_PAGE = 100  # below this a page is treated as "no selectable text"
GARBLED_THRESHOLD = 0.05  # share of replacement / private-use chars


@dataclass
class RawPage:
    number: int  # 1-based
    text: str
    width: float
    multi_column: bool
    has_images: bool = False


def _well_formed(uri: str) -> bool:
    if uri.lower().startswith("mailto:"):
        return bool(EMAIL_RE.fullmatch(uri[7:].split("?")[0]))
    if uri.lower().startswith("tel:"):
        return len(re.sub(r"\D", "", uri)) >= 7
    p = urlparse(uri if "://" in uri else "https://" + uri)
    return p.scheme in {"http", "https"} and "." in (p.netloc or "")


def personal_uris(doc: pymupdf.Document) -> list[str]:
    """Raw personal link targets. In memory only: used to scrub their printed
    form from the text and to mask them on the page image; never serialised."""
    return [ln["uri"] for page in doc for ln in page.get_links() if ln.get("uri") and classify_uri(ln["uri"])[1]]


def extract_links(doc: pymupdf.Document) -> list[LinkInfo]:
    links: list[LinkInfo] = []
    for page in doc:
        for ln in page.get_links():
            uri = ln.get("uri")
            if not uri:
                continue  # internal jumps (GOTO) are not "clickable links" for ATS
            kind, personal = classify_uri(uri)
            links.append(
                LinkInfo(
                    page=page.number + 1,
                    kind=kind,  # type: ignore[arg-type]
                    uri_redacted=f"[{kind.upper()}_LINK]" if personal else uri,
                    well_formed=_well_formed(uri),
                    personal=personal,
                )
            )
    return links


def find_gutter(blocks: list[tuple], rect: pymupdf.Rect) -> float | None:
    """Return the x of a vertical gutter splitting the page into two columns, or None.

    A gutter is an x position (in the middle 60% of the page) that no text block
    crosses, with text on both sides covering >30% of the text area's height. Title/date
    pairs on one line do not count, because full-width bullets cross that gap.
    """
    if len(blocks) < 4:
        return None
    w = rect.width
    h = max(b[3] for b in blocks) - min(b[1] for b in blocks)  # height of the text area
    for x in range(int(w * 0.2), int(w * 0.8), 5):
        if any(b[0] < x < b[2] for b in blocks):
            continue
        left = [b for b in blocks if b[2] <= x]
        right = [b for b in blocks if b[0] >= x]
        if not left or not right:
            continue
        span = lambda bs: max(b[3] for b in bs) - min(b[1] for b in bs)  # noqa: E731
        if span(left) > 0.3 * h and span(right) > 0.3 * h:
            return float(x)
    return None


def extract_pages(doc: pymupdf.Document) -> list[RawPage]:
    """Extract text per page with a simple column-aware reading order.

    Single column: PyMuPDF's natural top-to-bottom order.
    Two columns (sidebar resumes): read the whole left column, then the right,
    instead of interleaving lines across columns.
    """
    pages: list[RawPage] = []
    for page in doc:
        width = page.rect.width
        blocks = [b for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
        gutter = find_gutter(blocks, page.rect)
        multi = gutter is not None
        if multi:
            blocks.sort(key=lambda b: (0 if b[2] <= gutter else 1, b[1], b[0]))
        else:
            blocks.sort(key=lambda b: (b[1], b[0]))
        text = "\n".join(b[4].rstrip() for b in blocks)
        pages.append(RawPage(page.number + 1, text, width, multi, bool(page.get_images())))
    return pages


def headlines(page: pymupdf.Page) -> list[str]:
    """Large text lines of a page, biggest first: the name is usually the largest
    text wherever it sits. One-word lines stacked at the same size ("ALEX" above
    "CHEN") are also returned joined."""
    lines: list[tuple[float, pymupdf.Rect, str]] = []
    weights: dict[float, int] = {}
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            text = "".join(s["text"] for s in ln["spans"]).strip()
            if not text:
                continue
            for s in ln["spans"]:
                weights[round(s["size"], 1)] = weights.get(round(s["size"], 1), 0) + len(s["text"])
            lines.append((round(max(s["size"] for s in ln["spans"]), 1), pymupdf.Rect(ln["bbox"]), text))
    if not lines:
        return []
    body = max(weights, key=lambda k: weights[k])
    big = sorted((x for x in lines if x[0] >= body * 1.2), key=lambda x: (-x[0], x[1].y0, x[1].x0))
    out: list[str] = []
    for i, (size, rect, text) in enumerate(big):
        nxt = big[i + 1] if i + 1 < len(big) else None
        if nxt and nxt[0] == size and " " not in text + nxt[2]:
            below = abs(nxt[1].x0 - rect.x0) < size * 3 and 0 <= nxt[1].y0 - rect.y0 < size * 2.2
            beside = abs(nxt[1].y0 - rect.y0) < 2 and 0 <= nxt[1].x0 - rect.x1 < size * 2
            if below or beside:
                out.append(f"{text} {nxt[2]}")
        out.append(text)
    return out[:6]


def ats_check(pages: list[RawPage], links: list[LinkInfo]) -> AtsCheck:
    counts = [len(re.sub(r"\s", "", p.text)) for p in pages]
    # A short page with no pictures is just short (e.g. a cover page or a last
    # page with two lines). It only counts as "no selectable text" if it is
    # completely empty or it is mostly a picture (scan / Canva export).
    empty = [p.number for p, c in zip(pages, counts) if c == 0 or (c < MIN_CHARS_PER_PAGE and p.has_images)]
    all_text = "".join(p.text for p in pages)
    bad = sum(1 for ch in all_text if ch == "�" or "" <= ch <= "")
    garbled = round(bad / max(len(all_text), 1), 4)
    notes: list[str] = []

    if len(empty) == len(pages):
        status = "image_only"
        notes.append("No selectable text: ATS software will read this resume as blank (image-only PDF).")
    elif garbled > GARBLED_THRESHOLD:
        status = "garbled"
        notes.append("Text layer contains many unreadable glyphs (font encoding problem).")
    elif empty:
        status = "partial"
        notes.append(f"Pages {empty} have little or no selectable text.")
    else:
        status = "ok"

    multi = any(p.multi_column for p in pages)
    if multi:
        notes.append("Multi-column layout detected: many ATS parsers read across columns and scramble order.")

    text_urls = len(EMAIL_RE.findall(all_text)) + len(URL_RE.findall(all_text))
    unlinked = max(text_urls - len(links), 0)
    if unlinked:
        notes.append(f"{unlinked} URL/email(s) appear as plain text but are not clickable.")

    return AtsCheck(
        status=status,  # type: ignore[arg-type]
        chars_per_page=counts,
        pages_without_text=empty,
        garbled_ratio=garbled,
        multi_column_suspected=multi,
        unlinked_urls_in_text=unlinked,
        notes=notes,
    )
