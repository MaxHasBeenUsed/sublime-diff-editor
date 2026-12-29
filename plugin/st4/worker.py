"""Background diff worker pool with per-session latest-wins slot semantics.

This module intentionally does NOT import ``sublime`` so Layer 3 concurrency
tests can import and stress-test ``DiffWorkerPool`` directly with a real
``ThreadPoolExecutor(max_workers=2)`` outside Sublime Text 4.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Set

from ..core.diff_engine.cancel import CancelledError, CancelToken
from ..core.diff_engine.types import DiffResult

MarshalFn = Callable[[Callable[[], None]], None]
ErrorFn = Callable[[str, int, BaseException], None]


@dataclass
class _QueuedJob:
    session_id: str
    generation: int
    cancel_token: CancelToken
    job: Callable[[CancelToken], DiffResult]
    on_complete: Callable[[int, DiffResult], None]


class DiffWorkerPool:
    """Shared daemon ThreadPoolExecutor(max_workers=2) with latest-wins slots."""

    def __init__(
        self,
        max_workers: int = 2,
        marshal_callback: Optional[MarshalFn] = None,
        on_error: Optional[ErrorFn] = None,
    ) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="sublime-diff-editor",
        )
        self._marshal_callback = marshal_callback
        self._on_error = on_error
        self._lock = threading.Lock()
        self._pending: Dict[str, _QueuedJob] = {}
        self._active: Dict[str, _QueuedJob] = {}
        self._active_sessions: Set[str] = set()
        self._shutdown = False

    @property
    def is_shutdown(self) -> bool:
        """Return True once ``shutdown()`` has been called."""
        with self._lock:
            return self._shutdown

    def pending_count(self) -> int:
        """Return number of queued latest-wins jobs waiting for a worker slot."""
        with self._lock:
            return len(self._pending)

    def active_count(self) -> int:
        """Return number of jobs currently executing on worker threads."""
        with self._lock:
            return len(self._active)

    def _deliver(self, callback: Callable[[], None]) -> None:
        if self._marshal_callback is not None:
            self._marshal_callback(callback)
        else:
            callback()

    def submit(
        self,
        session_id: str,
        generation: int,
        cancel_token: CancelToken,
        job: Callable[[CancelToken], DiffResult],
        on_complete: Callable[[int, DiffResult], None],
    ) -> None:
        """Submit a diff job using per-session latest-wins replacement semantics."""
        queued = _QueuedJob(
            session_id=session_id,
            generation=generation,
            cancel_token=cancel_token,
            job=job,
            on_complete=on_complete,
        )
        dispatch: Optional[_QueuedJob] = None
        with self._lock:
            if self._shutdown:
                cancel_token.cancel()
                return

            prev_pending = self._pending.get(session_id)
            if prev_pending is not None:
                prev_pending.cancel_token.cancel()

            prev_active = self._active.get(session_id)
            if prev_active is not None and prev_active.generation < generation:
                prev_active.cancel_token.cancel()

            if session_id in self._active_sessions:
                self._pending[session_id] = queued
            else:
                self._active_sessions.add(session_id)
                self._active[session_id] = queued
                dispatch = queued

        if dispatch is not None:
            self._dispatch_job(dispatch)

    def submit_task(
        self,
        task: Callable[[], Any],
        on_complete: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[BaseException], None]] = None,
    ) -> bool:
        """Submit an auxiliary background task (e.g. chunked binary comparison)."""
        with self._lock:
            if self._shutdown:
                return False

        def _runner() -> None:
            try:
                value = task()
            except BaseException as exc:
                if on_error is not None:
                    err_cb = on_error
                    err_exc = exc

                    def _deliver_task_err(
                        _cb: Callable[[BaseException], None] = err_cb,
                        _exc: BaseException = err_exc,
                    ) -> None:
                        _cb(_exc)

                    self._deliver(_deliver_task_err)
                return
            if on_complete is not None and not self.is_shutdown:
                done_cb = on_complete
                done_val = value

                def _deliver_task_ok(
                    _cb: Callable[[Any], None] = done_cb,
                    _val: Any = done_val,
                ) -> None:
                    _cb(_val)

                self._deliver(_deliver_task_ok)

        try:
            self._executor.submit(_runner)
        except RuntimeError:
            return False
        return True

    def _dispatch_job(self, entry: _QueuedJob) -> None:
        def _runner() -> None:
            current: Optional[_QueuedJob] = entry
            while current is not None:
                result: Optional[DiffResult] = None
                failed_exc: Optional[BaseException] = None
                try:
                    if not current.cancel_token.is_cancelled() and not self.is_shutdown:
                        result = current.job(current.cancel_token)
                except CancelledError:
                    result = None
                except BaseException as exc:
                    failed_exc = exc

                should_deliver = (
                    result is not None
                    and not result.cancelled
                    and not current.cancel_token.is_cancelled()
                    and not self.is_shutdown
                )

                finished = current
                next_job: Optional[_QueuedJob] = None
                with self._lock:
                    if self._active.get(finished.session_id) is finished:
                        self._active.pop(finished.session_id, None)
                    pending = self._pending.pop(finished.session_id, None)
                    if pending is not None and not self._shutdown:
                        if pending.cancel_token.is_cancelled():
                            self._active_sessions.discard(finished.session_id)
                        else:
                            self._active[finished.session_id] = pending
                            next_job = pending
                    else:
                        self._active_sessions.discard(finished.session_id)

                if should_deliver and result is not None:
                    cb = finished.on_complete
                    gen = finished.generation
                    res = result

                    def _deliver_ok(
                        _cb: Callable[[int, DiffResult], None] = cb,
                        _gen: int = gen,
                        _res: DiffResult = res,
                    ) -> None:
                        _cb(_gen, _res)

                    self._deliver(_deliver_ok)
                elif failed_exc is not None and self._on_error is not None:
                    err_cb = self._on_error
                    sid = finished.session_id
                    gen = finished.generation
                    exc_val = failed_exc

                    def _deliver_err(
                        _err_cb: ErrorFn = err_cb,
                        _sid: str = sid,
                        _gen: int = gen,
                        _exc: BaseException = exc_val,
                    ) -> None:
                        _err_cb(_sid, _gen, _exc)

                    self._deliver(_deliver_err)

                current = next_job

        try:
            self._executor.submit(_runner)
        except RuntimeError:
            with self._lock:
                if self._active.get(entry.session_id) is entry:
                    self._active.pop(entry.session_id, None)
                self._active_sessions.discard(entry.session_id)

    def cancel_session(self, session_id: str) -> None:
        """Cancel any pending and active jobs belonging to ``session_id``."""
        with self._lock:
            pending = self._pending.pop(session_id, None)
            if pending is not None:
                pending.cancel_token.cancel()
            active = self._active.get(session_id)
            if active is not None:
                active.cancel_token.cancel()

    def cancel_all(self) -> None:
        """Cancel all pending and active jobs across every session."""
        with self._lock:
            for pending in self._pending.values():
                pending.cancel_token.cancel()
            self._pending.clear()
            for active in self._active.values():
                active.cancel_token.cancel()

    def shutdown(self, wait: bool = False) -> None:
        """Cancel all jobs and shut down the underlying ThreadPoolExecutor."""
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            for pending in self._pending.values():
                pending.cancel_token.cancel()
            self._pending.clear()
            for active in self._active.values():
                active.cancel_token.cancel()
        self._executor.shutdown(wait=wait)


__all__ = ["DiffWorkerPool", "ErrorFn", "MarshalFn"]
