"""All 46 ST4 commands and annotation navigation callbacks for Sublime Diff Editor."""

import os
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import sublime
import sublime_plugin

from ..core.diff_engine.types import DiffResult, Hunk, MovedBlock
from ..core.folding import UnchangedFold, apply_incremental_reveal
from ..core.hunk_actions import (
    EditPlan,
    build_nav_stops,
    counterpart_target_line,
    find_active_hunk,
    line_edits_to_char_edits,
    navigate_hunk,
    plan_copy_all,
    plan_hunk_copy,
    plan_move_action,
    plan_multi_hunk_copy,
    plan_partial_copy,
)
from ..core.session_state import (
    SOURCE_KIND_FILE,
    SOURCE_KIND_SELECTION,
)
from .bridge import (
    APPLY_EDITS_COMMAND,
    commit_proxy_to_origin,
    mark_proxy_modified,
    refresh_saved_snapshot,
    reload_proxy_from_origin,
)
from .host import (
    SourceSpec,
    close_diff_session,
    create_diff_session,
    swap_panes,
)
from .registry import (
    DiffSessionHandle,
    StagedComparisonSource,
    get_registry,
    get_settings,
    get_unload_epoch,
)
from .renderer import line_region

_STAGED_STATUS_KEY = "sublime_diff_editor.staged"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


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


def _view_label(view: sublime.View) -> str:
    fpath = view.file_name()
    if fpath:
        return os.path.basename(fpath)
    return view.name() or "untitled"


def _view_from_tab_args(
    window: sublime.Window,
    group: int = -1,
    index: int = -1,
) -> Optional[sublime.View]:
    if group >= 0 and index >= 0:
        views = window.views_in_group(group)
        if 0 <= index < len(views):
            return views[index]
    return window.active_view()


def _spec_from_view(view: sublime.View) -> SourceSpec:
    fpath = view.file_name()
    if fpath and not view.is_dirty() and os.path.isfile(fpath):
        return SourceSpec(kind="file", path=fpath)
    return SourceSpec(kind="origin_view", origin_view=view)


def _spec_from_staged(staged: StagedComparisonSource) -> Optional[SourceSpec]:
    if staged.source_kind == SOURCE_KIND_SELECTION:
        return SourceSpec(
            kind="ephemeral",
            text=staged.text or "",
            syntax=staged.syntax,
            line_endings=staged.line_endings,
            encoding=staged.encoding,
            read_only=False,
            label=staged.label or "[Selection]",
            source_kind=SOURCE_KIND_SELECTION,
        )
    if staged.view_id is not None:
        live = _find_view_by_id(staged.view_id)
        if live is not None and live.is_valid():
            return _spec_from_view(live)
    if staged.file_name and os.path.isfile(staged.file_name):
        return SourceSpec(kind="file", path=staged.file_name)
    return None


def _set_staged(source: StagedComparisonSource, feedback_view: Optional[sublime.View]) -> None:
    get_registry().set_staged(source)
    msg = f"Staged for compare: {source.label}"
    sublime.status_message(msg)
    if feedback_view is not None and feedback_view.is_valid():
        feedback_view.set_status(_STAGED_STATUS_KEY, f"Compare staged: {source.label}")


def _clear_staged() -> None:
    reg = get_registry()
    staged = reg.get_staged()
    reg.clear_staged()
    if staged is not None and staged.view_id is not None:
        view = _find_view_by_id(staged.view_id)
        if view is not None and view.is_valid():
            view.erase_status(_STAGED_STATUS_KEY)
    sublime.status_message("Cleared staged comparison source.")


def _open_session(
    origin_window: Optional[sublime.Window],
    left_spec: SourceSpec,
    right_spec: SourceSpec,
    is_saved_snapshot_session: bool = False,
) -> Optional[DiffSessionHandle]:
    handle = create_diff_session(
        origin_window=origin_window,
        left_spec=left_spec,
        right_spec=right_spec,
        settings=get_settings(),
        is_saved_snapshot_session=is_saved_snapshot_session,
        on_ready=wire_navigation_callbacks,
    )
    if handle is not None:
        wire_navigation_callbacks(handle)
    return handle


def _candidate_views_for_picker(
    origin_window: sublime.Window,
    exclude_view: sublime.View,
) -> List[sublime.View]:
    exclude_id = int(exclude_view.id())
    candidates: List[sublime.View] = []
    seen: Set[int] = {exclude_id}
    for win in [origin_window] + list(sublime.windows()):
        if not win.is_valid():
            continue
        for view in win.views():
            vid = int(view.id())
            if vid in seen or not view.is_valid():
                continue
            seen.add(vid)
            candidates.append(view)
    return candidates


def _format_picker_items(
    origin_window: sublime.Window,
    views: Sequence[sublime.View],
) -> List[List[str]]:
    basenames: Dict[str, int] = {}
    for view in views:
        name = _view_label(view)
        basenames[name] = basenames.get(name, 0) + 1

    folders = origin_window.folders() if origin_window.is_valid() else []
    items: List[List[str]] = []
    for view in views:
        name = _view_label(view)
        fpath = view.file_name()
        detail = ""
        if fpath:
            if basenames.get(name, 0) > 1:
                rel = ""
                for folder in folders:
                    try:
                        cand = os.path.relpath(fpath, folder)
                        if not cand.startswith(".."):
                            rel = cand
                            break
                    except ValueError:
                        continue
                detail = rel if rel else os.path.basename(os.path.dirname(fpath))
            else:
                detail = fpath
        else:
            detail = "Unsaved buffer"
        if view.is_dirty():
            detail = f"{detail} [modified]" if detail else "[modified]"
        items.append([name, detail])
    return items


def _active_session(window: sublime.Window) -> Optional[DiffSessionHandle]:
    handle = get_registry().get_by_window(int(window.id()))
    if handle is None or handle.is_closing or not handle.is_valid():
        return None
    return handle


def _focused_side_and_view(
    handle: DiffSessionHandle,
    window: Optional[sublime.Window] = None,
) -> Tuple[str, sublime.View]:
    win = window if window is not None else handle.window
    active = win.active_view() if win.is_valid() else None
    if active is not None:
        side = handle.side_for_view(int(active.id()))
        if side is not None:
            handle.controller.focused_side = side
            return (side, active)
    side = handle.controller.focused_side or "left"
    return (side, handle.view_for_side(side))


def _caret_line(view: sublime.View) -> int:
    sel = view.sel()
    if len(sel) == 0 or not view.is_valid():
        return 0
    return int(view.rowcol(sel[0].b)[0])


def _selected_line_ranges(view: sublime.View) -> List[Tuple[int, int]]:
    ranges: List[Tuple[int, int]] = []
    if not view.is_valid():
        return ranges
    for reg in view.sel():
        start_row = int(view.rowcol(reg.begin())[0])
        end_pos = reg.end()
        end_row, end_col = view.rowcol(end_pos)
        if not reg.empty() and end_col == 0 and end_row > start_row:
            end_row -= 1
        ranges.append((start_row, max(start_row, int(end_row))))
    return ranges


def _jump_to_line(
    handle: DiffSessionHandle,
    side: str,
    line: int,
    hunk_id: Optional[int],
    remembered_anchor_hunk_id: Optional[int],
    focus_pane: bool = False,
) -> None:
    view = handle.view_for_side(side)
    if not view.is_valid():
        return
    max_line = int(view.rowcol(view.size())[0]) if view.size() > 0 else 0
    clamped = max(0, min(line, max_line))
    pt = view.text_point(clamped, 0)

    handle.controller.focused_side = side
    handle.controller.active_hunk_id = hunk_id
    handle.remembered_anchor_hunk_id = remembered_anchor_hunk_id

    if focus_pane and handle.window.is_valid():
        handle.window.focus_view(view)

    sel = view.sel()
    sel.clear()
    sel.add(sublime.Region(pt, pt))
    view.show_at_center(pt)
    handle.scroll_sync.sync_now(leader_override=side)


def _apply_edit_plan(
    handle: DiffSessionHandle,
    plan: EditPlan,
    fallback_line: Optional[int] = None,
) -> bool:
    if plan.is_noop or not plan.edits:
        if plan.hint:
            sublime.status_message(plan.hint)
        return False

    target_side = plan.target_side
    target_view = handle.view_for_side(target_side)
    if not target_view.is_valid():
        return False
    if target_view.is_read_only():
        side_label = "Left" if target_side == "left" else "Right"
        sublime.status_message(f"{side_label} Pane is read-only; cannot apply edit.")
        return False

    target_text = _read_text(target_view)
    char_edits = line_edits_to_char_edits(target_text, plan.edits)
    if not char_edits:
        if plan.hint:
            sublime.status_message(plan.hint)
        return False

    focused_side, focused_view = _focused_side_and_view(handle)
    anchor_line = (
        fallback_line
        if fallback_line is not None
        else (min(e.start_line for e in plan.edits) if target_side == focused_side else None)
    )

    target_view.run_command(
        APPLY_EDITS_COMMAND,
        {"edits": [[s, e, text] for s, e, text in char_edits]},
    )
    if handle.proxy_for_side(target_side) is not None:
        mark_proxy_modified(handle, target_side)

    handle.controller.schedule_diff(immediate=True)

    if handle.controller.settings.advance_after_copy:
        epoch = get_unload_epoch()
        cur_line = anchor_line if anchor_line is not None else _caret_line(focused_view)

        def _advance() -> None:
            if get_unload_epoch() != epoch or not handle.is_valid():
                return
            diff = handle.controller.last_diff_result
            if diff is None or not diff.hunks:
                return
            nav = navigate_hunk(
                diff=diff,
                side=focused_side,
                current_line=cur_line,
                direction="next",
                wrap=handle.controller.settings.wrap_hunk_navigation,
                active_anchor_hunk_id=handle.remembered_anchor_hunk_id,
            )
            if nav.hunk_id is not None:
                _jump_to_line(
                    handle,
                    focused_side,
                    nav.target_line,
                    nav.hunk_id,
                    nav.remembered_anchor_hunk_id,
                )
                if nav.wrapped_notice:
                    sublime.status_message(nav.wrapped_notice)

        sublime.set_timeout(_advance, 20)
    elif anchor_line is not None and target_side == focused_side:
        max_line = int(target_view.rowcol(target_view.size())[0]) if target_view.size() > 0 else 0
        pt = target_view.text_point(max(0, min(anchor_line, max_line)), 0)
        sel = target_view.sel()
        sel.clear()
        sel.add(sublime.Region(pt, pt))

    return True


def _plan_copy_for_selection(
    handle: DiffSessionHandle,
    diff: DiffResult,
    direction: str,
) -> EditPlan:
    sel_side, sel_view = _focused_side_and_view(handle)
    left_text = _read_text(handle.left_view)
    right_text = _read_text(handle.right_view)
    line_ranges = _selected_line_ranges(sel_view)
    sel = sel_view.sel()
    has_non_empty = any(not r.empty() for r in sel)

    if not has_non_empty or len(line_ranges) == 0:
        caret = _caret_line(sel_view)
        active = find_active_hunk(
            diff=diff,
            side=sel_side,
            caret_line=caret,
            remembered_anchor_hunk_id=handle.remembered_anchor_hunk_id,
        )
        if active is None:
            return EditPlan(
                edits=(),
                target_side="right" if direction == "left_to_right" else "left",
                hint="No active hunk at caret.",
                is_noop=True,
            )
        return plan_hunk_copy(diff, left_text, right_text, active.hunk_id, direction)

    if len(line_ranges) == 1:
        lo, hi = line_ranges[0]
        matching: List[Hunk] = []
        for hunk in diff.hunks:
            span = hunk.left if sel_side == "left" else hunk.right
            if span.is_empty:
                line_count = diff.left_line_count if sel_side == "left" else diff.right_line_count
                anchor = max(0, min(span.start, max(0, line_count - 1)))
                if lo <= anchor <= hi:
                    matching.append(hunk)
            elif span.start <= hi and lo < span.end:
                matching.append(hunk)
        if len(matching) == 1:
            span = matching[0].left if sel_side == "left" else matching[0].right
            if not span.is_empty and (lo > span.start or hi < span.end - 1):
                return plan_partial_copy(
                    diff=diff,
                    left_text=left_text,
                    right_text=right_text,
                    hunk_id=matching[0].hunk_id,
                    selected_side=sel_side,
                    selected_start_line=lo,
                    selected_end_line=hi,
                    direction=direction,
                )
            return plan_hunk_copy(diff, left_text, right_text, matching[0].hunk_id, direction)

    return plan_multi_hunk_copy(
        diff=diff,
        left_text=left_text,
        right_text=right_text,
        selected_side=sel_side,
        selected_ranges=line_ranges,
        direction=direction,
    )


def _find_moved_block_by_id(diff: DiffResult, move_id: int) -> Optional[MovedBlock]:
    for mb in diff.moved_blocks:
        if mb.move_id == move_id:
            return mb
    return None


def _active_moved_block(
    handle: DiffSessionHandle,
    diff: DiffResult,
    side: str,
    caret_line: int,
) -> Optional[MovedBlock]:
    active = find_active_hunk(
        diff=diff,
        side=side,
        caret_line=caret_line,
        remembered_anchor_hunk_id=handle.remembered_anchor_hunk_id,
    )
    if active is not None and active.move_id is not None:
        return _find_moved_block_by_id(diff, active.move_id)
    for mb in diff.moved_blocks:
        span = mb.left if side == "left" else mb.right
        if not span.is_empty and span.start <= caret_line < span.end:
            return mb
    return None


def _find_fold_at_cursor(
    handle: DiffSessionHandle,
    view: sublime.View,
) -> Optional[UnchangedFold]:
    side = handle.side_for_view(int(view.id()))
    if side is None:
        return None
    caret = _caret_line(view)
    for fold in handle.renderer.active_folds:
        s, e = (
            (fold.left_start, fold.left_end)
            if side == "left"
            else (
                fold.right_start,
                fold.right_end,
            )
        )
        if s <= caret <= e:
            return fold
    return None


def _find_fold_by_id(handle: DiffSessionHandle, fold_id: str) -> Optional[UnchangedFold]:
    for fold in handle.renderer.active_folds:
        if fold.fold_id == fold_id:
            return fold
    return None


def _apply_fold_action(handle: DiffSessionHandle, fold: UnchangedFold, action: str) -> None:
    if action == "expand":
        updated = None
    else:
        updated = apply_incremental_reveal(
            fold=fold,
            direction=action,
            step=handle.controller.settings.unchanged_expand_step,
            min_hidden_lines=handle.controller.settings.unchanged_min_hidden_lines,
        )

    if updated is None:
        handle.sticky_unfolded_keys.add(fold.key)
        handle.reveal_overrides.pop(fold.key, None)
        if handle.left_view.is_valid():
            handle.left_view.unfold(line_region(handle.left_view, fold.left_start, fold.left_end))
        if handle.right_view.is_valid():
            handle.right_view.unfold(
                line_region(handle.right_view, fold.right_start, fold.right_end)
            )
    else:
        handle.reveal_overrides[fold.key] = (updated.top_revealed, updated.bottom_revealed)

    handle.controller.schedule_diff(immediate=True)


def _handle_fold_navigate(handle: DiffSessionHandle, href: str) -> None:
    if ":" not in href or not handle.is_valid():
        return
    action, fold_id = href.split(":", 1)
    fold = _find_fold_by_id(handle, fold_id)
    if fold is None:
        return
    if action in ("expand", "above", "below"):
        _apply_fold_action(handle, fold, action)


def _handle_copy_href(handle: DiffSessionHandle, target_side: str, hunk_id: int) -> None:
    diff = handle.controller.last_diff_result
    if diff is None or not handle.is_valid():
        return
    direction = "left_to_right" if target_side == "right" else "right_to_left"
    plan = plan_hunk_copy(
        diff=diff,
        left_text=_read_text(handle.left_view),
        right_text=_read_text(handle.right_view),
        hunk_id=hunk_id,
        direction=direction,
    )
    _apply_edit_plan(handle, plan)


def _handle_move_navigate(handle: DiffSessionHandle, href: str) -> None:
    if not handle.is_valid():
        return
    diff = handle.controller.last_diff_result
    if diff is None:
        return
    parts = href.split(":")
    if len(parts) < 3:
        return
    action = parts[0]
    if action == "copy":
        target_side = parts[1]
        try:
            hunk_id = int(parts[2])
        except ValueError:
            return
        _handle_copy_href(handle, target_side, hunk_id)
        return

    try:
        move_id = int(parts[1])
    except ValueError:
        return
    side_arg = parts[2]
    mb = _find_moved_block_by_id(diff, move_id)
    if mb is None:
        return

    if action == "jump":
        target_side = side_arg if side_arg in ("left", "right") else "right"
        target_line = mb.right.start if target_side == "right" else mb.left.start
        target_hunk_id = mb.dst_hunk_id if target_side == "right" else mb.src_hunk_id
        _jump_to_line(handle, target_side, target_line, target_hunk_id, None, focus_pane=True)
    elif action == "changes":
        from_side = side_arg if side_arg in ("left", "right") else "left"
        view = handle.view_for_side(from_side)
        if mb.is_exact and not mb.is_reindented_only:
            sublime.status_message("Moved block is identical.")
            return
        handle.renderer.show_moved_block_popup(view, move_id, from_side)
    elif action == "apply_move":
        plan = plan_move_action(
            diff,
            _read_text(handle.left_view),
            _read_text(handle.right_view),
            move_id,
            "apply_move_left",
        )
        _apply_edit_plan(handle, plan)
    elif action == "revert_move":
        plan = plan_move_action(
            diff,
            _read_text(handle.left_view),
            _read_text(handle.right_view),
            move_id,
            "revert_move_right",
        )
        _apply_edit_plan(handle, plan)


def _handle_action_navigate(handle: DiffSessionHandle, href: str) -> None:
    if not handle.is_valid():
        return
    parts = href.split(":")
    if len(parts) == 3 and parts[0] == "copy":
        try:
            hunk_id = int(parts[2])
        except ValueError:
            return
        _handle_copy_href(handle, parts[1], hunk_id)


def wire_navigation_callbacks(handle: DiffSessionHandle) -> None:
    """Attach renderer annotation on_navigate callbacks onto ``handle``."""
    handle.renderer.on_fold_navigate = lambda href: _handle_fold_navigate(handle, href)
    handle.renderer.on_move_navigate = lambda href: _handle_move_navigate(handle, href)
    handle.renderer.on_action_navigate = lambda href: _handle_action_navigate(handle, href)


def _navigate_command(window: sublime.Window, direction: str) -> None:
    handle = _active_session(window)
    if handle is None:
        return
    diff = handle.controller.last_diff_result
    if diff is None:
        return
    side, view = _focused_side_and_view(handle, window)
    if not diff.hunks:
        sublime.status_message("No differences.")
        return
    nav = navigate_hunk(
        diff=diff,
        side=side,
        current_line=_caret_line(view),
        direction=direction,
        wrap=handle.controller.settings.wrap_hunk_navigation,
        active_anchor_hunk_id=handle.remembered_anchor_hunk_id,
    )
    if nav.hunk_id is not None:
        _jump_to_line(handle, side, nav.target_line, nav.hunk_id, nav.remembered_anchor_hunk_id)
    if nav.wrapped_notice:
        sublime.status_message(nav.wrapped_notice)


def _copy_hunk_command(window: sublime.Window, direction: str) -> None:
    handle = _active_session(window)
    if handle is None:
        return
    diff = handle.controller.last_diff_result
    if diff is None:
        return
    target_side = "right" if direction == "left_to_right" else "left"
    target_view = handle.view_for_side(target_side)
    if target_view.is_read_only():
        label = "Right" if target_side == "right" else "Left"
        sublime.status_message(f"{label} Pane is read-only; cannot copy hunk.")
        return
    plan = _plan_copy_for_selection(handle, diff, direction)
    _apply_edit_plan(handle, plan)


def _copy_all_command(window: sublime.Window, direction: str) -> None:
    handle = _active_session(window)
    if handle is None:
        return
    diff = handle.controller.last_diff_result
    if diff is None:
        return
    target_side = "right" if direction == "left_to_right" else "left"
    target_view = handle.view_for_side(target_side)
    label = "Right" if target_side == "right" else "Left"
    if target_view.is_read_only():
        sublime.status_message(f"{label} Pane is read-only; cannot copy all hunks.")
        return
    if not diff.hunks:
        sublime.status_message("No differences to copy.")
        return
    if handle.controller.settings.confirm_copy_all:
        count = len(diff.hunks)
        noun = "hunk" if count == 1 else "hunks"
        if not sublime.ok_cancel_dialog(
            f"Copy all {count} {noun} to {label} Pane?",
            f"Copy All to {label}",
        ):
            return
    plan = plan_copy_all(
        diff=diff,
        left_text=_read_text(handle.left_view),
        right_text=_read_text(handle.right_view),
        direction=direction,
    )
    _apply_edit_plan(handle, plan)


def _move_action_command(window: sublime.Window, action: str) -> None:
    handle = _active_session(window)
    if handle is None:
        return
    diff = handle.controller.last_diff_result
    if diff is None:
        return
    target_side = "right" if action in ("copy_inner_right", "revert_move_right") else "left"
    target_view = handle.view_for_side(target_side)
    if target_view.is_read_only():
        label = "Right" if target_side == "right" else "Left"
        sublime.status_message(f"{label} Pane is read-only; cannot apply move action.")
        return
    side, view = _focused_side_and_view(handle, window)
    mb = _active_moved_block(handle, diff, side, _caret_line(view))
    if mb is None:
        sublime.status_message("Place cursor inside a moved block first.")
        return
    plan = plan_move_action(
        diff=diff,
        left_text=_read_text(handle.left_view),
        right_text=_read_text(handle.right_view),
        move_id=mb.move_id,
        action=action,
    )
    _apply_edit_plan(handle, plan)


def _copy_line_endings_command(window: sublime.Window, target_side: str) -> None:
    handle = _active_session(window)
    if handle is None:
        return
    src_side = "left" if target_side == "right" else "right"
    src_view = handle.view_for_side(src_side)
    dst_view = handle.view_for_side(target_side)
    if dst_view.is_read_only():
        label = "Right" if target_side == "right" else "Left"
        sublime.status_message(f"{label} Pane is read-only; cannot copy line endings.")
        return
    eol = src_view.line_endings()
    if eol:
        dst_view.set_line_endings(eol)
    if handle.proxy_for_side(target_side) is not None:
        mark_proxy_modified(handle, target_side)
    handle.controller.schedule_diff(immediate=True)
    sublime.status_message(f"Copied line endings ({eol}) to {target_side.capitalize()} Pane.")


def _toggle_command(window: sublime.Window, name: str) -> None:
    handle = _active_session(window)
    if handle is None:
        return
    handle.controller.toggle(name)


def _is_target_writable(window: sublime.Window, target_side: str) -> bool:
    handle = _active_session(window)
    if handle is None:
        return False
    return not handle.view_for_side(target_side).is_read_only()


def _is_active_pane_writable(window: sublime.Window) -> bool:
    handle = _active_session(window)
    if handle is None:
        return False
    _side, view = _focused_side_and_view(handle, window)
    return not view.is_read_only()


def _has_active_session(window: sublime.Window) -> bool:
    return _active_session(window) is not None


def _active_session_for_view(view: sublime.View) -> Optional[DiffSessionHandle]:
    handle = get_registry().get_by_view(int(view.id()))
    if handle is None or handle.is_closing or not handle.is_valid():
        return None
    return handle


def _has_active_session_for_view(view: sublime.View) -> bool:
    return _active_session_for_view(view) is not None


def _has_moved_blocks(window: sublime.Window) -> bool:
    handle = _active_session(window)
    if handle is None:
        return False
    diff = handle.controller.last_diff_result
    return bool(diff is not None and diff.moved_blocks)


def _has_moved_blocks_for_view(view: sublime.View) -> bool:
    handle = _active_session_for_view(view)
    if handle is None:
        return False
    diff = handle.controller.last_diff_result
    return bool(diff is not None and diff.moved_blocks)


def _has_active_folds(window: sublime.Window) -> bool:
    handle = _active_session(window)
    if handle is None:
        return False
    return bool(handle.renderer.active_folds)


def _has_active_folds_for_view(view: sublime.View) -> bool:
    handle = _active_session_for_view(view)
    if handle is None:
        return False
    return bool(handle.renderer.active_folds)


# ---------------------------------------------------------------------------
# Entry-point and session commands (1–10)
# ---------------------------------------------------------------------------


class SublimeDiffEditorCompareFilesCommand(sublime_plugin.ApplicationCommand):
    """Compare two on-disk files from CLI (left/right) or Side Bar (files)."""

    def run(  # type: ignore[override]
        self,
        left: Optional[str] = None,
        right: Optional[str] = None,
        files: Optional[List[str]] = None,
    ) -> None:
        if left and right:
            left_path, right_path = left, right
        elif files and len(files) == 2:
            left_path, right_path = files[0], files[1]
        elif files and len(files) > 2:
            sublime.status_message("Select exactly 2 files to compare.")
            return
        else:
            sublime.status_message("Select 2 files or provide 'left' and 'right' paths.")
            return
        _open_session(
            origin_window=sublime.active_window(),
            left_spec=SourceSpec(kind="file", path=left_path),
            right_spec=SourceSpec(kind="file", path=right_path),
        )

    def is_visible(
        self,
        left: Optional[str] = None,
        right: Optional[str] = None,
        files: Optional[List[str]] = None,
    ) -> bool:
        if files is None:
            return True
        return len(files) == 2


class SublimeDiffEditorCompareActiveWithCommand(sublime_plugin.WindowCommand):
    """Compare active (or tab-context clicked) view against another open view."""

    def run(self, group: int = -1, index: int = -1) -> None:
        active = self.window.active_view()
        clicked = _view_from_tab_args(self.window, group, index)
        if active is None or clicked is None:
            sublime.status_message("No active view to compare.")
            return

        # Tab context click on a different tab compares active vs clicked directly.
        if group >= 0 and index >= 0 and int(clicked.id()) != int(active.id()):
            _open_session(self.window, _spec_from_view(active), _spec_from_view(clicked))
            return

        candidates = _candidate_views_for_picker(self.window, active)
        if not candidates:
            sublime.status_message("No other open views to compare with.")
            return
        if len(candidates) == 1:
            _open_session(self.window, _spec_from_view(active), _spec_from_view(candidates[0]))
            return

        items = _format_picker_items(self.window, candidates)

        def _on_select(idx: int) -> None:
            if idx < 0 or idx >= len(candidates):
                return
            target = candidates[idx]
            if active.is_valid() and target.is_valid():
                _open_session(self.window, _spec_from_view(active), _spec_from_view(target))

        self.window.show_quick_panel(items, _on_select)


class SublimeDiffEditorCompareWithSavedCommand(sublime_plugin.WindowCommand):
    """Compare active (or tab-context) file view against its saved-on-disk snapshot."""

    def run(self, group: int = -1, index: int = -1) -> None:
        target = _view_from_tab_args(self.window, group, index)
        if target is None or not target.is_valid():
            sublime.status_message("No view to compare with saved version.")
            return
        fpath = target.file_name()
        if not fpath or not os.path.isfile(fpath):
            sublime.status_message("View is not backed by an existing file on disk.")
            return
        syntax = str(target.settings().get("syntax") or "")
        left_spec = SourceSpec(
            kind="saved_snapshot",
            path=fpath,
            syntax=syntax,
            line_endings=target.line_endings(),
            encoding=target.encoding(),
            read_only=True,
            label=f"[Saved] {os.path.basename(fpath)}",
        )
        right_spec = SourceSpec(kind="origin_view", origin_view=target)
        _open_session(
            origin_window=self.window,
            left_spec=left_spec,
            right_spec=right_spec,
            is_saved_snapshot_session=True,
        )

    def is_enabled(self, group: int = -1, index: int = -1) -> bool:
        target = _view_from_tab_args(self.window, group, index)
        if target is None:
            return False
        fpath = target.file_name()
        return bool(fpath and os.path.isfile(fpath))

    def is_visible(self, group: int = -1, index: int = -1) -> bool:
        return self.is_enabled(group=group, index=index)


class SublimeDiffEditorSelectForCompareCommand(sublime_plugin.WindowCommand):
    """Stage a file or open view as the Left Staged Comparison Source."""

    def run(
        self,
        files: Optional[List[str]] = None,
        group: int = -1,
        index: int = -1,
    ) -> None:
        if files and len(files) >= 1:
            fpath = files[0]
            staged = StagedComparisonSource(
                source_kind=SOURCE_KIND_FILE,
                file_name=fpath,
                window_id=int(self.window.id()),
                label=os.path.basename(fpath),
            )
            _set_staged(staged, self.window.active_view())
            return

        target = _view_from_tab_args(self.window, group, index)
        if target is None or not target.is_valid():
            sublime.status_message("No source selected for compare.")
            return
        staged = StagedComparisonSource(
            source_kind=SOURCE_KIND_FILE,
            file_name=target.file_name(),
            view_id=int(target.id()),
            window_id=int(self.window.id()),
            syntax=str(target.settings().get("syntax") or ""),
            line_endings=target.line_endings(),
            encoding=target.encoding(),
            label=_view_label(target),
        )
        _set_staged(staged, target)

    def is_visible(
        self,
        files: Optional[List[str]] = None,
        group: int = -1,
        index: int = -1,
    ) -> bool:
        if files is not None:
            return len(files) == 1
        return True


class SublimeDiffEditorCompareWithSelectedCommand(sublime_plugin.WindowCommand):
    """Pair the Staged Comparison Source (Left) with a second source (Right)."""

    def run(
        self,
        files: Optional[List[str]] = None,
        group: int = -1,
        index: int = -1,
    ) -> None:
        staged = get_registry().get_staged()
        if staged is None:
            sublime.status_message("Nothing staged for compare. Use 'Select for Compare' first.")
            return
        left_spec = _spec_from_staged(staged)
        if left_spec is None:
            _clear_staged()
            sublime.status_message("Staged comparison source is no longer available.")
            return

        right_spec: Optional[SourceSpec] = None
        if files and len(files) >= 1:
            right_spec = SourceSpec(kind="file", path=files[0])
        else:
            target = _view_from_tab_args(self.window, group, index)
            if target is not None and target.is_valid():
                right_spec = _spec_from_view(target)

        if right_spec is None:
            sublime.status_message("No target source to compare with staged source.")
            return

        _clear_staged()
        _open_session(self.window, left_spec, right_spec)

    def is_enabled(
        self,
        files: Optional[List[str]] = None,
        group: int = -1,
        index: int = -1,
    ) -> bool:
        return get_registry().get_staged() is not None

    def is_visible(
        self,
        files: Optional[List[str]] = None,
        group: int = -1,
        index: int = -1,
    ) -> bool:
        if get_registry().get_staged() is None:
            return False
        if files is not None:
            return len(files) == 1
        return True


class SublimeDiffEditorClearStagedCommand(sublime_plugin.WindowCommand):
    """Clear the global Staged Comparison Source."""

    def run(self) -> None:
        _clear_staged()

    def is_enabled(self) -> bool:
        return get_registry().get_staged() is not None

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorCompareSelectionsCommand(sublime_plugin.TextCommand):
    """Compare the first two selections in document order as editable Ephemeral Sources."""

    def run(self, edit: sublime.Edit) -> None:
        regs = [r for r in self.view.sel() if not r.empty()]
        if len(regs) < 2:
            sublime.status_message("Select two text regions to compare.")
            return
        ordered = sorted(regs, key=lambda r: (r.begin(), r.end()))
        first, second = ordered[0], ordered[1]
        name = _view_label(self.view)
        syntax = str(self.view.settings().get("syntax") or "")
        eol = self.view.line_endings()
        enc = self.view.encoding()

        l_row = int(self.view.rowcol(first.begin())[0]) + 1
        r_row = int(self.view.rowcol(second.begin())[0]) + 1
        left_spec = SourceSpec(
            kind="ephemeral",
            text=self.view.substr(first),
            syntax=syntax,
            line_endings=eol,
            encoding=enc,
            read_only=False,
            label=f"[Selection L{l_row}] {name}",
            source_kind=SOURCE_KIND_SELECTION,
        )
        right_spec = SourceSpec(
            kind="ephemeral",
            text=self.view.substr(second),
            syntax=syntax,
            line_endings=eol,
            encoding=enc,
            read_only=False,
            label=f"[Selection L{r_row}] {name}",
            source_kind=SOURCE_KIND_SELECTION,
        )
        _open_session(self.view.window(), left_spec, right_spec)

    def is_enabled(self) -> bool:
        return sum(1 for r in self.view.sel() if not r.empty()) >= 2

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorMarkSelectionCommand(sublime_plugin.TextCommand):
    """Stage the active text selection as a Staged Comparison Source."""

    def run(self, edit: sublime.Edit) -> None:
        sel = self.view.sel()
        reg = next((r for r in sel if not r.empty()), None)
        if reg is None:
            sublime.status_message("Select text to mark for compare.")
            return
        row = int(self.view.rowcol(reg.begin())[0]) + 1
        name = _view_label(self.view)
        win = self.view.window()
        staged = StagedComparisonSource(
            source_kind=SOURCE_KIND_SELECTION,
            view_id=int(self.view.id()),
            window_id=int(win.id()) if win is not None else None,
            text=self.view.substr(reg),
            syntax=str(self.view.settings().get("syntax") or ""),
            line_endings=self.view.line_endings(),
            encoding=self.view.encoding(),
            label=f"[Selection L{row}] {name}",
            selection_range=(reg.begin(), reg.end()),
        )
        _set_staged(staged, self.view)

    def is_enabled(self) -> bool:
        return any(not r.empty() for r in self.view.sel())

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorSwapPanesCommand(sublime_plugin.WindowCommand):
    """Exchange Left and Right Panes without losing edits."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is not None:
            swap_panes(handle)

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorCloseSessionCommand(sublime_plugin.WindowCommand):
    """Close the active Diff Session cleanly."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is not None:
            close_diff_session(handle, prompt_dirty=True)

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


# ---------------------------------------------------------------------------
# Navigation commands (11–17)
# ---------------------------------------------------------------------------


class SublimeDiffEditorNextHunkCommand(sublime_plugin.WindowCommand):
    """Jump to the next Hunk or Moved Block stop."""

    def run(self) -> None:
        _navigate_command(self.window, "next")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorPrevHunkCommand(sublime_plugin.WindowCommand):
    """Jump to the previous Hunk or Moved Block stop."""

    def run(self) -> None:
        _navigate_command(self.window, "prev")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorFirstHunkCommand(sublime_plugin.WindowCommand):
    """Jump to the first Hunk or Moved Block stop."""

    def run(self) -> None:
        _navigate_command(self.window, "first")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorLastHunkCommand(sublime_plugin.WindowCommand):
    """Jump to the last Hunk or Moved Block stop."""

    def run(self) -> None:
        _navigate_command(self.window, "last")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorJumpToHunkCommand(sublime_plugin.WindowCommand):
    """Show a quick panel listing all Hunks and Moved Block stops."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        diff = handle.controller.last_diff_result
        if diff is None or not diff.hunks:
            sublime.status_message("No differences.")
            return
        stops = build_nav_stops(diff)
        side, _view = _focused_side_and_view(handle, self.window)
        items = [
            [
                f"L{stop.left_line + 1} / R{stop.right_line + 1}  {stop.summary}",
                stop.kind.capitalize(),
            ]
            for stop in stops
        ]

        def _on_select(idx: int) -> None:
            if idx < 0 or idx >= len(stops) or not handle.is_valid():
                return
            stop = stops[idx]
            target_line = stop.left_line if side == "left" else stop.right_line
            _jump_to_line(handle, side, target_line, stop.hunk_id, None)

        self.window.show_quick_panel(items, _on_select)

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorJumpMovedCounterpartCommand(sublime_plugin.WindowCommand):
    """Bounce focus to the corresponding line of the active Moved Block counterpart."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        diff = handle.controller.last_diff_result
        if diff is None:
            return
        side, view = _focused_side_and_view(handle, self.window)
        caret = _caret_line(view)
        mb = _active_moved_block(handle, diff, side, caret)
        if mb is None:
            sublime.status_message("Cursor is not inside a moved block.")
            return
        target = counterpart_target_line(diff, mb.move_id, side, caret)
        if target is None:
            return
        target_side, target_line = target
        target_hunk_id = mb.dst_hunk_id if target_side == "right" else mb.src_hunk_id
        _jump_to_line(handle, target_side, target_line, target_hunk_id, None, focus_pane=True)

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return _has_moved_blocks(self.window)


class SublimeDiffEditorShowMovedChangesCommand(sublime_plugin.TextCommand):
    """Open the on-demand inner-diff popup for the Moved Block under the caret."""

    def run(self, edit: sublime.Edit) -> None:
        vid = int(self.view.id())
        handle = get_registry().get_by_view(vid)
        if handle is None or not handle.is_valid():
            return
        diff = handle.controller.last_diff_result
        side = handle.side_for_view(vid)
        if diff is None or side is None:
            return
        mb = _active_moved_block(handle, diff, side, _caret_line(self.view))
        if mb is None:
            sublime.status_message("Cursor is not inside a moved block.")
            return
        if mb.is_exact and not mb.is_reindented_only:
            sublime.status_message("Moved block is identical.")
            return
        handle.renderer.show_moved_block_popup(self.view, mb.move_id, side)

    def is_enabled(self) -> bool:
        return _has_active_session_for_view(self.view)

    def is_visible(self) -> bool:
        return _has_moved_blocks_for_view(self.view)


# ---------------------------------------------------------------------------
# Copy / revert / move / EOL commands (18–28)
# ---------------------------------------------------------------------------


class SublimeDiffEditorCopyHunkRightCommand(sublime_plugin.WindowCommand):
    """Copy the active (or selected) Hunk(s) from Left Pane to Right Pane."""

    def run(self) -> None:
        _copy_hunk_command(self.window, "left_to_right")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "right")

    def is_visible(self) -> bool:
        return _has_active_session(self.window)


class SublimeDiffEditorCopyHunkLeftCommand(sublime_plugin.WindowCommand):
    """Copy the active (or selected) Hunk(s) from Right Pane to Left Pane."""

    def run(self) -> None:
        _copy_hunk_command(self.window, "right_to_left")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "left")

    def is_visible(self) -> bool:
        return _has_active_session(self.window)


class SublimeDiffEditorRevertHunkCommand(sublime_plugin.WindowCommand):
    """Revert the active Hunk on the focused Pane from the other Pane."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        focused_side, _view = _focused_side_and_view(handle, self.window)
        direction = "right_to_left" if focused_side == "left" else "left_to_right"
        _copy_hunk_command(self.window, direction)

    def is_enabled(self) -> bool:
        return _is_active_pane_writable(self.window)

    def is_visible(self) -> bool:
        return _has_active_session(self.window)


class SublimeDiffEditorCopyAllRightCommand(sublime_plugin.WindowCommand):
    """Replace the entire Right Pane content with the Left Pane."""

    def run(self) -> None:
        _copy_all_command(self.window, "left_to_right")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "right")

    def is_visible(self) -> bool:
        return _has_active_session(self.window)


class SublimeDiffEditorCopyAllLeftCommand(sublime_plugin.WindowCommand):
    """Replace the entire Left Pane content with the Right Pane."""

    def run(self) -> None:
        _copy_all_command(self.window, "right_to_left")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "left")

    def is_visible(self) -> bool:
        return _has_active_session(self.window)


class SublimeDiffEditorCopyInnerChangesRightCommand(sublime_plugin.WindowCommand):
    """Sync inner edits/indentation of the active Moved Block to the Right Pane."""

    def run(self) -> None:
        _move_action_command(self.window, "copy_inner_right")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "right")

    def is_visible(self) -> bool:
        return _has_moved_blocks(self.window)


class SublimeDiffEditorCopyInnerChangesLeftCommand(sublime_plugin.WindowCommand):
    """Sync inner edits/indentation of the active Moved Block to the Left Pane."""

    def run(self) -> None:
        _move_action_command(self.window, "copy_inner_left")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "left")

    def is_visible(self) -> bool:
        return _has_moved_blocks(self.window)


class SublimeDiffEditorApplyMoveLeftCommand(sublime_plugin.WindowCommand):
    """Relocate the active Moved Block on the Left Pane in one atomic transaction."""

    def run(self) -> None:
        _move_action_command(self.window, "apply_move_left")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "left")

    def is_visible(self) -> bool:
        return _has_moved_blocks(self.window)


class SublimeDiffEditorRevertMoveRightCommand(sublime_plugin.WindowCommand):
    """Revert the active Moved Block back to its Left position on the Right Pane."""

    def run(self) -> None:
        _move_action_command(self.window, "revert_move_right")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "right")

    def is_visible(self) -> bool:
        return _has_moved_blocks(self.window)


class SublimeDiffEditorCopyLineEndingsRightCommand(sublime_plugin.WindowCommand):
    """Copy the Left Pane's line endings setting to the Right Pane."""

    def run(self) -> None:
        _copy_line_endings_command(self.window, "right")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "right")

    def is_visible(self) -> bool:
        return _has_active_session(self.window)


class SublimeDiffEditorCopyLineEndingsLeftCommand(sublime_plugin.WindowCommand):
    """Copy the Right Pane's line endings setting to the Left Pane."""

    def run(self) -> None:
        _copy_line_endings_command(self.window, "left")

    def is_enabled(self) -> bool:
        return _is_target_writable(self.window, "left")

    def is_visible(self) -> bool:
        return _has_active_session(self.window)


# ---------------------------------------------------------------------------
# Per-session toggle commands (29–34)
# ---------------------------------------------------------------------------


class SublimeDiffEditorToggleIgnoreWhitespaceCommand(sublime_plugin.WindowCommand):
    """Cycle ignore_whitespace (off -> trim -> all) for the active Diff Session."""

    def run(self) -> None:
        _toggle_command(self.window, "ignore_whitespace")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorToggleIgnoreBlankLinesCommand(sublime_plugin.WindowCommand):
    """Toggle ignore_blank_lines for the active Diff Session."""

    def run(self) -> None:
        _toggle_command(self.window, "ignore_blank_lines")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorToggleIgnoreLineEndingsCommand(sublime_plugin.WindowCommand):
    """Toggle ignore_line_endings for the active Diff Session."""

    def run(self) -> None:
        _toggle_command(self.window, "ignore_line_endings")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorToggleShowMovesCommand(sublime_plugin.WindowCommand):
    """Toggle Moved Block detection for the active Diff Session."""

    def run(self) -> None:
        _toggle_command(self.window, "show_moves")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorToggleHorizontalSyncCommand(sublime_plugin.WindowCommand):
    """Toggle horizontal scroll synchronization for the active Diff Session."""

    def run(self) -> None:
        _toggle_command(self.window, "sync_horizontal_scroll")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorToggleCollapseUnchangedCommand(sublime_plugin.WindowCommand):
    """Toggle symmetric Unchanged Fold collapsing for the active Diff Session."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        if handle.controller.toggles.collapse_unchanged:
            handle.sticky_unfolded_keys.clear()
            handle.reveal_overrides.clear()
        handle.controller.toggle("collapse_unchanged")

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


# ---------------------------------------------------------------------------
# Unchanged Fold commands (35–39)
# ---------------------------------------------------------------------------


class SublimeDiffEditorExpandFoldAtCursorCommand(sublime_plugin.TextCommand):
    """Symmetrically expand the Unchanged Fold at the cursor."""

    def run(self, edit: sublime.Edit) -> None:
        handle = get_registry().get_by_view(int(self.view.id()))
        if handle is None or not handle.is_valid():
            return
        fold = _find_fold_at_cursor(handle, self.view)
        if fold is None:
            sublime.status_message("No unchanged fold at cursor.")
            return
        _apply_fold_action(handle, fold, "expand")

    def is_enabled(self) -> bool:
        return _has_active_session_for_view(self.view)

    def is_visible(self) -> bool:
        return _has_active_folds_for_view(self.view)


class SublimeDiffEditorExpandFoldAboveCommand(sublime_plugin.TextCommand):
    """Reveal unchanged_expand_step lines from the top of the fold at the cursor."""

    def run(self, edit: sublime.Edit) -> None:
        handle = get_registry().get_by_view(int(self.view.id()))
        if handle is None or not handle.is_valid():
            return
        fold = _find_fold_at_cursor(handle, self.view)
        if fold is None:
            sublime.status_message("No unchanged fold at cursor.")
            return
        _apply_fold_action(handle, fold, "above")

    def is_enabled(self) -> bool:
        return _has_active_session_for_view(self.view)

    def is_visible(self) -> bool:
        return _has_active_folds_for_view(self.view)


class SublimeDiffEditorExpandFoldBelowCommand(sublime_plugin.TextCommand):
    """Reveal unchanged_expand_step lines from the bottom of the fold at the cursor."""

    def run(self, edit: sublime.Edit) -> None:
        handle = get_registry().get_by_view(int(self.view.id()))
        if handle is None or not handle.is_valid():
            return
        fold = _find_fold_at_cursor(handle, self.view)
        if fold is None:
            sublime.status_message("No unchanged fold at cursor.")
            return
        _apply_fold_action(handle, fold, "below")

    def is_enabled(self) -> bool:
        return _has_active_session_for_view(self.view)

    def is_visible(self) -> bool:
        return _has_active_folds_for_view(self.view)


class SublimeDiffEditorExpandAllFoldsCommand(sublime_plugin.WindowCommand):
    """Expand all plugin-owned Unchanged Folds and mark them sticky."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        for fold in handle.renderer.active_folds:
            handle.sticky_unfolded_keys.add(fold.key)
            handle.reveal_overrides.pop(fold.key, None)
            if handle.left_view.is_valid():
                handle.left_view.unfold(
                    line_region(handle.left_view, fold.left_start, fold.left_end)
                )
            if handle.right_view.is_valid():
                handle.right_view.unfold(
                    line_region(handle.right_view, fold.right_start, fold.right_end)
                )
        handle.controller.schedule_diff(immediate=True)

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return _has_active_folds(self.window)


class SublimeDiffEditorRefoldUnchangedCommand(sublime_plugin.WindowCommand):
    """Clear sticky manual unfolds and refold eligible unchanged regions."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        handle.sticky_unfolded_keys.clear()
        handle.reveal_overrides.clear()
        if not handle.controller.toggles.collapse_unchanged:
            handle.controller.toggles.collapse_unchanged = True
        handle.controller.schedule_diff(immediate=True)

    def is_enabled(self) -> bool:
        return _has_active_session(self.window)

    def is_visible(self) -> bool:
        return self.is_enabled()


# ---------------------------------------------------------------------------
# Bridge Proxy, Saved-on-Disk, and internal commands (40–46)
# ---------------------------------------------------------------------------


class SublimeDiffEditorBridgeSaveCommand(sublime_plugin.TextCommand):
    """Commit Bridge Proxy edits back to the origin view on Ctrl+S / Cmd+S."""

    def run(self, edit: sublime.Edit) -> None:
        vid = int(self.view.id())
        handle = get_registry().get_by_view(vid)
        if handle is None or not handle.is_valid():
            return
        side = handle.side_for_view(vid)
        if side is None or handle.proxy_for_side(side) is None:
            return
        commit_proxy_to_origin(handle, side)


class SublimeDiffEditorReloadProxyFromOriginCommand(sublime_plugin.WindowCommand):
    """Reload the focused (or present) Bridge Proxy from its live origin view."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        side, _view = _focused_side_and_view(handle, self.window)
        if handle.proxy_for_side(side) is None:
            other = "right" if side == "left" else "left"
            if handle.proxy_for_side(other) is not None:
                side = other
            else:
                sublime.status_message("No Bridge Proxy in the active Diff Session.")
                return
        reload_proxy_from_origin(handle, side, confirm_if_dirty=True)

    def is_enabled(self) -> bool:
        handle = _active_session(self.window)
        if handle is None:
            return False
        return handle.left_proxy is not None or handle.right_proxy is not None

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorRefreshSavedSnapshotCommand(sublime_plugin.WindowCommand):
    """Refresh the read-only Saved-on-Disk Ephemeral Source from disk."""

    def run(self) -> None:
        handle = _active_session(self.window)
        if handle is None:
            return
        if not handle.is_saved_snapshot_session:
            sublime.status_message("Active session is not a Saved-on-Disk comparison.")
            return
        refresh_saved_snapshot(handle)

    def is_enabled(self) -> bool:
        handle = _active_session(self.window)
        return bool(handle is not None and handle.is_saved_snapshot_session)

    def is_visible(self) -> bool:
        return self.is_enabled()


class SublimeDiffEditorInitBufferCommand(sublime_plugin.TextCommand):
    """Internal sentinel command populating a Bridge Proxy or Ephemeral Source."""

    def run(self, edit: sublime.Edit, text: str = "") -> None:
        self.view.replace(edit, sublime.Region(0, self.view.size()), text)


class SublimeDiffEditorApplyEditsCommand(sublime_plugin.TextCommand):
    """Internal command applying descending non-overlapping edits in one undo step."""

    def run(self, edit: sublime.Edit, edits: Optional[List[List[Any]]] = None) -> None:
        if not edits:
            return
        normalized: List[Tuple[int, int, str]] = [
            (int(item[0]), int(item[1]), str(item[2])) for item in edits
        ]
        normalized.sort(key=lambda item: (item[0], item[1]), reverse=True)
        buf_size = int(self.view.size())
        for start, end, text in normalized:
            s = max(0, min(start, buf_size))
            e = max(s, min(end, buf_size))
            self.view.replace(edit, sublime.Region(s, e), text)


class SublimeDiffEditorTextNoopCommand(sublime_plugin.TextCommand):
    """Internal type-matched no-op target for on_text_command interception."""

    def run(self, edit: sublime.Edit) -> None:
        return


class SublimeDiffEditorWindowNoopCommand(sublime_plugin.WindowCommand):
    """Internal type-matched no-op target for on_window_command interception."""

    def run(self) -> None:
        return


__all__ = [
    "SublimeDiffEditorApplyEditsCommand",
    "SublimeDiffEditorApplyMoveLeftCommand",
    "SublimeDiffEditorBridgeSaveCommand",
    "SublimeDiffEditorClearStagedCommand",
    "SublimeDiffEditorCloseSessionCommand",
    "SublimeDiffEditorCompareActiveWithCommand",
    "SublimeDiffEditorCompareFilesCommand",
    "SublimeDiffEditorCompareSelectionsCommand",
    "SublimeDiffEditorCompareWithSavedCommand",
    "SublimeDiffEditorCompareWithSelectedCommand",
    "SublimeDiffEditorCopyAllLeftCommand",
    "SublimeDiffEditorCopyAllRightCommand",
    "SublimeDiffEditorCopyHunkLeftCommand",
    "SublimeDiffEditorCopyHunkRightCommand",
    "SublimeDiffEditorCopyInnerChangesLeftCommand",
    "SublimeDiffEditorCopyInnerChangesRightCommand",
    "SublimeDiffEditorCopyLineEndingsLeftCommand",
    "SublimeDiffEditorCopyLineEndingsRightCommand",
    "SublimeDiffEditorExpandAllFoldsCommand",
    "SublimeDiffEditorExpandFoldAboveCommand",
    "SublimeDiffEditorExpandFoldAtCursorCommand",
    "SublimeDiffEditorExpandFoldBelowCommand",
    "SublimeDiffEditorFirstHunkCommand",
    "SublimeDiffEditorInitBufferCommand",
    "SublimeDiffEditorJumpMovedCounterpartCommand",
    "SublimeDiffEditorJumpToHunkCommand",
    "SublimeDiffEditorLastHunkCommand",
    "SublimeDiffEditorMarkSelectionCommand",
    "SublimeDiffEditorNextHunkCommand",
    "SublimeDiffEditorPrevHunkCommand",
    "SublimeDiffEditorRefoldUnchangedCommand",
    "SublimeDiffEditorRefreshSavedSnapshotCommand",
    "SublimeDiffEditorReloadProxyFromOriginCommand",
    "SublimeDiffEditorRevertHunkCommand",
    "SublimeDiffEditorRevertMoveRightCommand",
    "SublimeDiffEditorSelectForCompareCommand",
    "SublimeDiffEditorShowMovedChangesCommand",
    "SublimeDiffEditorSwapPanesCommand",
    "SublimeDiffEditorTextNoopCommand",
    "SublimeDiffEditorToggleCollapseUnchangedCommand",
    "SublimeDiffEditorToggleHorizontalSyncCommand",
    "SublimeDiffEditorToggleIgnoreBlankLinesCommand",
    "SublimeDiffEditorToggleIgnoreLineEndingsCommand",
    "SublimeDiffEditorToggleIgnoreWhitespaceCommand",
    "SublimeDiffEditorToggleShowMovesCommand",
    "SublimeDiffEditorWindowNoopCommand",
    "wire_navigation_callbacks",
]
