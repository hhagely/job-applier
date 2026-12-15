from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

from job_applier import applicant
from job_applier.contracts import (
    MAX_BACKUP_KEEP,
    MAX_GHOSTED_AFTER_DAYS,
    MIN_BACKUP_KEEP,
    MIN_GHOSTED_AFTER_DAYS,
)
from job_applier.countries import MAX_HYBRID_CITIES
from job_applier.job_answers import ANSWER_MAX_CHARS, QUESTION_MAX_CHARS
from job_applier.models.db import ApplicationStatus, FilterStatus


class CompanyOut(BaseModel):
    id: int
    name: str
    domain: Optional[str] = None
    is_blocked: bool
    notes: Optional[str] = None


class BlacklistedCompanyOut(BaseModel):
    id: int
    name: str
    normalized_name: str
    reason: Optional[str] = None
    created_at: datetime


class BlacklistAddIn(BaseModel):
    name: str
    reason: Optional[str] = None


class WatchedCompanyOut(BaseModel):
    """One hand-added company job board (a ``SourceSlug`` row the user created)."""

    id: int
    source: str
    slug: str
    label: str
    enabled: bool
    last_job_count: Optional[int] = None
    last_error: Optional[str] = None
    added_at: datetime


class WatchedCompanyAddIn(BaseModel):
    # A company name ("Stripe") or a pasted job-board URL — the server decides
    # which it got.
    query: str


class WatchedCompanyAddOut(BaseModel):
    status: Literal["added", "already_searched"]
    message: str
    companies: list[WatchedCompanyOut]


class ScoreOut(BaseModel):
    score: int
    rubric: dict
    reasoning: Optional[str]
    scored_by: str
    scored_at: datetime
    resume_id: Optional[int] = None
    resume_filename: Optional[str] = None
    score_kind: Literal["baseline", "tailored"] = "baseline"
    is_stale: bool = False


class ApplicationOut(BaseModel):
    status: ApplicationStatus
    notes: Optional[str]
    applied_at: Optional[datetime]
    updated_at: datetime
    next_followup_at: Optional[datetime] = None
    last_contact_at: Optional[datetime] = None
    outcome: Optional[str] = None
    used_for_unemployment: bool = False
    used_for_unemployment_at: Optional[datetime] = None


class StatusFacet(str, Enum):
    """A queue status facet: every ``ApplicationStatus``, plus ``none``.

    The queue filters on "unset" as if it were a status, but a posting the user
    has never triaged has *no* ``Application`` row at all — so the facet set is
    the enum plus one synthetic member. Mirrors ``StatusFilter`` / ``jobStatusKey``
    in ``web/src/lib/queueFilters.ts``; drift between the two is caught by
    ``tests/test_status_contract.py``.
    """

    new = "new"
    interested = "interested"
    drafted = "drafted"
    applied = "applied"
    screening = "screening"
    interviewing = "interviewing"
    rejected = "rejected"
    no_response = "no_response"
    archived = "archived"
    none = "none"


class StatusCountsOut(BaseModel):
    """Per-facet totals for the *whole* queue, not just a fetched page.

    The queue's chips are counts of everything matching, so they cannot be
    derived from the rows ``/api/jobs`` returned under a limit — a chip reading
    "applied 4" next to a list of 52 is the bug this exists to prevent.
    """

    counts: dict[StatusFacet, int]
    total: int


class SalaryOut(BaseModel):
    """A posting's stated pay range: ``min``/``max`` in ``currency`` per
    ``period`` (``year``, ``month``, ``week``, ``day``, ``hour``). Either bound
    may be missing when the source gave only one."""

    min: Optional[float] = None
    max: Optional[float] = None
    currency: str
    period: str


class JobOut(BaseModel):
    id: int
    source: str
    url: str
    title: str
    location: Optional[str]
    remote: bool
    employment_type: Optional[str]
    posted_at: Optional[datetime]
    ingested_at: datetime
    # The active profile's verdict; None when it never matched this posting.
    filter_status: Optional[FilterStatus]
    filter_reason: Optional[str]
    company: Optional[CompanyOut]
    score: Optional[ScoreOut]
    application: Optional[ApplicationOut]
    duplicate_of: Optional[int] = None
    # None when the posting states no salary we could read.
    salary: Optional[SalaryOut] = None


class OtherProfileStatus(BaseModel):
    """Another profile's status on the same posting (read-only)."""

    profile_id: int
    name: str
    status: ApplicationStatus


class JobDetail(JobOut):
    description: str
    # Other profiles that have done something with this posting. Profiles are
    # separate, so applying under one doesn't mark it under another; this is
    # what warns someone who uses two profiles as two searches.
    other_profiles: list[OtherProfileStatus] = []


class StatusUpdate(BaseModel):
    status: ApplicationStatus
    notes: Optional[str] = None
    next_followup_at: Optional[datetime] = None
    last_contact_at: Optional[datetime] = None
    outcome: Optional[str] = None


class BulkStatusUpdate(BaseModel):
    job_ids: list[int]
    status: ApplicationStatus
    next_followup_at: Optional[datetime] = None
    last_contact_at: Optional[datetime] = None
    outcome: Optional[str] = None


class NotesUpdate(BaseModel):
    notes: str


class UnemploymentUpdate(BaseModel):
    used: bool


class BulkUnemploymentUpdate(BaseModel):
    job_ids: list[int]
    used: bool


class FollowupUpdate(BaseModel):
    next_followup_at: Optional[datetime] = None
    last_contact_at: Optional[datetime] = None
    outcome: Optional[str] = None


class ScoreIn(BaseModel):
    score: int
    rubric: dict = {}
    reasoning: Optional[str] = None
    scored_by: str = "claude-code"
    score_kind: Literal["baseline", "tailored"] = "baseline"


class PendingMatchJob(BaseModel):
    id: int
    title: str
    company_name: str
    url: str
    location: Optional[str]
    description: str


class ResumeOut(BaseModel):
    id: int
    original_filename: str
    page_count: Optional[int]
    is_active: bool
    uploaded_at: datetime
    extracted_text: str


class ResumeSummaryOut(BaseModel):
    id: int
    original_filename: str
    is_active: bool
    uploaded_at: datetime


class MarketBody(BaseModel):
    """A country searched besides the US. ``country`` may be any code or name
    ``countries.lookup_country`` knows; the PUT normalizes it to alpha-2 and 422s
    a country outside the catalog."""

    country: str = Field(min_length=1, max_length=80)
    # The user would need a work visa there: a posting that won't sponsor is dropped.
    needs_sponsorship: bool = False
    # Where a hybrid / on-site role is acceptable instead of remote-only.
    hybrid_cities: list[str] = Field(default_factory=list, max_length=MAX_HYBRID_CITIES)


class CountryOut(BaseModel):
    code: str
    name: str
    # Other codes and names it goes by ("UK", "Britain"), so the /search picker
    # can resolve what the user types without a copy of the catalog.
    aliases: list[str] = []


class SearchProfileBody(BaseModel):
    """Shape used for both reading and writing a search profile's criteria.

    All fields are lists of strings so they round-trip cleanly through the JSON
    columns. Empty lists are legal — an empty list skips its rule, and the filter
    falls back to its built-in defaults only when ``title_terms``,
    ``seniority_terms`` and ``required_tech`` are all empty.
    """

    role_titles: list[str] = []
    # Job-function keywords the posting title must contain one of (any-of).
    title_terms: list[str] = []
    seniority_terms: list[str] = []
    required_tech: list[str] = []
    excluded_tech: list[str] = []
    extracted_skills: list[str] = []
    # Canonical full name of the user's state of residence (e.g. "Missouri"), or
    # None/"" to leave the state-allow-list rule off. Validated + normalized on the
    # PUT path. Used only for ingest filtering.
    home_state: Optional[str] = None
    # Countries searched besides the US (empty: the US only). Omitted (None) on a
    # PUT leaves them as they are, so a caller that predates them (the legacy
    # /suggest-roles command, the recommendations accept) can't wipe them.
    markets: Optional[list[MarketBody]] = None
    # Lowest acceptable yearly salary in USD; None turns the rule off. Omitted on
    # a PUT leaves it as it is (same reason as ``markets``); an explicit null or
    # 0 clears it (the PUT stores 0 as null).
    min_salary: Optional[int] = Field(default=None, ge=0, le=10_000_000)


class SearchProfileOut(SearchProfileBody):
    id: Optional[int] = None
    name: str = "Default"
    is_active: bool = True
    resume_id: Optional[int] = None
    # Always a list on the way out (None only means "keep" on a PUT).
    markets: list[MarketBody] = []
    # Filled on the profile list only, so every row can say which resume it uses.
    resume_filename: Optional[str] = None
    recommendations_draft: Optional[dict] = None
    updated_at: Optional[datetime] = None
    using_defaults: bool = False  # True when the filter is falling back


class SearchProfileCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    # Copy criteria + (a copy of) the resume from this profile; omitted starts a
    # blank profile with filter defaults and no resume.
    clone_from: Optional[int] = None


class SearchProfileMetaUpdate(BaseModel):
    """Rename a profile and/or switch it to another of its own uploads. Criteria
    go through PUT /api/search-profile, which edits the active profile only."""

    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    resume_id: Optional[int] = None


class SearchProfileRecommendationIn(BaseModel):
    """Payload posted by the /suggest-roles slash command after analyzing the
    resume. The shape mirrors ``SearchProfileBody`` plus a free-form rationale
    sentence the UI shows alongside the accept/reject buttons.
    """

    role_titles: list[str] = []
    title_terms: list[str] = []
    seniority_terms: list[str] = []
    required_tech: list[str] = []
    excluded_tech: list[str] = []
    extracted_skills: list[str] = []
    rationale: Optional[str] = None


class DraftIn(BaseModel):
    resume_md: Optional[str] = None
    cover_letter_md: Optional[str] = None


class DraftOut(BaseModel):
    job_id: int
    has_resume_md: bool
    has_resume_pdf: bool
    has_cover_letter_md: bool
    has_cover_letter_pdf: bool
    updated_at: Optional[datetime]
    resume_md: Optional[str] = None
    cover_letter_md: Optional[str] = None


class ModelOptionOut(BaseModel):
    value: str
    label: str


class ProviderOut(BaseModel):
    name: str
    display_name: str
    tier: Literal["recommended", "best-effort"]
    available: bool
    version: Optional[str] = None
    # Baseline-scoring model choices for *this* provider, so the Settings dropdown
    # can re-populate from the radio selection without waiting for a save. Empty
    # means the UI should offer a free-text field instead.
    scoring_models: list[ModelOptionOut] = []
    scoring_model_default: Optional[str] = None


class ProvidersOut(BaseModel):
    providers: list[ProviderOut]
    selected: Optional[str] = None
    model: Optional[str] = None
    # Baseline (bulk) scoring model: the persisted override (may be None) and the
    # selected provider's built-in default, shown as the input placeholder.
    scoring_model: Optional[str] = None
    scoring_model_default: Optional[str] = None


class SelectProviderIn(BaseModel):
    name: str
    model: Optional[str] = None
    scoring_model: Optional[str] = None


class AiTestIn(BaseModel):
    prompt: Optional[str] = None


class AiTestOut(BaseModel):
    ok: bool
    output: Optional[str] = None
    error: Optional[str] = None


class ScorePendingIn(BaseModel):
    job_ids: Optional[list[int]] = None
    include_stale: bool = True


class DraftBatchIn(BaseModel):
    job_ids: list[int]


class StartTaskOut(BaseModel):
    task_id: str


class JobQuestionOut(BaseModel):
    """One written question on a job's application, with its answer."""

    question: str
    required: bool = False
    # On the job's form (read from the ATS), not only asked about by hand.
    on_form: bool = False
    # A text area rather than a one-line box.
    multiline: bool = True
    # The answer saved for the job; else the saved question-and-answer list's
    # answer to the same question (``from_saved``); else None.
    answer: Optional[str] = None
    # What the AI said the person should add or check.
    note: Optional[str] = None
    from_saved: bool = False
    # The question is in the saved question-and-answer list.
    saved_for_later: bool = False
    updated_at: Optional[datetime] = None


class JobQuestionsOut(BaseModel):
    # Whether the job's form was read; when not, ``reason`` says why and only
    # hand-asked questions are listed.
    form_read: bool
    reason: Optional[str] = None
    questions: list[JobQuestionOut] = Field(default_factory=list)


class AnswerDraftIn(BaseModel):
    question: str = Field(min_length=1, max_length=QUESTION_MAX_CHARS)
    multiline: bool = True
    # The Applications window's batch profile; else the active profile.
    profile_id: Optional[int] = Field(default=None, gt=0)


class AnswerIn(BaseModel):
    question: str = Field(min_length=1, max_length=QUESTION_MAX_CHARS)
    answer: str = Field(default="", max_length=ANSWER_MAX_CHARS)
    # True adds it to the saved question-and-answer list, False takes it out;
    # None (a question added without an answer) leaves the list alone.
    save_for_later: Optional[bool] = None
    profile_id: Optional[int] = Field(default=None, gt=0)


class CompanyCoverageOut(BaseModel):
    """How many company job boards ingest currently watches, and when that list
    was last checked for new ones. Drives the "Companies searched" card on
    /search — the staleness of this list is otherwise invisible."""

    total: int
    enabled: int
    by_source: dict[str, int]
    # When the discovery pass last RAN (not when a row last changed): a run that
    # finds nothing new still counts as "we looked". None until the first run.
    last_checked_at: Optional[datetime] = None


# The saved question-and-answer list's bounds. "Save for later forms" checks
# them too (``application_info.set_saved_for_later``), to refuse in words.
SAVED_QUESTION_MAX_CHARS = 300
SAVED_ANSWER_MAX_CHARS = 2000
SAVED_ANSWERS_MAX = 50


class CustomAnswer(BaseModel):
    """One of the person's own recurring form questions and their answer
    ("Notice period" -> "2 weeks")."""

    question: str = Field(min_length=1, max_length=SAVED_QUESTION_MAX_CHARS)
    answer: str = Field(default="", max_length=SAVED_ANSWER_MAX_CHARS)

    @field_validator("question", "answer", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


class ApplicationInfo(BaseModel):
    """The routine answers application forms ask for, one set per profile
    (``applicant``). Every field is optional; blank text is stored as null.
    Used for reading and for the PUT, which replaces the whole set."""

    first_name: Optional[str] = Field(default=None, max_length=100)
    last_name: Optional[str] = Field(default=None, max_length=100)
    # What they go by, when forms ask ("Preferred name").
    preferred_name: Optional[str] = Field(default=None, max_length=100)
    email: Optional[str] = Field(default=None, max_length=254)
    phone: Optional[str] = Field(default=None, max_length=40)
    city: Optional[str] = Field(default=None, max_length=100)
    state: Optional[str] = Field(default=None, max_length=100)
    country: Optional[str] = Field(default=None, max_length=100)
    linkedin_url: Optional[str] = Field(default=None, max_length=500)
    github_url: Optional[str] = Field(default=None, max_length=500)
    website_url: Optional[str] = Field(default=None, max_length=500)
    # "Are you legally authorized to work in the US?" / "Will you now or in the
    # future require sponsorship?" None means not answered: leave it to the person.
    us_work_authorized: Optional[bool] = None
    needs_sponsorship: Optional[bool] = None
    custom_answers: list[CustomAnswer] = Field(default_factory=list, max_length=SAVED_ANSWERS_MAX)

    @field_validator(
        "first_name", "last_name", "preferred_name", "city", "state", "country", mode="before"
    )
    @classmethod
    def _text(cls, v: object) -> object:
        return applicant.clean_text(v) if isinstance(v, str) else v

    @field_validator("email", mode="before")
    @classmethod
    def _email(cls, v: object) -> object:
        return applicant.clean_email(v) if isinstance(v, str) else v

    @field_validator("phone", mode="before")
    @classmethod
    def _phone(cls, v: object) -> object:
        return applicant.clean_phone(v) if isinstance(v, str) else v

    @field_validator("linkedin_url", "github_url", "website_url", mode="before")
    @classmethod
    def _url(cls, v: object) -> object:
        return applicant.clean_url(v) if isinstance(v, str) else v


class PreferencesOut(BaseModel):
    """User-tunable app preferences (the ``AppSetting`` key/value rows).

    One object rather than an endpoint per key, so the next preference is a field
    here instead of another route.
    """

    ghosted_after_days: int


class PreferencesUpdate(BaseModel):
    """Partial update: an omitted field is left at its stored value.

    The bounds are enforced here rather than in the UI so a hand-rolled PATCH
    can't park a nonsense value in the key/value table.
    """

    ghosted_after_days: Optional[int] = Field(
        default=None,
        ge=MIN_GHOSTED_AFTER_DAYS,
        le=MAX_GHOSTED_AFTER_DAYS,
    )


class BackupOut(BaseModel):
    """One backup zip. ``error`` is set (and the rest mostly empty) for a file in
    the backup folder that isn't a restorable backup."""

    path: str
    filename: str
    kind: Literal["manual", "auto", "pre-restore"]
    created_at: Optional[str] = None
    app_version: Optional[str] = None
    size_bytes: int
    counts: dict[str, int] = {}
    error: Optional[str] = None


# Pydantic needs the literal values; keep in step with contracts.BACKUP_FREQUENCIES.
BackupFrequency = Literal["off", "daily", "weekly"]


class BackupSettingsOut(BaseModel):
    folder: str
    default_folder: str
    frequency: BackupFrequency
    keep: int
    last_auto_at: Optional[str] = None


class BackupStateOut(BaseModel):
    settings: BackupSettingsOut
    backups: list[BackupOut]


class BackupSettingsUpdate(BaseModel):
    """Partial update; an omitted field keeps its value and a blank ``folder``
    resets it to the default."""

    folder: Optional[str] = None
    frequency: Optional[BackupFrequency] = None
    keep: Optional[int] = Field(default=None, ge=MIN_BACKUP_KEEP, le=MAX_BACKUP_KEEP)


class BackupPathIn(BaseModel):
    path: str = Field(min_length=1)


class RestoreOut(BaseModel):
    restored: BackupOut
    safety_backup: Optional[BackupOut] = None


class TaskOut(BaseModel):
    id: str
    kind: str
    total: int
    done: int
    status: Literal["running", "done", "error"]
    errors: list[str] = []
    results: list[str] = []
    ref: str | None = None
