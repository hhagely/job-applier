"""Adapter-level unit tests for the sources.

Each adapter's parser is tested with a hand-built sample payload so the test
stays hermetic — no network, no fixture files. Workday exercises its slug
parsing and title gate (``parse_slug`` / ``TITLE_GATE``) rather than the
list/detail fetch dance.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

import httpx
import pytest

from job_applier.contracts import html_to_text
from job_applier.countries import US_MARKET, Market
from job_applier.filters import evaluate_shared
from job_applier.sources import ashby as ashby_mod
from job_applier.sources import greenhouse as greenhouse_mod
from job_applier.sources import jibe as jibe_mod
from job_applier.sources import lever as lever_mod
from job_applier.sources import oracle as oracle_mod
from job_applier.sources import pinpoint as pinpoint_mod
from job_applier.sources import smartrecruiters as smartrecruiters_mod
from job_applier.sources import teamtailor as teamtailor_mod
from job_applier.sources import workable as workable_mod
from job_applier.sources import workday as workday_mod
from job_applier.sources.ashby import _normalize as ashby_normalize
from job_applier.sources.base import RawJob, fetch_boards, looks_remote, parse_date_multi, parse_iso_date
from job_applier.sources.greenhouse import _normalize as greenhouse_normalize
from job_applier.sources.hackernews import (
    _html_to_text,
    _normalize_thread,
    _parse_header,
)
from job_applier.sources.lever import _normalize as lever_normalize
from job_applier.sources.jibe import _normalize as jibe_normalize
from job_applier.sources.oracle import (
    _derive_company as oracle_derive_company,
)
from job_applier.sources.oracle import _combine_description as oracle_combine_description
from job_applier.sources.oracle import _first_item as oracle_first_item
from job_applier.sources.oracle import _normalize as oracle_normalize
from job_applier.sources.oracle import _parse_list as oracle_parse_list
from job_applier.sources.oracle import parse_slug as oracle_parse_slug
from job_applier.sources import refresh as refresh_mod
from job_applier.sources import verify as verify_mod
from job_applier.sources.seeding import valid_slugs
from job_applier.sources.pinpoint import _normalize as pinpoint_normalize
from job_applier.sources.remoteok import _normalize as remoteok_normalize
from job_applier.sources.teamtailor import _normalize as teamtailor_normalize
from job_applier.sources.smartrecruiters import _normalize as sr_normalize
from job_applier.sources.weworkremotely import (
    _extract_company_url as wwr_extract_url,
)
from job_applier.sources.weworkremotely import _normalize as wwr_normalize
from job_applier.sources.workable import _normalize as workable_normalize
from job_applier.sources.workday import TITLE_GATE, parse_slug
from job_applier.sources.ycombinator import (
    _extract_jobposting_ld,
    _split_hn_title,
)


class TestSharedHelpers:
    def test_looks_remote_matches_any_fragment_case_insensitively(self):
        assert looks_remote("San Francisco, CA", "US Remote") is True
        assert looks_remote("REMOTE") is True
        assert looks_remote("Austin, TX", None) is False
        assert looks_remote() is False

    def test_html_to_text_flattens_blocks_and_unescapes(self):
        out = html_to_text("<p>Hello &amp; <a href='x'>world</a></p><div>Line 2</div>")
        assert "Hello & world" in out
        assert "Line 2" in out
        assert "<" not in out

    def test_html_to_text_empty_input(self):
        assert html_to_text("") == ""
        assert html_to_text(None) == ""


class TestSharedDateParsing:
    def test_parse_iso_date_handles_z_and_offset(self):
        want = datetime(2026, 4, 2, 21, 0, 55, tzinfo=timezone.utc)
        assert parse_iso_date("2026-04-02T21:00:55Z") == want
        assert parse_iso_date("2026-04-02T21:00:55+00:00") == want
        # An offset is converted to UTC, not dropped (the DB stores naive).
        got = parse_iso_date("2026-04-02T16:00:55-05:00")
        assert got == want and got.tzinfo == timezone.utc
        # Naive and date-only values are read as UTC.
        assert parse_iso_date("2026-04-02T21:00:55") == want
        assert parse_iso_date("2026-04-02") == datetime(2026, 4, 2, tzinfo=timezone.utc)

    def test_parse_rfc822_date_reads_pubdate_as_utc(self):
        from job_applier.sources.base import parse_rfc822_date

        assert parse_rfc822_date("Thu, 02 Apr 2026 16:00:55 -0500") == datetime(
            2026, 4, 2, 21, 0, 55, tzinfo=timezone.utc
        )
        assert parse_rfc822_date("") is None
        assert parse_rfc822_date("garbage") is None

    def test_parse_epoch_seconds_and_millis(self):
        from job_applier.sources.base import parse_epoch

        want = datetime(2026, 4, 2, 21, 0, 55, tzinfo=timezone.utc)
        ts = int(want.timestamp())
        assert parse_epoch(ts) == want
        assert parse_epoch(str(ts)) == want
        assert parse_epoch(ts * 1000, millis=True) == want
        assert parse_epoch(None) is None and parse_epoch(0) is None
        assert parse_epoch("soon") is None

    def test_parse_date_multi_converts_offsets_to_utc(self):
        assert parse_date_multi("2026-04-03T01:00:00+04:00") == datetime(
            2026, 4, 2, 21, tzinfo=timezone.utc
        )

    def test_parse_iso_date_rejects_empty_and_non_string(self):
        assert parse_iso_date(None) is None
        assert parse_iso_date("") is None
        assert parse_iso_date(12345) is None  # non-string
        assert parse_iso_date("not a date") is None

    def test_parse_date_multi_parses_date_only(self):
        # fromisoformat handles "YYYY-MM-DD" on 3.11+ (returns naive), so the
        # strptime fallback is a belt-and-suspenders for odder feeds.
        d = parse_date_multi("2026-04-02")
        assert d is not None
        assert (d.year, d.month, d.day) == (2026, 4, 2)

    def test_parse_date_multi_parses_naive_datetime(self):
        d = parse_date_multi("2026-04-02T21:00:55")
        assert d is not None
        assert (d.hour, d.minute, d.second) == (21, 0, 55)

    def test_parse_date_multi_gives_up_on_garbage(self):
        assert parse_date_multi("Posted 5 Days Ago") is None
        assert parse_date_multi(None) is None


class TestSlugValidation:
    """`valid_slugs` drops (and warns about) malformed packed slugs on write so a
    bad seed entry surfaces instead of silently never ingesting."""

    def test_drops_malformed_workday_slugs(self, caplog):
        good = "acme|wd1|Careers"  # tenant|region|site
        with caplog.at_level("WARNING"):
            kept = valid_slugs("workday", [good, "justtenant", "a|b", "x||z"])
        assert kept == [good]
        assert "malformed workday slug" in caplog.text

    def test_drops_malformed_oracle_slugs(self):
        good = "eeho.fa.us2.oraclecloud.com|CX_1|https://careers.acme.com"
        assert valid_slugs("oracle", [good, "onlyhost", "h|CX_1"]) == [good]

    def test_passes_non_packed_sources_through_untouched(self):
        slugs = ["stripe", "anything-goes", "a|b|c"]
        assert valid_slugs("greenhouse", slugs) == slugs


class TestSlugDiscoveryParsing:
    """Feed URL -> candidate slug, the front half of the discovery pass. The
    network half (verify) is exercised against the live APIs, not here."""

    def _candidates(self, urls, monkeypatch):
        """Run _fetch_candidates_from_simplify over a stubbed feed."""

        class FakeResp:
            def __init__(self, payload):
                self._payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self._payload

        class FakeClient:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get(self, _url):
                return FakeResp([{"url": u} for u in urls])

        monkeypatch.setattr(refresh_mod.httpx, "Client", lambda **kw: FakeClient())
        return refresh_mod._fetch_candidates_from_simplify()

    def test_finds_ashby_boards_in_the_feed(self, monkeypatch):
        found = self._candidates(
            ["https://jobs.ashbyhq.com/Notion/abc-123", "https://jobs.ashbyhq.com/ramp"],
            monkeypatch,
        )
        assert found["ashby"] == {"Notion", "ramp"}

    def test_ashby_keeps_the_branded_spelling(self, monkeypatch):
        # The slug doubles as the employer name in the queue, so when the feed
        # spells one company both ways we keep the capitalized form — and only
        # one candidate, or we'd add the same board twice.
        found = self._candidates(
            ["https://jobs.ashbyhq.com/notion/a", "https://jobs.ashbyhq.com/Notion/b"],
            monkeypatch,
        )
        assert found["ashby"] == {"Notion"}

    def test_other_sources_still_lowercase(self, monkeypatch):
        found = self._candidates(
            ["https://boards.greenhouse.io/Acme", "https://jobs.lever.co/Globex"],
            monkeypatch,
        )
        assert found["greenhouse"] == {"acme"}
        assert found["lever"] == {"globex"}

    def test_new_slugs_skips_existing_ashby_board_in_either_casing(self):
        existing = {"Notion": object(), "ramp": object()}
        new = refresh_mod._new_slugs("ashby", {"notion", "Ramp", "Linear"}, existing)
        assert new == ["Linear"]

    def test_new_slugs_is_exact_for_lowercased_sources(self):
        existing = {"acme": object()}
        assert refresh_mod._new_slugs("greenhouse", {"acme", "globex"}, existing) == [
            "globex"
        ]

    def test_board_exists_accepts_an_empty_board_where_404_means_missing(self):
        # Greenhouse/Lever/Ashby 404 an unknown slug, so a 200 proves the board
        # is real even with nothing posted right now.
        for source in ("greenhouse", "lever", "ashby"):
            assert verify_mod.board_exists(source, True, 0) is True
            assert verify_mod.board_exists(source, False, None) is False

    def test_board_exists_demands_a_posting_where_200_proves_nothing(self):
        # SmartRecruiters answers 200 for ANY string and Workable keeps
        # abandoned accounts alive, so an empty board there isn't evidence.
        for source in ("smartrecruiters", "workable"):
            assert verify_mod.board_exists(source, True, 0) is False
            assert verify_mod.board_exists(source, True, 3) is True

    def test_new_slugs_stays_exact_for_smartrecruiters(self):
        # SmartRecruiters' API IS case-sensitive, so `Visa` and `visa` may be
        # different boards — folding them would silently skip a real one.
        existing = {"visa": object()}
        assert refresh_mod._new_slugs("smartrecruiters", {"Visa"}, existing) == ["Visa"]


class TestRemoteOK:
    def test_basic_normalization(self):
        item = {
            "id": "12345",
            "slug": "senior-engineer-acme",
            "company": "Acme",
            "position": "Senior Software Engineer",
            "tags": ["typescript", "react"],
            "description": "<p>We use TypeScript and React.</p>",
            "url": "https://remoteok.com/remote-jobs/12345",
            "location": "Worldwide",
            "epoch": 1762000000,
        }
        raws = list(remoteok_normalize(item))
        assert len(raws) == 1
        r = raws[0]
        assert r.source == "remoteok"
        assert r.source_id == "12345"
        assert r.title == "Senior Software Engineer"
        assert r.company_name == "Acme"
        assert r.remote is True
        assert "typescript" in r.tags
        assert r.posted_at is not None

    def test_skips_blank_title(self):
        item = {"id": "1", "position": "", "company": "X"}
        assert list(remoteok_normalize(item)) == []

    def test_default_company_when_missing(self):
        item = {"id": "1", "position": "Senior Eng", "company": ""}
        raws = list(remoteok_normalize(item))
        assert raws[0].company_name == "Unknown"


class TestWeWorkRemotely:
    def _item_xml(
        self,
        title: str,
        link: str = "https://wwr.example/jobs/1",
        body_html: str = '<p>We use TypeScript. <a href="https://boards.greenhouse.io/acme/jobs/1">Apply here</a></p>',
    ) -> ET.Element:
        xml = f"""
        <item>
          <title>{title}</title>
          <region>Anywhere in the World</region>
          <category>Full-Stack Programming</category>
          <description><![CDATA[{body_html}]]></description>
          <pubDate>Fri, 17 Apr 2026 20:31:02 +0000</pubDate>
          <link>{link}</link>
          <guid>{link}</guid>
        </item>
        """
        return ET.fromstring(xml)

    def test_company_position_split_on_first_colon(self):
        item = self._item_xml("Acme Inc: Senior Backend Engineer")
        raw = wwr_normalize(item)
        assert raw is not None
        assert raw.company_name == "Acme Inc"
        assert raw.title == "Senior Backend Engineer"
        assert raw.remote is True
        assert raw.location == "Anywhere in the World"

    def test_url_points_at_extracted_company_link_not_wwr(self):
        item = self._item_xml("Acme: Senior Eng")
        raw = wwr_normalize(item)
        assert raw is not None
        assert raw.url == "https://boards.greenhouse.io/acme/jobs/1"
        assert raw.source_id == "https://wwr.example/jobs/1"  # stable WWR link
        assert raw.raw["wwr_link"] == "https://wwr.example/jobs/1"

    def test_position_with_colon_in_it_keeps_only_first_split(self):
        item = self._item_xml("Acme: Engineer: Backend, Senior")
        raw = wwr_normalize(item)
        assert raw.company_name == "Acme"
        assert raw.title == "Engineer: Backend, Senior"

    def test_no_colon_falls_back_to_unknown_company(self):
        item = self._item_xml("Standalone job title")
        raw = wwr_normalize(item)
        assert raw.company_name == "Unknown"
        assert raw.title == "Standalone job title"

    def test_missing_link_returns_none(self):
        xml = "<item><title>Acme: X</title></item>"
        assert wwr_normalize(ET.fromstring(xml)) is None

    def test_description_without_external_link_is_dropped(self):
        item = self._item_xml(
            "Acme: Senior Eng",
            body_html="<p>No apply link, just prose about TypeScript.</p>",
        )
        assert wwr_normalize(item) is None

    def test_only_wwr_link_in_description_is_dropped(self):
        item = self._item_xml(
            "Acme: Senior Eng",
            body_html='<p><a href="https://weworkremotely.com/remote-jobs/foo">Apply</a></p>',
        )
        assert wwr_normalize(item) is None


class TestWWRURLExtraction:
    def test_prefers_known_ats_over_arbitrary_url(self):
        html = (
            '<p>See <a href="https://acme.com/about">about us</a> '
            'or <a href="https://jobs.lever.co/acme/abc">apply</a>.</p>'
        )
        assert wwr_extract_url(html) == "https://jobs.lever.co/acme/abc"

    def test_falls_back_to_first_external_url_when_no_ats(self):
        html = '<p>Visit <a href="https://acme.com/careers">our careers page</a>.</p>'
        assert wwr_extract_url(html) == "https://acme.com/careers"

    def test_skips_social_hosts(self):
        html = (
            '<p><a href="https://twitter.com/acme">tweet</a> '
            '<a href="https://acme.com/careers">careers</a></p>'
        )
        assert wwr_extract_url(html) == "https://acme.com/careers"

    def test_skips_wwr_self_links(self):
        html = '<p><a href="https://weworkremotely.com/jobs/123">Apply</a></p>'
        assert wwr_extract_url(html) is None

    def test_ignores_non_http_schemes(self):
        html = (
            '<p><a href="mailto:jobs@acme.com">email</a> '
            '<a href="#section">jump</a></p>'
        )
        assert wwr_extract_url(html) is None

    def test_recognises_workday_subdomain(self):
        html = '<a href="https://acme.wd5.myworkdayjobs.com/External/job/X">Apply</a>'
        assert wwr_extract_url(html) == "https://acme.wd5.myworkdayjobs.com/External/job/X"

    def test_empty_input(self):
        assert wwr_extract_url("") is None


class TestGreenhouse:
    def test_basic_normalization(self):
        item = {
            "id": 42,
            "title": "Senior Software Engineer",
            "location": {"name": "San Francisco, CA"},
            "offices": [{"name": "HQ"}],
            "departments": [{"name": "Engineering"}],
            "metadata": [{"name": "Level", "value": "L5"}],
            "content": "<p>We use TypeScript &amp; Go.</p>",
            "absolute_url": "https://boards.greenhouse.io/acme/jobs/42",
            "updated_at": "2026-04-02T21:00:55+00:00",
        }
        raws = list(greenhouse_normalize("acme-inc", item))
        assert len(raws) == 1
        r = raws[0]
        assert r.source == "greenhouse"
        assert r.source_id == "acme-inc:42"
        # No company_name in payload -> slug is title-cased as the fallback.
        assert r.company_name == "Acme Inc"
        assert r.remote is False
        assert "Engineering" in r.tags
        # Content is HTML-entity-decoded.
        assert "TypeScript & Go" in r.description
        assert r.posted_at is not None

    def test_remote_inferred_from_location(self):
        item = {"id": 1, "title": "Staff Engineer", "location": {"name": "Remote - US"}, "content": "<p>x</p>"}
        r = next(greenhouse_normalize("co", item))
        assert r.remote is True

    def test_explicit_company_name_wins_over_slug(self):
        item = {"id": 7, "title": "Engineer", "company_name": "Acme Corp", "content": ""}
        r = next(greenhouse_normalize("acme-inc", item))
        assert r.company_name == "Acme Corp"

    def test_blank_title_skipped(self):
        assert list(greenhouse_normalize("co", {"id": 1, "title": ""})) == []

    def test_missing_id_skipped(self):
        # A job missing `id` is dropped (not KeyError-ing the whole board).
        assert list(greenhouse_normalize("co", {"title": "Engineer", "content": ""})) == []


class TestLever:
    def test_basic_normalization(self):
        item = {
            "id": "abc-123",
            "text": "Senior Backend Engineer",
            "categories": {
                "location": "New York",
                "team": "Platform",
                "commitment": "Full-time",
                "allLocations": ["New York"],
            },
            "workplaceType": "onsite",
            "description": "<p>We use Go.</p>",
            "hostedUrl": "https://jobs.lever.co/acme/abc-123",
            "createdAt": 1700000000000,
        }
        r = next(lever_normalize("acme", item))
        assert r.source == "lever"
        assert r.source_id == "acme:abc-123"
        assert r.company_name == "Acme"
        assert r.location == "New York"
        assert r.remote is False
        assert r.employment_type == "Full-time"
        assert "Platform" in r.tags
        assert r.posted_at is not None  # ms epoch parsed

    def test_workplace_type_remote_implies_remote(self):
        item = {"id": "1", "text": "Staff Engineer", "workplaceType": "remote", "categories": {}}
        r = next(lever_normalize("co", item))
        assert r.remote is True

    def test_stated_hybrid_overrides_remote_location(self):
        item = {
            "id": "1",
            "text": "Staff Engineer",
            "workplaceType": "hybrid",
            "categories": {"location": "Remote or NYC", "allLocations": ["Remote", "NYC"]},
        }
        r = next(lever_normalize("co", item))
        assert r.remote is False

    def test_ms_timestamp_and_plain_description_fallback(self):
        item = {
            "id": "2",
            "text": "Engineer",
            "categories": {},
            "descriptionPlain": "Plain text JD",
            "createdAt": 1700000000000,
        }
        r = next(lever_normalize("co", item))
        # No html/additional/lists -> falls back to descriptionPlain.
        assert r.description == "Plain text JD"
        # 1700000000000 ms == 2023-11-14 UTC.
        assert r.posted_at is not None and r.posted_at.year == 2023

    def test_blank_title_skipped(self):
        assert list(lever_normalize("co", {"id": "x", "text": ""})) == []

    def test_missing_id_skipped(self):
        assert list(lever_normalize("co", {"text": "Engineer", "categories": {}})) == []


class TestAshby:
    def test_basic_normalization(self):
        item = {
            "id": "abc-123",
            "title": "Senior Software Engineer",
            "department": "Engineering",
            "team": "Platform",
            "employmentType": "FullTime",
            "location": "Remote",
            "secondaryLocations": [],
            "publishedAt": "2026-04-02T21:00:55.755+00:00",
            "isListed": True,
            "isRemote": True,
            "workplaceType": "Remote",
            "jobUrl": "https://jobs.ashbyhq.com/Notion/abc-123",
            "applyUrl": "https://jobs.ashbyhq.com/Notion/abc-123/application",
            "descriptionHtml": "<p>We use TypeScript.</p>",
        }
        raws = list(ashby_normalize("Notion", item))
        assert len(raws) == 1
        r = raws[0]
        assert r.source == "ashby"
        assert r.source_id == "Notion:abc-123"
        assert r.company_name == "Notion"
        assert r.remote is True
        assert "Engineering" in r.tags
        assert r.posted_at is not None

    def test_workplace_type_remote_implies_remote(self):
        item = {
            "id": "x",
            "title": "Engineer",
            "location": "Office",
            "workplaceType": "Remote",
            "isRemote": False,
        }
        r = next(ashby_normalize("Co", item))
        assert r.remote is True

    def test_stated_hybrid_overrides_is_remote(self):
        # Ashby sends isRemote=True on Hybrid postings; the workplaceType wins.
        item = {
            "id": "x",
            "title": "Staff Software Engineer",
            "location": "Bengaluru-HQ",
            "workplaceType": "Hybrid",
            "isRemote": True,
        }
        r = next(ashby_normalize("Co", item))
        assert r.remote is False

    def test_countries_from_primary_and_secondary_addresses(self):
        item = {
            "id": "x",
            "title": "Staff Software Engineer",
            "location": "Bengaluru-HQ",
            "address": {"postalAddress": {"addressCountry": "India"}},
            "secondaryLocations": [
                {"location": "Remote", "address": {"postalAddress": {"addressCountry": "United States"}}}
            ],
        }
        r = next(ashby_normalize("Co", item))
        assert r.countries == ["IN", "US"]

    def test_blank_title_skipped(self):
        item = {"id": "x", "title": ""}
        assert list(ashby_normalize("Co", item)) == []

    def test_missing_id_skipped(self):
        assert list(ashby_normalize("Co", {"title": "Engineer"})) == []


class TestWorkday:
    def test_parse_valid_slug(self):
        b = parse_slug("salesforce|wd12|External_Career_Site")
        assert b is not None
        assert b.tenant == "salesforce"
        assert b.region == "wd12"
        assert b.site == "External_Career_Site"
        assert "salesforce.wd12.myworkdayjobs.com" in b.jobs_url

    def test_parse_invalid_slug(self):
        assert parse_slug("only-tenant") is None
        assert parse_slug("a|b") is None
        assert parse_slug("a||c") is None  # empty middle
        assert parse_slug("") is None

    def test_title_gate_passes_engineering_seniority(self):
        for t in [
            "Senior Software Engineer",
            "Sr. Backend Developer",
            "Staff Engineer, Platform",
            "Principal Architect",
            "Lead SDE",
            "Distinguished Engineer",
        ]:
            assert TITLE_GATE.search(t), f"expected pass: {t}"

    def test_title_gate_drops_non_engineering_or_junior(self):
        for t in [
            "Manager, Sales Development",
            "Marketing Manager",
            "Account Executive",
            "Junior Developer",
            "Engineer",  # no seniority marker
            "Senior Product Manager",  # no engineering token
        ]:
            assert not TITLE_GATE.search(t), f"expected drop: {t}"


_ORACLE_SLUG = (
    "eeho.fa.us2.oraclecloud.com|CX_45001"
    "|https://careers.oracle.com/en/sites/jobsearch|Oracle"
)
_ORACLE_SLUG_NOCO = (
    "eeho.fa.us2.oraclecloud.com|CX_45001"
    "|https://careers.oracle.com/en/sites/jobsearch"
)


class TestOracle:
    def test_parse_full_slug(self):
        s = oracle_parse_slug(_ORACLE_SLUG)
        assert s is not None
        assert s.api_host == "eeho.fa.us2.oraclecloud.com"
        assert s.site_number == "CX_45001"
        assert s.public_base == "https://careers.oracle.com/en/sites/jobsearch"
        assert s.company == "Oracle"
        assert "eeho.fa.us2.oraclecloud.com" in s.list_url
        assert "recruitingCEJobRequisitions" in s.list_url
        assert s.public_url("123") == (
            "https://careers.oracle.com/en/sites/jobsearch/job/123"
        )

    def test_parse_slug_derives_company_when_omitted(self):
        # A pure Fusion host has no recoverable company name (all labels are
        # noise/region/oraclecloud), so derivation falls back to the host
        # itself -- which is exactly why the seed carries an explicit company.
        s = oracle_parse_slug(_ORACLE_SLUG_NOCO)
        assert s is not None
        assert s.company == "eeho.fa.us2.oraclecloud.com"

    def test_parse_invalid_slug(self):
        assert oracle_parse_slug("host|CX_1") is None  # too few fields
        assert oracle_parse_slug("host||base") is None  # empty site number
        assert oracle_parse_slug("") is None

    def test_finder_strings_are_well_formed(self):
        s = oracle_parse_slug(_ORACLE_SLUG)
        finder = s.list_finder(limit=25, offset=50)
        assert finder.startswith("findReqs;")
        assert "siteNumber=CX_45001" in finder
        assert "limit=25" in finder
        assert "offset=50" in finder
        assert s.detail_finder("999") == 'ById;Id="999",siteNumber=CX_45001'

    def test_combine_description_keeps_html(self):
        # Oracle descriptions are rendered with {@html} on the frontend, so we
        # keep the markup and only join the sections with a blank line.
        detail = {
            "ExternalDescriptionStr": "<p>Build <b>systems</b>.</p>",
            "ExternalResponsibilitiesStr": "<ul><li>Ship.</li></ul>",
            "ExternalQualificationsStr": "",
        }
        combined = oracle_combine_description(detail)
        assert combined == "<p>Build <b>systems</b>.</p>\n\n<ul><li>Ship.</li></ul>"
        assert oracle_combine_description({}) == ""

    def test_parse_list_nested_shape(self):
        data = {
            "items": [
                {
                    "TotalJobsCount": 7,
                    "requisitionList": [{"Id": "1"}, {"Id": "2"}],
                }
            ]
        }
        postings, total = oracle_parse_list(data)
        assert [p["Id"] for p in postings] == ["1", "2"]
        assert total == 7

    def test_parse_list_empty(self):
        assert oracle_parse_list({"items": []}) == ([], None)
        assert oracle_parse_list({}) == ([], None)

    def test_normalize_builds_rawjob(self):
        s = oracle_parse_slug(_ORACLE_SLUG)
        posting = {"Id": "44", "Title": "Senior Software Engineer"}
        detail = {
            "Id": "44",
            "Title": "Senior Software Engineer",
            "ExternalDescriptionStr": "<p>Own the platform.</p>",
            "ExternalQualificationsStr": "<p>10y Python.</p>",
            "PrimaryLocation": "United States",
            "WorkplaceTypeCode": "ORA_REMOTE",
            "JobFamily": "Engineering",
        }
        raw = oracle_normalize(s, posting, detail)
        assert raw is not None
        assert raw.source == "oracle"
        assert raw.source_id == "eeho.fa.us2.oraclecloud.com:44"
        assert raw.company_name == "Oracle"
        assert raw.url == "https://careers.oracle.com/en/sites/jobsearch/job/44"
        assert "Own the platform." in raw.description
        assert "10y Python." in raw.description
        assert raw.remote is True
        assert raw.location == "United States"
        assert "Engineering" in raw.tags

    def test_normalize_remote_from_location_text(self):
        s = oracle_parse_slug(_ORACLE_SLUG_NOCO)
        raw = oracle_normalize(
            s,
            {"Id": "1", "Title": "Staff Engineer"},
            {
                "Id": "1",
                "Title": "Staff Engineer",
                "PrimaryLocation": "Remote, United States",
                "WorkplaceTypeCode": "ORA_ONSITE",
            },
        )
        assert raw is not None
        assert raw.remote is True

    def test_normalize_remote_from_bare_country_location(self):
        # A bare "United States" primary location (no city/state) is how Oracle
        # encodes a country-wide remote role, even with WorkplaceType blank.
        s = oracle_parse_slug(_ORACLE_SLUG)
        raw = oracle_normalize(
            s,
            {"Id": "1", "Title": "Principal Application Software Engineer"},
            {
                "Id": "1",
                "Title": "Principal Application Software Engineer",
                "PrimaryLocation": "United States",
                "WorkplaceType": "",
            },
        )
        assert raw is not None
        assert raw.remote is True

    def test_normalize_remote_from_bare_country_secondary_location(self):
        # A req can list specific offices and *also* carry a bare "United
        # States" secondary location -- that bare entry means it's remote.
        s = oracle_parse_slug(_ORACLE_SLUG)
        raw = oracle_normalize(
            s,
            {
                "Id": "1",
                "Title": "Lead Principal Platform Software Engineer",
                "secondaryLocations": [
                    {"Name": "Austin, TX, United States"},
                    {"Name": "United States"},
                ],
            },
            {
                "Id": "1",
                "Title": "Lead Principal Platform Software Engineer",
                "PrimaryLocation": "Nashville, TN, United States",
                "WorkplaceType": "",
            },
        )
        assert raw is not None
        assert raw.remote is True

    def test_normalize_not_remote_with_only_city_locations(self):
        # Example 3: every entry is "City, ST, United States" -- no bare country
        # entry, so it stays on-site.
        s = oracle_parse_slug(_ORACLE_SLUG)
        raw = oracle_normalize(
            s,
            {
                "Id": "1",
                "Title": "Senior Manager, Data Center Software Engineering",
                "secondaryLocations": [{"Name": "Austin, TX, United States"}],
            },
            {
                "Id": "1",
                "Title": "Senior Manager, Data Center Software Engineering",
                "PrimaryLocation": "Nashville, TN, United States",
                "WorkplaceType": "",
            },
        )
        assert raw is not None
        assert raw.remote is False

    def test_normalize_remote_from_title_marker_when_workplace_blank(self):
        # Oracle Health-style postings: WorkplaceType blank, location just
        # "United States", but the title carries an explicit remote marker.
        s = oracle_parse_slug(_ORACLE_SLUG)
        for title in (
            "Senior Application Developer - Backend Focus (Remote)",
            "[Remote] Principal Software Developer - Oracle Health",
            "Principal Software Developer - Platform Engineering- Remote",
        ):
            raw = oracle_normalize(
                s,
                {"Id": "1", "Title": title},
                {
                    "Id": "1",
                    "Title": title,
                    "PrimaryLocation": "United States",
                    "WorkplaceType": "",
                    "WorkplaceTypeCode": None,
                },
            )
            assert raw is not None
            assert raw.remote is True, title

    def test_normalize_remote_from_description_phrase(self):
        s = oracle_parse_slug(_ORACLE_SLUG)
        raw = oracle_normalize(
            s,
            {"Id": "1", "Title": "Senior Software Engineer"},
            {
                "Id": "1",
                "Title": "Senior Software Engineer",
                "ExternalDescriptionStr": "<p>This is a fully remote role.</p>",
                "PrimaryLocation": "United States",
            },
        )
        assert raw is not None
        assert raw.remote is True

    def test_normalize_not_remote_without_signal(self):
        # Blank workplace + a real city + no remote marker stays non-remote.
        s = oracle_parse_slug(_ORACLE_SLUG)
        raw = oracle_normalize(
            s,
            {"Id": "1", "Title": "Senior Software Engineer"},
            {
                "Id": "1",
                "Title": "Senior Software Engineer",
                "ExternalDescriptionStr": "<p>Build systems. Non-remote role.</p>",
                "PrimaryLocation": "Nashville, TN, United States",
                "WorkplaceType": "",
            },
        )
        assert raw is not None
        assert raw.remote is False

    def test_normalize_skips_missing_id_or_title(self):
        s = oracle_parse_slug(_ORACLE_SLUG_NOCO)
        assert oracle_normalize(s, {}, {"Title": "x"}) is None
        assert oracle_normalize(s, {}, {"Id": "1"}) is None

    def test_derive_company_skips_noise_subdomains(self):
        assert oracle_derive_company("careers.oracle.com") == "Oracle"
        assert oracle_derive_company("jobs.acme-corp.com") == "Acme Corp"


class TestHackerNewsParser:
    def test_html_to_text_strips_tags_and_unescapes(self):
        html = "<p>Hello &amp; <a href=\"x\">world</a></p><p>Line 2</p>"
        text = _html_to_text(html)
        assert "Hello & world" in text
        assert "Line 2" in text
        assert "<" not in text

    def test_parse_pipe_separated_header(self):
        text = "<p>Acme | NYC | REMOTE | Full-time | https://acme.com</p>"
        company, title, location, remote = _parse_header(text)
        assert company == "Acme"
        assert title is None  # NYC isn't a title
        assert location == "NYC"
        assert remote is True

    def test_title_extracted_when_present(self):
        text = "<p>Pathos AI | Senior Software / AI Engineer | NYC | Full-time</p>"
        company, title, location, _ = _parse_header(text)
        assert company == "Pathos AI"
        assert title == "Senior Software / AI Engineer"
        assert location == "NYC"

    def test_onsite_in_header_marks_not_remote(self):
        text = "<p>Acme | NYC | ONSITE | Full-time</p>"
        _, _, _, remote = _parse_header(text)
        assert remote is False

    def test_url_in_location_slot_is_skipped(self):
        text = "<p>Acme | https://x.com | REMOTE</p>"
        _, _, location, _ = _parse_header(text)
        assert location is None or "http" not in location

    def test_remote_with_qualifier_is_kept_as_location(self):
        text = "<p>Acme | Remote (US) | Full-time</p>"
        _, _, location, remote = _parse_header(text)
        assert location == "Remote (US)"
        assert remote is True

    def test_no_pipe_header_returns_none(self):
        text = "<p>Some unstructured prose without pipes.</p>"
        company, _, location, _ = _parse_header(text)
        assert company is not None
        assert location is None

    def test_normalize_thread_ignores_non_dict_payload(self):
        # A thread payload that came back as a list (not a dict) must not raise.
        assert list(_normalize_thread([], None)) == []


class TestWorkable:
    def test_basic_normalization_with_remote(self):
        item = {
            "id": 12345,
            "shortcode": "ABC123",
            "title": "Senior Software Engineer",
            "description": "<p>We build distributed systems in TypeScript.</p>",
            "requirements": "<p>5+ years TypeScript experience.</p>",
            "benefits": "<p>Unlimited PTO.</p>",
            "remote": True,
            "workplace": "remote",
            "type": "full",
            "department": ["Engineering"],
            "location": {
                "country": "United States",
                "countryCode": "US",
                "city": "Remote",
                "region": "",
            },
            "published": "2026-04-15T00:00:00.000Z",
        }
        raw = workable_normalize("rokt", item)
        assert raw is not None
        assert raw.source == "workable"
        assert raw.source_id == "rokt:ABC123"
        assert raw.title == "Senior Software Engineer"
        assert raw.company_name == "rokt"
        assert raw.remote is True
        assert "Engineering" in raw.tags
        assert "TypeScript" in raw.description
        assert raw.url == "https://apply.workable.com/rokt/j/ABC123/"
        assert raw.posted_at is not None

    def test_onsite_flag_propagates(self):
        item = {
            "id": 1,
            "shortcode": "X",
            "title": "Engineer",
            "description": "",
            "remote": False,
            "workplace": "on_site",
            "location": {"city": "NYC", "country": "United States"},
        }
        raw = workable_normalize("co", item)
        assert raw.remote is False
        assert "on_site" in raw.tags

    def test_missing_shortcode_skipped(self):
        item = {"id": 1, "title": "X"}
        assert workable_normalize("co", item) is None


class TestSmartRecruiters:
    def test_basic_normalization(self):
        item = {
            "id": "744000122509268",
            "name": "Senior Software Engineer",
            "company": {"name": "Visa", "identifier": "Visa"},
            "location": {
                "city": "Austin",
                "region": "TX",
                "country": "us",
                "fullLocation": "Austin, TX, United States",
                "remote": False,
                "hybrid": True,
            },
            "industry": {"label": "Information Technology"},
            "department": {"label": "Engineering"},
            "function": {"label": "Information Technology"},
            "typeOfEmployment": {"label": "Full-time"},
            "releasedDate": "2026-04-23T16:54:54.835Z",
            "postingUrl": "https://jobs.smartrecruiters.com/Visa/744000122509268",
            "jobAd": {
                "sections": {
                    "jobDescription": {
                        "title": "Job Description",
                        "text": "<p>Build payment systems in TypeScript.</p>",
                    },
                    "qualifications": {
                        "title": "Qualifications",
                        "text": "<p>5+ years experience.</p>",
                    },
                }
            },
        }
        raw = sr_normalize("Visa", item)
        assert raw is not None
        assert raw.source == "smartrecruiters"
        assert raw.source_id == "Visa:744000122509268"
        assert raw.company_name == "Visa"
        assert raw.title == "Senior Software Engineer"
        assert raw.location == "Austin, TX, United States"
        assert "TypeScript" in raw.description
        assert raw.employment_type == "Full-time"
        assert "hybrid" in raw.tags
        assert raw.remote is False  # hybrid, not remote

    def test_remote_flag_set_when_location_remote(self):
        item = {
            "id": "1",
            "name": "Eng",
            "company": {"name": "Co"},
            "location": {"remote": True, "fullLocation": "Remote, US"},
            "jobAd": {"sections": {}},
        }
        raw = sr_normalize("Co", item)
        assert raw.remote is True
        assert "remote" in raw.tags

    def test_missing_id_or_name_returns_none(self):
        assert sr_normalize("Co", {"name": "X"}) is None
        assert sr_normalize("Co", {"id": "1"}) is None

    def test_non_dict_detail_returns_none(self):
        # A detail payload that came back as a list (not a dict) must not raise.
        assert sr_normalize("Co", []) is None


class TestJibe:
    def test_basic_normalization(self):
        item = {
            "slug": "5414",
            "req_id": "5414",
            "title": "Senior Software Engineer, Elasticsearch",
            "description": "<strong>About GitHub</strong><br>We build TypeScript tooling.",
            "responsibilities": "<p>Own the Elasticsearch cluster.</p>",
            "qualifications": "<p>5+ years TypeScript / Go experience.</p>",
            "location_name": "US Remote",
            "full_location": "United States",
            "location_type": "ANY",
            "country": "United States",
            "country_code": "US",
            "employment_type": "FULL_TIME",
            "posted_date": "2026-05-19T17:00:00+0000",
            "apply_url": "https://careers-githubinc.icims.com/jobs/5414/login",
            "categories": [{"name": "Engineering"}],
            "tags3": ["Engineering"],
            "tags4": ["Experienced Professional"],
            "tags5": ["Individual Contributor"],
            "hiring_organization": "GitHub, Inc.",
        }
        raw = jibe_normalize("githubinc", item)
        assert raw is not None
        assert raw.source == "jibe"
        assert raw.source_id == "githubinc:5414"
        assert raw.title == "Senior Software Engineer, Elasticsearch"
        assert raw.company_name == "GitHub, Inc."
        assert raw.remote is True
        assert "Engineering" in raw.tags
        assert "remote" in raw.tags
        assert "TypeScript" in raw.description
        assert "Elasticsearch cluster" in raw.description
        assert raw.url == "https://githubinc.jibeapply.com/jobs/5414?lang=en-us"
        assert raw.location == "US Remote"
        assert raw.employment_type == "FULL_TIME"
        assert raw.posted_at is not None

    def test_remote_inferred_from_location_name_text(self):
        item = {
            "slug": "1",
            "title": "Staff Engineer",
            "location_name": "US Remote",
            "full_location": "United States",
            "description": "",
        }
        raw = jibe_normalize("co", item)
        assert raw.remote is True
        assert "remote" in raw.tags

    def test_non_remote_location_marks_not_remote(self):
        item = {
            "slug": "2",
            "title": "Engineer",
            "location_name": "San Francisco, CA",
            "description": "",
        }
        raw = jibe_normalize("co", item)
        assert raw.remote is False
        assert "remote" not in raw.tags

    def test_falls_back_to_tenant_when_hiring_organization_missing(self):
        item = {"slug": "3", "title": "Engineer", "description": ""}
        raw = jibe_normalize("acme-corp", item)
        assert raw.company_name == "acme-corp"

    def test_missing_title_or_slug_returns_none(self):
        assert jibe_normalize("co", {"slug": "1", "title": ""}) is None
        assert jibe_normalize("co", {"title": "Engineer"}) is None

    def test_req_id_used_when_slug_missing(self):
        item = {"req_id": "REQ-999", "title": "Engineer", "description": ""}
        raw = jibe_normalize("co", item)
        assert raw.source_id == "co:REQ-999"
        assert raw.url == "https://co.jibeapply.com/jobs/REQ-999?lang=en-us"


class TestYCombinator:
    def test_split_hn_title_canonical(self):
        company, role = _split_hn_title("Kyber (YC W23) Is Hiring a Founding Marketer")
        assert company == "Kyber"
        assert role == "Founding Marketer"

    def test_split_hn_title_sr_alias(self):
        company, role = _split_hn_title(
            "Pathos AI (YC S22) Is Hiring Senior Software / AI Engineer"
        )
        assert company == "Pathos AI"
        assert role == "Senior Software / AI Engineer"

    def test_split_hn_title_unmatched(self):
        company, role = _split_hn_title("Acme is hiring engineers")
        assert company is None
        assert role is None

    def test_extract_jobposting_ld_finds_block(self):
        html = """
        <html><head>
        <script type="application/ld+json">
        {"@context":"https://schema.org/","@type":"JobPosting","title":"Senior Engineer","description":"<p>Build stuff with TypeScript.</p>"}
        </script>
        </head><body>...</body></html>
        """
        ld = _extract_jobposting_ld(html)
        assert ld is not None
        assert ld["title"] == "Senior Engineer"

    def test_extract_jobposting_ld_returns_none_when_missing(self):
        html = "<html><body>no JSON-LD here</body></html>"
        assert _extract_jobposting_ld(html) is None

    def test_extract_jobposting_ld_inside_graph(self):
        html = """
        <script type="application/ld+json">
        {"@context":"https://schema.org/","@graph":[
            {"@type":"WebPage","name":"Page"},
            {"@type":"JobPosting","title":"Staff Engineer","description":"x"}
        ]}
        </script>
        """
        ld = _extract_jobposting_ld(html)
        assert ld is not None
        assert ld["title"] == "Staff Engineer"


class _FakeResp:
    """Same stub shape as ``TestSlugDiscoveryParsing.FakeResp``, plus the
    ``status_code`` the paging adapters check. A payload that *is* an exception
    is raised from ``json()`` — that's how a non-JSON body is simulated."""

    def __init__(self, payload, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _RoutedClient:
    """``httpx.Client`` stand-in that answers by URL fragment.

    Routes are matched in order and the first hit wins, so register the more
    specific fragment first when a detail URL extends its list URL.
    """

    def __init__(self, routes: list[tuple[str, object]]):
        self.routes = routes
        self.urls: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, **kwargs):
        return self._respond(url)

    def post(self, url, **kwargs):
        return self._respond(url)

    def _respond(self, url: str) -> _FakeResp:
        self.urls.append(url)
        for fragment, payload in self.routes:
            if fragment in url:
                return _FakeResp(payload)
        raise AssertionError(f"unrouted URL in test: {url}")


@pytest.fixture
def routed_client(monkeypatch):
    """Install a ``_RoutedClient`` over an adapter module's ``httpx.Client``.

    Also no-ops the politeness ``sleep`` so a fetch-level test stays instant.
    """

    def install(module, routes: list[tuple[str, object]]) -> _RoutedClient:
        client = _RoutedClient(routes)
        monkeypatch.setattr(module.httpx, "Client", lambda **kw: client)
        if hasattr(module, "time"):
            monkeypatch.setattr(module.time, "sleep", lambda _s: None)
        return client

    return install


_ORACLE_BAD_SLUG = "bad.example.com|CX_1|https://bad.example.com/jobs|Bad"
_ORACLE_GOOD_SLUG = "good.example.com|CX_2|https://good.example.com/jobs|Good"
_ORACLE_GOOD_LIST = {
    "items": [
        {
            "TotalJobsCount": 1,
            "requisitionList": [{"Id": "9", "Title": "Senior Software Engineer"}],
        }
    ]
}
_ORACLE_GOOD_DETAIL = {
    "items": [
        {
            "Id": "9",
            "Title": "Senior Software Engineer",
            "ExternalDescriptionStr": "<p>Build systems.</p>",
            "PrimaryLocation": "United States",
        }
    ]
}


class TestOracleMalformedPayloads:
    """Ingest isolates failures per *batch*, not per source, so an exception
    escaping an adapter generator silently drops every slug it hadn't reached
    yet. Malformed scraped JSON therefore has to cost one site, never the run."""

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param([], id="list-where-dict-expected"),
            pytest.param("<html>blocked</html>", id="bare-string"),
            pytest.param(None, id="null"),
            pytest.param({"items": "nope"}, id="items-not-a-list"),
            pytest.param({"items": [None]}, id="null-item"),
            pytest.param({"items": ["not-a-dict"]}, id="non-dict-item"),
        ],
    )
    def test_parse_list_tolerates_malformed_payloads(self, data):
        assert oracle_parse_list(data) == ([], None)

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param([], id="list-where-dict-expected"),
            pytest.param("<html>blocked</html>", id="bare-string"),
            pytest.param(None, id="null"),
            pytest.param({"items": ["not-a-dict"]}, id="non-dict-item"),
            pytest.param({}, id="no-items-no-id"),
        ],
    )
    def test_first_item_tolerates_malformed_payloads(self, data):
        assert oracle_first_item(data) is None

    @pytest.mark.parametrize(
        ("total", "expected"),
        [
            pytest.param(7, 7, id="int"),
            pytest.param("7", 7, id="numeric-string"),
            pytest.param("many", None, id="unparseable-string"),
            pytest.param(None, None, id="missing"),
        ],
    )
    def test_parse_list_coerces_the_total_count(self, total, expected):
        # An unvalidated string here used to raise TypeError on the
        # `offset >= total` pagination check.
        data = {
            "items": [{"TotalJobsCount": total, "requisitionList": [{"Id": "1"}]}]
        }
        _, parsed = oracle_parse_list(data)
        assert parsed == expected

    @pytest.mark.parametrize(
        "malformed",
        [
            pytest.param([], id="list-where-dict-expected"),
            pytest.param("<html>blocked</html>", id="bare-string"),
            pytest.param({"items": "nope"}, id="items-not-a-list"),
            pytest.param({"items": ["not-a-dict"]}, id="non-dict-item"),
            pytest.param(
                {
                    "items": [
                        {"requisitionList": ["not-a-dict"], "TotalJobsCount": "7"}
                    ]
                },
                id="non-dict-posting-and-string-total",
            ),
            pytest.param(ValueError("not json"), id="non-json-body"),
        ],
    )
    def test_a_broken_site_does_not_abort_the_remaining_sites(
        self, routed_client, malformed
    ):
        routed_client(
            oracle_mod,
            [
                ("bad.example.com", malformed),
                ("good.example.com/hcmRestApi/resources/latest/"
                 "recruitingCEJobRequisitionDetails", _ORACLE_GOOD_DETAIL),
                ("good.example.com/hcmRestApi/resources/latest/"
                 "recruitingCEJobRequisitions", _ORACLE_GOOD_LIST),
            ],
        )
        source = oracle_mod.OracleSource([_ORACLE_BAD_SLUG, _ORACLE_GOOD_SLUG])
        assert [j.source_id for j in source.fetch()] == ["good.example.com:9"]

    def test_a_non_json_page_is_logged_not_silently_truncated(
        self, routed_client, caplog
    ):
        routed_client(oracle_mod, [("bad.example.com", ValueError("not json"))])
        with caplog.at_level("WARNING"):
            jobs = list(oracle_mod.OracleSource([_ORACLE_BAD_SLUG]).fetch())
        assert jobs == []
        assert "non-JSON" in caplog.text


_WORKABLE_LIST = {
    "results": [{"shortcode": "ABC", "title": "Senior Software Engineer"}]
}
_WORKABLE_DETAIL = {
    "shortcode": "ABC",
    "title": "Senior Software Engineer",
    "description": "<p>We use TypeScript.</p>",
    "remote": True,
    "location": {"city": "Remote", "country": "United States"},
}


class TestWorkableMalformedPayloads:
    @pytest.mark.parametrize(
        "item",
        [
            pytest.param([], id="list-where-dict-expected"),
            pytest.param("nope", id="bare-string"),
            pytest.param(None, id="null"),
            pytest.param(42, id="number"),
        ],
    )
    def test_normalize_tolerates_a_non_dict_item(self, item):
        assert workable_normalize("co", item) is None

    @pytest.mark.parametrize(
        "malformed",
        [
            pytest.param([], id="list-where-dict-expected"),
            pytest.param("<html>blocked</html>", id="bare-string"),
            pytest.param({"results": {"a": 1}}, id="results-not-a-list"),
            pytest.param({"results": ["nope", 42]}, id="non-dict-results"),
            pytest.param(ValueError("not json"), id="non-json-body"),
        ],
    )
    def test_a_broken_slug_does_not_abort_the_remaining_slugs(
        self, routed_client, malformed
    ):
        routed_client(
            workable_mod,
            [
                ("accounts/bad/jobs", malformed),
                ("accounts/good/jobs/ABC", _WORKABLE_DETAIL),
                ("accounts/good/jobs", _WORKABLE_LIST),
            ],
        )
        source = workable_mod.WorkableSource(["bad", "good"])
        assert [j.source_id for j in source.fetch()] == ["good:ABC"]


_SR_LIST = {
    "content": [{"id": "1", "name": "Senior Software Engineer"}],
    "totalFound": 1,
}
_SR_DETAIL = {
    "id": "1",
    "name": "Senior Software Engineer",
    "company": {"name": "Good"},
    "location": {"remote": True, "fullLocation": "Remote, US"},
    "jobAd": {"sections": {}},
    "postingUrl": "https://jobs.smartrecruiters.com/Good/1",
}


class TestSmartRecruitersMalformedPayloads:
    @pytest.mark.parametrize(
        "malformed",
        [
            pytest.param([], id="list-where-dict-expected"),
            pytest.param("<html>blocked</html>", id="bare-string"),
            pytest.param({"content": {"id": "1"}}, id="content-not-a-list"),
            pytest.param(
                {"content": ["nope", 42], "totalFound": "2"},
                id="non-dict-content-and-string-total",
            ),
            pytest.param(
                {
                    "content": [{"id": "1", "name": "Senior Software Engineer"}],
                    "totalFound": "lots",
                },
                id="unparseable-total",
            ),
            pytest.param(ValueError("not json"), id="non-json-body"),
        ],
    )
    def test_a_broken_slug_does_not_abort_the_remaining_slugs(
        self, routed_client, malformed
    ):
        routed_client(
            smartrecruiters_mod,
            [
                ("companies/Bad/postings", malformed),
                ("companies/Good/postings/1", _SR_DETAIL),
                ("companies/Good/postings", _SR_LIST),
            ],
        )
        source = smartrecruiters_mod.SmartRecruitersSource(["Bad", "Good"])
        assert [j.source_id for j in source.fetch()] == ["Good:1"]

    @pytest.mark.parametrize(
        ("total_found", "expected_list_calls"),
        [
            # A known total that the first page satisfies: stop after one page.
            pytest.param(100, 1, id="numeric-total-stops-paging"),
            # An unknown total must not read as 0 -- `offset >= 0` is always
            # true, which would silently truncate the board to its first page.
            pytest.param("lots", 2, id="unparseable-total-keeps-paging"),
        ],
    )
    def test_an_unparseable_total_does_not_truncate_the_board(
        self, routed_client, total_found, expected_list_calls
    ):
        # Entries carry no id, so none of them costs a detail fetch and the
        # only thing being counted is how many list pages were asked for.
        # MAX_JOBS_PER_SLUG (200) stops the full-page case at two.
        page = {
            "content": [{"name": "Warehouse Associate"} for _ in range(100)],
            "totalFound": total_found,
        }
        client = routed_client(
            smartrecruiters_mod, [("companies/Good/postings", page)]
        )
        list(smartrecruiters_mod.SmartRecruitersSource(["Good"]).fetch())
        assert len(client.urls) == expected_list_calls


_WD_LIST = {
    "jobPostings": [
        {"externalPath": "/job/1", "title": "Senior Software Engineer"}
    ]
}
_WD_DETAIL = {
    "jobPostingInfo": {
        "title": "Senior Software Engineer",
        "jobDescription": "<p>We use TypeScript.</p>",
        "jobReqId": "R1",
        "location": "Remote, US",
        "remoteType": "remote",
    }
}


class TestWorkdayMalformedPayloads:
    @pytest.mark.parametrize(
        "malformed",
        [
            pytest.param([], id="list-where-dict-expected"),
            pytest.param("<html>blocked</html>", id="bare-string"),
            pytest.param({"jobPostings": {"a": 1}}, id="postings-not-a-list"),
            pytest.param({"jobPostings": ["nope", 42]}, id="non-dict-postings"),
            pytest.param(ValueError("not json"), id="non-json-body"),
        ],
    )
    def test_a_broken_tenant_does_not_abort_the_remaining_tenants(
        self, routed_client, malformed
    ):
        routed_client(
            workday_mod,
            [
                ("bad.wd1", malformed),
                ("good.wd1.myworkdayjobs.com/wday/cxs/good/Site/job/1", _WD_DETAIL),
                ("good.wd1.myworkdayjobs.com/wday/cxs/good/Site/jobs", _WD_LIST),
            ],
        )
        source = workday_mod.WorkdaySource(["bad|wd1|Site", "good|wd1|Site"])
        assert [j.source_id for j in source.fetch()] == ["good:R1"]

    def test_a_non_json_page_is_logged_not_silently_truncated(
        self, routed_client, caplog
    ):
        routed_client(workday_mod, [("bad.wd1", ValueError("not json"))])
        with caplog.at_level("WARNING"):
            jobs = list(workday_mod.WorkdaySource(["bad|wd1|Site"]).fetch())
        assert jobs == []
        assert "non-JSON" in caplog.text


# ---- Pinpoint ---------------------------------------------------------------


def _pinpoint_item(**over):
    item = {
        "id": "289463",
        "title": "Senior Engineer",
        "url": "https://careers.acme.com/en/postings/abc",
        "description": "<p>Build things.</p>",
        "key_responsibilities": "<p>Ship.</p>",
        "key_responsibilities_header": "You",
        "employment_type_text": "Permanent - Full Time",
        "workplace_type": "hybrid",
        "job": {"department": {"name": "Engineering"}},
        "location": {"name": "Edinburgh", "city": "Edinburgh", "province": "City of Edinburgh"},
    }
    return {**item, **over}


def test_pinpoint_normalizes_a_posting():
    [job] = pinpoint_normalize("made-tech", _pinpoint_item())
    assert job.source == "pinpoint"
    assert job.source_id == "made-tech:289463"
    assert job.company_name == "Made Tech"
    assert job.location == "Edinburgh, City of Edinburgh"
    assert job.remote is False
    assert "Build things" in job.description and "<h3>You</h3><p>Ship.</p>" in job.description
    assert job.tags == ["Engineering", "hybrid"]


@pytest.mark.parametrize(
    ("workplace_type", "name", "remote"),
    [("remote", "London", True), ("onsite", "Remote office", False), (None, "Remote UK", True)],
)
def test_pinpoint_stated_workplace_type_decides_remote(workplace_type, name, remote):
    item = _pinpoint_item(workplace_type=workplace_type, location={"name": name})
    [job] = pinpoint_normalize("acme", item)
    assert job.remote is remote


def test_pinpoint_reads_the_country_from_the_location_text():
    [job] = pinpoint_normalize("acme", _pinpoint_item(workplace_type="remote"))
    assert job.countries == []
    assert evaluate_shared(job, (US_MARKET,)).status.value == "dropped"
    assert evaluate_shared(job, (US_MARKET, Market("GB"))).status.value == "passed"


# ---- Teamtailor -------------------------------------------------------------

_TEAMTAILOR_ITEM = """<item>
  <title>Senior Engineer</title>
  <description>&lt;p&gt;Build things.&lt;/p&gt;</description>
  <pubDate>Tue, 03 Nov 2026 19:37:57 +0100</pubDate>
  <link>https://acme.teamtailor.com/jobs/1-senior-engineer</link>
  <remoteStatus>{status}</remoteStatus>
  <guid>{guid}</guid>
  <tt:locations>
    <tt:location><tt:name>HQ</tt:name><tt:city>London</tt:city><tt:country>United Kingdom</tt:country></tt:location>
    <tt:location><tt:name>Dublin Office</tt:name><tt:city></tt:city><tt:country>Ireland</tt:country></tt:location>
  </tt:locations>
  <tt:department>Engineering</tt:department>
</item>"""


def _teamtailor_feed(items: list[str]) -> str:
    return (
        '<?xml version="1.0"?><rss version="2.0" xmlns:tt="https://teamtailor.com/locations">'
        f"<channel><title>Acme Ltd</title>{''.join(items)}</channel></rss>"
    )


@pytest.mark.parametrize(("status", "remote"), [("fully", True), ("hybrid", False), ("none", False)])
def test_teamtailor_normalizes_a_posting(status, remote):
    channel = ET.fromstring(
        _teamtailor_feed([_TEAMTAILOR_ITEM.format(status=status, guid="abc")])
    ).find("channel")
    [job] = teamtailor_normalize("acme", "Acme Ltd", channel.find("item"))
    assert job.source_id == "acme:abc"
    assert job.company_name == "Acme Ltd"
    assert job.remote is remote
    assert job.location == "London, United Kingdom; Dublin Office, Ireland"
    assert job.countries == ["GB", "IE"]
    assert job.description == "<p>Build things.</p>"
    assert job.posted_at is not None


def test_teamtailor_pages_by_offset_past_the_feed_limit():
    def page(start: int, count: int) -> str:
        return _teamtailor_feed(
            [_TEAMTAILOR_ITEM.format(status="fully", guid=f"g{start + i}") for i in range(count)]
        )

    pages = {0: page(0, teamtailor_mod.PAGE_SIZE), teamtailor_mod.PAGE_SIZE: page(100, 30)}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=pages[int(request.url.params["offset"])])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        jobs = list(teamtailor_mod._fetch_board(client, "acme"))
    assert len(jobs) == 130


def test_teamtailor_stops_when_a_feed_ignores_the_offset():
    full = _teamtailor_feed(
        [_TEAMTAILOR_ITEM.format(status="fully", guid=f"g{i}") for i in range(teamtailor_mod.PAGE_SIZE)]
    )
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(200, text=full)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        jobs = list(teamtailor_mod._fetch_board(client, "acme"))
    assert len(jobs) == teamtailor_mod.PAGE_SIZE
    assert len(calls) == 2


# ---- Workable's rate limit --------------------------------------------------


def _workable_429_client(retry_after, calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(429, headers={"Retry-After": retry_after} if retry_after else {})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_workable_gives_up_at_once_on_a_long_retry_after(monkeypatch):
    """Sleeping 10 seconds against a day-long block only delays the scrape."""
    monkeypatch.setattr(workable_mod.time, "sleep", lambda _: pytest.fail("should not wait"))
    calls = []
    source = workable_mod.WorkableSource(["a"])
    with _workable_429_client("86400", calls) as client:
        assert source._post_with_backoff(client, "https://x.test/", {}, label="a") is None
    assert len(calls) == 1 and source._rate_limited


@pytest.mark.parametrize("retry_after", ["5", None, "Wed, 21 Oct 2026 07:28:00 GMT"])
def test_workable_retries_once_on_a_short_or_unreadable_retry_after(monkeypatch, retry_after):
    slept = []
    monkeypatch.setattr(workable_mod.time, "sleep", slept.append)
    calls = []
    source = workable_mod.WorkableSource(["a"])
    with _workable_429_client(retry_after, calls) as client:
        assert source._post_with_backoff(client, "https://x.test/", {}, label="a") is None
    assert len(calls) == 2 and slept == [workable_mod.RATE_LIMIT_BACKOFF_S]
    assert source._rate_limited


def test_workable_tries_boards_in_a_different_order_each_run(monkeypatch):
    """A fixed order would starve the same boards every time the limit trips."""
    seen = []
    source = workable_mod.WorkableSource([f"s{i}" for i in range(30)])
    monkeypatch.setattr(source, "_fetch_slug", lambda _client, slug: seen.append(slug) or [])

    list(source.fetch())
    first = list(seen)
    seen.clear()
    list(source.fetch())

    assert sorted(first) == sorted(source.company_slugs)
    assert first != seen


def test_workable_fetches_one_board_at_a_time(monkeypatch):
    """Its rate limit is per IP and a block can last a day, so no concurrency."""
    threads = []
    source = workable_mod.WorkableSource(["a", "b", "c"])
    monkeypatch.setattr(
        source,
        "_fetch_slug",
        lambda _client, _slug: threads.append(threading.current_thread()) or [],
    )

    list(source.fetch())

    assert threads == [threading.main_thread()] * 3


def _job(source_id: str) -> RawJob:
    return RawJob(
        source="test",
        source_id=source_id,
        url="",
        title="Senior Engineer",
        company_name="Acme",
        description="",
    )


class TestFetchBoards:
    def test_a_failing_board_keeps_its_jobs_and_does_not_stop_the_others(self, caplog):
        def fetch_one(board: str):
            yield _job(f"{board}:1")
            if board == "bad":
                raise RuntimeError("boom")
            yield _job(f"{board}:2")

        jobs = list(fetch_boards(["bad", "good"], fetch_one, source="test", workers=2))

        assert sorted(j.source_id for j in jobs) == ["bad:1", "good:1", "good:2"]
        assert "test[bad] failed" in caplog.text

    def test_a_slow_board_does_not_hold_up_the_others(self):
        release = threading.Event()

        def fetch_one(board: str):
            if board == "slow":
                assert release.wait(timeout=5)
            yield _job(board)

        jobs = fetch_boards(["slow", "fast"], fetch_one, source="test", workers=2)

        assert next(jobs).source_id == "fast"
        release.set()
        assert [j.source_id for j in jobs] == ["slow"]

    def test_starts_no_more_boards_than_workers_until_the_consumer_catches_up(self):
        started = []
        lock = threading.Lock()

        def fetch_one(board: int):
            with lock:
                started.append(board)
            yield _job(str(board))

        jobs = fetch_boards(range(20), fetch_one, source="test", workers=3)
        next(jobs)
        # Paused here, as during a batch write: nothing new starts until the consumer
        # returns, which is what bounds the boards held in memory.
        assert len(started) <= 3

        assert len(list(jobs)) == 19
        assert sorted(started) == list(range(20))


@pytest.mark.parametrize(
    ("module", "cls", "boards", "body"),
    [
        pytest.param(lever_mod, "LeverSource", ["a", "b"], "[]", id="lever"),
        pytest.param(greenhouse_mod, "GreenhouseSource", ["a", "b"], '{"jobs": []}', id="greenhouse"),
        pytest.param(ashby_mod, "AshbySource", ["a", "b"], '{"jobs": []}', id="ashby"),
        pytest.param(pinpoint_mod, "PinpointSource", ["a", "b"], '{"data": []}', id="pinpoint"),
        pytest.param(
            teamtailor_mod, "TeamtailorSource", ["a", "b"], "<rss><channel/></rss>", id="teamtailor"
        ),
        pytest.param(jibe_mod, "JibeSource", ["a", "b"], '{"jobs": []}', id="jibe"),
        pytest.param(
            smartrecruiters_mod, "SmartRecruitersSource", ["a", "b"], '{"content": []}', id="smartrecruiters"
        ),
        pytest.param(
            workday_mod, "WorkdaySource", ["a|wd1|S", "b|wd1|S"], '{"jobPostings": []}', id="workday"
        ),
        pytest.param(
            oracle_mod, "OracleSource", [_ORACLE_BAD_SLUG, _ORACLE_GOOD_SLUG], '{"items": []}', id="oracle"
        ),
    ],
)
def test_adapter_fetches_its_boards_concurrently(monkeypatch, module, cls, boards, body):
    """Each request waits for one from the other board, which only a concurrent
    fetch can supply; a sequential adapter breaks the barrier."""
    barrier = threading.Barrier(2)

    def handler(_request: httpx.Request) -> httpx.Response:
        barrier.wait(timeout=5)
        return httpx.Response(200, text=body)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(module.httpx, "Client", lambda **kw: client)

    assert list(getattr(module, cls)(boards).fetch()) == []
    assert not barrier.broken


_SR_ONSITE = {
    "city": "Austin",
    "region": "TX",
    "country": "us",
    "remote": False,
    "hybrid": False,
    "fullLocation": "Austin, TX, United States",
}
_SR_REMOTE = {"country": "us", "remote": True, "fullLocation": "Remote, United States"}


def _sr_hybrid(city: str) -> dict:
    return {
        "city": city,
        "country": "gb",
        "remote": False,
        "hybrid": True,
        "fullLocation": f"{city}, United Kingdom",
    }


class TestSmartRecruitersListSkip:
    MARKETS = (US_MARKET, Market("GB", hybrid_cities=("Edinburgh",)))

    def _requests_detail(self, routed_client, location, markets) -> bool:
        summary = {"id": "1", "name": "Senior Software Engineer"}
        if location is not None:
            summary["location"] = location
        client = routed_client(
            smartrecruiters_mod,
            [
                ("companies/Good/postings/1", _SR_DETAIL),
                ("companies/Good/postings", {"content": [summary], "totalFound": 1}),
            ],
        )
        source = smartrecruiters_mod.SmartRecruitersSource(["Good"], markets=markets)
        list(source.fetch())
        return any(url.endswith("/postings/1") for url in client.urls)

    @pytest.mark.parametrize(
        ("location", "expected"),
        [
            pytest.param(_SR_ONSITE, False, id="on-site-is-skipped"),
            pytest.param(_SR_REMOTE, True, id="remote-is-fetched"),
            pytest.param(_sr_hybrid("Edinburgh"), True, id="hybrid-in-a-searched-city-is-fetched"),
            pytest.param(_sr_hybrid("Manchester"), False, id="hybrid-elsewhere-is-skipped"),
            pytest.param(None, True, id="no-location-block-is-fetched"),
        ],
    )
    def test_detail_request(self, routed_client, location, expected):
        assert self._requests_detail(routed_client, location, self.MARKETS) is expected

    def test_without_markets_nothing_is_skipped(self, routed_client):
        assert self._requests_detail(routed_client, _SR_ONSITE, None) is True
