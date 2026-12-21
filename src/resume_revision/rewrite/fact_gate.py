"""[C5] Layer A — deterministic fact gate (spec §3).

Every number, date and tool/product name in a rewrite must come from the original bullet
or from Phase 2's `verified_facts`. Harmless format changes ("1,000"→"1k", "Postgres"→"PostgreSQL")
pass via normalize.py. Scope inflation without new facts ("helped"→"led") is NOT caught here: that is
Layer B's job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..schemas import Placeholder, VerifiedFacts, Violation
from .normalize import extract_quantities, mask_dates, singular, tool_key

_BRACKET = re.compile(r"\[([^\[\]]*)\]")
_PII = re.compile(r"[A-Z][A-Z_ ]*")  # Phase 1 placeholders: [NAME], [EMAIL], [PHONE], [URL] ...
_DATE_SPAN = re.compile(
    r"\b(?:(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|spring|summer|fall|autumn|winter)\.?\s+)?"
    r"(?<![$\d,.])(?:19|20)\d{2}\b(?![%\d,])|\bq[1-4]\b|\bfy\s?\d{2,4}\b",
    re.IGNORECASE,
)
# A placeholder may only ask for a NUMBER (spec §3.5): its hint must name a measurable quantity.
_QUANTITY_HINT = re.compile(
    r"%|\$|#|\bpercent|\bnumber\b|\bcount\b|\bamount\b|\bhow many\b|\bsize\b|\bvolume\b|\btotal\b|"
    r"\b(?:hours?|days?|weeks?|months?|years?|minutes?|seconds?|ms|time|score|rate)\b|\bdollars?\b|\brevenue\b|\bbudget\b|"
    r"\bfold\b|\bx\b",
    re.IGNORECASE,
)
_DATE_KEY = re.compile(r"(?:19|20)\d{2}|q[1-4]|fy\s?\d{2,4}", re.IGNORECASE)
_ALNUM = re.compile(r"\b[A-Za-z]+\d[A-Za-z0-9]*\b")  # S3, EC2, B2B: names, not quantities
_TOKEN = re.compile(r"(?<![\w.])[A-Za-z][A-Za-z0-9+#&]*(?:[.\-'][A-Za-z0-9+#]+)*")

# Capitalized words that are not tools/products.
_NOT_TOOLS = {
    "i", "a", "an", "the", "and", "or", "of", "for", "to", "in", "on",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
    "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "spring", "summer", "fall", "autumn", "winter",
    # roles / generic business acronyms: inflation of these is Layer B's call
    "ceo", "cfo", "cto", "coo", "vp", "ta", "kpi", "kpis", "roi", "usd", "q1", "q2", "q3", "q4",
}
# Tools that are often written in lower case.
_LOWER_TOOLS = {
    "pandas", "numpy", "scipy", "matplotlib", "seaborn", "scikit-learn", "sklearn", "pytorch", "tensorflow",
    "keras", "python", "sql", "excel", "tableau", "docker", "kubernetes", "git", "react", "postgres", "mysql",
    "mongodb", "redis", "kafka", "spark", "hadoop", "airflow", "aws", "gcp", "azure", "java", "javascript",
    "typescript", "quickbooks", "netsuite", "sap", "xero", "salesforce", "jira", "figma",
}


@dataclass
class GateResult:
    violations: list[Violation] = field(default_factory=list)
    placeholders: list[Placeholder] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.violations


def _v(kind: str, detail: str, span: str | None = None) -> Violation:
    return Violation(layer="A", kind=kind, span=span, detail=detail)


def _canon(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _blank(text: str, pattern: re.Pattern | str) -> str:
    pat = re.compile(pattern, re.IGNORECASE) if isinstance(pattern, str) else pattern
    return pat.sub(lambda m: " " * len(m.group(0)), text)


def _mask_names_with_digits(text: str, names: list[str]) -> str:
    for n in sorted((n for n in names if re.search(r"\d", n)), key=len, reverse=True):
        text = _blank(text, rf"(?<!\w){re.escape(n)}(?!\w)")
    return text


def _date_keys(text: str) -> set[str]:
    return {re.sub(r"\s+", "", k.lower()) for d in _DATE_SPAN.finditer(text) for k in _DATE_KEY.findall(d.group(0))}


def _numbers_view(text: str, names: list[str]) -> str:
    """Text with everything that is not a quantity blanked out: names with digits, dates, alnum IDs."""
    text = _mask_names_with_digits(text, names)
    text = mask_dates(_blank(text, _DATE_SPAN))
    return _blank(text, _ALNUM)


def _tool_phrases(text: str) -> list[str]:
    """Candidate tool/product names: capitalized/CamelCase/symbol tokens not at a sentence start,
    plus known lower-case tools. Adjacent candidates form one phrase ("Power BI")."""
    phrases: list[list[str]] = []
    last_end = -2
    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        before = text[: m.start()].rstrip()
        sentence_start = not before or before[-1] in ".!?;:"
        looks_named = (
            tok[0].isupper() or any(c.isupper() for c in tok[1:]) or any(c.isdigit() for c in tok)
            or "+" in tok or "#" in tok
        )
        is_cand = ((looks_named and not sentence_start) or tok.lower() in _LOWER_TOOLS) \
            and tok.lower() not in _NOT_TOOLS
        if is_cand:
            if phrases and text[last_end:m.start()].strip() == "" and last_end >= 0:
                phrases[-1].append(tok)
            else:
                phrases.append([tok])
            last_end = m.end()
        else:
            last_end = -2
    return [" ".join(p) for p in phrases]


def check_rewrite(original: str, rewritten: str, facts: VerifiedFacts) -> GateResult:
    res = GateResult()
    if not rewritten.strip() or _canon(rewritten) == _canon(original):
        res.violations.append(_v("empty_rewrite", "The rewrite is empty or identical to the original bullet."))
        return res

    # 1. placeholders (spec §3.5)
    valid: list[Placeholder] = []
    for m in _BRACKET.finditer(rewritten):
        token, inner = m.group(0), m.group(1).strip()
        if inner.upper().startswith("ADD:"):
            hint = inner[4:].strip()
            if not hint or re.search(r"\d", hint):
                res.violations.append(_v("bad_placeholder", f"Placeholder '{token}' must describe the missing "
                                         "value in words and contain no number, e.g. [ADD: % time saved].", token))
            elif not _QUANTITY_HINT.search(hint):
                res.violations.append(_v("bad_placeholder", f"Placeholder '{token}' does not ask for a number. "
                                         "Placeholders are only for a missing measurable quantity (e.g. "
                                         "[ADD: % time saved], [ADD: number of clients]); do not use them for "
                                         "vague outcomes. If no number fits, write the bullet without one.", token))
            else:
                valid.append(Placeholder(token=token, hint=hint))
        elif _PII.fullmatch(inner):
            if token not in original:
                res.violations.append(_v("pii_placeholder_added", f"Placeholder '{token}' was not in the original "
                                         "bullet. Do not add personal-data placeholders.", token))
        else:
            res.violations.append(_v("bad_placeholder", f"'{token}' is not an allowed placeholder. The only allowed "
                                     "form is [ADD: <what to fill in, no numbers>].", token))
    if len(valid) > 1:
        res.violations.append(_v("bad_placeholder", f"Use at most one [ADD: ...] placeholder per bullet "
                                 f"(found {len(valid)}).", valid[1].token))
    res.placeholders = valid
    body = _blank(rewritten, _BRACKET)
    orig_body = _blank(original, _BRACKET)

    names = facts.tools + facts.projects
    # 2. dates: only allowed if the original bullet has them (spec §3.3)
    for d in sorted(_date_keys(body) - _date_keys(orig_body)):
        res.violations.append(_v("unknown_date", f"Date '{d.upper() if d.startswith('q') else d}' does not appear "
                                 "in the original bullet. Do not add or move dates.", d))

    # 3. numbers (spec §3.2): original bullet + every verified fact form the whitelist
    allowed = {q.key for src in [orig_body, *facts.metrics, *facts.tools, *facts.projects]
               for q in extract_quantities(_numbers_view(src, names))}
    for q in extract_quantities(_numbers_view(body, names)):
        if q.key not in allowed:
            res.violations.append(_v("unknown_number", f"Number '{q.text}' is not in the original bullet or the "
                                     "verified facts. Remove it, or use one [ADD: ...] placeholder.", q.text))

    # 4. tool / product names (spec §3.4)
    orig_tokens = [t.group(0) for t in _TOKEN.finditer(orig_body)]
    orig_words = {singular(t) for t in orig_tokens}
    allowed_tools = {tool_key(n) for n in names}
    for n in (1, 2, 3):
        allowed_tools |= {tool_key(" ".join(orig_tokens[i:i + n])) for i in range(len(orig_tokens) - n + 1)}

    def known(s: str) -> bool:
        return tool_key(s) in allowed_tools

    for phrase in _tool_phrases(body):
        phrase = re.sub(r"['’]s\b", "", phrase)  # possessive: "Meta AI's" → "Meta AI"
        parts = phrase.split()
        if known(phrase) or all(known(p) or singular(p) in orig_words for p in parts):
            continue
        res.violations.append(_v("unknown_tool", f"'{phrase}' is not in the original bullet or the verified "
                                 "tools. Do not add tools, products or names.", phrase))
    return res
