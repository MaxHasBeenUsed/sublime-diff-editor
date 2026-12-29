"""Dedicated 2-column window Diff Session host, Swap Panes, close guards, and rehydration."""

import os
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import sublime

from ..core.diff_engine import compute_diff
from ..core.folding import FoldKey
from ..core.session_state import (
    BINARY_COMPARE_MAX_BYTES,
    SESSION_METADATA_KEY,
    SOURCE_KIND_BRIDGE_PROXY,
    SOURCE_KIND_FILE,
    SOURCE_KIND_SAVED_SNAPSHOT,
    SOURCE_KIND_SELECTION,
    BridgeProxyState,
    SessionController,
    SessionToggles,
    Settings,
    compare_binary_files,
    decide_single_pane_close,
    find_rehydratable_pairs,
    is_binary_file,
    serialize_session_metadata,
)
from .bridge import (
    init_bridge_proxy_state,
    populate_initial_buffer,
    prompt_dirty_proxy_on_close,
    transition_to_orphaned,
)
from .registry import (
    DiffSessionHandle,
    SessionRegistry,
    ST4TimerPort,
    ST4ViewAdapter,
    ST4WindowAdapter,
    get_registry,
    get_settings,
    get_unload_epoch,
    get_worker_pool,
)
from .renderer import ST4Renderer
from .scroll_sync import ScrollSyncLoop
from .worker import DiffWorkerPool

TWO_COLUMN_LAYOUT: Dict[str, Any] = {
    "cols": [0.0, 0.5, 1.0],
    "rows": [0.0, 1.0],
    "cells": [[0, 0, 1, 1], [1, 0, 2, 1]],
}

SINGLE_COLUMN_LAYOUT: Dict[str, Any] = {
    "cols": [0.0, 1.0],
    "rows": [0.0, 1.0],
    "cells": [[0, 0, 1, 1]],
}

_LOAD_POLL_MS = 25
_LOAD_MAX_TRIES = 80


def _nff(name: str, fallback: int = 0) -> int:
    """Safely look up ``sublime.NewFileFlags.<name>`` with legacy fallback."""
    nff = getattr(sublime, "NewFileFlags", None)
    if nff is not None and hasattr(nff, name):
        return int(getattr(nff, name))
    return int(getattr(sublime, name, fallback))


FLAG_FORCE_GROUP = _nff("FORCE_GROUP", 8)


@dataclass
class SourceSpec:
    """Describes one Pane input when opening a new dedicated-window Diff Session."""

    kind: str  # "file" | "origin_view" | "saved_snapshot" | "ephemeral"
    path: Optional[str] = None
    origin_view: Optional[sublime.View] = None
    text: Optional[str] = None
    syntax: Optional[str] = None
    line_endings: Optional[str] = None
    encoding: Optional[str] = None
    read_only: bool = False
    label: str = ""
    source_kind: Optional[str] = None


def apply_window_chrome(window: sublime.Window, settings: Settings) -> None:
    """Apply configured chrome visibility flags to a dedicated Diff Session window."""
    window.set_sidebar_visible(bool(settings.show_sidebar))
    window.set_minimap_visible(bool(settings.show_minimap))
    window.set_status_bar_visible(bool(settings.show_status_bar))
    window.set_tabs_visible(bool(settings.show_tabs))
    window.set_menu_visible(bool(settings.show_menu))


def inherit_project_folders(
    origin_window: Optional[sublime.Window],
    target_window: sublime.Window,
    settings: Settings,
) -> None:
    """Copy origin window project folders into the dedicated window when enabled."""
    if not settings.inherit_project_folders or origin_window is None:
        return
    if not origin_window.is_valid():
        return
    folders = origin_window.folders()
    if folders:
        target_window.set_project_data({"folders": [{"path": p} for p in folders]})


def apply_word_wrap_setting(view: sublime.View, settings: Settings) -> None:
    """Apply word_wrap override only when explicitly True or False (not 'inherit')."""
    if isinstance(settings.word_wrap, bool) and view.is_valid():
        view.settings().set("word_wrap", settings.word_wrap)


def open_file_in_group(window: sublime.Window, path: str, group: int) -> sublime.View:
    """Open an on-disk file in ``group`` with explicit ``set_view_index`` (#4417)."""
    view = window.open_file(path, flags=FLAG_FORCE_GROUP, group=group)
    window.set_view_index(view, group, 0)
    return view


def _read_text(view: sublime.View) -> str:
    if not view.is_valid():
        return ""
    return view.substr(sublime.Region(0, view.size()))


def _find_view_by_id(view_id: Optional[int]) -> Optional[sublime.View]:
    if view_id is None:
        return None
    for win in sublime.windows():
        if not win.is_valid():
            continue
        for view in win.views():
            if int(view.id()) == view_id and view.is_valid():
                return view
    return None


def validate_file_source(path: str) -> Tuple[bool, Optional[str]]:
    """Pre-sniff an on-disk file; return (is_binary, error_message)."""
    if not os.path.isfile(path):
        return (False, f"File not found: {path}")
    try:
        binary = is_binary_file(path)
    except OSError as exc:
        return (False, f"Cannot read file '{path}': {exc}")
    return (binary, None)


def handle_binary_comparison(
    left_path: Optional[str],
    right_path: Optional[str],
    left_is_binary: bool,
    right_is_binary: bool,
    worker_pool: Optional[DiffWorkerPool] = None,
) -> None:
    """Report binary mismatch or stream-compare equal-size binaries <= 50 MB off-thread."""
    if left_is_binary != right_is_binary:
        sublime.status_message("Cannot diff binary file against text file.")
        return
    if not (left_path and right_path):
        sublime.status_message("Binary files cannot be opened in text diff view.")
        return

    try:
        size_l = os.path.getsize(left_path)
        size_r = os.path.getsize(right_path)
    except OSError as exc:
        sublime.status_message(f"Binary comparison failed: {exc}")
        return

    if size_l != size_r:
        sublime.status_message(f"Binary files differ in size ({size_l} bytes vs {size_r} bytes).")
        return
    if size_l > BINARY_COMPARE_MAX_BYTES:
        sublime.status_message(
            f"Binary files have identical size ({size_l} bytes); byte comparison skipped (> 50 MB)."
        )
        return

    pool = worker_pool if worker_pool is not None else get_worker_pool()

    def _on_done(outcome: Any) -> None:
        if outcome == "identical":
            sublime.status_message("Binary files are byte-identical.")
        elif outcome == "different":
            sublime.status_message("Binary files differ.")
        elif outcome == "size_mismatch":
            sublime.status_message("Binary files differ in size.")
        else:
            sublime.status_message("Binary comparison skipped.")

    def _on_err(exc: BaseException) -> None:
        sublime.status_message(f"Binary comparison failed: {exc}")

    pool.submit_task(
        lambda: compare_binary_files(left_path, right_path),
        on_complete=_on_done,
        on_error=_on_err,
    )


def check_post_open_view_supported(view: sublime.View) -> Optional[str]:
    """Reject non-text sheets (sheet.view() is None) and Hexadecimal views."""
    if not view.is_valid():
        return "View closed before diff could initialize."
    sheet = view.sheet()
    if sheet is not None and sheet.view() is None:
        return "Non-text sheet cannot be compared in a text Diff Session."
    if view.encoding() == "Hexadecimal":
        return "Hexadecimal/binary view cannot be compared in a text Diff Session."
    return None


def _materialize_spec(
    diff_window: sublime.Window,
    group: int,
    spec: SourceSpec,
    is_saved_snapshot_session: bool,
) -> Tuple[sublime.View, str, Optional[BridgeProxyState], Optional[int]]:
    """Open or create one Pane view according to ``spec``."""
    if spec.kind == "file":
        assert spec.path is not None
        view = open_file_in_group(diff_window, spec.path, group)
        return (view, SOURCE_KIND_FILE, None, None)

    if spec.kind == "origin_view":
        assert spec.origin_view is not None
        origin = spec.origin_view
        view = diff_window.new_file()
        diff_window.set_view_index(view, group, 0)
        origin_text = _read_text(origin)
        origin_name = os.path.basename(origin.file_name() or origin.name() or "untitled")
        label = spec.label or f"[Bridge] {origin_name}"
        syntax = str(origin.settings().get("syntax") or "")
        populate_initial_buffer(
            view=view,
            text=origin_text,
            name=label,
            syntax=syntax,
            line_endings=origin.line_endings(),
            encoding=origin.encoding(),
            read_only=bool(origin.is_read_only()),
            is_bridge_proxy=True,
            is_ephemeral=False,
        )
        proxy_state = init_bridge_proxy_state(
            origin_view=origin,
            is_saved_snapshot_session=is_saved_snapshot_session,
        )
        return (view, SOURCE_KIND_BRIDGE_PROXY, proxy_state, int(origin.id()))

    if spec.kind == "saved_snapshot":
        assert spec.path is not None
        view = diff_window.new_file()
        diff_window.set_view_index(view, group, 0)
        with open(spec.path, encoding="utf-8", errors="replace", newline="") as fh:
            raw_text = fh.read()
        text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
        label = spec.label or f"[Saved] {os.path.basename(spec.path)}"
        populate_initial_buffer(
            view=view,
            text=text,
            name=label,
            syntax=spec.syntax,
            line_endings=spec.line_endings,
            encoding=spec.encoding,
            read_only=True,
            is_bridge_proxy=False,
            is_ephemeral=True,
        )
        return (view, SOURCE_KIND_SAVED_SNAPSHOT, None, None)

    # Editable/read-only Ephemeral Source (e.g. text selection or diverged Bridge Proxy snapshot).
    view = diff_window.new_file()
    diff_window.set_view_index(view, group, 0)
    populate_initial_buffer(
        view=view,
        text=spec.text or "",
        name=spec.label or "[Selection]",
        syntax=spec.syntax,
        line_endings=spec.line_endings,
        encoding=spec.encoding,
        read_only=spec.read_only,
        is_bridge_proxy=False,
        is_ephemeral=True,
    )
    src_kind = spec.source_kind or SOURCE_KIND_SELECTION
    return (view, src_kind, None, None)


def _wire_handle_callbacks(handle: DiffSessionHandle) -> None:
    """Connect renderer symmetric-unfold and resize hooks onto ``handle``."""

    def _on_symmetric_unfold(keys: Tuple[FoldKey, ...]) -> None:
        handle.sticky_unfolded_keys.update(keys)
        handle.controller.schedule_diff(immediate=True)

    def _on_resize() -> None:
        handle.controller.schedule_diff(immediate=True)

    handle.renderer.on_peer_sync = lambda focused_side: handle.scroll_sync.sync_now(
        leader_override=focused_side
    )
    handle.scroll_sync.set_callbacks(
        on_symmetric_unfold=_on_symmetric_unfold,
        on_resize=_on_resize,
    )


def _build_session_handle(
    session_id: str,
    window: sublime.Window,
    left_view: sublime.View,
    right_view: sublime.View,
    left_source_kind: str,
    right_source_kind: str,
    settings: Settings,
    worker_pool: DiffWorkerPool,
    toggles: Optional[SessionToggles] = None,
    left_proxy: Optional[BridgeProxyState] = None,
    right_proxy: Optional[BridgeProxyState] = None,
    left_origin_view_id: Optional[int] = None,
    right_origin_view_id: Optional[int] = None,
    is_saved_snapshot_session: bool = False,
    saved_snapshot_path: Optional[str] = None,
    saved_snapshot_side: Optional[str] = None,
) -> DiffSessionHandle:
    sticky_keys: Set[FoldKey] = set()
    reveal_overrides: Dict[FoldKey, Tuple[int, int]] = {}
    left_adapter = ST4ViewAdapter(left_view)
    right_adapter = ST4ViewAdapter(right_view)
    window_adapter = ST4WindowAdapter(window)

    renderer = ST4Renderer(
        left_view=left_view,
        right_view=right_view,
        settings=settings,
        sticky_unfolded_keys=sticky_keys,
        reveal_overrides=reveal_overrides,
    )
    controller = SessionController(
        session_id=session_id,
        left_view=left_adapter,
        right_view=right_adapter,
        window=window_adapter,
        timer=ST4TimerPort(),
        worker=worker_pool,
        renderer=renderer,
        settings=settings,
        diff_fn=compute_diff,
        left_source_kind=left_source_kind,
        right_source_kind=right_source_kind,
        toggles=toggles,
        unload_epoch=get_unload_epoch(),
        origin_view_id=left_origin_view_id or right_origin_view_id,
        origin_file_name=saved_snapshot_path,
        focused_side="left",
    )
    scroll_sync = ScrollSyncLoop(
        window=window,
        left_view=left_view,
        right_view=right_view,
        renderer=renderer,
        controller=controller,
    )
    handle = DiffSessionHandle(
        session_id=session_id,
        window=window,
        left_view=left_view,
        right_view=right_view,
        left_adapter=left_adapter,
        right_adapter=right_adapter,
        window_adapter=window_adapter,
        controller=controller,
        renderer=renderer,
        scroll_sync=scroll_sync,
        left_source_kind=left_source_kind,
        right_source_kind=right_source_kind,
        left_proxy=left_proxy,
        right_proxy=right_proxy,
        left_origin_view_id=left_origin_view_id,
        right_origin_view_id=right_origin_view_id,
        is_saved_snapshot_session=is_saved_snapshot_session,
        saved_snapshot_path=saved_snapshot_path,
        saved_snapshot_side=saved_snapshot_side,
        sticky_unfolded_keys=sticky_keys,
        reveal_overrides=reveal_overrides,
    )
    _wire_handle_callbacks(handle)
    return handle


def _persist_session_metadata(handle: DiffSessionHandle) -> None:
    if handle.left_view.is_valid():
        left_meta = serialize_session_metadata(
            session_id=handle.session_id,
            role="left",
            source_kind=handle.left_source_kind,
            origin_view_id=handle.left_origin_view_id,
            origin_file_name=(
                handle.left_proxy.origin_file_name
                if handle.left_proxy is not None
                else (handle.saved_snapshot_path if handle.saved_snapshot_side == "left" else None)
            ),
            toggles=handle.controller.toggles,
        )
        handle.left_view.settings().set(SESSION_METADATA_KEY, left_meta)

    if handle.right_view.is_valid():
        right_meta = serialize_session_metadata(
            session_id=handle.session_id,
            role="right",
            source_kind=handle.right_source_kind,
            origin_view_id=handle.right_origin_view_id,
            origin_file_name=(
                handle.right_proxy.origin_file_name
                if handle.right_proxy is not None
                else (handle.saved_snapshot_path if handle.saved_snapshot_side == "right" else None)
            ),
            toggles=handle.controller.toggles,
        )
        handle.right_view.settings().set(SESSION_METADATA_KEY, right_meta)


def create_diff_session(
    origin_window: Optional[sublime.Window],
    left_spec: SourceSpec,
    right_spec: SourceSpec,
    settings: Optional[Settings] = None,
    registry: Optional[SessionRegistry] = None,
    worker_pool: Optional[DiffWorkerPool] = None,
    is_saved_snapshot_session: bool = False,
    on_ready: Optional[Callable[[DiffSessionHandle], None]] = None,
) -> Optional[DiffSessionHandle]:
    """Open a new dedicated 2-column window Diff Session (ADR-0002)."""
    cfg = settings if settings is not None else get_settings()
    reg = registry if registry is not None else get_registry()
    pool = worker_pool if worker_pool is not None else get_worker_pool()

    # Pre-sniff on-disk files for binaries before opening a dedicated window.
    left_bin = False
    right_bin = False
    if left_spec.kind == "file" and left_spec.path:
        left_bin, err = validate_file_source(left_spec.path)
        if err:
            sublime.status_message(err)
            return None
    if right_spec.kind == "file" and right_spec.path:
        right_bin, err = validate_file_source(right_spec.path)
        if err:
            sublime.status_message(err)
            return None
    if left_bin or right_bin:
        handle_binary_comparison(left_spec.path, right_spec.path, left_bin, right_bin, pool)
        return None

    # Dedicated 2-column window ONLY (never same-window split).
    sublime.run_command("new_window")
    diff_window = sublime.active_window()
    if diff_window is None or not diff_window.is_valid():
        sublime.status_message("Failed to create dedicated diff window.")
        return None

    apply_window_chrome(diff_window, cfg)
    inherit_project_folders(origin_window, diff_window, cfg)
    diff_window.set_layout(TWO_COLUMN_LAYOUT)

    left_view, left_kind, left_proxy, left_oid = _materialize_spec(
        diff_window, 0, left_spec, is_saved_snapshot_session
    )
    right_view, right_kind, right_proxy, right_oid = _materialize_spec(
        diff_window, 1, right_spec, is_saved_snapshot_session
    )
    apply_word_wrap_setting(left_view, cfg)
    apply_word_wrap_setting(right_view, cfg)
    diff_window.focus_view(left_view)

    saved_path: Optional[str] = None
    saved_side: Optional[str] = None
    if is_saved_snapshot_session:
        if left_spec.kind == "saved_snapshot":
            saved_path = left_spec.path
            saved_side = "left"
        elif right_spec.kind == "saved_snapshot":
            saved_path = right_spec.path
            saved_side = "right"

    session_id = uuid.uuid4().hex
    handle = _build_session_handle(
        session_id=session_id,
        window=diff_window,
        left_view=left_view,
        right_view=right_view,
        left_source_kind=left_kind,
        right_source_kind=right_kind,
        settings=cfg,
        worker_pool=pool,
        left_proxy=left_proxy,
        right_proxy=right_proxy,
        left_origin_view_id=left_oid,
        right_origin_view_id=right_oid,
        is_saved_snapshot_session=is_saved_snapshot_session,
        saved_snapshot_path=saved_path,
        saved_snapshot_side=saved_side,
    )

    _persist_session_metadata(handle)
    reg.register(handle)

    epoch = get_unload_epoch()
    tries = [0]

    def _poll_until_loaded() -> None:
        if get_unload_epoch() != epoch or handle.is_closing:
            return
        if not (handle.left_view.is_valid() and handle.right_view.is_valid()):
            close_diff_session(handle, prompt_dirty=False, registry=reg)
            return
        if (handle.left_view.is_loading() or handle.right_view.is_loading()) and (
            tries[0] < _LOAD_MAX_TRIES
        ):
            tries[0] += 1
            sublime.set_timeout(_poll_until_loaded, _LOAD_POLL_MS)
            return

        err_l = check_post_open_view_supported(handle.left_view)
        err_r = check_post_open_view_supported(handle.right_view)
        if err_l or err_r:
            sublime.status_message(err_l or err_r or "Unsupported view.")
            close_diff_session(handle, prompt_dirty=False, registry=reg)
            return

        for side_view in (handle.left_view, handle.right_view):
            fpath = side_view.file_name()
            if fpath and not os.path.exists(fpath):
                if side_view.id() == handle.left_view.id():
                    handle.controller.left_missing_on_disk = True
                else:
                    handle.controller.right_missing_on_disk = True

        handle.renderer.calibrate_if_needed(force=True)
        if handle.controller.activate(get_unload_epoch()):
            handle.scroll_sync.start()
            if on_ready is not None:
                on_ready(handle)

    _poll_until_loaded()
    return handle


def swap_panes(handle: DiffSessionHandle, registry: Optional[SessionRegistry] = None) -> None:
    """Exchange Left and Right views between groups 0 and 1 without losing edits."""
    if not handle.is_valid():
        return
    reg = registry if registry is not None else get_registry()
    handle.controller.is_swapping = True
    try:
        old_left = handle.left_view
        old_right = handle.right_view
        handle.window.set_view_index(old_right, 0, 0)
        handle.window.set_view_index(old_left, 1, 0)

        handle.swap_side_refs()
        handle.renderer.swap_views(handle.left_view, handle.right_view)
        handle.scroll_sync.swap_views(handle.left_view, handle.right_view)
        _persist_session_metadata(handle)
        reg.update_view_mapping(handle)
    finally:
        handle.controller.is_swapping = False

    handle.controller.schedule_diff(immediate=True)


def _is_window_open(window: sublime.Window) -> bool:
    if not window.is_valid():
        return False
    target_id = int(window.id())
    return any(w.is_valid() and int(w.id()) == target_id for w in sublime.windows())


def _defer_close_window(window: sublime.Window) -> None:
    if not window.is_valid():
        return
    epoch = get_unload_epoch()
    target_id = int(window.id())

    def _do_close() -> None:
        if get_unload_epoch() != epoch:
            return
        if _is_window_open(window) and int(window.id()) == target_id:
            window.run_command("close_window")

    sublime.set_timeout(_do_close, 0)


def _begin_teardown_session(handle: DiffSessionHandle, registry: SessionRegistry) -> None:
    if handle.is_closing:
        return
    handle.is_closing = True
    handle.scroll_sync.stop()
    handle.controller.begin_closing()
    registry.unregister(handle.session_id)


def _teardown_session(handle: DiffSessionHandle, registry: SessionRegistry) -> None:
    if handle.is_closing:
        return
    _begin_teardown_session(handle, registry)
    handle.controller.close(reason="closed")


def close_diff_session(
    handle: DiffSessionHandle,
    prompt_dirty: bool = True,
    registry: Optional[SessionRegistry] = None,
) -> bool:
    """Close a Diff Session, optionally prompting for dirty Bridge Proxies."""
    reg = registry if registry is not None else get_registry()
    if handle.is_closing:
        return True

    if prompt_dirty:
        for side in ("left", "right"):
            outcome = prompt_dirty_proxy_on_close(handle, side, can_cancel=True)
            if outcome == "cancelled":
                return False

    window = handle.window
    _teardown_session(handle, reg)
    _defer_close_window(window)
    return True


def handle_window_close(
    handle: DiffSessionHandle,
    registry: Optional[SessionRegistry] = None,
) -> None:
    """Teardown a Diff Session when ST4 starts closing its dedicated window."""
    reg = registry if registry is not None else get_registry()
    if handle.is_closing:
        return

    for side in ("left", "right"):
        prompt_dirty_proxy_on_close(handle, side, can_cancel=False)

    _begin_teardown_session(handle, reg)
    epoch = get_unload_epoch()

    def _finish_close() -> None:
        if get_unload_epoch() != epoch:
            return
        handle.controller.close(reason="window_closed")

    sublime.set_timeout(_finish_close, 0)


def handle_single_pane_close(
    handle: DiffSessionHandle,
    closing_view_id: int,
    registry: Optional[SessionRegistry] = None,
) -> None:
    """Handle smart teardown when one Pane of a Diff Session closes or moves away."""
    if handle.is_closing or handle.controller.is_swapping:
        return
    reg = registry if registry is not None else get_registry()

    closing_side = handle.side_for_view(closing_view_id)
    if closing_side is None:
        return
    remaining_side = "right" if closing_side == "left" else "left"
    remaining_view = handle.view_for_side(remaining_side)
    remaining_kind = handle.source_kind_for_side(remaining_side)
    remaining_proxy = handle.proxy_for_side(remaining_side)
    window = handle.window
    epoch = get_unload_epoch()

    _begin_teardown_session(handle, reg)

    def _finalize() -> None:
        if (
            get_unload_epoch() != epoch
            or not _is_window_open(window)
            or not remaining_view.is_valid()
        ):
            handle.controller.close(reason="window_closed")
            return

        remaining_dirty = bool(remaining_proxy is not None and remaining_proxy.local_dirty)
        action = decide_single_pane_close(
            remaining_source_kind=remaining_kind,
            remaining_is_dirty_proxy=remaining_dirty,
        )

        keep_remaining_open = action == "collapse_to_single"
        if action == "prompt_dirty_proxy_and_close":
            outcome = prompt_dirty_proxy_on_close(handle, remaining_side, can_cancel=True)
            if outcome == "cancelled":
                keep_remaining_open = True

        handle.controller.close(reason="peer_closed")
        if not _is_window_open(window):
            return

        if keep_remaining_open:
            window.set_layout(SINGLE_COLUMN_LAYOUT)
        else:
            window.run_command("close_window")

    sublime.set_timeout(_finalize, 0)


def should_block_close_last_workspace_window(
    closing_window_id: int,
    registry: Optional[SessionRegistry] = None,
    settings: Optional[Settings] = None,
) -> bool:
    """Return True when closing a window would leave only Diff Session windows open."""
    cfg = settings if settings is not None else get_settings()
    if not cfg.confirm_close_last_workspace_window:
        return False
    reg = registry if registry is not None else get_registry()
    if reg.is_diff_window(closing_window_id):
        return False

    remaining_windows = [
        win for win in sublime.windows() if win.is_valid() and int(win.id()) != closing_window_id
    ]
    if not remaining_windows:
        return False
    return all(reg.is_diff_window(int(win.id())) for win in remaining_windows)


def rehydrate_sessions(
    registry: Optional[SessionRegistry] = None,
    settings: Optional[Settings] = None,
    worker_pool: Optional[DiffWorkerPool] = None,
) -> List[DiffSessionHandle]:
    """Scan open windows for paired session metadata and rehydrate Diff Sessions."""
    reg = registry if registry is not None else get_registry()
    cfg = settings if settings is not None else get_settings()
    pool = worker_pool if worker_pool is not None else get_worker_pool()

    entries: List[Tuple[int, Dict[str, Any]]] = []
    views_by_id: Dict[int, sublime.View] = {}
    for win in sublime.windows():
        if not win.is_valid():
            continue
        for view in win.views():
            if not view.is_valid():
                continue
            meta = view.settings().get(SESSION_METADATA_KEY)
            if isinstance(meta, dict):
                vid = int(view.id())
                entries.append((vid, meta))
                views_by_id[vid] = view

    pairs = find_rehydratable_pairs(entries)
    rehydrated: List[DiffSessionHandle] = []

    for left_vid, right_vid, left_meta, right_meta in pairs:
        left_view = views_by_id.get(left_vid)
        right_view = views_by_id.get(right_vid)
        if left_view is None or right_view is None:
            continue
        window = left_view.window()
        if window is None or not window.is_valid():
            continue

        session_id = str(left_meta.get("session_id") or "")
        if not session_id:
            continue
        left_kind = str(left_meta.get("source_kind") or SOURCE_KIND_FILE)
        right_kind = str(right_meta.get("source_kind") or SOURCE_KIND_FILE)
        toggles_raw = left_meta.get("toggles")
        toggles = (
            SessionToggles.from_dict(toggles_raw)
            if isinstance(toggles_raw, dict)
            else SessionToggles.from_settings(cfg)
        )

        left_oid_raw = left_meta.get("origin_view_id")
        right_oid_raw = right_meta.get("origin_view_id")
        left_oid = int(left_oid_raw) if isinstance(left_oid_raw, int) else None
        right_oid = int(right_oid_raw) if isinstance(right_oid_raw, int) else None

        is_saved = (
            left_kind == SOURCE_KIND_SAVED_SNAPSHOT or right_kind == SOURCE_KIND_SAVED_SNAPSHOT
        )
        saved_path: Optional[str] = None
        saved_side: Optional[str] = None
        if left_kind == SOURCE_KIND_SAVED_SNAPSHOT:
            saved_path = (
                str(left_meta["origin_file_name"])
                if isinstance(left_meta.get("origin_file_name"), str)
                else None
            )
            saved_side = "left"
        elif right_kind == SOURCE_KIND_SAVED_SNAPSHOT:
            saved_path = (
                str(right_meta["origin_file_name"])
                if isinstance(right_meta.get("origin_file_name"), str)
                else None
            )
            saved_side = "right"

        left_proxy: Optional[BridgeProxyState] = None
        if left_kind == SOURCE_KIND_BRIDGE_PROXY:
            origin_v = _find_view_by_id(left_oid)
            if origin_v is not None:
                left_proxy = init_bridge_proxy_state(origin_v, is_saved_snapshot_session=is_saved)
            else:
                left_proxy = BridgeProxyState(
                    origin_view_id=left_oid if left_oid is not None else -1,
                    origin_file_name=(
                        str(left_meta["origin_file_name"])
                        if isinstance(left_meta.get("origin_file_name"), str)
                        else None
                    ),
                    baseline_change_count=0,
                    baseline_hash="",
                    orphaned=False,
                    is_saved_snapshot_session=is_saved,
                )

        right_proxy: Optional[BridgeProxyState] = None
        if right_kind == SOURCE_KIND_BRIDGE_PROXY:
            origin_v = _find_view_by_id(right_oid)
            if origin_v is not None:
                right_proxy = init_bridge_proxy_state(origin_v, is_saved_snapshot_session=is_saved)
            else:
                right_proxy = BridgeProxyState(
                    origin_view_id=right_oid if right_oid is not None else -1,
                    origin_file_name=(
                        str(right_meta["origin_file_name"])
                        if isinstance(right_meta.get("origin_file_name"), str)
                        else None
                    ),
                    baseline_change_count=0,
                    baseline_hash="",
                    orphaned=False,
                    is_saved_snapshot_session=is_saved,
                )

        handle = _build_session_handle(
            session_id=session_id,
            window=window,
            left_view=left_view,
            right_view=right_view,
            left_source_kind=left_kind,
            right_source_kind=right_kind,
            settings=cfg,
            worker_pool=pool,
            toggles=toggles,
            left_proxy=left_proxy,
            right_proxy=right_proxy,
            left_origin_view_id=left_oid,
            right_origin_view_id=right_oid,
            is_saved_snapshot_session=is_saved,
            saved_snapshot_path=saved_path,
            saved_snapshot_side=saved_side,
        )
        reg.register(handle)

        if left_proxy is not None and _find_view_by_id(left_oid) is None:
            transition_to_orphaned(handle, left_oid if left_oid is not None else -1)
        if right_proxy is not None and _find_view_by_id(right_oid) is None:
            transition_to_orphaned(handle, right_oid if right_oid is not None else -1)

        handle.renderer.calibrate_if_needed(force=True)
        if handle.controller.activate(get_unload_epoch()):
            handle.scroll_sync.start()
        rehydrated.append(handle)

    return rehydrated


__all__ = [
    "FLAG_FORCE_GROUP",
    "SINGLE_COLUMN_LAYOUT",
    "SourceSpec",
    "TWO_COLUMN_LAYOUT",
    "apply_window_chrome",
    "apply_word_wrap_setting",
    "check_post_open_view_supported",
    "close_diff_session",
    "create_diff_session",
    "handle_binary_comparison",
    "handle_single_pane_close",
    "handle_window_close",
    "inherit_project_folders",
    "open_file_in_group",
    "rehydrate_sessions",
    "should_block_close_last_workspace_window",
    "swap_panes",
    "validate_file_source",
]
