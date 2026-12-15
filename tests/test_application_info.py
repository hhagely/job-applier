"""Application details: the cleaners and resume parser in ``applicant``, and the
``/api/application-info`` endpoints."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from job_applier import applicant
from job_applier.api.app import app
from job_applier.api.application_info import read_stored
from job_applier.models.db import Resume, SearchProfile, get_session

RESUME_TEXT = """Herb Hagely
 Senior Software Engineer
 St Louis, Missouri    herb.hagely@example.com    linkedin.com/in/herbhagely-b22228bb
PROFESSIONAL SUMMARY
Built things at Acme (acme.com) with React and Node.js. See github.com/acme/widgets.
"""


# ---------------------------------------------------------------------------
# Resume parsing
# ---------------------------------------------------------------------------


def test_reads_the_contact_block():
    assert applicant.from_resume_text(RESUME_TEXT) == {
        "first_name": "Herb",
        "last_name": "Hagely",
        "email": "herb.hagely@example.com",
        "linkedin_url": "https://linkedin.com/in/herbhagely-b22228bb",
        "city": "St Louis",
        "state": "Missouri",
        "country": "United States",
    }


def test_reads_phone_github_and_site_from_a_separated_header():
    text = (
        "Ada Lovelace\n"
        "St. Louis, MO | (314) 555-0123 | ada@example.com\n"
        "github.com/ada · ada.dev · React · Node.js\n"
        "EXPERIENCE\n"
    )
    found = applicant.from_resume_text(text)
    assert found["phone"] == "(314) 555-0123"
    assert found["github_url"] == "https://github.com/ada"
    assert found["website_url"] == "https://ada.dev"
    assert (found["city"], found["state"]) == ("St. Louis", "Missouri")


def test_body_links_and_a_skills_line_are_not_the_persons():
    found = applicant.from_resume_text(RESUME_TEXT)
    # acme.com and the repo link are in the body; "Node.js" is a skill.
    assert "website_url" not in found
    assert "github_url" not in found


def test_a_repo_link_in_the_header_is_not_the_github_profile():
    found = applicant.from_resume_text("Ada Lovelace\ngithub.com/ada/portfolio | ada@example.com\n")
    assert "github_url" not in found


def test_a_non_us_city_line_is_not_read_as_a_location():
    found = applicant.from_resume_text("Jo Bloggs\nLondon, England  jo@example.com\n")
    assert "state" not in found and "city" not in found


def test_a_heading_first_line_is_not_a_name():
    assert "first_name" not in applicant.from_resume_text("RESUME 2026\njo@example.com\n")


# ---------------------------------------------------------------------------
# Cleaners
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("linkedin.com/in/me", "https://linkedin.com/in/me"),
        ("  http://me.dev  ", "http://me.dev"),
        ("", None),
        (None, None),
    ],
)
def test_clean_url(raw, expected):
    assert applicant.clean_url(raw) == expected


@pytest.mark.parametrize("raw", ["javascript:alert(1)", "ftp://x.com", "localhost", "a b.com"])
def test_clean_url_refuses(raw):
    with pytest.raises(ValueError):
        applicant.clean_url(raw)


@pytest.mark.parametrize("raw", ["+1 (314) 555-0123", "314.555.0123 x12", "+44 20 7946 0958"])
def test_clean_phone_accepts(raw):
    assert applicant.clean_phone(raw) == raw


@pytest.mark.parametrize("raw", ["call me", "555", "314-555-0123; drop table"])
def test_clean_phone_refuses(raw):
    with pytest.raises(ValueError):
        applicant.clean_phone(raw)


def test_read_stored_drops_only_the_invalid_fields():
    info = read_stored({"email": "not-an-email", "first_name": "Ada", "bogus": 1})
    assert info.first_name == "Ada"
    assert info.email is None


def test_read_stored_tolerates_garbage():
    assert read_stored(None).model_dump()["custom_answers"] == []
    assert read_stored({"custom_answers": "oops"}).custom_answers == []


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)

    def _session_dep():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = _session_dep
    with TestClient(app) as c:
        yield c, engine
    app.dependency_overrides.clear()


def test_get_is_empty_on_a_fresh_install(client):
    c, _ = client
    body = c.get("/api/application-info").json()
    assert body["email"] is None and body["custom_answers"] == []


def test_put_round_trips_and_normalizes(client, rematches):
    c, engine = client
    payload = {
        "first_name": "  Ada ",
        "email": "ada@example.com",
        "phone": "",
        "linkedin_url": "linkedin.com/in/ada",
        "us_work_authorized": True,
        "needs_sponsorship": False,
        "custom_answers": [{"question": " Notice period ", "answer": "2 weeks"}],
    }
    put = c.put("/api/application-info", json=payload)
    assert put.status_code == 200
    body = c.get("/api/application-info").json()
    assert body["first_name"] == "Ada"
    assert body["phone"] is None
    assert body["linkedin_url"] == "https://linkedin.com/in/ada"
    assert (body["us_work_authorized"], body["needs_sponsorship"]) == (True, False)
    assert body["custom_answers"] == [{"question": "Notice period", "answer": "2 weeks"}]
    # Saved on the active profile, and saving never re-matches it.
    with Session(engine) as s:
        p = s.exec(select(SearchProfile)).one()
        assert p.application_info["email"] == "ada@example.com"
    assert rematches == []


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "nope"},
        {"phone": "call me maybe"},
        {"website_url": "javascript:alert(1)"},
        {"custom_answers": [{"question": "", "answer": "x"}]},
        {"custom_answers": [{"question": "q", "answer": "a"}] * 51},
    ],
)
def test_put_refuses_invalid_values(client, payload):
    c, _ = client
    assert c.put("/api/application-info", json=payload).status_code == 422


def test_from_resume_needs_a_resume(client):
    c, _ = client
    assert c.get("/api/application-info/from-resume").status_code == 404


def test_from_resume_suggests_without_saving(client):
    c, engine = client
    with Session(engine) as s:
        p = SearchProfile(name="Default", is_active=True)
        s.add(p)
        s.flush()
        r = Resume(
            profile_id=p.id,
            original_filename="r.pdf",
            pdf_path="/tmp/r.pdf",
            extracted_text=RESUME_TEXT,
            is_active=True,
        )
        s.add(r)
        s.flush()
        p.resume_id = r.id
        s.commit()
    body = c.get("/api/application-info/from-resume").json()
    assert body["email"] == "herb.hagely@example.com"
    assert body["state"] == "Missouri"
    assert c.get("/api/application-info").json()["email"] is None


def test_details_belong_to_the_active_profile(client):
    c, _ = client
    c.put("/api/application-info", json={"email": "a@example.com"})
    a_id = c.get("/api/search-profile").json()["id"]
    b_id = c.post("/api/search-profiles", json={"name": "B"}).json()["id"]

    c.post(f"/api/search-profiles/{b_id}/activate")
    assert c.get("/api/application-info").json()["email"] is None
    c.put("/api/application-info", json={"email": "b@example.com"})

    c.post(f"/api/search-profiles/{a_id}/activate")
    assert c.get("/api/application-info").json()["email"] == "a@example.com"
