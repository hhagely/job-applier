"""CHANGELOG.md is the release text (and the update popover's "What's new"), so
release.py must pull the right section out and refuse an unfinished one."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPTS = _ROOT / "desktop" / "scripts"


def _load_release():
    sys.path.insert(0, str(_SCRIPTS))
    try:
        spec = importlib.util.spec_from_file_location("release_script", _SCRIPTS / "release.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(_SCRIPTS))


release = _load_release()

_CHANGELOG = """# Changelog

<!-- guidance, not part of any section
## v9.9.9 -->

## v0.9.0

### New
- Thing one
<!-- hidden raw material -->

## v0.8.0-rc1

- rc note

## v0.8.0

- Older thing
"""


def test_section_is_the_versions_body_without_comments():
    assert release.changelog_section(_CHANGELOG, "0.9.0") == "### New\n- Thing one"
    assert release.changelog_section(_CHANGELOG, "0.8.0") == "- Older thing"
    assert release.changelog_section(_CHANGELOG, "0.8.0-rc1") == "- rc note"
    assert release.changelog_section(_CHANGELOG, "0.7.0") is None
    # A heading inside a comment is guidance, not a section.
    assert release.changelog_section(_CHANGELOG, "9.9.9") is None


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("# Changelog\n", "no '## v1.0.0' section"),
        ("## v1.0.0\n\n- " + release.NOTES_TODO + "\n", "TODO"),
        ("## v1.0.0\n\nJust prose.\n<!-- - hidden bullet -->\n", "no bullet points"),
    ],
)
def test_unfinished_notes_are_refused(text, reason):
    assert reason in release.notes_problem(text, "1.0.0")


def test_scaffold_goes_above_the_newest_section_and_is_unfinished():
    scaffold = release.scaffold_section("1.0.0", ["Refactor things", "Add a feature"])
    text = release.with_section(_CHANGELOG, scaffold)
    assert text.index("-->") < text.index("## v1.0.0") < text.index("## v0.9.0")
    assert release.changelog_section(text, "0.9.0") == "### New\n- Thing one"
    assert "TODO" in release.notes_problem(text, "1.0.0")
    # The PR titles are raw material inside a comment, never the release text.
    assert "Refactor things" not in release.changelog_section(text, "1.0.0")


def test_repo_changelog_has_finished_notes_for_the_current_version():
    from job_applier import __version__

    text = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert release.notes_problem(text, __version__) is None


def test_notes_are_printed_as_utf8_whatever_the_locale(tmp_path):
    import subprocess

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("## v1.0.0\n\n- Arrows → and “quotes”\n", encoding="utf-8")
    script = (
        "import sys, runpy; sys.argv = ['release.py', 'notes', '1.0.0'];"
        f"sys.path.insert(0, {str(_SCRIPTS)!r});"
        "import release, pathlib;"
        f"release._CHANGELOG = pathlib.Path({str(changelog)!r});"
        "raise SystemExit(release.main(sys.argv))"
    )
    out = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        env={"PYTHONIOENCODING": "cp1252", "PATH": ""},
        check=True,
    ).stdout
    assert out.decode("utf-8").strip() == "- Arrows → and “quotes”"


@pytest.mark.parametrize("text", ["", "# Changelog\n\n<!-- guidance\n## v0.1.0 -->\n"])
def test_scaffold_is_appended_when_there_is_no_section_yet(text):
    result = release.with_section(text, release.scaffold_section("1.0.0", []))
    assert result.rstrip().endswith("-->")
    assert "TODO" in release.notes_problem(result, "1.0.0")
