"""PyInstaller entry point for the bundled backend sidecar.

Electron spawns the frozen binary with ``JOB_APPLIER_API_PORT`` and
``JOB_APPLIER_DATA_DIR`` set; this runs the FastAPI app in production mode (no
reload) on that port. In the packaged app Electron also names its log file in
``JOB_APPLIER_BACKEND_LOG``; if a windowed build starts with no stdout/stderr,
``_attach_log`` sends output there so a startup traceback still reaches it.
Kept deliberately tiny so PyInstaller's analysis starts from a clean, explicit
root.
"""

from __future__ import annotations

import os
import sys


def _attach_log() -> None:
    """Send output to the log file Electron names when there is no stdout.

    Electron hands the backend a log file as stdout/stderr. A windowed build
    can still start with ``sys.stdout``/``sys.stderr`` set to None, and then a
    startup traceback would be lost, so open the same file ourselves.
    """
    log_path = os.environ.get("JOB_APPLIER_BACKEND_LOG")
    if not log_path or (sys.stdout is not None and sys.stderr is not None):
        return
    try:
        log = open(log_path, "a", buffering=1, encoding="utf-8")  # noqa: SIM115
    except OSError:
        return
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log


def main() -> None:
    _attach_log()
    import uvicorn

    port = int(os.environ.get("JOB_APPLIER_API_PORT", "8000"))
    host = os.environ.get("JOB_APPLIER_API_HOST", "127.0.0.1")
    uvicorn.run("job_applier.api.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
