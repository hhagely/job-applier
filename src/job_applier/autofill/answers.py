"""Which saved application detail answers a form question, by its wording.

ATS-agnostic: every source module asks these. Deliberately conservative, since
a wrong answer on an application is worse than a blank one: a question is
answered only when its wording clearly asks for one saved detail. Anything else
is left for the person (``needs_you``).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Optional

from job_applier.countries import text_countries

if TYPE_CHECKING:
    from job_applier.api.schemas import ApplicationInfo

_NON_WORD_RE = re.compile(r"[^a-z0-9]+")
# Words that turn a sponsorship question around in ways a keyword match can't
# follow ("...and do not require sponsorship?"). Normalizing splits "doesn't"
# into "doesn t", so the stems are listed too.
_NEGATIONS = frozenset({"not", "no", "never", "don", "doesn", "won", "isn", "aren", "cannot"})
_WEBSITE_WORDS = ("website", "portfolio", "personal site", "personal url", "blog")
_AUTHORIZED_WORDS = (
    "authorized",
    "authorised",
    "authorization",
    "authorisation",
    "eligible",
    "legally able",
    "right to work",
)


def normalize(text: str) -> str:
    """Lowercase words only: "LinkedIn Profile*" -> "linkedin profile"."""
    return _NON_WORD_RE.sub(" ", text.lower()).strip()


def url_for(label: str, info: ApplicationInfo) -> Optional[str]:
    """The saved link a question asks for (LinkedIn, GitHub, a personal site)."""
    norm = normalize(label)
    if "linkedin" in norm:
        return info.linkedin_url
    if "github" in norm:
        return info.github_url
    if any(w in norm for w in _WEBSITE_WORDS):
        return info.website_url
    return None


def is_link_question(label: str) -> bool:
    """Whether the question asks for a profile link (LinkedIn, GitHub, a site),
    which is a saved detail, not something to write an answer to."""
    norm = normalize(label)
    return any(w in norm for w in ("linkedin", "github", "twitter")) or any(
        w in norm for w in _WEBSITE_WORDS
    )


def yes_no_for(label: str, info: ApplicationInfo) -> Optional[bool]:
    """The saved yes/no answer to a sponsorship or US work-authorization question,
    or None when the question is neither, names another country, or the person
    left the answer unset.

    "Do you require sponsorship?" is ``needs_sponsorship``; "Can you work
    *without* sponsorship?" is its opposite. A question naming a country other
    than the US ("authorized to work in the UK?") is never answered from the US
    answer. "*Permanent* work authorization" takes both answers: yes only when
    authorized with no sponsorship needed now or later, no when not authorized
    or sponsorship will be needed.
    """
    norm = normalize(label)
    if text_countries(label):
        return None
    if "sponsor" in norm:
        return _sponsorship_answer(norm.split(), info)
    if "work" in norm and any(w in norm for w in _AUTHORIZED_WORDS):
        if "permanent" in norm:
            if info.us_work_authorized is False or info.needs_sponsorship is True:
                return False
            if info.us_work_authorized and info.needs_sponsorship is False:
                return True
            return None
        return info.us_work_authorized
    return None


def _sponsorship_answer(words: list[str], info: ApplicationInfo) -> Optional[bool]:
    """The answer to a sponsorship question, worded plainly ("Will you require
    sponsorship?") or inverted by a "without" just before it ("Can you work in the
    US without sponsorship?"). Any other wording is left for the person: another
    negation ("do not require sponsorship"), a "without" that qualifies something
    else ("sponsorship to work without restriction"), or two questions in one
    ("authorized ... and require sponsorship")."""
    if info.needs_sponsorship is None:
        return None
    at = next(i for i, w in enumerate(words) if "sponsor" in w)
    before, after = words[:at], words[at + 1 :]
    if _NEGATIONS & set(words) or "without" in after or "and" in before:
        return None
    return (not info.needs_sponsorship) if "without" in before else info.needs_sponsorship


def custom_answer_for(label: str, info: ApplicationInfo) -> Optional[str]:
    """The person's own answer to a question worded the same way (ignoring case
    and punctuation). Only an exact wording match counts."""
    norm = normalize(label)
    for row in info.custom_answers:
        if normalize(row.question) == norm and row.answer:
            return row.answer
    return None


def pick_option(options: list[str], wanted: bool | str) -> Optional[str]:
    """The option that says ``wanted``: "Yes"/"No" (or one starting "Yes, ..."/
    "No, ...") for a bool, the same wording for a string. None when no option
    clearly does."""
    if isinstance(wanted, bool):
        word = "yes" if wanted else "no"
        for opt in options:
            norm = normalize(opt)
            if norm == word or norm.startswith(word + " "):
                return opt
        return None
    target = normalize(wanted)
    return next((opt for opt in options if normalize(opt) == target), None)


def text_answer_for(
    label: str, info: ApplicationInfo, job_answers: dict[str, str]
) -> Optional[str]:
    """What to type into a question's text box, in order: a saved link it asks
    for, the answer saved for this job (``job_answers``, keyed by ``normalize``),
    then the person's saved answer to the same wording. Shared by every ATS so
    they all answer a question the same way."""
    return url_for(label, info) or job_answers.get(normalize(label)) or custom_answer_for(label, info)


def choice_for(label: str, options: list[str], info: ApplicationInfo) -> Optional[str]:
    """Which of a pick-one question's ``options`` to choose: the saved yes/no
    answer when it's a sponsorship or work-authorization question, else the
    person's saved answer to the same wording, and only when an option clearly
    says it. None leaves the question to the person."""
    wanted: bool | str | None = yes_no_for(label, info)
    if wanted is None:
        wanted = custom_answer_for(label, info)
    return pick_option(options, wanted) if wanted is not None else None
