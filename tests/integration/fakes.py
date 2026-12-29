"""Faithful in-memory fakes of core.ports with a manual-pump scheduler.

No fake sublime or sublime_plugin modules are defined here.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from plugin.core.diff_engine.cancel import CancelToken
from plugin.core.diff_engine.types import DiffResult
from plugin.core.ports import BufferSnapshot, CommitPlan, ViewPort


class FakeView:
    """In-memory ViewPort supporting buffer linking, edits, settings, and geometry."""

    def __init__(
        self,
        view_id: int,
        text: str = "",
        buffer_id: Optional[int] = None,
        change_count: int = 0,
        line_endings: str = "Unix",
        encoding: str = "UTF-8",
        is_read_only: bool = False,
        is_loading: bool = False,
        is_valid: bool = True,
        is_dirty: bool = False,
        is_scratch: bool = False,
        file_name: Optional[str] = None,
        settings: Optional[Dict[str, Any]] = None,
        viewport_pos: Tuple[float, float] = (0.0, 0.0),
        viewport_ext: Tuple[float, float] = (800.0, 600.0),
        layout_ext: Tuple[float, float] = (1200.0, 2000.0),
        line_height: float = 20.0,
        caret_line: int = 0,
        status: Optional[Dict[str, str]] = None,
        folded_ranges: Optional[List[Tuple[int, int]]] = None,
    ) -> None:
        self._view_id = view_id
        self._buffer_id = view_id if buffer_id is None else buffer_id
        self._change_count = change_count
        self._text = text
        self._line_endings = line_endings
        self._encoding = encoding
        self._is_read_only = is_read_only
        self._is_loading = is_loading
        self._is_valid = is_valid
        self._is_dirty = is_dirty
        self._is_scratch = is_scratch
        self._file_name = file_name
        self._settings: Dict[str, Any] = dict(settings) if settings is not None else {}
        self._viewport_pos = viewport_pos
        self._viewport_ext = viewport_ext
        self._layout_ext = layout_ext
        self._line_height = line_height
        self._caret_line = caret_line
        self._status: Dict[str, str] = dict(status) if status is not None else {}
        self._folded_ranges: List[Tuple[int, int]] = (
            list(folded_ranges) if folded_ranges is not None else []
        )
        self._linked_peers: List[FakeView] = []
        self.geometry_events: List[str] = []

    def link_same_buffer(self, other: "FakeView") -> None:
        """Link another FakeView to share buffer_id and edit propagation."""
        other._buffer_id = self._buffer_id
        other._text = self._text
        other._change_count = self._change_count
        other._is_dirty = self._is_dirty
        if other not in self._linked_peers:
            self._linked_peers.append(other)
        if self not in other._linked_peers:
            other._linked_peers.append(self)

    def apply_edit(
        self,
        new_text: str,
        mark_dirty: bool = True,
        update_peers: bool = True,
    ) -> int:
        """Replace buffer text, increment change_count, and sync same-buffer peers."""
        self._text = new_text
        self._change_count += 1
        self._is_dirty = mark_dirty
        if update_peers:
            for peer in self._linked_peers:
                peer._text = new_text
                peer._change_count = self._change_count
                peer._is_dirty = mark_dirty
        return self._change_count

    def mark_saved(self) -> None:
        """Mark buffer clean without altering text or change_count."""
        self._is_dirty = False
        for peer in self._linked_peers:
            peer._is_dirty = False

    def set_loading(self, loading: bool) -> None:
        self._is_loading = loading

    def set_valid(self, valid: bool) -> None:
        self._is_valid = valid

    def set_read_only(self, read_only: bool) -> None:
        self._is_read_only = read_only

    def set_dirty(self, dirty: bool) -> None:
        self._is_dirty = dirty

    def set_scratch(self, scratch: bool) -> None:
        self._is_scratch = scratch

    def set_line_endings(self, line_endings: str) -> None:
        self._line_endings = line_endings

    def set_encoding(self, encoding: str) -> None:
        self._encoding = encoding

    def set_file_name(self, file_name: Optional[str]) -> None:
        self._file_name = file_name

    def set_caret_line(self, line: int) -> None:
        self._caret_line = max(0, line)

    def set_line_height(self, height: float) -> None:
        self._line_height = height

    def set_layout_extent(self, wh: Tuple[float, float]) -> None:
        self._layout_ext = wh

    def set_viewport_extent(self, wh: Tuple[float, float]) -> None:
        self._viewport_ext = wh

    def status_dict(self) -> Dict[str, str]:
        return dict(self._status)

    def settings_dict(self) -> Dict[str, Any]:
        return dict(self._settings)

    # ViewPort protocol methods

    def view_id(self) -> int:
        return self._view_id

    def buffer_id(self) -> int:
        return self._buffer_id

    def change_count(self) -> int:
        return self._change_count

    def text(self) -> str:
        return self._text

    def line_endings(self) -> str:
        return self._line_endings

    def encoding(self) -> str:
        return self._encoding

    def is_read_only(self) -> bool:
        return self._is_read_only

    def is_loading(self) -> bool:
        return self._is_loading

    def is_valid(self) -> bool:
        return self._is_valid

    def is_dirty(self) -> bool:
        return self._is_dirty

    def is_scratch(self) -> bool:
        return self._is_scratch

    def file_name(self) -> Optional[str]:
        return self._file_name

    def size_bytes(self) -> int:
        return len(self._text.encode("utf-8", errors="surrogatepass"))

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self._settings.get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self._settings[key] = value

    def erase_setting(self, key: str) -> None:
        self._settings.pop(key, None)

    def viewport_position(self) -> Tuple[float, float]:
        return self._viewport_pos

    def set_viewport_position(self, xy: Tuple[float, float], animate: bool = False) -> None:
        _ = animate
        max_x = max(0.0, self._layout_ext[0] - self._viewport_ext[0])
        max_y = max(0.0, self._layout_ext[1] - self._viewport_ext[1])
        clamped_x = min(max(0.0, xy[0]), max_x)
        clamped_y = min(max(0.0, xy[1]), max_y)
        self._viewport_pos = (clamped_x, clamped_y)

    def text_to_layout(self, line: int) -> Tuple[float, float]:
        self.geometry_events.append(f"text_to_layout:{line}")
        return (0.0, float(max(0, line)) * self._line_height)

    def layout_extent(self) -> Tuple[float, float]:
        return self._layout_ext

    def viewport_extent(self) -> Tuple[float, float]:
        return self._viewport_ext

    def line_height(self) -> float:
        return self._line_height

    def caret_line(self) -> int:
        self.geometry_events.append("caret_line")
        return self._caret_line

    def snapshot(self) -> BufferSnapshot:
        return BufferSnapshot(
            view_id=self._view_id,
            buffer_id=self._buffer_id,
            change_count=self._change_count,
            text=self._text,
            line_endings=self._line_endings,
            encoding=self._encoding,
            is_read_only=self._is_read_only,
            file_name=self._file_name,
            size_bytes=self.size_bytes(),
        )

    def set_status(self, key: str, value: str) -> None:
        self._status[key] = value

    def erase_status(self, key: str) -> None:
        self._status.pop(key, None)

    def folded_line_ranges(self) -> List[Tuple[int, int]]:
        return list(self._folded_ranges)

    def fold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None:
        merged = set(self._folded_ranges)
        for item in ranges:
            merged.add((item[0], item[1]))
        self._folded_ranges = sorted(merged)

    def unfold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None:
        to_remove = {(item[0], item[1]) for item in ranges}
        self._folded_ranges = [r for r in self._folded_ranges if r not in to_remove]


class FakeWindow:
    """In-memory WindowPort tracking group view ordering, layout, folders, and close state."""

    def __init__(
        self,
        window_id: int = 1,
        folders: Optional[List[str]] = None,
        layout: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._window_id = window_id
        self._is_valid = True
        self._folders: List[str] = list(folders) if folders is not None else []
        self.layout: Dict[str, Any] = (
            dict(layout)
            if layout is not None
            else {
                "cols": [0.0, 0.5, 1.0],
                "rows": [0.0, 1.0],
                "cells": [[0, 0, 1, 1], [1, 0, 2, 1]],
            }
        )
        self._groups: Dict[int, List[ViewPort]] = {}
        self._active_in_group: Dict[int, Optional[ViewPort]] = {}
        self.closed = False

    def set_active_view_in_group(self, group: int, view: Optional[ViewPort]) -> None:
        self._active_in_group[group] = view
        if view is not None:
            group_views = self._groups.setdefault(group, [])
            if view not in group_views:
                group_views.append(view)

    def views_in_group(self, group: int) -> List[ViewPort]:
        return list(self._groups.get(group, ()))

    def all_views(self) -> List[ViewPort]:
        result: List[ViewPort] = []
        for group in sorted(self._groups):
            result.extend(self._groups[group])
        return result

    # WindowPort protocol methods

    def window_id(self) -> int:
        return self._window_id

    def is_valid(self) -> bool:
        return self._is_valid and not self.closed

    def folders(self) -> List[str]:
        return list(self._folders)

    def active_view_in_group(self, group: int) -> Optional[ViewPort]:
        return self._active_in_group.get(group)

    def set_layout(self, layout: Dict[str, Any]) -> None:
        self.layout = dict(layout)

    def set_view_index(self, view: ViewPort, group: int, index: int) -> None:
        for grp, views in self._groups.items():
            if view in views:
                views.remove(view)
                if self._active_in_group.get(grp) is view:
                    self._active_in_group[grp] = views[0] if views else None
        target = self._groups.setdefault(group, [])
        clamped = max(0, min(index, len(target)))
        target.insert(clamped, view)
        if self._active_in_group.get(group) is None or clamped == 0:
            self._active_in_group[group] = view

    def close(self) -> None:
        self.closed = True
        self._is_valid = False


@dataclass
class _TimerEntry:
    due_ms: int
    seq: int
    callback: Callable[[], None]
    cancelled: bool = False


class ManualTimerHandle:
    """Cancellable handle returned by ManualTimerQueue.schedule()."""

    def __init__(self, entry: _TimerEntry) -> None:
        self._entry = entry

    @property
    def cancelled(self) -> bool:
        return self._entry.cancelled

    def cancel(self) -> None:
        self._entry.cancelled = True


class ManualTimerQueue:
    """Deterministic virtual-clock TimerPort driven manually by tests."""

    def __init__(self, start_ms: int = 0) -> None:
        self.now_ms = start_ms
        self._seq = 0
        self._entries: List[_TimerEntry] = []
        self.scheduled_delays: List[int] = []

    def schedule(self, delay_ms: int, callback: Callable[[], None]) -> ManualTimerHandle:
        safe_delay = max(0, delay_ms)
        self.scheduled_delays.append(safe_delay)
        entry = _TimerEntry(due_ms=self.now_ms + safe_delay, seq=self._seq, callback=callback)
        self._seq += 1
        self._entries.append(entry)
        return ManualTimerHandle(entry)

    def pending_count(self) -> int:
        return sum(1 for entry in self._entries if not entry.cancelled)

    def _next_entry(self) -> Optional[_TimerEntry]:
        live = [entry for entry in self._entries if not entry.cancelled]
        if not live:
            return None
        return min(live, key=lambda item: (item.due_ms, item.seq))

    def next_due_ms(self) -> Optional[int]:
        entry = self._next_entry()
        return None if entry is None else entry.due_ms

    def run_next(self) -> bool:
        """Advance clock to the earliest pending timer and invoke it once."""
        entry = self._next_entry()
        if entry is None:
            return False
        self._entries.remove(entry)
        if entry.due_ms > self.now_ms:
            self.now_ms = entry.due_ms
        entry.callback()
        return True

    def advance(self, ms: int) -> int:
        """Advance virtual clock by ms and run all due timers in order."""
        target = self.now_ms + max(0, ms)
        fired = 0
        while True:
            entry = self._next_entry()
            if entry is None or entry.due_ms > target:
                break
            self._entries.remove(entry)
            if entry.due_ms > self.now_ms:
                self.now_ms = entry.due_ms
            entry.callback()
            fired += 1
        self.now_ms = target
        return fired


@dataclass
class PendingWorkerJob:
    """Single queued worker invocation inside ManualWorkerQueue."""

    session_id: str
    generation: int
    cancel_token: CancelToken
    job: Callable[[CancelToken], DiffResult]
    on_complete: Callable[[int, DiffResult], None]
    result: Optional[DiffResult] = None
    completed: bool = False


class ManualWorkerQueue:
    """Deterministic WorkerPort with latest-wins preemption and out-of-order completion."""

    def __init__(self) -> None:
        self.jobs: List[PendingWorkerJob] = []
        self.latest_by_session: Dict[str, PendingWorkerJob] = {}
        self.cancelled_generations: List[Tuple[str, int]] = []
        self.cancelled_sessions: List[str] = []

    def submit(
        self,
        session_id: str,
        generation: int,
        cancel_token: CancelToken,
        job: Callable[[CancelToken], DiffResult],
        on_complete: Callable[[int, DiffResult], None],
    ) -> None:
        previous = self.latest_by_session.get(session_id)
        if previous is not None and not previous.completed:
            previous.cancel_token.cancel()
            self.cancelled_generations.append((session_id, previous.generation))
        entry = PendingWorkerJob(
            session_id=session_id,
            generation=generation,
            cancel_token=cancel_token,
            job=job,
            on_complete=on_complete,
        )
        self.jobs.append(entry)
        self.latest_by_session[session_id] = entry

    def cancel_session(self, session_id: str) -> None:
        self.cancelled_sessions.append(session_id)
        for entry in self.jobs:
            if entry.session_id == session_id and not entry.completed:
                entry.cancel_token.cancel()
                self.cancelled_generations.append((session_id, entry.generation))
        self.latest_by_session.pop(session_id, None)

    def pending_count(self) -> int:
        return sum(1 for entry in self.jobs if not entry.completed)

    def run_job(self, idx: int) -> DiffResult:
        """Execute job[idx] without delivering its callback yet."""
        entry = self.jobs[idx]
        result = entry.job(entry.cancel_token)
        entry.result = result
        return result

    def complete_by_index(self, idx: int) -> bool:
        """Execute job[idx] if needed and deliver its on_complete callback."""
        entry = self.jobs[idx]
        if entry.completed:
            return False
        if entry.result is None:
            entry.result = entry.job(entry.cancel_token)
        entry.completed = True
        entry.on_complete(entry.generation, entry.result)
        return True

    def complete_with_result(self, idx: int, result: DiffResult) -> bool:
        """Deliver an explicit DiffResult for job[idx] to simulate stale/out-of-order returns."""
        entry = self.jobs[idx]
        if entry.completed:
            return False
        entry.result = result
        entry.completed = True
        entry.on_complete(entry.generation, result)
        return True

    def complete_next(self) -> bool:
        """Complete the earliest uncompleted job in submission order."""
        for idx, entry in enumerate(self.jobs):
            if not entry.completed:
                return self.complete_by_index(idx)
        return False


class RecordingRenderer:
    """RendererPort spy recording exact call ordering, plans, and status writes."""

    def __init__(self) -> None:
        self.events: List[str] = []
        self.plans: List[CommitPlan] = []
        self.last_plan: Optional[CommitPlan] = None
        self.status_updates: List[Tuple[str, str]] = []
        self.sync_calls: List[Tuple[Optional[str], Optional[int], Optional[float]]] = []
        self.cleared = False
        self.clear_count = 0
        self.commit_hook: Optional[Callable[[str], None]] = None

    def reset_events(self) -> None:
        self.events.clear()

    def _record(self, event_name: str) -> None:
        self.events.append(event_name)
        if self.commit_hook is not None:
            self.commit_hook(event_name)

    def apply_regions_and_annotations(self, plan: CommitPlan) -> None:
        self.plans.append(plan)
        self.last_plan = plan
        self._record("apply_regions_and_annotations")

    def reconcile_folds(self, plan: CommitPlan) -> None:
        _ = plan
        self._record("reconcile_folds")

    def update_alignment_gaps(self, plan: CommitPlan) -> None:
        _ = plan
        self._record("update_alignment_gaps")

    def rebuild_anchor_map(self, plan: CommitPlan) -> None:
        _ = plan
        self._record("rebuild_anchor_map")

    def sync_viewport_and_peer(
        self,
        focused_side: Optional[str],
        anchor_line: Optional[int],
        old_anchor_y: Optional[float],
    ) -> None:
        self.sync_calls.append((focused_side, anchor_line, old_anchor_y))
        self._record("sync_viewport_and_peer")

    def update_status_bar(self, left_status: str, right_status: str) -> None:
        self.status_updates.append((left_status, right_status))
        self._record("update_status_bar")

    def clear(self) -> None:
        self.cleared = True
        self.clear_count += 1
        self._record("clear")
