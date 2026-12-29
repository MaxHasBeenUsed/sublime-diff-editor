"""ST4 session registry, port adapters, staging holder, and unload epoch."""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import sublime

from ..core.folding import FoldKey
from ..core.ports import BufferSnapshot, TimerHandle, TimerPort, ViewPort, WindowPort
from ..core.session_state import (
    SOURCE_KIND_FILE,
    BridgeProxyState,
    SessionController,
    Settings,
)
from .worker import DiffWorkerPool

_unload_epoch: int = 0
_current_settings: Settings = Settings()
_worker_pool: Optional[DiffWorkerPool] = None


def get_unload_epoch() -> int:
    """Return the current plugin unload epoch integer."""
    return _unload_epoch


def bump_unload_epoch() -> int:
    """Increment and return the plugin unload epoch to invalidate queued callbacks."""
    global _unload_epoch
    _unload_epoch += 1
    return _unload_epoch


def get_settings() -> Settings:
    """Return the latest validated Settings snapshot."""
    return _current_settings


def set_settings(settings: Settings) -> None:
    """Replace the active validated Settings snapshot."""
    global _current_settings
    _current_settings = settings


def get_worker_pool() -> DiffWorkerPool:
    """Return the shared DiffWorkerPool, lazily creating it if needed."""
    global _worker_pool
    if _worker_pool is None or _worker_pool.is_shutdown:
        _worker_pool = DiffWorkerPool(
            max_workers=2,
            marshal_callback=lambda fn: sublime.set_timeout(fn, 0),
        )
    return _worker_pool


def set_worker_pool(pool: Optional[DiffWorkerPool]) -> None:
    """Explicitly replace or clear the shared DiffWorkerPool holder."""
    global _worker_pool
    _worker_pool = pool


def shutdown_worker_pool(wait: bool = False) -> None:
    """Shut down and clear the shared DiffWorkerPool if initialized."""
    global _worker_pool
    pool = _worker_pool
    _worker_pool = None
    if pool is not None:
        pool.shutdown(wait=wait)


class _ST4TimerHandle(TimerHandle):
    def __init__(self) -> None:
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled


class ST4TimerPort(TimerPort):
    """UI-thread TimerPort backed by ``sublime.set_timeout`` with epoch guard."""

    def schedule(self, delay_ms: int, callback: Callable[[], None]) -> TimerHandle:
        handle = _ST4TimerHandle()
        epoch = get_unload_epoch()

        def _invoke() -> None:
            if handle.cancelled or get_unload_epoch() != epoch:
                return
            callback()

        sublime.set_timeout(_invoke, max(0, int(delay_ms)))
        return handle


@dataclass
class StagedComparisonSource:
    """Represents a Comparison Source staged via 'Select for Compare'."""

    source_kind: str = SOURCE_KIND_FILE
    file_name: Optional[str] = None
    view_id: Optional[int] = None
    window_id: Optional[int] = None
    text: Optional[str] = None
    syntax: Optional[str] = None
    line_endings: Optional[str] = None
    encoding: Optional[str] = None
    label: str = ""
    selection_range: Optional[Tuple[int, int]] = None


class ST4ViewAdapter(ViewPort):
    """Thin ViewPort adapter wrapping a live ``sublime.View``."""

    def __init__(self, view: sublime.View) -> None:
        self._view = view

    @property
    def raw_view(self) -> sublime.View:
        return self._view

    def rebind(self, view: sublime.View) -> None:
        self._view = view

    def view_id(self) -> int:
        return int(self._view.id())

    def buffer_id(self) -> int:
        return int(self._view.buffer_id())

    def change_count(self) -> int:
        return int(self._view.change_count())

    def text(self) -> str:
        if not self._view.is_valid():
            return ""
        return self._view.substr(sublime.Region(0, self._view.size()))

    def line_endings(self) -> str:
        return self._view.line_endings()

    def encoding(self) -> str:
        return self._view.encoding()

    def is_read_only(self) -> bool:
        return bool(self._view.is_read_only())

    def is_loading(self) -> bool:
        return bool(self._view.is_loading())

    def is_valid(self) -> bool:
        return bool(self._view.is_valid())

    def is_dirty(self) -> bool:
        return bool(self._view.is_dirty())

    def is_scratch(self) -> bool:
        return bool(self._view.is_scratch())

    def file_name(self) -> Optional[str]:
        return self._view.file_name()

    def size_bytes(self) -> int:
        if not self._view.is_valid():
            return 0
        return int(self._view.size())

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self._view.settings().get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self._view.settings().set(key, value)

    def erase_setting(self, key: str) -> None:
        self._view.settings().erase(key)

    def viewport_position(self) -> Tuple[float, float]:
        pos = self._view.viewport_position()
        return (float(pos[0]), float(pos[1]))

    def set_viewport_position(self, xy: Tuple[float, float], animate: bool = False) -> None:
        self._view.set_viewport_position((float(xy[0]), float(xy[1])), animate=animate)

    def text_to_layout(self, line: int) -> Tuple[float, float]:
        max_line = self._view.rowcol(self._view.size())[0] if self._view.size() > 0 else 0
        clamped = max(0, min(line, max_line))
        pt = self._view.text_point(clamped, 0)
        xy = self._view.text_to_layout(pt)
        return (float(xy[0]), float(xy[1]))

    def layout_extent(self) -> Tuple[float, float]:
        ext = self._view.layout_extent()
        return (float(ext[0]), float(ext[1]))

    def viewport_extent(self) -> Tuple[float, float]:
        ext = self._view.viewport_extent()
        return (float(ext[0]), float(ext[1]))

    def line_height(self) -> float:
        return float(self._view.line_height())

    def caret_line(self) -> int:
        sel = self._view.sel()
        if len(sel) == 0:
            return 0
        return int(self._view.rowcol(sel[0].b)[0])

    def snapshot(self) -> BufferSnapshot:
        text = self.text()
        return BufferSnapshot(
            view_id=self.view_id(),
            buffer_id=self.buffer_id(),
            change_count=self.change_count(),
            text=text,
            line_endings=self.line_endings(),
            encoding=self.encoding(),
            is_read_only=self.is_read_only(),
            file_name=self.file_name(),
            size_bytes=len(text.encode("utf-8", errors="surrogatepass")),
        )

    def set_status(self, key: str, value: str) -> None:
        self._view.set_status(key, value)

    def erase_status(self, key: str) -> None:
        self._view.erase_status(key)

    def _lines_to_region(self, start_line: int, end_line: int) -> sublime.Region:
        max_line = self._view.rowcol(self._view.size())[0] if self._view.size() > 0 else 0
        s = max(0, min(start_line, max_line))
        e = max(s, min(end_line, max_line))
        a = self._view.line(self._view.text_point(s, 0)).a
        b = self._view.line(self._view.text_point(e, 0)).b
        return sublime.Region(a, b)

    def folded_line_ranges(self) -> List[Tuple[int, int]]:
        ranges: List[Tuple[int, int]] = []
        for reg in self._view.folded_regions():
            start_row = int(self._view.rowcol(reg.a)[0])
            end_row = int(self._view.rowcol(reg.b)[0])
            ranges.append((start_row, end_row))
        return ranges

    def fold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None:
        if not ranges:
            return
        regions = [self._lines_to_region(s, e) for s, e in ranges]
        self._view.fold(regions)

    def unfold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None:
        if not ranges:
            return
        regions = [self._lines_to_region(s, e) for s, e in ranges]
        self._view.unfold(regions)


class ST4WindowAdapter(WindowPort):
    """Thin WindowPort adapter wrapping a live ``sublime.Window``."""

    def __init__(self, window: sublime.Window) -> None:
        self._window = window

    @property
    def raw_window(self) -> sublime.Window:
        return self._window

    def window_id(self) -> int:
        return int(self._window.id())

    def is_valid(self) -> bool:
        return bool(self._window.is_valid())

    def folders(self) -> List[str]:
        return list(self._window.folders())

    def active_view_in_group(self, group: int) -> Optional[ViewPort]:
        view = self._window.active_view_in_group(group)
        if view is None:
            return None
        return ST4ViewAdapter(view)

    def set_layout(self, layout: Dict[str, Any]) -> None:
        self._window.set_layout(layout)

    def set_view_index(self, view: ViewPort, group: int, index: int) -> None:
        raw: Optional[sublime.View] = None
        if isinstance(view, ST4ViewAdapter):
            raw = view.raw_view
        else:
            for candidate in self._window.views():
                if int(candidate.id()) == view.view_id():
                    raw = candidate
                    break
        if raw is not None:
            self._window.set_view_index(raw, group, index)

    def close(self) -> None:
        if self._window.is_valid():
            self._window.run_command("close_window")


@dataclass
class DiffSessionHandle:
    """Runtime bundle tying ST4 objects, controller, renderer, scroll sync, and proxies."""

    session_id: str
    window: sublime.Window
    left_view: sublime.View
    right_view: sublime.View
    left_adapter: ST4ViewAdapter
    right_adapter: ST4ViewAdapter
    window_adapter: ST4WindowAdapter
    controller: SessionController
    renderer: Any
    scroll_sync: Any
    left_source_kind: str = SOURCE_KIND_FILE
    right_source_kind: str = SOURCE_KIND_FILE
    left_proxy: Optional[BridgeProxyState] = None
    right_proxy: Optional[BridgeProxyState] = None
    left_origin_view_id: Optional[int] = None
    right_origin_view_id: Optional[int] = None
    is_saved_snapshot_session: bool = False
    saved_snapshot_path: Optional[str] = None
    saved_snapshot_side: Optional[str] = None
    remembered_anchor_hunk_id: Optional[int] = None
    sticky_unfolded_keys: Set[FoldKey] = field(default_factory=set)
    reveal_overrides: Dict[FoldKey, Tuple[int, int]] = field(default_factory=dict)
    is_closing: bool = False

    def is_valid(self) -> bool:
        return (
            not self.is_closing
            and bool(self.window.is_valid())
            and bool(self.left_view.is_valid())
            and bool(self.right_view.is_valid())
        )

    def side_for_view(self, view_id: int) -> Optional[str]:
        if int(self.left_view.id()) == view_id:
            return "left"
        if int(self.right_view.id()) == view_id:
            return "right"
        return None

    def view_for_side(self, side: str) -> sublime.View:
        return self.left_view if side == "left" else self.right_view

    def peer_view(self, view_id: int) -> Optional[sublime.View]:
        if int(self.left_view.id()) == view_id:
            return self.right_view
        if int(self.right_view.id()) == view_id:
            return self.left_view
        return None

    def source_kind_for_side(self, side: str) -> str:
        return self.left_source_kind if side == "left" else self.right_source_kind

    def proxy_for_side(self, side: str) -> Optional[BridgeProxyState]:
        return self.left_proxy if side == "left" else self.right_proxy

    def proxy_for_view(self, view_id: int) -> Optional[BridgeProxyState]:
        side = self.side_for_view(view_id)
        if side is None:
            return None
        return self.proxy_for_side(side)

    def origin_view_ids(self) -> List[int]:
        ids: List[int] = []
        for candidate in (
            self.left_origin_view_id,
            self.right_origin_view_id,
            self.left_proxy.origin_view_id if self.left_proxy is not None else None,
            self.right_proxy.origin_view_id if self.right_proxy is not None else None,
        ):
            if candidate is not None and candidate not in ids:
                ids.append(candidate)
        return ids

    def swap_side_refs(self) -> None:
        """Exchange Left and Right references after swapping views between groups."""
        self.left_view, self.right_view = self.right_view, self.left_view
        self.left_adapter, self.right_adapter = self.right_adapter, self.left_adapter
        self.left_source_kind, self.right_source_kind = (
            self.right_source_kind,
            self.left_source_kind,
        )
        self.left_proxy, self.right_proxy = self.right_proxy, self.left_proxy
        self.left_origin_view_id, self.right_origin_view_id = (
            self.right_origin_view_id,
            self.left_origin_view_id,
        )
        if self.saved_snapshot_side == "left":
            self.saved_snapshot_side = "right"
        elif self.saved_snapshot_side == "right":
            self.saved_snapshot_side = "left"

        self.controller.left_view = self.left_adapter
        self.controller.right_view = self.right_adapter
        self.controller.left_source_kind = self.left_source_kind
        self.controller.right_source_kind = self.right_source_kind
        if self.controller.focused_side == "left":
            self.controller.focused_side = "right"
        elif self.controller.focused_side == "right":
            self.controller.focused_side = "left"


class SessionRegistry:
    """Central O(1) lookup registry for active Diff Sessions and staging."""

    def __init__(self) -> None:
        self.by_view: Dict[int, DiffSessionHandle] = {}
        self.by_window: Dict[int, DiffSessionHandle] = {}
        self.by_session: Dict[str, DiffSessionHandle] = {}
        self.by_origin_view: Dict[int, List[DiffSessionHandle]] = {}
        self._staged: Optional[StagedComparisonSource] = None
        self._session_views: Dict[str, Tuple[int, int]] = {}
        self._session_origins: Dict[str, List[int]] = {}

    def register(self, handle: DiffSessionHandle) -> None:
        """Index a DiffSessionHandle across all O(1) lookup tables."""
        self.unregister(handle.session_id)
        sid = handle.session_id
        left_id = int(handle.left_view.id())
        right_id = int(handle.right_view.id())
        win_id = int(handle.window.id())

        self.by_session[sid] = handle
        self.by_window[win_id] = handle
        self.by_view[left_id] = handle
        self.by_view[right_id] = handle
        self._session_views[sid] = (left_id, right_id)

        origin_ids = handle.origin_view_ids()
        self._session_origins[sid] = origin_ids
        for oid in origin_ids:
            bucket = self.by_origin_view.setdefault(oid, [])
            if handle not in bucket:
                bucket.append(handle)

    def unregister(self, session_id: str) -> Optional[DiffSessionHandle]:
        """Remove a session from all lookup tables."""
        handle = self.by_session.pop(session_id, None)
        if handle is None:
            return None

        win_id = int(handle.window.id())
        if self.by_window.get(win_id) is handle:
            self.by_window.pop(win_id, None)

        view_pair = self._session_views.pop(session_id, None)
        if view_pair is not None:
            for vid in view_pair:
                if self.by_view.get(vid) is handle:
                    self.by_view.pop(vid, None)
        for vid in (int(handle.left_view.id()), int(handle.right_view.id())):
            if self.by_view.get(vid) is handle:
                self.by_view.pop(vid, None)

        origin_ids = self._session_origins.pop(session_id, [])
        for oid in origin_ids:
            bucket = self.by_origin_view.get(oid)
            if bucket is not None:
                remaining = [item for item in bucket if item is not handle]
                if remaining:
                    self.by_origin_view[oid] = remaining
                else:
                    self.by_origin_view.pop(oid, None)

        return handle

    def update_view_mapping(self, handle: DiffSessionHandle) -> None:
        """Refresh ``by_view`` entries when a session replaces or swaps views."""
        sid = handle.session_id
        if sid not in self.by_session:
            return
        old_pair = self._session_views.get(sid)
        if old_pair is not None:
            for vid in old_pair:
                if self.by_view.get(vid) is handle:
                    self.by_view.pop(vid, None)
        left_id = int(handle.left_view.id())
        right_id = int(handle.right_view.id())
        self.by_view[left_id] = handle
        self.by_view[right_id] = handle
        self._session_views[sid] = (left_id, right_id)

    def reindex_origin(self, handle: DiffSessionHandle) -> None:
        """Refresh ``by_origin_view`` entries (e.g. after a Bridge Proxy is orphaned)."""
        sid = handle.session_id
        if sid not in self.by_session:
            return
        old_ids = self._session_origins.pop(sid, [])
        for oid in old_ids:
            bucket = self.by_origin_view.get(oid)
            if bucket is not None:
                remaining = [item for item in bucket if item is not handle]
                if remaining:
                    self.by_origin_view[oid] = remaining
                else:
                    self.by_origin_view.pop(oid, None)
        new_ids = handle.origin_view_ids()
        self._session_origins[sid] = new_ids
        for oid in new_ids:
            bucket = self.by_origin_view.setdefault(oid, [])
            if handle not in bucket:
                bucket.append(handle)

    def get_by_view(self, view_id: int) -> Optional[DiffSessionHandle]:
        return self.by_view.get(view_id)

    def get_by_window(self, window_id: int) -> Optional[DiffSessionHandle]:
        return self.by_window.get(window_id)

    def get_by_session(self, session_id: str) -> Optional[DiffSessionHandle]:
        return self.by_session.get(session_id)

    def get_by_origin_view(self, origin_view_id: int) -> List[DiffSessionHandle]:
        bucket = self.by_origin_view.get(origin_view_id)
        return list(bucket) if bucket else []

    def all_sessions(self) -> List[DiffSessionHandle]:
        return list(self.by_session.values())

    def is_diff_window(self, window_id: int) -> bool:
        return window_id in self.by_window

    @property
    def staged_source(self) -> Optional[StagedComparisonSource]:
        return self._staged

    def get_staged(self) -> Optional[StagedComparisonSource]:
        return self._staged

    def set_staged(self, source: Optional[StagedComparisonSource]) -> None:
        self._staged = source

    def clear_staged(self) -> None:
        self._staged = None

    def clear(self) -> None:
        """Clear all registered sessions without closing views."""
        self.by_view.clear()
        self.by_window.clear()
        self.by_session.clear()
        self.by_origin_view.clear()
        self._session_views.clear()
        self._session_origins.clear()
        self._staged = None


_registry = SessionRegistry()


def get_registry() -> SessionRegistry:
    """Return the global singleton SessionRegistry."""
    return _registry


__all__ = [
    "DiffSessionHandle",
    "ST4TimerPort",
    "ST4ViewAdapter",
    "ST4WindowAdapter",
    "SessionRegistry",
    "StagedComparisonSource",
    "bump_unload_epoch",
    "get_registry",
    "get_settings",
    "get_unload_epoch",
    "get_worker_pool",
    "set_settings",
    "set_worker_pool",
    "shutdown_worker_pool",
]
