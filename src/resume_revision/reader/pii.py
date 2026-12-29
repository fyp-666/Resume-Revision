"""Regex + heuristic PII scrubbing (runs 100% locally, before any API call).

Covers: emails, phone numbers (CN mobile / international / US style),
personal URLs (LinkedIn, GitHub, any http(s)/www link) and the candidate's
name (guessed from PDF metadata + the first header line).

Phase 4A adds: names found by font size anywhere on the page (sidebars,
stacked or single-word names) or through the email address, street addresses,
chat handles and birth dates. Heuristics, not a guarantee: a name that is
neither prominent nor related to the email address can still be missed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..schemas import RedactionSummary

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(
    r"(?:(?:https?://|www\.)[^\s|,;()<>]+"  # explicit http(s)/www
    r"|(?:linkedin\.com|github\.com|gitlab\.com)/[^\s|,;()<>]+)",  # bare profile links
    re.IGNORECASE,
)
PHONE_RE = re.compile(
    r"(?<![\w.])(?:"
    r"(?:\+?86[\s\-]?)?1[3-9]\d[\s\-]?\d{4}[\s\-]?\d{4}"  # CN mobile
    r"|\(\+?\d{1,3}\)[\s.\-]?\d{1,4}[\s.\-]?\d{3,4}[\s.\-]?\d{3,4}"  # (+82) 10-9030-1843
    r"|\+?\d{1,3}[\s.\-]?\(?\d{2,4}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{3,4}"  # intl
    r"|\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}"  # US
    r")(?![\w.])"
)
# Years / date ranges look like phone numbers to a naive regex — skip them.
_DATE_LIKE = re.compile(r"^\(?(19|20)\d{2}\)?[\s.\-–]+\(?(19|20)\d{2}\)?$")

_HEADER_WORD = re.compile(r"^(?:(?![\d_a-z])\w[^\W\d_]*(?:['’\-][^\W\d_]+)*|(?:[A-Z]\.?){1,3})$")  # "Jane", "José", "O'Neil", "A.N."
# Section headings and job titles are often as large as the name: never a name.
_HEADING_WORDS = re.compile(
    r"\b(?:experience|education|skills?|projects?|summary|profile|about|contact|objective|languages?|awards?|honou?rs"
    r"|certifications?|interests?|strengths?|publications?|references?|referees|activities|leadership|employment|work"
    r"|professional|technical|coursework|volunteer\w*|achievements?|hobbies|portfolio|philosophy|details|info\w*"
    r"|engineer\w*|developer|intern|analyst|manager|designer|scientist|consultant|accountant|assistant|architect"
    r"|university|college|institute|school|page)\b|教育|经历|经验|技能|项目|简介|评价|奖|证书|联系|求职|意向|工作|实习", re.I)
_GENERIC_AUTHOR = re.compile(r"microsoft|office|user|admin|windows|canva|adobe|python|latex|owner|author|unknown|@", re.I)
_STREET = (
    r"\d{1,5}[A-Za-z]?\s+(?:[A-Z0-9][\w.'’\-]*\s+){1,4}"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Court|Ct|Way|Place|Pl|Terrace|Circle|Parkway|Pkwy)\b\.?"
    r"(?:,?\s*(?:Apt|Apartment|Unit|Suite|Ste|#)\.?\s*[\w\-]+)?"
)
ADDRESS_RE = re.compile(rf"\b{_STREET}|(?<=[A-Z]{{2}}\s)\d{{5}}(?:-\d{{4}})?\b|\bP\.?O\.? Box \d+")
ADDRESS_LINE_RE = re.compile(rf"^\s*{_STREET}(?:,?\s+[A-Z][\w .]*,?\s+[A-Z]{{2}}(?:\s+\d{{5}})?)?\s*$", re.M)
ADDRESS_LABEL_RE = re.compile(r"(?:(?<=地址)|(?<=住址)|(?<=现居)|(?<=\baddress))\s*[:：][ \t]*[^\n|]+", re.I)
HANDLE_RE = re.compile(
    r"(?:\b(?:wechat|weixin|skype|telegram|whatsapp|qq)|微信)(?:\s*(?:id|号))?\s*[:：]\s*@?[\w.+\-]{3,}", re.I)
ZONE_HANDLE_RE = re.compile(
    r"\b(?:linkedin|github|gitlab|twitter|x|instagram|orcid)\s*[:：]\s*@?[\w./\-]{3,}|(?<![\w@.\]])@[A-Za-z0-9_][\w.\-]{2,}", re.I)
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*"
_FULL_DATE = rf"(?:\d{{1,2}}\s+{_MONTH}\.?,?\s+\d{{4}}|{_MONTH}\.?\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,4}}[./\-年]\d{{1,2}}(?:[./\-月]\d{{1,4}}日?|月))"
BIRTH_RE = re.compile(rf"(?:\b(?:date of birth|birth ?date|birthday|born|d\.?o\.?b\.?)|出生日期|出生年月|生日)\s*(?:on)?\s*[:：]?\s*{_FULL_DATE}", re.I)
BIRTH_LINE_RE = re.compile(rf"^[ \t]*{_FULL_DATE}[ \t]*$", re.I | re.M)
# Product names that look like domains.
_NOT_DOMAINS = {"asp.net", "ado.net", "vb.net", "ml.net", "socket.io", "draw.io", "fast.ai"}
# Personal sites written as bare text in the header ("janedoe.dev", "fb.co/dd").
BARE_DOMAIN_RE = re.compile(
    r"(?<![\w@.])[a-z0-9][a-z0-9\-]*(?:\.[a-z0-9\-]+)*\.(?:com|io|dev|me|net|org|co|ai|app|xyz|site|page|tech|info|cn)"
    r"(?:/[^\s|,;()<>]*)?(?![\w])",
    re.IGNORECASE,
)
_NOT_NAME_WORDS = re.compile(r"resume|résumé|curriculum|vitae|\bcv\b|example|sample|template|updated|简历", re.I)
_CJK_NAME = re.compile(r"^[一-鿿]{2,4}$")
_NOT_NAMES = {"resume", "curriculum", "vitae", "cv", "profile", "summary", "简历", "个人简历"}

PLACEHOLDER = {
    "email": "[EMAIL]",
    "phone": "[PHONE]",
    "url": "[URL]",
    "name": "[NAME]",
    "address": "[ADDRESS]",
    "handle": "[HANDLE]",
    "birth": "[BIRTH_DATE]",
}


@dataclass
class ScrubResult:
    text: str
    summary: RedactionSummary
    # Raw strings that were removed. Kept in memory ONLY so the image masker
    # can find them on the page; never serialised into the report.
    found: list[str] = field(default_factory=list)


def _looks_like_name(line: str, min_words: int = 2) -> bool:
    if line.lower() in _NOT_NAMES or _NOT_NAME_WORDS.search(line) or _HEADING_WORDS.search(line):
        return False
    if re.search(r"[\d@|:/]", line):
        return False
    words = line.split()
    if _CJK_NAME.match(line):
        return True
    return min_words <= len(words) <= 4 and all(_HEADER_WORD.match(w) for w in words) and len(line) >= 3


def names_from_email(raw_text: str) -> list[str]:
    """'jane.doe@…', 'janedoe92@…' or 'jdoe@…' → the matching "Jane Doe" printed in the text."""
    out: list[str] = []
    pairs = re.findall(r"(?=(?<!\w)([^\W\d_a-z][^\W\d_]+)[ \t]+([^\W\d_a-z][^\W\d_]+)(?!\w))", raw_text)
    for email in EMAIL_RE.findall(raw_text):
        local = re.sub(r"[^a-z]", "", email.split("@")[0].lower())
        if len(local) < 4:
            continue
        for a, b in pairs:
            x, y = a.lower(), b.lower()
            if local in {x + y, y + x, x[0] + y, x + y[0], y + x[0]} and _looks_like_name(f"{a} {b}"):
                if f"{a} {b}" not in out:
                    out.append(f"{a} {b}")
    return out


def guess_name(raw_text: str, metadata_author: str | None = None, headlines: list[str] | None = None) -> list[str]:
    """Return candidate name strings (full name first, then its parts).

    Sources: the PDF author, the largest text on the page (`headlines`, biggest
    first, wherever it sits), a name matching the email address, and the first
    of the top 6 lines shaped like a name, skipping titles such as
    "Accounting Resume Example" or "Last Updated on ...".
    """
    candidates: list[str] = []
    author = (metadata_author or "").strip()
    if author and not _NOT_NAME_WORDS.search(author) and not _GENERIC_AUTHOR.search(author):
        candidates.append(author)
    for i, line in enumerate(headlines or []):
        # a single word ("Alice") only counts when it is the largest text of all
        if _looks_like_name(line, min_words=1 if i == 0 else 2):
            candidates.append(line)
            break
    candidates.extend(names_from_email(raw_text))
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()][:6]
    for line in lines:
        if _looks_like_name(line):
            candidates.append(line)
            break
    out: list[str] = []
    for full in candidates:
        if full not in out:
            out.append(full)
        if " " in full:  # also catch "Jane" / "Doe" used alone
            out.extend(p for p in full.split() if len(p) >= 3 and p not in out)
    return out


def _is_phone(s: str) -> bool:
    digits = re.sub(r"\D", "", s)
    return 7 <= len(digits) <= 15 and not _DATE_LIKE.match(s.strip())


def scrub_text(
    raw_text: str,
    names: list[str] | None = None,
    literals: list[str] | None = None,
    header_lines: int = 0,
    footer_lines: int = 0,
) -> ScrubResult:
    """Replace PII with placeholders. Order matters: URLs/emails first so a
    phone regex never chews digits out of a URL. `names` comes from
    guess_name() on page 1 so the same name is also removed on later pages.
    `literals` are exact strings known to be personal (the display form of the
    PDF's own personal links, e.g. "janedoe.dev"). `header_lines` > 0 also
    treats the first N lines as the contact block, `footer_lines` the last N;
    lines that already contain an email/phone/link count too. Bare domains,
    "@handles" and embedded addresses are removed only there, so tool names like
    "ASP.NET" in the body are left alone; a line that is nothing but an address
    or a domain (sidebars) is removed anywhere."""
    summary = RedactionSummary()
    found: list[str] = []
    text = raw_text

    def _sub(pattern: re.Pattern[str], key: str, counter: str, check=None) -> None:
        nonlocal text

        def repl(m: re.Match[str]) -> str:
            s = m.group(0)
            if check and not check(s):
                return s
            found.append(s)
            setattr(summary, counter, getattr(summary, counter) + 1)
            return PLACEHOLDER[key]

        text = pattern.sub(repl, text)

    _sub(EMAIL_RE, "email", "emails")
    _sub(URL_RE, "url", "urls")
    for lit in sorted({x for x in literals or [] if len(x) >= 5}, key=len, reverse=True):
        pat = re.compile(rf"(?<![\w.]){re.escape(lit)}(?![\w])", re.IGNORECASE)
        text, n = pat.subn(PLACEHOLDER["url"], text)
        if n:
            found.append(lit)
            summary.urls += n
    is_domain = lambda s: s.lower() not in _NOT_DOMAINS  # noqa: E731
    _sub(BIRTH_RE, "birth", "birth_dates")
    _sub(HANDLE_RE, "handle", "handles")
    _sub(ADDRESS_LINE_RE, "address", "addresses")
    _sub(PHONE_RE, "phone", "phones", check=_is_phone)

    lines = text.split("\n")
    for i, line in enumerate(lines):
        in_block = i < header_lines or i >= len(lines) - footer_lines
        has_contact = any(PLACEHOLDER[k] in line for k in ("email", "phone", "url"))
        text = line
        if in_block or (has_contact and (header_lines or footer_lines)):
            _sub(BARE_DOMAIN_RE, "url", "urls", check=is_domain)
            _sub(ADDRESS_LABEL_RE, "address", "addresses")
            _sub(ZONE_HANDLE_RE, "handle", "handles")
            _sub(ADDRESS_RE, "address", "addresses")
            _sub(BIRTH_LINE_RE, "birth", "birth_dates")
        elif BARE_DOMAIN_RE.fullmatch(line.strip()):
            _sub(BARE_DOMAIN_RE, "url", "urls", check=is_domain)
        lines[i] = text
    text = "\n".join(lines)

    for name in names or []:
        # never match inside a placeholder already inserted ("[NAME]" contains "Name")
        pat = re.compile(rf"(?<![\w\[]){re.escape(name)}(?![\w\]])", re.IGNORECASE)
        text, n = pat.subn(PLACEHOLDER["name"], text)
        if n:
            found.append(name)
            summary.names += n
    return ScrubResult(text=text, summary=summary, found=found)


def display_variants(uri: str) -> list[str]:
    """How a personal link is usually printed: 'https://www.x.dev/a/' → 'www.x.dev/a', 'x.dev/a'."""
    u = re.sub(r"^(mailto:|tel:)", "", uri.strip(), flags=re.I).split("?")[0]
    u = re.sub(r"^https?://", "", u, flags=re.I).rstrip("/")
    out = [u]
    if u.lower().startswith("www."):
        out.append(u[4:])
    return [v for v in out if v]


def classify_uri(uri: str) -> tuple[str, bool]:
    """Return (kind, personal). Every link in the contact block counts as
    personal; project links (e.g. github.com/user/repo) still reveal the
    username, so they are treated as personal too."""
    u = uri.lower()
    if u.startswith("mailto:"):
        return "email", True
    if u.startswith("tel:"):
        return "phone", True
    if "linkedin.com" in u:
        return "linkedin", True
    if "github.com" in u or "gitlab.com" in u:
        return "github", True
    if u.startswith(("http://", "https://", "www.")):
        return "portfolio", True
    return "other", False
