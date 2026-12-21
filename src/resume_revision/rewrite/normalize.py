"""Normalization helpers shared by the Phase 3 fact gate and Phase 2 fact grounding.

Two jobs:
- turn every quantity in a sentence into a comparable `Quantity` ("1,000" == "1k" == "one thousand",
  "doubled" == "2x", "2-3" == "two to three"), with dates/years kept apart from performance metrics;
- turn tool names into a canonical key ("MS Excel" == "Excel" == "Microsoft Excel", "Postgres" == "PostgreSQL").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

UnitClass = str  # "plain" | "percent" | "currency" | "multiplier"


@dataclass(frozen=True)
class Quantity:
    low: Decimal
    high: Decimal  # == low for a single number
    unit: UnitClass
    text: str  # as written, for error messages

    @property
    def key(self) -> tuple[Decimal, Decimal, UnitClass]:
        return (self.low, self.high, self.unit)


# ---------------------------------------------------------------------------
# numbers
# ---------------------------------------------------------------------------

WORD_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000, "million": 1_000_000,
    "billion": 1_000_000_000, "dozen": 12,
}
MULTIPLIER_WORDS = {
    "double": 2, "doubled": 2, "doubles": 2, "doubling": 2, "twice": 2, "twofold": 2, "two-fold": 2,
    "triple": 3, "tripled": 3, "triples": 3, "tripling": 3, "threefold": 3, "three-fold": 3,
    "quadrupled": 4, "fourfold": 4, "four-fold": 4, "half": Decimal("0.5"), "halved": Decimal("0.5"),
}
SCALE = {"k": 1000, "thousand": 1000, "m": 1_000_000, "mm": 1_000_000, "million": 1_000_000,
         "b": 1_000_000_000, "bn": 1_000_000_000, "billion": 1_000_000_000}

_W = "|".join(sorted(WORD_NUMBERS, key=len, reverse=True))
_NUM_CORE = rf"(?:\d+(?:,\d{{3}})*(?:\.\d+)?|\.\d+|(?:{_W})\b(?:[- ](?:{_W})\b)?)"
_ONE = (
    rf"(?P<cur>\$|usd\s?)?(?P<num>{_NUM_CORE})"
    r"(?:\s?(?P<scale>k|mm|m|bn|b|thousand|million|billion)\b)?"
    r"(?P<plus>\+)?"
    r"(?:\s?(?P<pct>%|percent\b|per cent\b)|\s?(?P<mult>x\b|×|-fold\b|\s?fold\b))?"
    r"(?P<dollars>\s?(?:dollars|usd)\b)?"
)
# A range "2-3", "2 to 3", "two to three": both ends share the unit written after the second number.
_RANGE = re.compile(
    rf"(?<![\w.])(?P<a>{_NUM_CORE})\s*(?:-|–|—|to)\s*(?=(?:\$|usd\s?)?{_NUM_CORE})" + _ONE.replace("?P<", "?P<r_"),
    re.IGNORECASE,
)
_MULT_WORD = re.compile(r"\b(" + "|".join(re.escape(w) for w in sorted(MULTIPLIER_WORDS, key=len, reverse=True))
                        + r")\b", re.IGNORECASE)

# Dates are checked separately from metrics (spec §3.3).
_MONTHS = ("jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
           "sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_DATE = re.compile(
    rf"\b(?:(?:{_MONTHS}|spring|summer|fall|autumn|winter)\.?\s+)?(?<![$\d,.])(?:19|20)\d{{2}}\b(?![%\d,])"
    r"|\bq[1-4]\b|\bfy\s?\d{2,4}\b",
    re.IGNORECASE,
)


def _word_value(tok: str) -> Decimal | None:
    tok = tok.lower().replace("-", " ").strip()
    parts = tok.split()
    if not parts or any(p not in WORD_NUMBERS for p in parts):
        return None
    total = Decimal(0)
    for p in parts:  # "twenty five" → 25, "five hundred" → 500
        v = Decimal(WORD_NUMBERS[p])
        total = total * v if v >= 100 and total else total + v
    return total


def _value(num: str) -> Decimal | None:
    if num[0].isdigit() or num[0] == ".":
        return Decimal(num.replace(",", ""))
    return _word_value(num)


def _unit(m: re.Match, p: str = "") -> UnitClass:
    g = m.groupdict()
    if g.get(p + "pct"):
        return "percent"
    if g.get(p + "cur") or g.get(p + "dollars"):
        return "currency"
    if g.get(p + "mult"):
        return "multiplier"
    return "plain"


def _scaled(v: Decimal, m: re.Match, p: str = "") -> Decimal:
    s = m.groupdict().get(p + "scale")
    return v * SCALE[s.lower()] if s else v


def extract_dates(text: str) -> set[str]:
    return {re.sub(r"\s+", " ", d.lower()).strip(".") for d in _DATE.findall(text)}


def mask_dates(text: str) -> str:
    return _DATE.sub(lambda m: " " * len(m.group(0)), text)


def extract_quantities(text: str) -> list[Quantity]:
    """All quantities in `text` (dates must be masked first)."""
    out: list[Quantity] = []
    taken = [False] * len(text)

    def free(a: int, b: int) -> bool:
        return not any(taken[a:b])

    def take(a: int, b: int) -> None:
        for i in range(a, b):
            taken[i] = True

    for m in _RANGE.finditer(text):
        lo, hi = _value(m.group("a")), _value(m.group("r_num"))
        if lo is None or hi is None or not free(m.start(), m.end()):
            continue
        unit = _unit(m, "r_")
        lo, hi = _scaled(lo, m, "r_"), _scaled(hi, m, "r_")
        out.append(Quantity(min(lo, hi), max(lo, hi), unit, m.group(0).strip()))
        take(m.start(), m.end())

    for m in _MULT_WORD.finditer(text):
        if free(m.start(), m.end()):
            v = Decimal(MULTIPLIER_WORDS[m.group(1).lower()])
            out.append(Quantity(v, v, "multiplier", m.group(0)))
            take(m.start(), m.end())

    for m in re.finditer(rf"(?<![\w.]){_ONE}", text, re.IGNORECASE):
        if not m.group("num") or not free(m.start("num"), m.end("num")):
            continue
        v = _value(m.group("num"))
        if v is None:
            continue
        v = _scaled(v, m)
        out.append(Quantity(v, v, _unit(m), m.group(0).strip()))
        take(m.start(), m.end())
    return out


# ---------------------------------------------------------------------------
# tool names
# ---------------------------------------------------------------------------

SYNONYMS = {  # normalized alias → canonical key (spec §3.4; extend as real data shows false alarms)
    "postgres": "postgresql", "psql": "postgresql",
    "js": "javascript", "ts": "typescript", "k8s": "kubernetes", "sklearn": "scikitlearn",
    "excel": "microsoftexcel", "msexcel": "microsoftexcel",
    "word": "microsoftword", "msword": "microsoftword",
    "powerpoint": "microsoftpowerpoint", "ppt": "microsoftpowerpoint", "mspowerpoint": "microsoftpowerpoint",
    "googlesuite": "googleworkspace", "gsuite": "googleworkspace",
    "aws": "amazonwebservices", "gcp": "googlecloudplatform", "googlecloud": "googlecloudplatform",
}


def tool_key(name: str) -> str:
    k = re.sub(r"[\s.\-_/]+", "", name.lower())
    return SYNONYMS.get(k, k)


def singular(word: str) -> str:
    w = word.lower()
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w
