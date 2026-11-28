# PyInstaller spec for the job-applier backend sidecar (Phase 6).
#
# The hazard is dynamic imports: source adapters are imported by name in
# sources/__init__.py, so static analysis misses them. collect_submodules pulls
# the whole job_applier package (every adapter) plus uvicorn's dynamic workers.
# The ai/prompts/*.md templates are read via importlib.resources, so they ship
# as data. Playwright is excluded — the packaged app prints via Electron.
#
# Build:  uv run pyinstaller desktop/sidecar/job-applier-backend.spec
# Output: dist/job-applier-backend/  (onedir)

import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hiddenimports = (
    collect_submodules("job_applier")
    + collect_submodules("uvicorn")
    + [
        "anyio",
        "sqlalchemy.dialects.sqlite",
    ]
)

datas = collect_data_files("job_applier", includes=["ai/prompts/*.md"])

# SPECPATH is the directory containing this spec, so `make sidecar` works from the
# repo root regardless of the current working directory.
import os  # noqa: E402

a = Analysis(
    [os.path.join(SPECPATH, "entry.py")],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["playwright", "tkinter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="job-applier-backend",
    # Windowed (no-console) subsystem: the sidecar is spawned by Electron, a
    # windowless GUI process. A console=True exe would make Windows allocate a
    # stray empty command-prompt window alongside the app for the child's stdout.
    # It talks over HTTP and never needs a TTY, so build it headless.
    # macOS is the exception: console=False there means a windowed .app (argv
    # emulation, Apple-event handling), which a plain child process isn't. Linux
    # ignores the flag.
    console=sys.platform == "darwin",
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="job-applier-backend",
)
