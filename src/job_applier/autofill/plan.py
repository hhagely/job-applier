"""The shape of a fill plan: what the desktop shell types into one apply page.

The backend decides every value (``autofill.greenhouse`` and friends); the
Electron main process only finds each field on the page and enters it. That keeps
the matching logic in Python, where it's tested, and the code that touches an
untrusted web page small.
"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# text: an <input>/<textarea>, set and announced with input/change events.
# combobox: a searchable dropdown; type ``value``, pick the option matching ``match``.
# location: a place-search dropdown; same as combobox, but the options load from a
#   geocoder after typing, so the filler waits for them.
# file: an <input type=file>; ``value`` is an absolute path to a draft PDF.
# choice: one of a question's visible options (a yes/no button, a radio
#   button's label); click the one whose text is ``value``.
StepKind = Literal["text", "combobox", "location", "file", "choice"]


class FillStep(BaseModel):
    field_id: str  # the element id on the apply page
    label: str  # the question as the form words it, for the status list
    kind: StepKind
    value: str
    # For combobox / location: pick the first option whose text contains every one
    # of these, ignoring case and punctuation.
    match: list[str] = Field(default_factory=list)
    # A field the ATS's question list doesn't promise; skipped quietly if the page
    # hasn't got it.
    optional: bool = False
    # For file: the name the employer sees ("Jane-Doe-Resume.pdf"); the shell
    # uploads a copy of ``value`` under it.
    file_name: Optional[str] = None


class NeedsYou(BaseModel):
    """A question the plan leaves for the person."""

    label: str
    required: bool
    # Set for a question answered by typing (a text box or text area), which an
    # answer saved for the job can fill: the field's element id, and whether it
    # takes more than one line.
    field_id: Optional[str] = None
    multiline: bool = False


class FillPlan(BaseModel):
    job_id: int
    supported: bool
    # Why there's nothing to fill (unsupported site, posting closed), when not supported.
    reason: Optional[str] = None
    # The page to open: the ATS's own apply page when supported, else the posting.
    apply_url: str
    # Whether the job has a tailored draft (its PDFs are what gets attached).
    has_draft: bool
    steps: list[FillStep] = Field(default_factory=list)
    needs_you: list[NeedsYou] = Field(default_factory=list)


class FormUnavailable(Exception):
    """The ATS says the form is gone (posting closed or removed). ``str(e)`` is the
    reason to show."""
