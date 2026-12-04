"""Exchange rates for the minimum-salary rule: the ECB feed is parsed, stored
on each scrape, kept when a fetch fails, and used by matching. No network: the
download is stubbed (conftest makes it fail by default)."""

from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from job_applier import fx, ingest, matching
from job_applier.config import settings
from job_applier.contracts import FX_RATES_KEY
from job_applier.models import db
from job_applier.models.db import FilterStatus, JobProfileLink, SearchProfile, get_setting, set_setting
from job_applier.sources.base import RawJob

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
  xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <Cube>
    <Cube time='2026-12-03'>
      <Cube currency='USD' rate='1.0900'/>
      <Cube currency='JPY' rate='163.50'/>
      <Cube currency='GBP' rate='0.8583'/>
    </Cube>
  </Cube>
</gesmes:Envelope>
"""


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "jobs.db")
    monkeypatch.setattr(db, "_engine", None)
    db.create_db_and_tables()
    yield db.engine()
    monkeypatch.setattr(db, "_engine", None)


def _rates(engine) -> tuple[str | None, dict[str, float]]:
    with Session(engine) as s:
        return fx.stored_rates(s)


def test_parse_ecb_quotes_every_currency_in_us_dollars():
    date, rates = fx.parse_ecb(FEED)
    assert date == "2026-12-03"
    assert rates["USD"] == 1.0
    assert rates["EUR"] == pytest.approx(1.09)
    assert rates["GBP"] == pytest.approx(1.09 / 0.8583)
    assert rates["JPY"] == pytest.approx(1.09 / 163.5)


@pytest.mark.parametrize(
    "feed",
    ["", "<html>maintenance</html>", FEED.replace("currency='USD'", "currency='XXX'"),
     FEED.replace("rate='0.8583'", "rate='0'")],
)
def test_parse_ecb_rejects_an_unexpected_feed(feed):
    with pytest.raises(ValueError):
        fx.parse_ecb(feed)


def test_refresh_stores_the_rates_with_their_date(fresh_db, monkeypatch):
    monkeypatch.setattr(fx, "_download", lambda: FEED)
    assert fx.refresh_rates() is True
    date, rates = _rates(fresh_db)
    assert date == "2026-12-03"
    assert rates["EUR"] == pytest.approx(1.09)


@pytest.mark.parametrize("download", ["offline", "bad feed"])
def test_a_failed_fetch_keeps_the_last_good_rates(fresh_db, monkeypatch, download):
    monkeypatch.setattr(fx, "_download", lambda: FEED)
    fx.refresh_rates()
    if download == "bad feed":
        monkeypatch.setattr(fx, "_download", lambda: "<html>maintenance</html>")
    else:
        monkeypatch.setattr(fx, "_download", lambda: (_ for _ in ()).throw(httpx.ConnectError("x")))
    assert fx.refresh_rates() is False
    assert _rates(fresh_db) == ("2026-12-03", fx.parse_ecb(FEED)[1])


def test_a_failed_store_keeps_the_last_good_rates(fresh_db, monkeypatch):
    monkeypatch.setattr(fx, "_download", lambda: FEED)
    fx.refresh_rates()
    newer = FEED.replace("2026-12-03", "2026-12-04").replace("rate='0.8583'", "rate='0.9'")
    monkeypatch.setattr(fx, "_download", lambda: newer)

    def locked(*_a, **_k):
        raise OperationalError("UPDATE", {}, Exception("database is locked"))

    monkeypatch.setattr(fx, "set_setting", locked)
    assert fx.refresh_rates() is False
    assert _rates(fresh_db) == ("2026-12-03", fx.parse_ecb(FEED)[1])


@pytest.mark.parametrize("stored", [None, "not json", "[]", '{"usd_per": "x"}'])
def test_missing_or_malformed_stored_rates_read_as_none(fresh_db, stored):
    if stored is not None:
        with Session(fresh_db) as s:
            set_setting(s, FX_RATES_KEY, stored)
    assert _rates(fresh_db) == (None, {})


def test_a_scrape_refreshes_the_rates_and_survives_a_failed_fetch(fresh_db, monkeypatch):
    # conftest's stub makes the download fail: the scrape still completes.
    ingest.run_ingest(sources=[])
    assert _rates(fresh_db) == (None, {})
    monkeypatch.setattr(fx, "_download", lambda: FEED)
    ingest.run_ingest(sources=[])
    with Session(fresh_db) as s:
        assert json.loads(get_setting(s, FX_RATES_KEY))["date"] == "2026-12-03"


def test_matching_converts_with_the_stored_rates(fresh_db, monkeypatch):
    with Session(fresh_db) as s:
        p = SearchProfile(
            name="Picky", is_active=True, min_salary=150000,
            seniority_terms=["senior"], required_tech=["typescript"],
        )
        s.add(p)
        s.commit()
        pid = p.id
    stats = ingest.IngestStats()
    with Session(fresh_db) as s:
        caches = ingest._IngestCaches.load(s)
        for i, pay in enumerate(["€60,000 - €70,000", "£100,000 - £120,000"]):
            ingest.ingest_one(
                s,
                RawJob(
                    source="test", source_id=f"t-{i}", url=f"https://example.com/{i}",
                    title=f"Senior Engineer {i}", company_name=f"Co{i}",
                    description=f"TypeScript. Salary range: {pay}",
                    location="Remote - US", remote=True,
                ),
                stats,
                caches=caches,
            )
        s.commit()
    low_eur, high_gbp = caches.new_ids

    # No rates yet: nothing in another currency is dropped.
    matching.match_profile(pid)
    monkeypatch.setattr(fx, "_download", lambda: FEED)
    fx.refresh_rates()
    matching.match_profile(pid, rematch=True)

    with Session(fresh_db) as s:
        links = {
            link.job_id: link
            for link in s.exec(
                select(JobProfileLink).execution_options(all_profiles=True)
            ).all()
        }
    assert links[low_eur].filter_status is FilterStatus.dropped
    assert links[low_eur].filter_reason == "salary max €70k (~$76.3k) below your $150k minimum"
    assert links[high_gbp].filter_status is FilterStatus.passed
