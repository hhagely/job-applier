#!/usr/bin/env python3
"""Cut a release (Phase 7): bump the version on a PR branch, then tag main.

``main`` is protected (a repository ruleset requires every change to land through a
pull request), so a release is TWO phases instead of one direct push:

    make release BUMP=minor           # phase 1: bump on release/v0.2.0 + open a PR
    # ... review + merge that PR on GitHub ...
    make release-tag VERSION=0.2.0    # phase 2: tag the merged commit + push the tag

Phase 1 takes ``BUMP=major|minor|patch`` (derived from the current version) or an
explicit ``VERSION=X.Y.Z``; phase 2 always names the version it expects to find on
``main``, since that is the check that the right commit gets tagged.

Pushing the ``v*`` tag is what triggers ``.github/workflows/release.yml`` (per-OS
build -> data-isolation guard -> draft GitHub Release). The tag is pushed from your
machine, so the workflow fires as designed; the version bump reaches ``main`` the
only way the ruleset allows (a PR), not via a rejected ``git push origin main``.

Add ``DRY_RUN=1`` (``--dry-run``) to either phase to run every read-only check and
print the plan without branching, committing, pushing, tagging, or opening anything.

phase 1 (prepare):
  1. validate the version + a clean working tree,
  2. branch ``release/vX.Y.Z`` off the latest ``origin/main``,
  3. rewrite __version__ (src/job_applier/__init__.py) + version (pyproject.toml) +
     uv.lock (the job-applier self-package) + stamp desktop/package.json, add a
     ``## vX.Y.Z`` section to CHANGELOG.md (unless one is already there) seeded with
     a TODO and the merged PR titles as raw material, and commit "Release vX.Y.Z",
  4. push the branch and open a PR into ``main``. Before merging it, replace the
     TODO with the user-facing notes (see the comment at the top of CHANGELOG.md).

phase 2 (tag):
  1. fetch origin and verify ``origin/main`` is now at vX.Y.Z (i.e. the PR merged),
  2. verify the tag does not exist yet,
  3. verify CHANGELOG.md on ``origin/main`` has finished notes for vX.Y.Z,
  4. tag ``origin/main``'s commit ``vX.Y.Z`` and push the tag.

``release.py notes X.Y.Z`` prints that version's CHANGELOG.md section; release.yml
uses it as the release body, which is what the in-app update popover shows under
"What's new". After CI finishes, publish the resulting DRAFT release from the
Releases page.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

# Reuse the single-source-of-truth stamp logic.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import stamp_version  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[2]
_INIT_REL = "src/job_applier/__init__.py"
_INIT = _REPO_ROOT / _INIT_REL
_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_UV_LOCK = _REPO_ROOT / "uv.lock"
_CHANGELOG_REL = "CHANGELOG.md"
_CHANGELOG = _REPO_ROOT / _CHANGELOG_REL
_DEFAULT_BRANCH = "main"

# X.Y.Z with an optional pre-release suffix (e.g. 0.2.0-rc1).
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?$")
_VERSION_ASSIGN_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)
_PLAIN_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_BUMP_KINDS = ("major", "minor", "patch")

# The line `prepare` seeds a new CHANGELOG.md section with; `tag` refuses to release
# while it's still there.
NOTES_TODO = "TODO: replace with the user-facing notes for this release."
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_VERSION_HEADING_RE = re.compile(r"^## v?\d", re.MULTILINE)
_BULLET_RE = re.compile(r"^\s*[-*] \S", re.MULTILINE)


def _die(msg: str) -> "None":
    print(f"error: {msg}", file=sys.stderr)
    raise SystemExit(1)


def _git(*args: str, capture: bool = False) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=_REPO_ROOT,
        text=True,
        capture_output=capture,
        check=True,
    )
    return (result.stdout or "").strip() if capture else ""


def _gh(*args: str, capture: bool = False) -> str:
    result = subprocess.run(
        ["gh", *args],
        cwd=_REPO_ROOT,
        text=True,
        capture_output=capture,
        check=True,
    )
    return (result.stdout or "").strip() if capture else ""


def _ref_exists(ref: str) -> bool:
    """True if a local ref (branch/tag/commit) resolves."""
    return (
        subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", ref],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
        ).returncode
        == 0
    )


def _remote_has(kind: str, name: str) -> bool:
    """True if origin has a matching branch (kind='--heads') or tag ('--tags')."""
    return bool(_git("ls-remote", kind, "origin", name, capture=True))


def _version_at(ref: str) -> str:
    """Parse __version__ from __init__.py as it exists at *ref* (e.g. origin/main)."""
    m = _VERSION_ASSIGN_RE.search(_git("show", f"{ref}:{_INIT_REL}", capture=True))
    if not m:
        _die(f"could not find __version__ at {ref}")
    return m.group(1)


def _repo_slug() -> str | None:
    """owner/repo parsed from origin's URL (ssh or https), or None."""
    url = _git("remote", "get-url", "origin", capture=True)
    m = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", url)
    return m.group(1) if m else None


def _replace_once(path: Path, pattern: str, repl: str, what: str) -> None:
    text = path.read_text(encoding="utf-8")
    new_text, count = re.subn(pattern, repl, text, count=1, flags=re.MULTILINE)
    if count == 0:
        _die(f"could not find {what} in {path}")
    path.write_text(new_text, encoding="utf-8")


def _bumped(current: str, kind: str) -> str:
    """Apply a major/minor/patch bump to *current*.

    Deliberately refuses a pre-release current version (0.2.0-rc1): whether the next
    patch is 0.2.0 (promote the rc) or 0.2.1 is a judgement call, so make the caller
    say it with VERSION= instead of guessing wrong.
    """
    m = _PLAIN_VERSION_RE.match(current)
    if not m:
        _die(f"current version '{current}' is not a plain X.Y.Z; pass VERSION=X.Y.Z instead")
    major, minor, patch = (int(g) for g in m.groups())
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def _masked(text: str) -> str:
    """*text* with HTML comments blanked out, offsets unchanged.

    Headings are searched in this, so a ``## vX.Y.Z`` written inside a comment
    (the guidance at the top of CHANGELOG.md, say) is never taken for a section.
    """
    return _HTML_COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)


def changelog_section(text: str, version: str) -> str | None:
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


def notes_problem(text: str, version: str) -> str | None:
    """Why CHANGELOG.md *text* isn't ready to release *version*, or None if it is."""
    section = changelog_section(text, version)
    if section is None:
        return f"{_CHANGELOG_REL} has no '## v{version}' section"
    if NOTES_TODO in section:
        return f"{_CHANGELOG_REL}'s v{version} section still has its TODO line"
    if not _BULLET_RE.search(section):
        return f"{_CHANGELOG_REL}'s v{version} section has no bullet points"
    return None


def scaffold_section(version: str, titles: list[str]) -> str:
    """A new CHANGELOG.md section: the TODO line plus *titles* as hidden raw material."""
    raw = "\n".join(f"  - {t}" for t in titles) or "  (none found)"
    return (
        f"## v{version}\n\n"
        f"- {NOTES_TODO}\n\n"
        "<!-- Merged since the last release (raw material, not the notes):\n"
        f"{raw}\n-->\n"
    )


def with_section(text: str, section: str) -> str:
    """*text* with *section* inserted above the newest version's section."""
    m = _VERSION_HEADING_RE.search(_masked(text))
    if not m:
        return text.rstrip("\n") + "\n\n" + section
    return text[: m.start()] + section + "\n" + text[m.start() :]


def _merged_titles(ref: str) -> list[str]:
    """PR titles merged into *ref* since the last tag (empty if none can be found)."""
    try:
        last = _git("describe", "--tags", "--abbrev=0", ref, capture=True)
    except subprocess.CalledProcessError:
        return []
    log = _git("log", "--first-parent", "--format=%s%x1f%b%x1e", f"{last}..{ref}", capture=True)
    titles = []
    for entry in filter(None, (e.strip() for e in log.split("\x1e"))):
        subject, _, body = entry.partition("\x1f")
        # A merge commit's subject is "Merge pull request #N from ..."; the PR title
        # is the first line of its body.
        first = body.strip().splitlines()[0] if body.strip() else ""
        titles.append(first if subject.startswith("Merge pull request") and first else subject)
    return titles


def _take_bump(args: list[str]) -> str | None:
    """Pop a ``--bump KIND`` pair out of *args* (mutating it); None if absent."""
    if "--bump" not in args:
        return None
    i = args.index("--bump")
    kind = (args[i + 1] if i + 1 < len(args) else "").lower()
    del args[i : i + 2]
    if kind not in _BUMP_KINDS:
        _die(f"--bump needs one of {'|'.join(_BUMP_KINDS)} (got '{kind or 'nothing'}')")
    return kind


def _parse(
    argv: list[str], subcmd: str, *, allow_bump: bool = False
) -> tuple[str | None, str | None, bool]:
    """Resolve argv to (version, bump_kind, dry_run) -- exactly one of the first two.

    ``prepare`` also accepts ``--bump major|minor|patch``; resolving that to a number
    is the caller's job, because it needs origin/main first. ``tag`` always takes the
    literal version, because naming it is how phase 2 verifies it is tagging the
    commit it thinks it is.
    """
    dry_run = "--dry-run" in argv
    args = [a for a in argv if a != "--dry-run"]
    kind = _take_bump(args) if allow_bump else None

    if kind and args:
        _die(f"pass either a version or --bump {'|'.join(_BUMP_KINDS)}, not both")
    if kind:
        return None, kind, dry_run
    if len(args) != 1:
        bump = f" | --bump {'|'.join(_BUMP_KINDS)}" if allow_bump else ""
        _die(f"usage: release.py {subcmd} X.Y.Z{bump} [--dry-run]")
    version = args[0].lstrip("vV")
    if not _VERSION_RE.match(version):
        _die(f"'{version}' is not a valid version (expected X.Y.Z[-suffix])")
    return version, None, dry_run


def prepare(argv: list[str]) -> int:
    """Phase 1: bump the version on a release/ branch and open a PR into main."""
    arg_version, kind, dry_run = _parse(argv, "prepare", allow_bump=True)

    # --- preconditions (all read-only) --------------------------------------
    if _git("status", "--porcelain", capture=True):
        _die("working tree is not clean; commit or stash first, then re-run")

    # The release branches off origin/main, so origin/main's version -- not the local
    # checkout's, which may be behind -- is what a --bump counts from. Fetching here
    # (rather than after the dry-run exit) is what makes the printed plan trustworthy.
    _git("fetch", "origin", _DEFAULT_BRANCH)
    current = _version_at(f"origin/{_DEFAULT_BRANCH}")
    version = _bumped(current, kind) if kind else arg_version
    tag = f"v{version}"
    branch = f"release/{tag}"

    if version == current:
        _die(f"origin/{_DEFAULT_BRANCH} is already at {version}; bump to a new version")
    if _remote_has("--tags", tag):
        _die(f"tag {tag} already exists on origin (already released?)")
    if _remote_has("--heads", branch) or _ref_exists(f"refs/heads/{branch}"):
        _die(f"branch {branch} already exists; delete it or pick a new version")

    if dry_run:
        print(f"[dry-run] would prepare release {tag} (origin/{_DEFAULT_BRANCH} is at {current}). Would:")
        print(f"  1. branch {branch} off origin/{_DEFAULT_BRANCH}")
        print(f"  2. bump to {version} in __init__.py, pyproject.toml, uv.lock, desktop/package.json")
        print(f"     and add a v{version} section to {_CHANGELOG_REL} if it has none")
        print(f"  3. commit 'Release {tag}', push {branch}, open a PR into {_DEFAULT_BRANCH}")
        print(f"then, after the PR merges: make release-tag VERSION={version}")
        print("nothing was committed, pushed, or tagged.")
        return 0

    # --- branch off the latest origin/main + bump ---------------------------
    # Echo the resolved version first: with BUMP= the caller never typed it, so this
    # is their only chance to see it before anything is branched or pushed.
    print(f"preparing {tag} (origin/{_DEFAULT_BRANCH} is at {current})")
    start = _git("rev-parse", "--abbrev-ref", "HEAD", capture=True)
    _git("checkout", "-b", branch, f"origin/{_DEFAULT_BRANCH}")

    # Once we've switched branches, any failure must restore the caller's branch
    # instead of stranding them on the half-built release/ branch.
    try:
        _replace_once(
            _INIT,
            r'^__version__\s*=\s*["\'][^"\']+["\']',
            f'__version__ = "{version}"',
            "__version__",
        )
        _replace_once(
            _PYPROJECT,
            r'^version\s*=\s*"[^"]*"',
            f'version = "{version}"',
            "version",
        )
        # Keep uv.lock in lockstep: job-applier is an editable/self package inside
        # its own lockfile, so a bump that skips uv.lock leaves the manifest and the
        # lock inconsistent -- and the next `uv run` (e.g. this very script) would
        # auto-sync + rewrite uv.lock, dirtying the tree and failing the clean check.
        _replace_once(
            _UV_LOCK,
            r'^name = "job-applier"\nversion = "[^"]*"',
            f'name = "job-applier"\nversion = "{version}"',
            'job-applier version in uv.lock',
        )
        stamp_version.stamp()  # desktop/package.json
        changelog = _CHANGELOG.read_text(encoding="utf-8") if _CHANGELOG.exists() else ""
        needs_notes = changelog_section(changelog, version) is None
        if needs_notes:
            section = scaffold_section(version, _merged_titles("HEAD"))
            _CHANGELOG.write_text(with_section(changelog, section), encoding="utf-8")
        _git("add", _INIT_REL, "pyproject.toml", "uv.lock", "desktop/package.json", _CHANGELOG_REL)
        _git("commit", "-m", f"Release {tag}")
        _git("push", "-u", "origin", branch)
        print(f"pushed {branch} with the {version} bump")

        # --- open the PR (best-effort: the branch is already safe on origin) -----
        body = (
            f"Version bump to **{version}** "
            "(`__init__.py`, `pyproject.toml`, `uv.lock`, `desktop/package.json`).\n\n"
            f"Before merging, write the v{version} notes in `{_CHANGELOG_REL}`: only what "
            "a user of the app would notice (new features, fixed bugs, changed behavior), "
            "in plain words. They become the release text and the update popover's "
            "\"What's new\". Leave out refactors, tests, CI and docs.\n\n"
            f"After this merges, tag the release: `make release-tag VERSION={version}`."
        )
        try:
            url = _gh(
                "pr", "create",
                "--base", _DEFAULT_BRANCH,
                "--head", branch,
                "--title", f"Release {tag}",
                "--body", body,
                capture=True,
            )
            print(f"opened PR: {url}")
        except (FileNotFoundError, subprocess.CalledProcessError) as exc:
            slug = _repo_slug()
            where = (
                f"https://github.com/{slug}/compare/{_DEFAULT_BRANCH}...{branch}?expand=1"
                if slug
                else f"a PR from {branch} into {_DEFAULT_BRANCH}"
            )
            print(f"warning: could not open the PR automatically ({exc}); open it manually:\n  {where}")
    except BaseException:
        # Best-effort: don't leave the user on the release branch. The error
        # (and its one-line reason via __main__) still surfaces after this.
        subprocess.run(
            ["git", "checkout", start], cwd=_REPO_ROOT, capture_output=True, text=True
        )
        raise

    _git("checkout", start)  # the bump is safe on the pushed branch; return to where we were
    if needs_notes:
        print(f"\nwrite the user-facing notes in {_CHANGELOG_REL} on {branch} before merging.")
    print(
        f"\nprepared {tag}. Merge the PR, then run:\n"
        f"  make release-tag VERSION={version}"
    )
    return 0


def tag_release(argv: list[str]) -> int:
    """Phase 2: verify the bump merged into main, then tag it and push the tag."""
    version, _kind, dry_run = _parse(argv, "tag")
    tag = f"v{version}"

    _git("fetch", "origin", _DEFAULT_BRANCH, "--tags")
    if _remote_has("--tags", tag):
        _die(f"tag {tag} already exists on origin (already released?)")
    if _ref_exists(f"refs/tags/{tag}"):
        _die(f"local tag {tag} already exists; remove it with: git tag -d {tag}")

    main_version = _version_at(f"origin/{_DEFAULT_BRANCH}")
    if main_version != version:
        _die(
            f"origin/{_DEFAULT_BRANCH} is at version {main_version}, not {version}; "
            f"merge the release PR first (make release VERSION={version})"
        )
    try:
        changelog = _git("show", f"origin/{_DEFAULT_BRANCH}:{_CHANGELOG_REL}", capture=True)
    except subprocess.CalledProcessError:
        changelog = ""
    problem = notes_problem(changelog, version)
    if problem:
        _die(f"{problem} on origin/{_DEFAULT_BRANCH}; write the user-facing notes, merge, then re-run")
    sha = _git("rev-parse", f"origin/{_DEFAULT_BRANCH}", capture=True)

    if dry_run:
        print(f"[dry-run] origin/{_DEFAULT_BRANCH} is at {version} ({sha[:9]}). Would:")
        print(f"  tag {sha[:9]} as {tag} and push it to origin (triggers release.yml)")
        print("nothing was changed.")
        return 0

    _git("tag", tag, sha)
    _git("push", "origin", tag)
    slug = _repo_slug()
    releases = f"https://github.com/{slug}/releases" if slug else "the Releases page"
    print(
        f"pushed {tag}. The release workflow is now building.\n"
        f"When it finishes, publish the DRAFT release at:\n  {releases}"
    )
    return 0


def print_notes(argv: list[str]) -> int:
    """Print CHANGELOG.md's section for a version: the release body release.yml uses."""
    if len(argv) != 1:
        _die("usage: release.py notes X.Y.Z")
    version = argv[0].lstrip("vV")
    text = _CHANGELOG.read_text(encoding="utf-8") if _CHANGELOG.exists() else ""
    problem = notes_problem(text, version)
    if problem:
        _die(problem)
    # release.yml redirects this to a file on every OS. Windows would write it in
    # the locale code page (or fail on a character it lacks), and gh reads UTF-8.
    sys.stdout.reconfigure(encoding="utf-8")
    print(changelog_section(text, version))
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] in {"-h", "--help"}:
        _die("usage: release.py {prepare X.Y.Z|--bump KIND | tag X.Y.Z | notes X.Y.Z} [--dry-run]")
    sub, rest = argv[1], argv[2:]
    if sub == "prepare":
        return prepare(rest)
    if sub == "tag":
        return tag_release(rest)
    if sub == "notes":
        return print_notes(rest)
    _die(f"unknown subcommand '{sub}' (expected 'prepare', 'tag' or 'notes')")
    return 2  # unreachable; _die raises


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except subprocess.CalledProcessError as exc:
        # A git/gh command failed; show a one-line reason, not a Python traceback.
        _die(f"command failed (exit {exc.returncode}): {' '.join(map(str, exc.cmd))}")
