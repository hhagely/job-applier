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
from collections.abc import Mapping
from typing import Any, Optional

# Yearly multipliers. ``day`` is a valid period too, kept for display, but has
# none: how many days a year a day rate covers would be a guess.
_PER_YEAR = {"year": 1, "month": 12, "week": 52, "hour": 2080}

# A full-time salary, annualized, outside this is not a salary (a stipend, a
# benefit credit, a funding round that slipped past the suffix check).
# In US dollars: a currency worth much less than a dollar scales both bounds by
# ``_ROUGH_PER_USD`` (¥9,000,000 is a salary, $9,000,000 isn't).
_MIN_ANNUAL = 15_000
_MAX_ANNUAL = 5_000_000

# Roughly how many units of a currency buy one US dollar, for the plausibility
# bounds only (never for conversion, which uses ``fx``'s daily rates). Only
# orders of magnitude matter here, so these needn't track the market. A currency
# missing from the table is treated as worth about a dollar.
_ROUGH_PER_USD = {
    "BRL": 5.5, "CNY": 7.2, "CZK": 23, "DKK": 7, "HKD": 7.8, "HUF": 370,
    "IDR": 16_000, "ILS": 3.7, "INR": 85, "ISK": 140, "JPY": 150, "KRW": 1_400,
    "MXN": 18, "MYR": 4.5, "NOK": 11, "PHP": 58, "PLN": 4, "RON": 4.6,
    "SEK": 10.5, "THB": 35, "TRY": 35, "ZAR": 18, "BGN": 1.8,
}


@dataclass(frozen=True)
class Salary:
    """A pay range. ``min``/``max`` are in ``currency`` per ``period`` (``year``,
    ``month``, ``week``, ``day``, or ``hour``). Either bound may be ``None`` when
    a source's structured pay gave only one; a single figure parsed from text
    sets both to it."""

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
    """``$150k`` / ``£42.5k`` / ``$31.20`` / ``JPY 9M`` for a drop reason.
    Rounds before choosing the format, so $53,040 is ``$53k``, not ``$53.0k``."""
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    if value >= 1_000_000:
        m = round(value / 1_000_000, 1)
        return f"{symbol}{m:.0f}M" if m == int(m) else f"{symbol}{m:.1f}M"
    if value >= 1000:
        k = round(value / 1000, 1)
        return f"{symbol}{k:.0f}k" if k == int(k) or k >= 100 else f"{symbol}{k:.1f}k"
    return f"{symbol}{value:.0f}" if value == int(value) else f"{symbol}{value:.2f}"


# ¥ is left out on purpose: it's both the yen and the yuan.
_SYMBOLS = {
    "USD": "$", "CAD": "CA$", "AUD": "A$", "GBP": "£", "EUR": "€", "NZD": "NZ$",
    "SGD": "S$", "HKD": "HK$", "MXN": "MX$", "BRL": "R$", "INR": "₹", "KRW": "₩",
    "ILS": "₪", "PHP": "₱",
}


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
    currency = currency.strip().upper()
    if not _plausible(hi if hi is not None else lo, period, currency):
        return None
    return Salary(min=lo, max=hi, currency=currency, period=period)


def _plausible(value: Optional[float], period: str, currency: str) -> bool:
    """A figure that annualizes to a full-time salary in ``currency`` (a period
    with no safe conversion passes: there's nothing to check it against)."""
    annual = annualize(value, period)
    scale = _ROUGH_PER_USD.get(currency, 1)
    return annual is None or _MIN_ANNUAL * scale <= annual <= _MAX_ANNUAL * scale


# ---- description text -------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")

# Every currency the ECB quotes (what ``fx`` can convert).
_ECB_CODES = (
    "USD|EUR|JPY|BGN|CZK|DKK|GBP|HUF|PLN|RON|SEK|CHF|ISK|NOK|TRY|AUD|BRL|CAD|CNY|"
    "HKD|IDR|ILS|INR|KRW|MXN|MYR|NZD|PHP|SGD|THB|ZAR"
)
# Codes that may stand in for a symbol before a figure ("CHF 120,000"). PHP is
# left out: "PHP 8" is far likelier the language than the peso (₱ is read).
_CODE_SYMBOLS = _ECB_CODES.replace("|PHP", "")
# A symbol, or a code standing in for one. Letter-led ones must not follow a
# letter, so "SR$" or "PROJECTS 2024" isn't read as one.
_CURRENCY = (
    r"(?P<{n}>(?<![A-Za-z])(?:CA\$|C\$|AU\$|A\$|US\$|NZ\$|S\$|HK\$|MX\$|R\$|"
    + _CODE_SYMBOLS
    + r")|\$|£|€|¥|₹|₩|₪|₱)"
)
_NUMBER = r"(?P<{n}>\d{{1,3}}(?:,\d{{3}})+(?:\.\d{{1,2}})?|\d+(?:\.\d{{1,2}})?)"
_SUFFIX = r"(?P<{n}>[kK](?![a-zA-Z]))?"
# Not a salary: "$2.4B", "$100M+ ARR", "$5 million".
_BIG = r"(?!\s?(?:[mMbB](?![a-zA-Z])|million|billion|mm\b))"
# Currency codes written next to a figure ("$160,000 USD", "CNY ¥500,000").
_CODES = _ECB_CODES
_CODE_PREFIX = rf"(?:(?:{_CODES})\s?)?"
_CODE_SUFFIX = rf"(?:\s?(?P<code>{_CODES})\b)?"
# A code before the first figure's symbol: it names the currency ¥ leaves open.
_LEAD_CODE = rf"(?:(?<![A-Za-z])(?P<lead>{_CODES})\s?)?"


def _figure(n: int, *, symbol_optional: bool = False) -> str:
    """One amount, its groups suffixed ``n``: symbol, number, optional ``k``."""
    symbol = _CURRENCY.format(n=f"c{n}") + r"\s?"
    if symbol_optional:
        symbol = f"(?:{symbol})?"
    return symbol + _NUMBER.format(n=f"n{n}") + _SUFFIX.format(n=f"k{n}") + _BIG


# The second figure's symbol is optional: "$150,000 - 180,000".
_RANGE = re.compile(
    _LEAD_CODE + _figure(1) + r"\s*(?:-|–|—|to|and)\s*" + _CODE_PREFIX
    + _figure(2, symbol_optional=True) + _CODE_SUFFIX
)
_SINGLE = re.compile(_LEAD_CODE + _figure(1) + _CODE_SUFFIX)
# Anything ``_RANGE``/``_SINGLE`` could start from ("&" for escaped HTML).
_MAY_HAVE_CURRENCY = re.compile(rf"[$£€¥₹₩₪₱&]|\b(?:{_CODES})\b")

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
    rf"\s*(?:(?:{_CODES}|in|of|a|an|annual|yearly|one[\s-]?time|total)\s+)*"
    + _NOT_PAY.pattern,
    re.I,
)
_PAY = re.compile(
    r"\b(?:salary|salaries|pay|compensation|base|wage|wages|rate|ote|earnings|band|range)\b",
    re.I,
)

# A symbol's currency. ¥ is ``None``: yen or yuan, so it's read only when a
# code says which.
_PREFIX_CURRENCY: dict[str, Optional[str]] = {
    "CA$": "CAD", "C$": "CAD", "AU$": "AUD", "A$": "AUD", "US$": "USD", "$": "USD",
    "£": "GBP", "€": "EUR", "NZ$": "NZD", "S$": "SGD", "HK$": "HKD", "MX$": "MXN",
    "R$": "BRL", "₹": "INR", "₩": "KRW", "₪": "ILS", "₱": "PHP", "¥": None,
    **{code: code for code in _CODE_SYMBOLS.split("|")},
}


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
    currency = m.group("code") or m.group("lead") or _PREFIX_CURRENCY[m.group("c1")]
    if currency is None:
        return None
    period = _period_for(text, m.start(), m.end(), hi)
    if period is None:
        if explicit_only:
            return None
        # An unmarked range in salary magnitudes is yearly; anything smaller
        # could be hourly or a benefit, so it isn't read at all.
        period = "year"
    if not _plausible(hi, period, currency) or lo > hi:
        return None
    return Salary(min=lo, max=hi, currency=currency, period=period)


def parse_salary_text(description: str) -> Optional[Salary]:
    """A salary range stated in a job description ("$150,000 - $180,000",
    "$150k to $180k", "$75/hr"), or ``None``.

    A range in salary magnitudes is read as yearly unless a period follows it.
    A single figure, or a range too small to be yearly, is read only when pay
    words introduce it and a period follows it ("Pay: $75/hr") or an "hourly"
    heading comes just before it ("Hourly Rate Range $23.41 - $31.20"), since a
    lone "$5,000" is as likely a stipend as a salary. Figures named as a benefit
    ("bonus", "401k match", "relocation package") are skipped. When
    the text states several ranges (pay zones, per-location bands), the result
    spans them all: the lowest minimum and the highest maximum in one currency,
    annualized when they're stated per different periods. That currency is USD
    when any range is in it (the minimum salary is in USD, and the US is always
    searched), else the first one found.
    """
    if not _MAY_HAVE_CURRENCY.search(description):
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
    currencies = {s.currency for s in found}
    currency = MIN_SALARY_CURRENCY if MIN_SALARY_CURRENCY in currencies else found[0].currency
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


def salary_columns(salary: Optional[Salary]) -> dict[str, Any]:
    """``salary`` as ``JobPosting``'s ``salary_*`` column values (all ``None``
    when there's no salary): the inverse of ``stored_salary``."""
    return {
        "salary_min": salary.min if salary else None,
        "salary_max": salary.max if salary else None,
        "salary_currency": salary.currency if salary else None,
        "salary_period": salary.period if salary else None,
    }


#: Every ``salary_*`` column, in ``salary_columns`` order.
SALARY_COLUMNS = tuple(salary_columns(None))

#: The currency ``SearchProfile.min_salary`` is stated in.
MIN_SALARY_CURRENCY = "USD"



def to_usd(amount: float, currency: str, usd_rates: Mapping[str, float]) -> Optional[float]:
    """``amount`` of ``currency`` in US dollars, using ``usd_rates`` (US dollars
    per unit, from ``fx``), or ``None`` when the currency has no known rate."""
    if currency == MIN_SALARY_CURRENCY:
        return amount
    rate = usd_rates.get(currency)
    return amount * rate if rate else None
