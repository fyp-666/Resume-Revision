"""Regex + heuristic PII scrubbing (runs 100% locally, before any API call).

Covers: emails, phone numbers (CN mobile / international / US style),
personal URLs (LinkedIn, GitHub, any http(s)/www link) and the candidate's
name (guessed from PDF metadata + the first header line).

Known gap (by design for Phase 1): street addresses, unusual names and
names that only appear mid-text are not reliably caught — see ARCHITECTURE.md.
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

_HEADER_WORD = re.compile(r"^(?:[A-Z][a-zA-Z'\-]+|(?:[A-Z]\.?){1,3})$")  # "Jane", "DOE", "A.N.", "Q"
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
}


@dataclass
class ScrubResult:
    text: str
    summary: RedactionSummary
    # Raw strings that were removed. Kept in memory ONLY so the image masker
    # can find them on the page; never serialised into the report.
    found: list[str] = field(default_factory=list)


def guess_name(raw_text: str, metadata_author: str | None = None) -> list[str]:
    """Return candidate name strings (full name first, then its parts).

    Looks at the first 6 non-empty lines of the first page that has real text
    and takes the first line shaped like a name, skipping titles such as
    "Accounting Resume Example" or "Last Updated on ...".
    """
    candidates: list[str] = []
    if metadata_author and metadata_author.strip() and not _NOT_NAME_WORDS.search(metadata_author):
        candidates.append(metadata_author.strip())
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()][:6]
    for line in lines:
        if line.lower() in _NOT_NAMES or _NOT_NAME_WORDS.search(line) or re.search(r"[\d@|:/]", line):
            continue
        words = line.split()
        if _CJK_NAME.match(line) or (2 <= len(words) <= 4 and all(_HEADER_WORD.match(w) for w in words)):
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
) -> ScrubResult:
    """Replace PII with placeholders. Order matters: URLs/emails first so a
    phone regex never chews digits out of a URL. `names` comes from
    guess_name() on page 1 so the same name is also removed on later pages.
    `literals` are exact strings known to be personal (the display form of the
    PDF's own personal links, e.g. "janedoe.dev"). `header_lines` > 0 also
    removes bare domains in the first N lines (the contact block) only, so
    tool names like "ASP.NET" in the body are left alone."""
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
    if header_lines:
        head, sep, rest = _split_lines(text, header_lines)
        text = head
        _sub(BARE_DOMAIN_RE, "url", "urls")
        text = text + sep + rest
    _sub(PHONE_RE, "phone", "phones", check=_is_phone)

    for name in names or []:
        # never match inside a placeholder already inserted ("[NAME]" contains "Name")
        pat = re.compile(rf"(?<![\w\[]){re.escape(name)}(?![\w\]])", re.IGNORECASE)
        text, n = pat.subn(PLACEHOLDER["name"], text)
        if n:
            found.append(name)
            summary.names += n
    return ScrubResult(text=text, summary=summary, found=found)


def _split_lines(text: str, n: int) -> tuple[str, str, str]:
    parts = text.split("\n")
    if len(parts) <= n:
        return text, "", ""
    return "\n".join(parts[:n]), "\n", "\n".join(parts[n:])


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
