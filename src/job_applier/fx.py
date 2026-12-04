"""Exchange rates for the minimum-salary rule: the European Central Bank's daily
reference rates, fetched once per scrape and stored in ``AppSetting``.

The minimum is stated in US dollars (``salary.MIN_SALARY_CURRENCY``); a posting
paid in another currency is converted with these before it's compared. The ECB
quotes ~30 currencies against the euro, free and keyless; they're stored here as
US dollars per unit of each currency so matching only multiplies.

A failed fetch keeps whatever was stored last, and a currency with no rate is
never converted, so the rule keeps the posting rather than guess.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from typing import Optional

import httpx
from sqlmodel import Session

from job_applier.contracts import FX_RATES_KEY
from job_applier.filters import FilterConfig
from job_applier.models.db import engine, get_setting, set_setting
from job_applier.salary import MIN_SALARY_CURRENCY

log = logging.getLogger(__name__)

ECB_DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"

_TIME = re.compile(r"""<Cube\s+time=['"](\d{4}-\d{2}-\d{2})['"]""")
_RATE = re.compile(r"""<Cube\s+currency=['"]([A-Z]{3})['"]\s+rate=['"]([0-9]+(?:\.[0-9]+)?)['"]""")


def _download() -> str:
    resp = httpx.get(ECB_DAILY_URL, timeout=20.0, follow_redirects=True)
    resp.raise_for_status()
    return resp.text


def parse_ecb(xml: str) -> tuple[str, dict[str, float]]:
    """The ECB daily feed as ``(date, usd_per_unit)``: US dollars per one unit of
    each currency it quotes, EUR included.

    Raises:
        ValueError: the feed has no date, no USD rate, or a zero rate.
    """
    date = _TIME.search(xml)
    per_eur = {code: float(rate) for code, rate in _RATE.findall(xml)}
    usd_per_eur = per_eur.get(MIN_SALARY_CURRENCY)
    if date is None or not usd_per_eur or any(r <= 0 for r in per_eur.values()):
        raise ValueError("unexpected ECB reference-rate feed")
    per_eur["EUR"] = 1.0
    rates = {code: usd_per_eur / rate for code, rate in per_eur.items()}
    rates[MIN_SALARY_CURRENCY] = 1.0
    return date.group(1), rates


def refresh_rates() -> bool:
    """Fetch today's rates and store them. Never raises: on any failure the
    previously stored rates stay and ``False`` is returned. The download runs
    with no session open; the write is one short transaction."""
    try:
        date, rates = parse_ecb(_download())
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("exchange-rate fetch failed, keeping the stored rates: %s", exc)
        return False
    try:
        with Session(engine()) as session:
            set_setting(session, FX_RATES_KEY, json.dumps({"date": date, "usd_per": rates}))
    except Exception:  # noqa: BLE001 - a lost lock race keeps the old rates; a scrape mustn't fail over it
        log.exception("storing exchange rates failed, keeping the stored rates")
        return False
    return True


def stored_rates(session: Session) -> tuple[Optional[str], dict[str, float]]:
    """The stored ``(date, usd_per_unit)``, or ``(None, {})`` when none were
    ever fetched. Parsed defensively: a malformed row reads as no rates."""
    raw = get_setting(session, FX_RATES_KEY)
    try:
        data = json.loads(raw) if raw else {}
        rates = data.get("usd_per") if isinstance(data, dict) else None
        if not isinstance(rates, dict):
            return None, {}
        clean = {
            str(code): float(rate)
            for code, rate in rates.items()
            if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate > 0
        }
        date = data.get("date")
        return (date if isinstance(date, str) else None), clean
    except (ValueError, TypeError):
        return None, {}


def with_rates(cfg: FilterConfig, session: Session) -> FilterConfig:
    """``cfg`` carrying the stored exchange rates for the minimum-salary rule."""
    return replace(cfg, usd_rates=stored_rates(session)[1])
