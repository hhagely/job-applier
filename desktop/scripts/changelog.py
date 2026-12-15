"""CHANGELOG.md parsing for release.py: pure text in, text out, no git.

Each version's section is that release's GitHub text, and its bullets are what
the app's update popover lists under "What's new", so they're written for users.
"""

from __future__ import annotations

import re

FILE_NAME = "CHANGELOG.md"
# The line `release.py prepare` seeds a new section with; `tag` refuses to release
# while it's still there.
NOTES_TODO = "TODO: replace with the user-facing notes for this release."
# `git log --format` for titles_from_log: subject, unit separator, body, record
# separator.
LOG_FORMAT = "%s%x1f%b%x1e"

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_VERSION_HEADING_RE = re.compile(r"^## v?\d", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*[-*] \S", re.MULTILINE)


def _masked(text: str) -> str:
    """*text* with HTML comments blanked out, offsets unchanged.

    Headings are searched in this, so a ``## vX.Y.Z`` written inside a comment
    (the guidance at the top of CHANGELOG.md, say) is never taken for a section.
    """
    return _HTML_COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)


def section(text: str, version: str) -> str | None:
    """The body of CHANGELOG.md's ``## vX.Y.Z`` section, comments removed, or None.

    HTML comments are dropped because the body becomes the GitHub release text,
    which the update popover reads.
    """
    heading = re.compile(rf"^## v?{re.escape(version)}(?=[ \t]|$).*$", re.MULTILINE)
    masked = _masked(text)
    m = heading.search(masked)
    if not m:
        return None
    nxt = _VERSION_HEADING_RE.search(masked, m.end())
    body = text[m.end() : nxt.start() if nxt else len(text)]
    return _HTML_COMMENT_RE.sub("", body).strip()


def problem(text: str, version: str) -> str | None:
    """Why CHANGELOG.md *text* isn't ready to release *version*, or None if it is."""
    body = section(text, version)
    if body is None:
        return f"{FILE_NAME} has no '## v{version}' section"
    if NOTES_TODO in body:
        return f"{FILE_NAME}'s v{version} section still has its TODO line"
    if not _BULLET_RE.search(body):
        return f"{FILE_NAME}'s v{version} section has no bullet points"
    return None


def scaffold(version: str, titles: list[str]) -> str:
    """A new CHANGELOG.md section: the TODO line plus *titles* as hidden raw material."""
    raw = "\n".join(f"  - {t}" for t in titles) or "  (none found)"
    return (
        f"## v{version}\n\n"
        f"- {NOTES_TODO}\n\n"
        "<!-- Merged since the last release (raw material, not the notes):\n"
        f"{raw}\n-->\n"
    )


def with_section(text: str, new: str) -> str:
    """*text* with the *new* section inserted above the newest version's section."""
    m = _VERSION_HEADING_RE.search(_masked(text))
    if not m:
        return text.rstrip("\n") + "\n\n" + new
    return text[: m.start()] + new + "\n" + text[m.start() :]


def titles_from_log(log: str) -> list[str]:
    """PR titles from ``git log --first-parent --format=LOG_FORMAT`` output.

    A merge commit's subject is "Merge pull request #N from ..." and the PR title
    is the first line of its body; any other commit (or a merge with no body)
    contributes its subject.
    """
    titles = []
    for entry in filter(None, (e.strip() for e in log.split("\x1e"))):
        subject, _, body = entry.partition("\x1f")
        first = body.strip().splitlines()[0] if body.strip() else ""
        titles.append(first if subject.startswith("Merge pull request") and first else subject)
    return titles
