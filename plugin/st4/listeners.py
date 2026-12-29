"""Single global ST4 EventListener with O(1) registry dispatch."""

from typing import Any, Dict, List, Optional, Set, Tuple

import sublime
import sublime_plugin

from ..core.folding import FoldKey, UnchangedFold
from ..core.hunk_actions import find_active_hunk
from ..core.ports import CommitPlan
from ..core.session_state import SessionLifecycleState, format_status_bar
from .bridge import (
    commit_proxy_to_origin,
    handle_post_undo_safety_net,
    mark_origin_modified,
    mark_proxy_modified,
    refresh_saved_snapshot,
    should_block_undo_command,
    transition_to_orphaned,
)
from .host import (
    check_post_open_view_supported,
    close_diff_session,
    handle_single_pane_close,
    handle_window_close,
    should_block_close_last_workspace_window,
)
from .registry import DiffSessionHandle, get_registry, get_unload_epoch
from .renderer import line_region

_IMMEDIATE_SYNC_COMMANDS: Tuple[str, ...] = (
    "scroll_lines",
    "move",
    "drag_select",
    "move_to",
)
_SAVE_COMMANDS: Tuple[str, ...] = ("save", "save_all")
_FOLD_DELETE_COMMANDS: Tuple[str, ...] = ("left_delete", "right_delete")


def _fold_range_for_side(fold: UnchangedFold, side: str) -> Tuple[int, int]:
    if side == "left":
        return (fold.left_start, fold.left_end)
    return (fold.right_start, fold.right_end)


def _folds_entered_by_selection(
    view: sublime.View,
    folds: Tuple[UnchangedFold, ...],
    side: str,
) -> List[FoldKey]:
    """Return FoldKeys whose collapsed interior contains a caret or selection."""
    if not folds or not view.is_valid():
        return []
    sel = view.sel()
    if len(sel) == 0:
        return []
    matched: List[FoldKey] = []
    seen: Set[FoldKey] = set()
    for fold in folds:
        start_line, end_line = _fold_range_for_side(fold, side)
        fold_reg = line_region(view, start_line, end_line)
        for sel_reg in sel:
            if sel_reg.empty():
                if fold_reg.a < sel_reg.a < fold_reg.b:
                    if fold.key not in seen:
                        matched.append(fold.key)
                        seen.add(fold.key)
                    break
            else:
                lo = sel_reg.begin()
                hi = sel_reg.end()
                if lo < fold_reg.b and hi > fold_reg.a:
                    if fold.key not in seen:
                        matched.append(fold.key)
                        seen.add(fold.key)
                    break
    return matched


def _folds_at_delete_boundary(
    view: sublime.View,
    folds: Tuple[UnchangedFold, ...],
    side: str,
    command_name: str,
) -> List[FoldKey]:
    """Return FoldKeys adjacent to a destructive delete command boundary."""
    if not folds or not view.is_valid():
        return []
    sel = view.sel()
    if len(sel) == 0:
        return []
    matched: List[FoldKey] = []
    seen: Set[FoldKey] = set()
    buf_size = int(view.size())
    for fold in folds:
        start_line, end_line = _fold_range_for_side(fold, side)
        fold_reg = line_region(view, start_line, end_line)
        for sel_reg in sel:
            hit = False
            if sel_reg.empty():
                pt = int(sel_reg.a)
                if command_name == "left_delete":
                    after_eol = min(buf_size, fold_reg.b + 1)
                    hit = fold_reg.a < pt <= after_eol
                elif command_name == "right_delete":
                    before_eol = max(0, fold_reg.a - 1)
                    hit = before_eol <= pt < fold_reg.b
            else:
                lo = sel_reg.begin()
                hi = sel_reg.end()
                hit = lo <= fold_reg.b and hi >= fold_reg.a
            if hit:
                if fold.key not in seen:
                    matched.append(fold.key)
                    seen.add(fold.key)
                break
    return matched


def _symmetrically_unfold_keys(
    handle: DiffSessionHandle,
    keys: List[FoldKey],
    leader_side: str,
) -> None:
    """Immediately unfold matched plugin folds on both Panes, mark sticky, and resync."""
    if not keys:
        return
    key_set = set(keys)
    handle.sticky_unfolded_keys.update(key_set)
    for k in key_set:
        handle.reveal_overrides.pop(k, None)

    was_committing = handle.controller.is_committing
    handle.controller.is_committing = True
    try:
        for fold in handle.renderer.active_folds:
            if fold.key not in key_set:
                continue
            if handle.left_view.is_valid():
                handle.left_view.unfold(
                    line_region(handle.left_view, fold.left_start, fold.left_end)
                )
            if handle.right_view.is_valid():
                handle.right_view.unfold(
                    line_region(handle.right_view, fold.right_start, fold.right_end)
                )
    finally:
        handle.controller.is_committing = was_committing

    handle.controller.schedule_diff(immediate=True)
    handle.scroll_sync.sync_now(leader_override=leader_side)


def _refresh_active_hunk_visuals(handle: DiffSessionHandle) -> None:
    """Re-apply active outline, annotations, and status bar without re-diffing."""
    ctrl = handle.controller
    diff = ctrl.last_diff_result
    if diff is None or not handle.is_valid():
        return

    left_snap = handle.left_adapter.snapshot()
    right_snap = handle.right_adapter.snapshot()

    active_hunk_idx: Optional[int] = None
    active_move_idx: Optional[int] = None
    target_side: Optional[str] = None
    target_line: Optional[int] = None

    if ctrl.active_hunk_id is not None:
        active_hunk = None
        for idx, hunk in enumerate(diff.hunks):
            if hunk.hunk_id == ctrl.active_hunk_id:
                active_hunk_idx = idx
                active_hunk = hunk
                break
        if active_hunk is not None and active_hunk.move_id is not None:
            for m_idx, mb in enumerate(diff.moved_blocks):
                if mb.move_id == active_hunk.move_id:
                    active_move_idx = m_idx
                    if active_hunk.move_role == "src":
                        target_side = "right"
                        target_line = mb.right.start + 1
                    elif active_hunk.move_role == "dst":
                        target_side = "left"
                        target_line = mb.left.start + 1
                    break

    same_buffer = left_snap.buffer_id == right_snap.buffer_id
    notice = ctrl.transient_notice
    if diff.hit_timeout:
        notice = "Diff timed out (partial result)"

    left_status = format_status_bar(
        hunk_count=len(diff.hunks),
        active_hunk_index=active_hunk_idx,
        move_count=len(diff.moved_blocks),
        active_move_index=active_move_idx,
        active_move_target_side=target_side,
        active_move_target_line=target_line,
        toggles=ctrl.toggles,
        left_eol=left_snap.line_endings,
        right_eol=right_snap.line_endings,
        left_encoding=left_snap.encoding,
        right_encoding=right_snap.encoding,
        is_read_only=left_snap.is_read_only,
        same_buffer=same_buffer,
        origin_modified=ctrl.origin_modified,
        missing_on_disk=ctrl.left_missing_on_disk,
        notice=notice,
    )
    right_status = format_status_bar(
        hunk_count=len(diff.hunks),
        active_hunk_index=active_hunk_idx,
        move_count=len(diff.moved_blocks),
        active_move_index=active_move_idx,
        active_move_target_side=target_side,
        active_move_target_line=target_line,
        toggles=ctrl.toggles,
        left_eol=left_snap.line_endings,
        right_eol=right_snap.line_endings,
        left_encoding=left_snap.encoding,
        right_encoding=right_snap.encoding,
        is_read_only=right_snap.is_read_only,
        same_buffer=same_buffer,
        origin_modified=ctrl.origin_modified,
        missing_on_disk=ctrl.right_missing_on_disk,
        notice=notice,
    )
    plan = CommitPlan(
        diff=diff,
        left_snapshot=left_snap,
        right_snapshot=right_snap,
        active_hunk_id=ctrl.active_hunk_id,
        left_status=left_status,
        right_status=right_status,
        collapse_unchanged=ctrl.toggles.collapse_unchanged,
        show_moves=ctrl.toggles.show_moves,
        gaps_paused=False,
    )
    ctrl.is_committing = True
    try:
        handle.renderer.apply_regions_and_annotations(plan)
        changed_l = ctrl.status_cache_left.update(left_status)
        changed_r = ctrl.status_cache_right.update(right_status)
        if changed_l is not None or changed_r is not None:
            handle.renderer.update_status_bar(left_status, right_status)
    finally:
        ctrl.is_committing = False


class SublimeDiffEditorEventListener(sublime_plugin.EventListener):
    """Single global EventListener dispatching diff view events in O(1)."""

    def on_load(self, view: sublime.View) -> None:
        reg = get_registry()
        handle = reg.get_by_view(int(view.id()))
        if handle is None or handle.is_closing:
            return

        err = check_post_open_view_supported(view)
        if err is not None:
            sublime.status_message(err)
            close_diff_session(handle, prompt_dirty=False, registry=reg)
            return

        if handle.controller.lifecycle_state != SessionLifecycleState.LOADING:
            return
        if not (handle.left_view.is_valid() and handle.right_view.is_valid()):
            return
        if handle.left_view.is_loading() or handle.right_view.is_loading():
            return

        err_l = check_post_open_view_supported(handle.left_view)
        err_r = check_post_open_view_supported(handle.right_view)
        if err_l or err_r:
            sublime.status_message(err_l or err_r or "Unsupported view.")
            close_diff_session(handle, prompt_dirty=False, registry=reg)
            return

        handle.renderer.calibrate_if_needed(force=True)
        if handle.controller.activate(get_unload_epoch()):
            handle.scroll_sync.start()

    def on_modified(self, view: sublime.View) -> None:
        reg = get_registry()
        vid = int(view.id())
        handle = reg.get_by_view(vid)
        if handle is not None and not handle.is_closing:
            handle_post_undo_safety_net(view, handle)
            side = handle.side_for_view(vid)
            if side is not None and handle.proxy_for_side(side) is not None:
                mark_proxy_modified(handle, side)
            handle.controller.on_buffer_modified(vid)

        origin_deps = reg.get_by_origin_view(vid)
        if origin_deps:
            for dep in origin_deps:
                if dep.is_closing or dep.controller.is_writing_back:
                    continue
                mark_origin_modified(dep, view)

    def on_selection_modified(self, view: sublime.View) -> None:
        reg = get_registry()
        vid = int(view.id())
        handle = reg.get_by_view(vid)
        if handle is None or handle.is_closing:
            return
        if handle.controller.is_committing or handle.controller.is_swapping:
            return

        side = handle.side_for_view(vid)
        if side is None:
            return
        handle.controller.focused_side = side

        if handle.controller.toggles.collapse_unchanged:
            unfolded = list(handle.renderer.check_symmetric_unfold())
            entered = _folds_entered_by_selection(view, handle.renderer.active_folds, side)
            combined: List[FoldKey] = []
            for key in unfolded + entered:
                if key not in combined:
                    combined.append(key)
            if combined:
                _symmetrically_unfold_keys(handle, combined, side)
                return

        diff = handle.controller.last_diff_result
        if diff is not None:
            sel = view.sel()
            caret_line = int(view.rowcol(sel[0].b)[0]) if len(sel) > 0 else 0
            active = find_active_hunk(
                diff=diff,
                side=side,
                caret_line=caret_line,
                remembered_anchor_hunk_id=handle.remembered_anchor_hunk_id,
            )
            new_active_id = active.hunk_id if active is not None else None
            if (
                handle.remembered_anchor_hunk_id is not None
                and new_active_id != handle.remembered_anchor_hunk_id
            ):
                handle.remembered_anchor_hunk_id = None

            if new_active_id != handle.controller.active_hunk_id:
                handle.controller.active_hunk_id = new_active_id
                _refresh_active_hunk_visuals(handle)

        handle.scroll_sync.sync_now()

    def on_pre_close(self, view: sublime.View) -> None:
        reg = get_registry()
        vid = int(view.id())
        handle = reg.get_by_view(vid)
        if handle is None or handle.is_closing or handle.controller.is_swapping:
            return
        handle_single_pane_close(handle, vid, registry=reg)

    def on_close(self, view: sublime.View) -> None:
        reg = get_registry()
        vid = int(view.id())
        handle = reg.get_by_view(vid)
        if handle is not None and not handle.is_closing and not handle.controller.is_swapping:
            handle_single_pane_close(handle, vid, registry=reg)

        origin_deps = reg.get_by_origin_view(vid)
        if origin_deps:
            for dep in origin_deps:
                if not dep.is_closing:
                    transition_to_orphaned(dep, vid)

    def on_post_save_async(self, view: sublime.View) -> None:
        reg = get_registry()
        vid = int(view.id())
        origin_deps = reg.get_by_origin_view(vid)
        if not origin_deps:
            return
        targets = [
            dep
            for dep in origin_deps
            if (
                dep.is_saved_snapshot_session
                and not dep.is_closing
                and not dep.controller.is_writing_back
            )
        ]
        if not targets:
            return

        epoch = get_unload_epoch()

        def _refresh() -> None:
            if get_unload_epoch() != epoch:
                return
            for dep in targets:
                if not dep.is_closing and dep.is_valid() and not dep.controller.is_writing_back:
                    refresh_saved_snapshot(dep)

        sublime.set_timeout(_refresh, 0)

    def on_reload(self, view: sublime.View) -> None:
        reg = get_registry()
        vid = int(view.id())
        handle = reg.get_by_view(vid)
        if handle is not None and not handle.is_closing:
            handle.controller.schedule_diff(immediate=True)

        origin_deps = reg.get_by_origin_view(vid)
        if origin_deps:
            for dep in origin_deps:
                if dep.is_closing or dep.controller.is_writing_back:
                    continue
                if dep.is_saved_snapshot_session:
                    refresh_saved_snapshot(dep)
                mark_origin_modified(dep, view)

    def on_revert(self, view: sublime.View) -> None:
        self.on_reload(view)

    def on_text_command(
        self,
        view: sublime.View,
        command_name: str,
        args: Optional[Dict[str, Any]],
    ) -> Optional[Tuple[str, Optional[Dict[str, Any]]]]:
        reg = get_registry()
        vid = int(view.id())
        handle = reg.get_by_view(vid)
        if handle is None or handle.is_closing:
            return None

        if should_block_undo_command(view, command_name):
            return ("sublime_diff_editor_text_noop", {})

        side = handle.side_for_view(vid)
        if command_name in _SAVE_COMMANDS and side is not None:
            if handle.proxy_for_side(side) is not None:
                epoch = get_unload_epoch()
                target_handle = handle
                target_side = side

                def _commit_save() -> None:
                    if get_unload_epoch() == epoch and target_handle.is_valid():
                        commit_proxy_to_origin(target_handle, target_side)

                sublime.set_timeout(_commit_save, 0)
                return ("sublime_diff_editor_text_noop", {})

        if (
            command_name in _FOLD_DELETE_COMMANDS
            and side is not None
            and handle.controller.toggles.collapse_unchanged
        ):
            boundary_keys = _folds_at_delete_boundary(
                view, handle.renderer.active_folds, side, command_name
            )
            if boundary_keys:
                _symmetrically_unfold_keys(handle, boundary_keys, side)
                return ("sublime_diff_editor_text_noop", {})

        if command_name in _IMMEDIATE_SYNC_COMMANDS and side is not None:
            epoch = get_unload_epoch()
            target_handle = handle
            target_side = side

            def _sync() -> None:
                if (
                    get_unload_epoch() == epoch
                    and target_handle.is_valid()
                    and not target_handle.controller.is_swapping
                ):
                    target_handle.scroll_sync.sync_now(leader_override=target_side)

            sublime.set_timeout(_sync, 0)

        return None

    def on_window_command(
        self,
        window: sublime.Window,
        command_name: str,
        args: Optional[Dict[str, Any]],
    ) -> Optional[Tuple[str, Optional[Dict[str, Any]]]]:
        if command_name == "close_window":
            handle = get_registry().get_by_window(int(window.id()))
            if handle is not None and not handle.is_closing:
                has_dirty_proxy = (
                    handle.left_proxy is not None and handle.left_proxy.local_dirty
                ) or (handle.right_proxy is not None and handle.right_proxy.local_dirty)
                if has_dirty_proxy:
                    return ("sublime_diff_editor_close_session", {})
            return None
        if command_name not in _SAVE_COMMANDS:
            return None
        reg = get_registry()
        handle = reg.get_by_window(int(window.id()))
        if handle is None or handle.is_closing:
            return None
        active_view = window.active_view()
        if active_view is None:
            return None
        vid = int(active_view.id())
        side = handle.side_for_view(vid)
        if side is None or handle.proxy_for_side(side) is None:
            return None

        epoch = get_unload_epoch()
        target_handle = handle
        target_side = side

        def _commit_save() -> None:
            if get_unload_epoch() == epoch and target_handle.is_valid():
                commit_proxy_to_origin(target_handle, target_side)

        sublime.set_timeout(_commit_save, 0)
        return ("sublime_diff_editor_window_noop", {})

    def on_pre_close_window(self, window: sublime.Window) -> None:
        reg = get_registry()
        handle = reg.get_by_window(int(window.id()))
        if handle is not None and not handle.is_closing:
            handle_window_close(handle, registry=reg)
            return
        if not should_block_close_last_workspace_window(int(window.id()), registry=reg):
            return
        should_close_diffs = sublime.ok_cancel_dialog(
            "Closing this window leaves only Diff Session windows open.\n\n"
            "Close all open Diff Sessions first?",
            "Close Diff Sessions",
        )
        if should_close_diffs:
            for handle in list(reg.all_sessions()):
                close_diff_session(handle, prompt_dirty=True, registry=reg)

    def on_query_context(
        self,
        view: sublime.View,
        key: str,
        operator: int,
        operand: Any,
        match_all: bool,
    ) -> Optional[bool]:
        if key not in ("diff_session_active", "diff_proxy_view", "diff_pane_writable"):
            return None

        reg = get_registry()
        vid = int(view.id())
        handle = reg.get_by_view(vid)

        if key == "diff_session_active":
            value = handle is not None and not handle.is_closing
        elif key == "diff_proxy_view":
            value = (
                handle is not None
                and not handle.is_closing
                and handle.proxy_for_view(vid) is not None
            )
        else:
            value = handle is not None and not handle.is_closing and not view.is_read_only()

        if operator == sublime.OP_EQUAL:
            return value == bool(operand)
        if operator == sublime.OP_NOT_EQUAL:
            return value != bool(operand)
        return None


__all__ = ["SublimeDiffEditorEventListener"]
