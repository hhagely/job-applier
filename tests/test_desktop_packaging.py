"""The Electron shell's own modules must be listed in electron-builder.yml
``files:`` (or the packaged app fails at ``require``, which no dev run shows) and
in package.json ``electronmon.patterns`` (or hot restart silently ignores them)."""

from __future__ import annotations

import json
import re
from pathlib import Path

_DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
_LOCAL_REQUIRE = re.compile(r"""require\(\s*['"]\./([\w-]+)(?:\.js)?['"]\s*\)""")


def _shell_modules() -> set[str]:
    """Every local module reachable by ``require`` from main.js and preload.js."""
    seen: set[str] = set()
    pending = ["main.js", "preload.js"]
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        source = (_DESKTOP / name).read_text(encoding="utf-8")
        pending.extend(f"{dep}.js" for dep in _LOCAL_REQUIRE.findall(source))
    return seen


def _builder_files() -> set[str]:
    """The top-level ``files:`` list of electron-builder.yml."""
    text = (_DESKTOP / "electron-builder.yml").read_text(encoding="utf-8")
    block = re.search(r"^files:\n((?:[ \t]+-[^\n]*\n)+)", text, re.MULTILINE)
    assert block, "electron-builder.yml has no top-level files: list"
    return {line.strip()[1:].strip() for line in block.group(1).splitlines()}


def test_walks_past_main_js():
    modules = _shell_modules()
    assert {"backend.js", "backend-log.js", "util.js"} <= modules


def test_every_shell_module_is_packaged():
    assert _shell_modules() - _builder_files() == set()


def test_every_shell_module_restarts_electronmon():
    package = json.loads((_DESKTOP / "package.json").read_text(encoding="utf-8"))
    assert _shell_modules() - set(package["electronmon"]["patterns"]) == set()


def test_loopback_urls_and_dev_paths_are_defined_once():
    """The web server's ORIGIN must match the URL the window loads (SvelteKit's
    CSRF check), and the backend and web server must agree on dev vs packaged, so
    each value comes from one module: the loopback host from util.js, isDev and
    repoRoot from paths.js, which is also the only one to read app.isPackaged."""
    owners = {
        re.compile(r"127\.0\.0\.1"): "util.js",
        re.compile(r"\b(?:const|let|var)\s+(?:isDev|repoRoot)\b"): "paths.js",
        re.compile(r"\bisPackaged\b"): "paths.js",
    }
    for pattern, owner in owners.items():
        # The owner must still hold it, or a rename would leave this checking nothing.
        assert pattern.search(
            (_DESKTOP / owner).read_text(encoding="utf-8")
        ), f"{pattern.pattern} missing from {owner}"
        offenders = {
            name
            for name in _shell_modules()
            if name != owner
            and pattern.search((_DESKTOP / name).read_text(encoding="utf-8"))
        }
        assert offenders == set(), f"{pattern.pattern} outside {owner}: {offenders}"
