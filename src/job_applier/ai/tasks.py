"""Background task execution + a tiny in-process pub/sub, kept minimal and
dependency-free.

Execution: one stdlib ``ThreadPoolExecutor`` with ``max_workers=1`` per *lane*.
A single worker within a lane gives a serialized queue for free — starting a
second batch while one runs queues it instead of racing.

There are two lanes, because the reason to serialize only applies to one of them.
AI tasks (scoring, drafting, suggest-roles) share a worker on purpose: concurrent CLI spawns race
the same provider login and burn the same subscription window. Network-lane tasks
(``ingest``, ``refresh_companies``, and the CPU/DB-bound ``match``) never shell out
to a provider, so they have no such constraint, and putting them in
the AI lane meant a multi-minute scrape blocked the user from scoring or drafting
anything until it finished. They now get their own worker, so the two kinds of
work overlap.

Executors are created lazily per lane and ``shutdown()`` (wired to app teardown so
Electron closing cancels in-flight work) drops them all so the next ``start_task``
recreates what it needs — which also keeps the module singleton reusable across
the test suite's many app-lifespan cycles.

Progress: an in-memory registry plus a subscriber list. Workers ``publish`` a
snapshot on start, on every progress step, and on the terminal transition; the SSE
endpoint ``subscribe``s a callback and forwards each snapshot to a connected
client (push, not poll). Single-user, single-process, and the queue is
re-derivable from the pending-match selection, so a module-level dict needs no
durability. Each worker opens its OWN DB Session (never shares a handle across
threads).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Literal, Optional
from uuid import uuid4

log = logging.getLogger(__name__)

TaskStatus = Literal["running", "done", "error"]

# A serialized JSON-safe view of a TaskState, as pushed to subscribers.
TaskSnapshot = dict

# The task kinds, named once. The frontend's progress labels (KIND_LABELS in
# web/src/lib/taskStream.svelte.ts) key on these strings; a test keeps them in step.
INGEST = "ingest"
REFRESH_COMPANIES = "refresh_companies"
MATCH = "match"
SCORE_PENDING = "score_pending"
DRAFT = "draft"
DRAFT_BATCH = "draft_batch"
SUGGEST_ROLES = "suggest_roles"
ANSWER = "answer"
TASK_KINDS = frozenset(
    {INGEST, REFRESH_COMPANIES, MATCH, SCORE_PENDING, DRAFT, DRAFT_BATCH, SUGGEST_ROLES, ANSWER}
)

# Task kinds that only touch the network + DB, never an AI CLI. These get their
# own worker so a long scrape doesn't hold up scoring/drafting; everything else
# shares the AI lane, where serializing is the point (see the module docstring).
# ``match`` is DB-only; it rides this lane so it queues behind a scrape's writes.
NET_KINDS = frozenset({INGEST, REFRESH_COMPANIES, MATCH})
AI_LANE = "ai"
NET_LANE = "net"

# lane name -> its single-worker executor, created on demand.
_executors: "dict[str, ThreadPoolExecutor]" = {}
_tasks: "dict[str, TaskState]" = {}
# Subscribers are callbacks the SSE endpoint registers; each forwards a snapshot
# to one connected client. Guarded by ``_lock`` alongside ``_tasks``/``_executors``.
_subscribers: "set[Callable[[TaskSnapshot], None]]" = set()
_lock = threading.Lock()
# Set while an ``exclusive()`` section runs (a backup restore swapping the DB):
# ``start_task`` refuses new work until it clears. Guarded by ``_lock``.
_blocked_by: Optional[str] = None


class TasksBlocked(RuntimeError):
    """``start_task`` was called while an ``exclusive()`` section holds the
    runner. The API maps it to a 409."""


class TasksBusy(RuntimeError):
    """``exclusive()`` was entered while a task is running (or queued)."""

    def __init__(self, kind: str) -> None:
        super().__init__(f"a {kind} task is running")
        self.kind = kind


def lane_for(kind: str) -> str:
    """Which lane a task ``kind`` runs in."""
    return NET_LANE if kind in NET_KINDS else AI_LANE


def _get_executor(lane: str) -> ThreadPoolExecutor:
    """Return ``lane``'s single-worker executor, creating it on first use (and
    after a prior ``shutdown()``)."""
    with _lock:
        executor = _executors.get(lane)
        if executor is None:
            executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix=f"job-applier-{lane}"
            )
            _executors[lane] = executor
        return executor


@dataclass
class TaskState:
    id: str
    kind: str
    total: int
    done: int = 0
    errors: list[str] = field(default_factory=list)
    results: list[str] = field(default_factory=list)
    status: TaskStatus = "running"
    # Optional discriminator within a kind — e.g. the job id for a per-job draft —
    # so a client can track "this job's draft" rather than "any draft".
    ref: Optional[str] = None
    # The profile the task works for. The worker pins it (see ``_run``), so a run
    # keeps reading and writing that profile's rows even if the user switches
    # profiles mid-run.
    profile_id: Optional[int] = None

    def publish(self) -> None:
        """Fan this task's current state out to every subscriber. Workers call
        this from the worker thread after mutating progress; a convenience alias
        for the module-level :func:`publish`."""
        publish(self)


def snapshot(state: TaskState) -> TaskSnapshot:
    """A JSON-safe copy of ``state`` (lists copied so a subscriber can't observe
    a later in-place mutation mid-serialization)."""
    return {
        "id": state.id,
        "kind": state.kind,
        "total": state.total,
        "done": state.done,
        "status": state.status,
        "errors": list(state.errors),
        "results": list(state.results),
        "ref": state.ref,
    }


def subscribe(callback: "Callable[[TaskSnapshot], None]") -> None:
    """Register ``callback`` to receive every future published snapshot. The SSE
    handler passes a thread-safe forwarder here; pair with :func:`unsubscribe`."""
    with _lock:
        _subscribers.add(callback)


def unsubscribe(callback: "Callable[[TaskSnapshot], None]") -> None:
    with _lock:
        _subscribers.discard(callback)


def publish(state: TaskState) -> None:
    """Snapshot ``state`` and hand it to each subscriber. Called from the worker
    thread, so subscribers MUST be non-blocking and thread-safe (the SSE
    forwarder just schedules a put on the request's event loop). A raising
    subscriber is swallowed so one dead client can't break the worker."""
    event = snapshot(state)
    with _lock:
        callbacks = list(_subscribers)
    for cb in callbacks:
        try:
            cb(event)
        except Exception:  # noqa: BLE001 - a dead subscriber can't break the worker
            log.debug("task subscriber raised; dropping this event for it", exc_info=True)


def start_task(
    kind: str,
    total: int,
    fn: Callable[[TaskState], None],
    *,
    ref: Optional[str] = None,
    profile_id: Optional[int] = None,
) -> str:
    """Register a task and submit it. ``fn`` receives the ``TaskState`` to update
    as it makes progress and runs on the (single) worker thread. ``ref`` is an
    optional per-kind discriminator (e.g. a job id) echoed to subscribers.
    ``profile_id`` pins the worker to a profile (callers pass the request's).

    Raises:
        TasksBlocked: an ``exclusive()`` section (a restore) is in progress.
    """
    tid = uuid4().hex
    state = TaskState(id=tid, kind=kind, total=total, ref=ref, profile_id=profile_id)
    with _lock:
        if _blocked_by is not None:
            raise TasksBlocked(f"Wait for the {_blocked_by} to finish, then try again.")
        _tasks[tid] = state
    # Announce the task immediately so an already-connected client sees it appear
    # before the first progress step.
    publish(state)
    _get_executor(lane_for(kind)).submit(_run, state, fn)
    return tid


def _run(state: TaskState, fn: Callable[[TaskState], None]) -> None:
    token = None
    if state.profile_id is not None:
        # Imported here so this module stays free of DB imports; setting the
        # ContextVar touches no database.
        from job_applier.models.scoping import current_profile_id

        token = current_profile_id.set(state.profile_id)
    try:
        fn(state)
        state.status = "done"
    except Exception as exc:  # noqa: BLE001 - surface fatal task errors to the UI
        state.status = "error"
        state.errors.append(str(exc))
    finally:
        # Always emit the terminal snapshot so subscribers stop waiting.
        publish(state)
        if token is not None:
            from job_applier.models.scoping import current_profile_id

            current_profile_id.reset(token)


@contextmanager
def exclusive(reason: str) -> Iterator[None]:
    """Hold the runner for work that must not overlap any task, e.g. a restore
    replacing the database under every worker's feet. Checks and blocks in one
    step under ``_lock``, so no task can slip in between the check and the work.
    A queued task already counts: its state is ``running`` from ``start_task``.

    Raises:
        TasksBusy: a task is running or queued (``.kind`` names it).
        TasksBlocked: another exclusive section already holds the runner.
    """
    global _blocked_by
    with _lock:
        if _blocked_by is not None:
            raise TasksBlocked(f"Wait for the {_blocked_by} to finish, then try again.")
        for state in _tasks.values():
            if state.status == "running":
                raise TasksBusy(state.kind)
        _blocked_by = reason
    try:
        yield
    finally:
        with _lock:
            _blocked_by = None


def get_task(tid: str) -> "TaskState | None":
    return _tasks.get(tid)


def active_task(
    kind: str, profile_id: Optional[int] = None, *, ref: Optional[str] = None
) -> "TaskState | None":
    """The running (or queued) task of ``kind``, if one is in flight. Used to
    dedupe starts — e.g. score-pending returns the live run instead of queueing a
    duplicate. With ``profile_id``, only that profile's run counts: one person's
    scoring run is not a duplicate of another's. With ``ref``, only a run for that
    entity (e.g. one job's answer) counts."""
    with _lock:
        for state in _tasks.values():
            if (
                state.kind == kind
                and state.status == "running"
                and (profile_id is None or state.profile_id == profile_id)
                and (ref is None or state.ref == ref)
            ):
                return state
    return None


def busy_for_profile(profile_id: int, *, ignore: tuple[str, ...] = ()) -> "TaskState | None":
    """A running task pinned to ``profile_id`` (any kind not in ``ignore``), if
    any. Deleting a profile refuses while one is in flight: the worker would
    write rows and draft folders for an id that no longer exists."""
    with _lock:
        for state in _tasks.values():
            if (
                state.profile_id == profile_id
                and state.status == "running"
                and state.kind not in ignore
            ):
                return state
    return None


def active_snapshots() -> "list[TaskSnapshot]":
    """Snapshots of every currently-running task, for a client that just connected
    (or reconnected) to re-attach its progress UI."""
    with _lock:
        return [snapshot(s) for s in _tasks.values() if s.status == "running"]


def shutdown() -> None:
    """Cancel queued work and drop every lane's executor (idempotent). Wired to app
    teardown so Electron closing tears the workers down; the next ``start_task``
    lazily recreates the lane it needs, so this is safe to call between
    app-lifespan cycles."""
    with _lock:
        executors = list(_executors.values())
        _executors.clear()
    for executor in executors:
        executor.shutdown(wait=False, cancel_futures=True)
