"""Application details: the routine answers job application forms ask for.

Name, contact details, location, profile links, US work authorization, and the
person's own list of recurring questions with their answers. Stored per profile
in ``SearchProfile.application_info`` (a profile is a person) and edited at
``/search?tab=details``; the API shape is ``ApplicationInfo`` in ``api/schemas``, whose
validators call the cleaners here.

Nothing here is read by the filter, scoring, or any AI flow. It exists so a
form can be filled with facts the person typed (or confirmed) themselves.

``from_resume_text`` proposes values from the resume's extracted text with plain
pattern matching, no AI: the user reviews them before anything is saved.
"""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import urlsplit

from job_applier.filters import normalize_home_state

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Digits plus the separators phone numbers are written with, an optional
# leading + and an optional extension ("x123", "ext. 12").
_PHONE_CHARS_RE = re.compile(r"^\+?[\d\s().-]+(?:\s*(?:x|ext\.?)\s*\d+)?$", re.I)
# A North American number as resumes write it: (314) 555-0123, 314.555.0123,
# +1 314 555 0123. Only looked for in the header, so a stray ID in the body
# can't be read as one.
_US_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}(?!\d)")
_LINKEDIN_RE = re.compile(r"(?:https?://)?(?:[\w-]+\.)?linkedin\.com/in/[\w%-]+/?", re.I)
# A profile, not a repo: exactly one path segment.
_GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?github\.com/[\w-]+/?(?![\w/-])", re.I)
_DOMAIN_RE = re.compile(r"(https?://|www\.)?(?:[a-z0-9-]+\.)+([a-z]{2,})(?:/[^\s]*)?", re.I)
# Endings a personal site uses. A bare "x.y" needs one of these, so a skills
# line in the header ("React · Node.js") isn't read as a website.
_SITE_TLDS = frozenset(
    "com dev io me net org co app ai xyz site tech page blog us info design codes so sh".split()
)
# How resumes separate the pieces of a contact line.
_SEPARATORS_RE = re.compile(r"\s{2,}|\t|\s+[|•·]\s+|\s+[-–—]\s+")
_NAME_RE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ'.-]+(?:\s+[A-Za-zÀ-ÖØ-öø-ÿ'.-]+){1,3}$")
_CITY_STATE_RE = re.compile(r"^([A-Za-z .'-]+),\s*([A-Za-z .]+)$")
# The contact block sits at the top; past this many lines it's the resume body.
_HEADER_LINES = 8


def clean_text(raw: Optional[str]) -> Optional[str]:
    """Trimmed text, or None for blank."""
    if raw is None:
        return None
    text = raw.strip()
    return text or None


def clean_email(raw: Optional[str]) -> Optional[str]:
    """A plausible email address, or None for blank. Raises ``ValueError`` on
    anything else, so a typo is caught when it's typed, not on a form."""
    text = clean_text(raw)
    if text is None:
        return None
    if not _EMAIL_RE.fullmatch(text):
        raise ValueError("not an email address")
    return text


def clean_phone(raw: Optional[str]) -> Optional[str]:
    """A phone number as written (digits, spaces, + ( ) - . and an extension),
    or None for blank. Raises ``ValueError`` for anything else."""
    text = clean_text(raw)
    if text is None:
        return None
    if not _PHONE_CHARS_RE.match(text) or sum(c.isdigit() for c in text) < 7:
        raise ValueError("not a phone number")
    return text


def clean_url(raw: Optional[str]) -> Optional[str]:
    """An http(s) URL, with ``https://`` added when the scheme is left off
    ("linkedin.com/in/me"), or None for blank. Raises ``ValueError`` for any
    other scheme, a host without a dot, or text containing a space."""
    text = clean_text(raw)
    if text is None:
        return None
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or "." not in parts.netloc or " " in text:
        raise ValueError("not a web address")
    return text


def _header_pieces(text: str) -> list[str]:
    """The separate pieces of the resume's first few lines: each line split
    where resumes put a separator ("St Louis, MO - me@x.com | site.dev")."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()][:_HEADER_LINES]
    return [p.strip() for ln in lines for p in _SEPARATORS_RE.split(ln) if p.strip()]


def _first_url(pattern: re.Pattern[str], text: str) -> Optional[str]:
    m = pattern.search(text)
    if m is None:
        return None
    try:
        return clean_url(m.group(0).rstrip("/"))
    except ValueError:
        return None


def from_resume_text(text: str) -> dict:
    """Application details found in a resume's extracted text.

    Returns only the keys it found, each already in the stored shape, for the
    UI to offer as suggestions. Email and LinkedIn are looked for anywhere;
    everything else only in the header, where the contact block is, so a
    company's site or a repo link in the body isn't mistaken for the person's.
    """
    found: dict = {}
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    pieces = _header_pieces(text)
    header = "\n".join(lines[:_HEADER_LINES])

    if lines and _NAME_RE.match(lines[0]) and len(lines[0]) <= 60:
        first, _, last = lines[0].partition(" ")
        found["first_name"] = first
        found["last_name"] = last.strip()

    email = _EMAIL_RE.search(text)
    if email:
        found["email"] = email.group(0)

    phone = _US_PHONE_RE.search(header)
    if phone:
        found["phone"] = phone.group(0).strip()

    linkedin = _first_url(_LINKEDIN_RE, text)
    if linkedin:
        found["linkedin_url"] = linkedin
    github = _first_url(_GITHUB_RE, header)
    if github:
        found["github_url"] = github

    website = _website(pieces)
    if website:
        found["website_url"] = website
    found.update(_location(pieces))
    return found


def _website(pieces: list[str]) -> Optional[str]:
    """The first header piece that is a personal site (not LinkedIn/GitHub)."""
    for piece in pieces:
        site = None if "@" in piece else _DOMAIN_RE.fullmatch(piece)
        if not site or not (site.group(1) or site.group(2).lower() in _SITE_TLDS):
            continue
        lowered = piece.lower()
        if "linkedin.com" in lowered or "github.com" in lowered:
            continue
        try:
            return clean_url(piece.rstrip("/"))
        except ValueError:
            continue
    return None


def _location(pieces: list[str]) -> dict:
    """City, state and country from the first "City, State" header piece whose
    state is a US state (by name or code). Only US locations are recognized."""
    for piece in pieces:
        m = _CITY_STATE_RE.match(piece)
        if not m:
            continue
        try:
            state = normalize_home_state(m.group(2))
        except ValueError:
            continue
        if state:
            return {"city": m.group(1).strip(), "state": state, "country": "United States"}
    return {}
