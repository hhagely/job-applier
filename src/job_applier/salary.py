"""A posting's salary range: read from the source's structured pay data when it
sends any, otherwise parsed out of the description text.

Stdlib-only, like ``countries``, so ingest, the filter, and the migrations can
all import it. Everything here errs toward *no salary*: the minimum-salary rule
drops a posting on what this returns, so a figure that might be a signing bonus,
a benefit, or a funding round is discarded rather than guessed at.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Optional

#: Periods a salary can be stated per. ``day`` is kept for display, but isn't
#: annualized: how many days a year a day rate covers would be a guess.
PERIODS = ("year", "month", "week", "day", "hour")

_PER_YEAR = {"year": 1, "month": 12, "week": 52, "hour": 2080}

# A full-time salary, annualized, outside this is not a salary (a stipend, a
# benefit credit, a funding round that slipped past the suffix check).
_MIN_ANNUAL = 15_000
_MAX_ANNUAL = 5_000_000


@dataclass(frozen=True)
class Salary:
    """A pay range. ``min``/``max`` are in ``currency`` per ``period``; a single
    stated figure has both set to it."""

    min: Optional[float]
    max: Optional[float]
    currency: str
    period: str


def annualize(value: Optional[float], period: Optional[str]) -> Optional[float]:
    """``value`` per ``period`` as a yearly figure (hourly x 2080), or ``None``
    when either is missing or the period has no safe conversion."""
    if value is None or period not in _PER_YEAR:
        return None
    return value * _PER_YEAR[period]


def short_money(value: float, currency: str) -> str:
    """``$150k`` / ``£42.5k`` / ``$31.2`` for a drop reason."""
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    if value >= 1000:
        k = value / 1000
        return f"{symbol}{k:.0f}k" if k == int(k) or k >= 100 else f"{symbol}{k:.1f}k"
    return f"{symbol}{value:g}"


_SYMBOLS = {"USD": "$", "CAD": "CA$", "AUD": "A$", "GBP": "£", "EUR": "€"}


def posting_salary(source: str, raw: Any, description: Optional[str]) -> Optional[Salary]:
    """The posting's salary: the source's structured pay data first, then the
    description text. ``None`` when neither states one we can read."""
    structured = _structured(source, raw) if isinstance(raw, dict) else None
    return structured or parse_salary_text(description or "")


# ---- structured source data ----------------------------------------------

_ASHBY_PERIOD = {"1 YEAR": "year", "1 MONTH": "month", "1 WEEK": "week", "1 DAY": "day", "1 HOUR": "hour"}
_LEVER_PERIOD = {
    "per-year-salary": "year",
    "per-month-salary": "month",
    "per-week-salary": "week",
    "per-day-wage": "day",
    "per-hour-wage": "hour",
}
_SR_PERIOD = {"YEARLY": "year", "MONTHLY": "month", "WEEKLY": "week", "DAILY": "day", "HOURLY": "hour"}


def _structured(source: str, raw: dict) -> Optional[Salary]:
    if source == "ashby":
        comp = raw.get("compensation")
        parts = comp.get("summaryComponents") if isinstance(comp, dict) else None
        for part in parts if isinstance(parts, list) else []:
            if isinstance(part, dict) and part.get("compensationType") == "Salary":
                found = _make(
                    part.get("minValue"),
                    part.get("maxValue"),
                    part.get("currencyCode"),
                    _ASHBY_PERIOD.get(str(part.get("interval") or "")),
                )
                if found:
                    return found
        return None
    if source == "lever":
        rng = raw.get("salaryRange")
        if isinstance(rng, dict):
            return _make(
                rng.get("min"), rng.get("max"), rng.get("currency"),
                _LEVER_PERIOD.get(str(rng.get("interval") or "")),
            )
        return None
    if source == "smartrecruiters":
        comp = raw.get("compensation")
        if isinstance(comp, dict):
            return _make(
                comp.get("min"), comp.get("max"), comp.get("currency"),
                _SR_PERIOD.get(str(comp.get("period") or "")),
            )
    return None


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def _make(lo: Any, hi: Any, currency: Any, period: Optional[str]) -> Optional[Salary]:
    lo, hi = _number(lo), _number(hi)
    if period is None or not isinstance(currency, str) or not currency.strip():
        return None
    if lo is None and hi is None:
        return None
    if lo is not None and hi is not None and lo > hi:
        lo, hi = hi, lo
    if not _plausible(hi if hi is not None else lo, period):
        return None
    return Salary(min=lo, max=hi, currency=currency.strip().upper(), period=period)


def _plausible(value: Optional[float], period: str) -> bool:
    """A figure that annualizes to a full-time salary (a period with no safe
    conversion passes: there's nothing to check it against)."""
    annual = annualize(value, period)
    return annual is None or _MIN_ANNUAL <= annual <= _MAX_ANNUAL


# ---- description text -------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")

_CURRENCY = r"(?P<{n}>CA\$|C\$|AU\$|A\$|US\$|\$|£|€)"
_NUMBER = r"(?P<{n}>\d{{1,3}}(?:,\d{{3}})+(?:\.\d{{1,2}})?|\d+(?:\.\d{{1,2}})?)"
_SUFFIX = r"(?P<{n}>[kK](?![a-zA-Z]))?"
# Not a salary: "$2.4B", "$100M+ ARR", "$5 million".
_BIG = r"(?!\s?(?:[mMbB](?![a-zA-Z])|million|billion|mm\b))"
_CODE_PREFIX = r"(?:(?:USD|CAD|AUD|GBP|EUR)\s?)?"
_RANGE = re.compile(
    _CURRENCY.format(n="c1") + r"\s?" + _NUMBER.format(n="n1") + _SUFFIX.format(n="k1") + _BIG
    + r"\s*(?:-|–|—|to|and)\s*" + _CODE_PREFIX
    + r"(?:" + _CURRENCY.format(n="c2") + r"\s?)?" + _NUMBER.format(n="n2") + _SUFFIX.format(n="k2") + _BIG
    + r"(?:\s?(?P<code>USD|CAD|AUD|GBP|EUR|NZD|SGD|CHF)\b)?"
)
_SINGLE = re.compile(
    _CURRENCY.format(n="c1") + r"\s?" + _NUMBER.format(n="n1") + _SUFFIX.format(n="k1") + _BIG
    + r"(?:\s?(?P<code>USD|CAD|AUD|GBP|EUR|NZD|SGD|CHF)\b)?"
)

_PERIOD_AFTER = [
    ("hour", re.compile(r"^\s*(?:/\s?(?:hr|hour)\b|per\s+hour|an\s+hour|hourly)", re.I)),
    ("year", re.compile(r"^\s*(?:/\s?(?:yr|year|annum)\b|per\s+(?:year|annum)|a\s+year|annually|annual)", re.I)),
    ("month", re.compile(r"^\s*(?:/\s?(?:mo|month)\b|per\s+month|a\s+month|monthly)", re.I)),
    ("week", re.compile(r"^\s*(?:/\s?(?:wk|week)\b|per\s+week|a\s+week|weekly)", re.I)),
    ("day", re.compile(r"^\s*(?:/\s?day\b|per\s+day|a\s+day|daily)", re.I)),
]
_HOURLY_BEFORE = re.compile(r"\bhourly\b|\bper hour\b", re.I)
# Money that isn't pay, when it's named just before the figure.
_NOT_PAY = re.compile(
    r"\b(?:bonus|stipend|equity|401\s?\(?k\)?|reimburse\w*|allowance|credit|budget|"
    r"relocation|sign[\s-]?on|signing|referral|funding|raised|revenue|arr|valuation|"
    r"donat\w*|grant|tuition|wellness|perk|match\w*|contribut\w*)\b",
    re.I,
)
# A non-pay word naming the figure right after it: "$20,000 - $40,000 relocation
# package", "$10k - $20k signing bonus", "a $5,000 annual stipend". Only filler
# may sit between, so "$150k - $180k plus bonus" still reads as a salary.
_NOT_PAY_AFTER = re.compile(
    r"\s*(?:(?:USD|CAD|AUD|GBP|EUR|in|of|a|an|annual|yearly|one[\s-]?time|total)\s+)*"
    + _NOT_PAY.pattern,
    re.I,
)
_PAY = re.compile(
    r"\b(?:salary|salaries|pay|compensation|base|wage|wages|rate|ote|earnings|band|range)\b",
    re.I,
)

_PREFIX_CURRENCY = {"CA$": "CAD", "C$": "CAD", "AU$": "AUD", "A$": "AUD", "US$": "USD", "$": "USD", "£": "GBP", "€": "EUR"}


def _plain_text(description: str) -> str:
    # Unescape twice: Greenhouse stores its HTML entity-escaped (&lt;div&gt;).
    text = html.unescape(html.unescape(description))
    return _SPACE.sub(" ", _TAG.sub(" ", text))


def _amount(num: str, k: Optional[str]) -> float:
    value = float(num.replace(",", ""))
    return value * 1000 if k else value


def _period_for(text: str, start: int, end: int, value: float) -> Optional[str]:
    after = text[end : end + 30]
    for period, pattern in _PERIOD_AFTER:
        if pattern.search(after):
            return period
    # "Hourly Rate Range $23.41 - $31.20": a heading before the figures. Only
    # for figures that size, since "an hourly role paying $42,000-$50,000 a
    # year" says "hourly" too.
    if value < 1000 and _HOURLY_BEFORE.search(text[max(0, start - 60) : start]):
        return "hour"
    return None


def _last_end(pattern: re.Pattern[str], text: str) -> int:
    return max((m.end() for m in pattern.finditer(text)), default=-1)


def _reads_as_pay(before: str, *, need_pay: bool) -> bool:
    """Whether the words just before a figure introduce pay. A non-pay word
    ("bonus", "401k match") rules it out unless a pay word comes after it, so
    "benefits incl. 401k. Base salary range $X - $Y" still reads as pay. A lone
    figure needs a pay word: "up to $15,000 annually" is usually a benefit."""
    pay, not_pay = _last_end(_PAY, before), _last_end(_NOT_PAY, before)
    if not_pay > pay:
        return False
    return pay >= 0 or not need_pay


def _candidate(
    text: str,
    m: re.Match[str],
    lo: float,
    hi: float,
    *,
    explicit_only: bool,
    prev_end: int,
) -> Optional[Salary]:
    window = max(0, m.start() - 80)
    if not _reads_as_pay(text[window : m.start()], need_pay=explicit_only):
        return None
    # A non-pay word right after the figure ("relocation package") rules it out
    # only when no pay word introduced it since the previous figure: stripped
    # tags put the next heading right after a real range ("Pay Range: $X - $Y
    # Bonus: ..."), and that range is still pay.
    introduced = _PAY.search(text, max(window, prev_end), m.start())
    if introduced is None and _NOT_PAY_AFTER.match(text, m.end()):
        return None
    currency = m.group("code") or _PREFIX_CURRENCY[m.group("c1")]
    period = _period_for(text, m.start(), m.end(), hi)
    if period is None:
        if explicit_only:
            return None
        # An unmarked range in salary magnitudes is yearly; anything smaller
        # could be hourly or a benefit, so it isn't read at all.
        period = "year"
    if not _plausible(hi, period) or lo > hi:
        return None
    return Salary(min=lo, max=hi, currency=currency, period=period)


def parse_salary_text(description: str) -> Optional[Salary]:
    """A salary range stated in a job description ("$150,000 - $180,000",
    "$150k to $180k", "$75/hr"), or ``None``.

    A range in salary magnitudes is read as yearly unless a period follows it.
    A single figure, or a range too small to be yearly, is read only when a
    period follows it and pay words introduce it ("Pay: $75/hr"), since a lone
    "$5,000" is as likely a stipend as a salary. Figures introduced by a benefit
    word ("bonus", "401k match") are skipped. When
    the text states several ranges (pay zones, per-location bands), the result
    spans them all: the lowest minimum and the highest maximum in the first
    currency found, annualized when they're stated per different periods.
    """
    if not any(c in description for c in "$£€&"):
        return None
    text = _plain_text(description)
    found: list[Salary] = []
    covered: list[tuple[int, int]] = []
    for m in _RANGE.finditer(text):
        k1, k2 = m.group("k1"), m.group("k2")
        lo = _amount(m.group("n1"), k1 or (k2 if float(m.group("n1").replace(",", "")) < 1000 else None))
        hi = _amount(m.group("n2"), k2)
        prev_end = covered[-1][1] if covered else 0
        cand = _candidate(
            text, m, lo, hi, explicit_only=lo < 1000 and not k1 and not k2, prev_end=prev_end
        )
        if cand:
            found.append(cand)
        covered.append(m.span())
    for m in _SINGLE.finditer(text):
        if any(s <= m.start() < e for s, e in covered):
            continue
        value = _amount(m.group("n1"), m.group("k1"))
        prev_end = max((e for _, e in covered if e <= m.start()), default=0)
        cand = _candidate(text, m, value, value, explicit_only=True, prev_end=prev_end)
        if cand:
            found.append(cand)
    return _combine(found)


def _combine(found: list[Salary]) -> Optional[Salary]:
    if not found:
        return None
    currency = found[0].currency
    same = [s for s in found if s.currency == currency]
    periods = {s.period for s in same}
    if len(periods) > 1:
        same = [
            Salary(annualize(s.min, s.period), annualize(s.max, s.period), currency, "year")
            for s in same
            if s.period in _PER_YEAR
        ]
        if not same:
            return None
    period = same[0].period
    mins = [s.min for s in same if s.min is not None]
    maxes = [s.max for s in same if s.max is not None]
    return Salary(
        min=min(mins) if mins else None,
        max=max(maxes) if maxes else None,
        currency=currency,
        period=period,
    )


def stored_salary(row: Any) -> Optional[Salary]:
    """The ``Salary`` a row's ``salary_*`` columns hold (a ``JobPosting`` or a
    query row with those names), or ``None`` when they're empty."""
    currency, period = row.salary_currency, row.salary_period
    if not currency or not period or (row.salary_min is None and row.salary_max is None):
        return None
    return Salary(min=row.salary_min, max=row.salary_max, currency=currency, period=period)


#: The currency ``SearchProfile.min_salary`` is stated in.
MIN_SALARY_CURRENCY = "USD"


def below_minimum(salary: Optional[Salary], minimum: Optional[int]) -> Optional[str]:
    """The drop reason when ``salary`` tops out below a yearly USD ``minimum``,
    else ``None``. Never a guess: no minimum, no salary, no stated top, another
    currency, or a period with no safe yearly conversion all keep the posting.
    The top of the range is what's compared, so a range reaching the minimum stays.
    """
    if not minimum or salary is None or salary.currency != MIN_SALARY_CURRENCY:
        return None
    top = annualize(salary.max, salary.period)
    if top is None or top >= minimum:
        return None
    stated = short_money(top, salary.currency)
    if salary.period != "year":
        stated += f" a year ({short_money(salary.max or 0, salary.currency)}/{salary.period})"
    return f"salary max {stated} below your {short_money(minimum, MIN_SALARY_CURRENCY)} minimum"
