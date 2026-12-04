"""A posting's salary range: read from the source's structured pay data when it
sends any, otherwise parsed out of the description text.

Stdlib-only, like ``countries``, so ingest, the filter, and the migrations can
all import it. Everything here errs toward *no salary*: the minimum-salary rule
drops a posting on what this returns, so a figure that might be a signing bonus,
a benefit, or a funding round is discarded rather than guessed at.
"""

from __future__ import annotations

import html
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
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
    Rounds before choosing the format, so $53,040 is ``$53k``, not ``$53.0k``,
    and rounds halves up, as the frontend's ``formatAmount`` does."""
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    if value >= 1_000_000:
        m = math.floor(value / 100_000 + 0.5) / 10
        return f"{symbol}{m:.0f}M" if m == int(m) else f"{symbol}{m:.1f}M"
    if value >= 1000:
        k = math.floor(value / 100 + 0.5) / 10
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

# The one list of currency symbols every pattern below is built from. A sign's
# currency; ¥ is ``None``: yen or yuan, so it's read only when a code says which.
_SIGN_CURRENCY: dict[str, Optional[str]] = {
    "$": "USD", "£": "GBP", "€": "EUR", "¥": None, "₹": "INR", "₩": "KRW", "₪": "ILS", "₱": "PHP",
}
# Symbols that start with a letter, read only before a figure.
_LETTER_SYMBOL_CURRENCY = {
    "CA$": "CAD", "C$": "CAD", "AU$": "AUD", "A$": "AUD", "US$": "USD", "NZ$": "NZD",
    "S$": "SGD", "HK$": "HKD", "MX$": "MXN", "R$": "BRL", "Rs": "INR", "Rs.": "INR",
}
# Any symbol or code's currency.
_PREFIX_CURRENCY: dict[str, Optional[str]] = {
    **_LETTER_SYMBOL_CURRENCY,
    **_SIGN_CURRENCY,
    **{code: code for code in _CODE_SYMBOLS.split("|")},
}
_SIGN_CLASS = re.escape("".join(_SIGN_CURRENCY))


def _alternation(symbols: Any) -> str:
    """``symbols`` as a regex alternation, longest first so "Rs." beats "Rs"."""
    return "|".join(re.escape(sym) for sym in sorted(symbols, key=len, reverse=True))


# A symbol, or a code standing in for one. Letter-led ones must not follow a
# letter, so "SR$" or "PROJECTS 2024" isn't read as one.
_CURRENCY = (
    r"(?P<{n}>(?<![A-Za-z])(?:"
    + _alternation(_LETTER_SYMBOL_CURRENCY)
    + "|" + _CODE_SYMBOLS
    + r")|" + _alternation(_SIGN_CURRENCY) + ")"
)
# A figure in any common grouping. Only shapes money can't be confused in:
# a dot or space before exactly three digits groups thousands ("70.000",
# "70 000"; money never has three decimals). The US shape takes no lookahead,
# so a typo'd "$220,0000" still reads as $220,000.
_GROUPED = (
    r"\d{{1,3}}(?:,\d{{3}})+(?:\.\d{{1,2}})?"  # 150,000.00
    r"|\d{{1,3}}(?:,\d{{2}})+,\d{{3}}(?:\.\d{{1,2}})?(?!\d)"  # 25,00,000 (Indian)
    r"|\d{{1,3}}(?:\.\d{{3}})+(?:,\d{{1,2}})?(?!\d)"  # 70.000,50
    r"|\d{{1,3}}(?: \d{{3}})+(?:[.,]\d{{1,2}})?(?!\d)"  # 70 000
)
_NUMBER = r"(?P<{n}>" + _GROUPED + r"|\d+(?:\.\d{{1,2}})?)"
# With the currency after the figure (the European order), a bare decimal comma
# too: "28,61 €". Not before it: "$100,00 - $140,000" is a typo, not $100.
_NUMBER_POST = r"(?P<{n}>" + _GROUPED + r"|\d+,\d{{2}}(?![\d,])|\d+(?:\.\d{{1,2}})?)"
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

# The currency written after the figures instead: "70.000 €", "600 000 SEK",
# "60.000 € - 75.000 €". A trailing "$" isn't read ("150 000 $" is usually
# Canadian, in French), nor "kr" (Swedish, Norwegian, or Danish).
_POST_SYMBOLS = _alternation(sym for sym in _SIGN_CURRENCY if sym != "$") + f"|{_CODES}"
_POST = rf"\s?(?P<post>{_POST_SYMBOLS})(?![A-Za-z])"
# Not right after a symbol or another figure: those are ``_RANGE``/``_SINGLE``'s.
_BARE_START = rf"(?<![\d.,{_SIGN_CLASS}])"


def _bare_figure(n: int) -> str:
    return _NUMBER_POST.format(n=f"n{n}") + _SUFFIX.format(n=f"k{n}") + _BIG


_RANGE_POST = re.compile(
    _BARE_START + _bare_figure(1) + rf"(?:\s?(?:{_POST_SYMBOLS})(?![A-Za-z]))?"
    + r"\s*(?:-|–|—|to|and)\s*" + _bare_figure(2) + _POST
)
_SINGLE_POST = re.compile(_BARE_START + _bare_figure(1) + _POST)

# Indian notation: "25 LPA", "₹25 - 30 lakhs", "Rs. 1.2 crore". Always rupees.
_LAKH_AMOUNT = r"(?P<{n}>\d+(?:\.\d{{1,2}})?)"
_LAKH_PREFIX = r"(?:(?<![A-Za-z])(?:INR|Rs\.?|₹)\s?)?"
_LAKH = re.compile(
    _LAKH_PREFIX + _LAKH_AMOUNT.format(n="n1")
    + r"(?:\s*(?:-|–|—|to)\s*" + _LAKH_PREFIX + _LAKH_AMOUNT.format(n="n2") + r")?"
    + r"\s*(?P<unit>LPA|lpa|[Ll]akhs?|[Ll]acs?|[Cc]rores?|Cr)\b"
)
# A rupee marker before a lakh figure: without one (or "LPA"), "10 - 20 lakh"
# could as well be users or customers, so it's read only after a pay word.
_RUPEE_MARKED = re.compile(r"INR|Rs|₹")
_LAKH_UNIT = {"lpa": 100_000, "lakh": 100_000, "lac": 100_000, "crore": 10_000_000, "cr": 10_000_000}

# Anything the patterns above could start from ("&" for escaped HTML).
_MAY_HAVE_CURRENCY = re.compile(
    rf"[{_SIGN_CLASS}&]|\b(?:{_CODES}|Rs|LPA|lpa)\b|[Ll]akh|[Cc]rore|\b[Ll]acs?\b"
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
    rf"\s*(?:(?:{_CODES}|in|of|a|an|annual|yearly|one[\s-]?time|total)\s+)*"
    + _NOT_PAY.pattern,
    re.I,
)
_PAY = re.compile(
    r"\b(?:salary|salaries|pay|compensation|base|wage|wages|rate|ote|earnings|band|range|ctc)\b",
    re.I,
)

def _plain_text(description: str) -> str:
    # Unescape twice: Greenhouse stores its HTML entity-escaped (&lt;div&gt;).
    text = html.unescape(html.unescape(description))
    return _SPACE.sub(" ", _TAG.sub(" ", text))


_DECIMAL_COMMA = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+,\d{1,2}")


def _number_value(num: str) -> float:
    """A ``_NUMBER`` match as a float: "70.000,50" and "28,61" use a decimal
    comma; every other shape groups with commas (or spaces) and has a dot."""
    num = num.replace(" ", "")
    if _DECIMAL_COMMA.fullmatch(num):
        return float(num.replace(".", "").replace(",", "."))
    return float(num.replace(",", ""))


def _amount(num: str, k: Optional[str]) -> float:
    value = _number_value(num)
    return value * 1000 if k else value


def _currency_of(m: re.Match[str]) -> Optional[str]:
    """The currency a figure match names: a code or symbol after it, a code
    before it, or its symbol. ``None`` for a bare ¥."""
    groups = m.groupdict()
    if groups.get("post"):
        return _PREFIX_CURRENCY.get(groups["post"], groups["post"])
    return groups.get("code") or groups.get("lead") or _PREFIX_CURRENCY[groups["c1"]]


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
    currency: Optional[str] = None,
    period: Optional[str] = None,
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
    currency = currency or _currency_of(m)
    if currency is None:
        return None
    period = period or _period_for(text, m.start(), m.end(), hi)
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
    searched), else the one stated first in the text.
    """
    if not _MAY_HAVE_CURRENCY.search(description):
        return None
    text = _plain_text(description)
    # (position, salary): the currency is taken from the earliest figure.
    found: list[tuple[int, Salary]] = []
    covered: list[tuple[int, int]] = []

    def overlaps(m: re.Match[str]) -> bool:
        return any(s < m.end() and m.start() < e for s, e in covered)

    def prev_end(m: re.Match[str]) -> int:
        return max((e for _, e in covered if e <= m.start()), default=0)

    # Lakhs first: "₹25 - 30 LPA" is also a (too small) ``_RANGE``.
    for m in _LAKH.finditer(text):
        unit = m.group("unit").lower().rstrip("s")
        scale = _LAKH_UNIT[unit]
        lo = float(m.group("n1")) * scale
        hi = float(m.group("n2")) * scale if m.group("n2") else lo
        # LPA is per year by name; a bare lakh figure is too, by convention
        # (Indian pay is stated as annual CTC) unless a period follows.
        period = "year" if unit == "lpa" else _period_for(text, m.start(), m.end(), hi) or "year"
        marked = unit == "lpa" or _RUPEE_MARKED.match(m.group(0)) is not None
        cand = _candidate(
            text, m, lo, hi, explicit_only=m.group("n2") is None or not marked,
            prev_end=prev_end(m), currency="INR", period=period,
        )
        if cand:
            found.append((m.start(), cand))
        covered.append(m.span())
    for pattern in (_RANGE, _RANGE_POST):
        for m in pattern.finditer(text):
            if overlaps(m):
                continue
            k1, k2 = m.group("k1"), m.group("k2")
            lo = _amount(m.group("n1"), k1 or (k2 if _number_value(m.group("n1")) < 1000 else None))
            hi = _amount(m.group("n2"), k2)
            cand = _candidate(
                text, m, lo, hi, explicit_only=lo < 1000 and not k1 and not k2, prev_end=prev_end(m)
            )
            if cand:
                found.append((m.start(), cand))
            covered.append(m.span())
    for pattern in (_SINGLE, _SINGLE_POST):
        for m in pattern.finditer(text):
            if overlaps(m):
                continue
            value = _amount(m.group("n1"), m.group("k1"))
            cand = _candidate(text, m, value, value, explicit_only=True, prev_end=prev_end(m))
            if cand:
                found.append((m.start(), cand))
    return _combine([s for _, s in sorted(found, key=lambda f: f[0])])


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
