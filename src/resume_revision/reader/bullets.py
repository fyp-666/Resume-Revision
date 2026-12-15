"""Split scrubbed resume text into bullets with stable Python-assigned IDs.

IDs are assigned here (b1, b2, ...) instead of letting each grading model
invent its own split — otherwise model A and model B could disagree on what
"bullet 3" is and the panel scores could not be averaged.
"""

from __future__ import annotations

import re

from ..schemas import Bullet

BULLET_GLYPH = re.compile(r"^\s*(?:[•●▪◦‣∙·○■□➢➤►\-–\*]|\d{1,2}[.)])\s+")
_HEADING = re.compile(r"^[A-Z][A-Z &/]{2,}$|^[一-鿿]{2,8}$")
MIN_WORDS = 4
_YEAR = re.compile(r"\b(19|20)\d{2}\b|至今|present", re.IGNORECASE)


def _looks_like_heading(line: str) -> bool:
    return bool(_HEADING.match(line.strip()))


_CONNECTOR_END = re.compile(r"(,|\b(and|or|to|of|for|with|by|in|on|the|a|an|from|across|using|via))$", re.IGNORECASE)


def _is_continuation(current: str, line: str) -> bool:
    """Is `line` the wrapped tail of the bullet `current`?

    Wrapped tails usually start lowercase or with a number ("week to 1",
    "200+ users"). An uppercase start only continues the bullet if the previous
    line clearly stopped mid-phrase ("...built with" / "Redis"). Job-title,
    date and heading lines are never continuations.
    """
    if _looks_like_heading(line) or _YEAR.search(line):
        return False
    if line[0].islower() or line[0].isdigit() or line[0] in "%$(+&":
        return True
    return bool(_CONNECTOR_END.search(current.rstrip()))


GLYPH_ONLY = re.compile(r"^\s*[•●▪◦‣∙·○■□➢➤►\-–\*]\s*$")

# Section headings → canonical name. Bullets under SKIP_SECTIONS are facts
# (degrees, GPA, course lists, skills), not achievements, so they are not graded.
SECTION_KEYWORDS = {
    "experience": ["experience", "employment", "work history", "internship", "工作经历", "实习经历", "工作经验"],
    "projects": ["project", "项目"],
    "leadership": ["leadership", "activities", "volunteer", "service", "extracurricular", "社团", "校园经历"],
    "research": ["research", "科研"],
    "education": ["education", "academic background", "教育"],
    "coursework": ["coursework", "courses"],
    "skills": ["skill", "technical tools", "technologies", "languages", "技能"],
    "awards": ["award", "honor", "honour", "achievements", "荣誉", "奖"],
    "certifications": ["certification", "licenses", "证书"],
    "publications": ["publication", "论文"],
    "other": ["interests", "references", "summary", "profile", "objective"],
}
SKIP_SECTIONS = {"education", "coursework", "skills", "awards", "certifications", "publications", "other"}


def detect_section(line: str) -> str | None:
    t = line.strip().rstrip(":：").strip()
    if not t or len(t.split()) > 5 or t.endswith(".") or _YEAR.search(t) or "," in t:
        return None
    low = t.lower()
    for name, keys in SECTION_KEYWORDS.items():
        if any(k in low for k in keys):
            return name
    return None


def split_bullets(page_texts: list[tuple[int, str]]) -> list[Bullet]:
    """page_texts: [(page_number, scrubbed_text), ...]

    Handles the common PDF quirks seen in real resumes:
    - Word/Google-Docs exports put the bullet glyph alone on its own line,
      with the text on the next line;
    - LaTeX hyphenates at line ends ("imag-" / "ination");
    - the section a bullet sits under decides whether it is graded at all.
    """
    items: list[tuple[int, str, str | None]] = []
    section: str | None = None
    for page_no, text in page_texts:
        current: str | None = None
        cur_section = section

        def flush() -> None:
            nonlocal current
            if current:
                items.append((page_no, current, cur_section))
            current = None

        for raw in text.splitlines():
            line = raw.strip()
            if not line:
                if current:  # blank line ends a bullet (but not a glyph waiting for its text)
                    flush()
                continue
            sec = detect_section(line)
            if sec and not BULLET_GLYPH.match(raw):
                flush()
                section = sec
                continue
            if GLYPH_ONLY.match(raw):
                flush()
                current, cur_section = "", section  # text follows on the next line
                continue
            m = BULLET_GLYPH.match(raw)
            if m:
                flush()
                current, cur_section = raw[m.end():].strip(), section
            elif current == "":
                current = line  # first text line after a lone glyph
            elif current is not None and current.endswith("-") and current[-2:-1].isalpha():
                current = current[:-1] + line  # de-hyphenate
            elif current is not None and _is_continuation(current, line):
                current += " " + line  # wrapped continuation of the bullet
            else:
                flush()
        flush()

    bullets = []
    for page_no, text, sec in items:
        text = re.sub(r"\s+", " ", text).strip()
        if sec in SKIP_SECTIONS:
            continue
        if len(text.split()) >= MIN_WORDS or len(text) >= 12 and re.search(r"[\u4e00-\u9fff]", text):
            bullets.append(Bullet(bullet_id=f"b{len(bullets) + 1}", text=text, page=page_no, section=sec))
    return bullets
