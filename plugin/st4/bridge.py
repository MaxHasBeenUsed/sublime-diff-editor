"""Bridge Proxy and Ephemeral Source lifecycle, undo guards, and write-back."""

import os
from typing import Callable, List, Optional, Set, Tuple

import sublime

from ..core.session_state import (
    BridgeProxyState,
    check_origin_divergence,
    compute_content_hash,
    decide_write_back,
    mark_orphaned,
    update_after_write_back,
)
from .registry import DiffSessionHandle, get_registry

INIT_COMMAND = "sublime_diff_editor_init_buffer"
APPLY_EDITS_COMMAND = "sublime_diff_editor_apply_edits"

INIT_GUARD_SETTING = "sublime_diff_editor.init_guarded"
BRIDGE_PROXY_SETTING = "sublime_diff_editor.is_bridge_proxy"
EPHEMERAL_SETTING = "sublime_diff_editor.is_ephemeral"
PROXY_STATUS_KEY = "sublime_diff_editor.bridge"

ORPHANED_NOTICE = "Origin view closed — Save As to keep changes"

_redoing_views: Set[int] = set()

ConflictOpener = Callable[[DiffSessionHandle, str, sublime.View, str], None]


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


def _replace_preserving_view_state(view: sublime.View, new_text: str) -> None:
    """Replace full buffer text in one atomic undoable edit keeping caret and viewport."""
    old_sel: List[Tuple[int, int]] = [(int(r.a), int(r.b)) for r in view.sel()]
    old_vp = view.viewport_position()
    view.run_command(
        APPLY_EDITS_COMMAND,
        {"edits": [[0, int(view.size()), new_text]]},
    )
    max_pos = int(view.size())
    sel = view.sel()
    sel.clear()
    for a, b in old_sel:
        sel.add(sublime.Region(min(a, max_pos), min(b, max_pos)))
    view.set_viewport_position((float(old_vp[0]), float(old_vp[1])), animate=False)


def _display_name(proxy: BridgeProxyState, view: Optional[sublime.View]) -> str:
    if proxy.origin_file_name:
        return os.path.basename(proxy.origin_file_name)
    if view is not None and view.is_valid():
        return view.name() or "untitled"
    return "untitled"


def populate_initial_buffer(
    view: sublime.View,
    text: str,
    name: Optional[str] = None,
    syntax: Optional[str] = None,
    line_endings: Optional[str] = None,
    encoding: Optional[str] = None,
    read_only: bool = False,
    is_bridge_proxy: bool = False,
    is_ephemeral: bool = False,
) -> None:
    """Populate a Bridge Proxy or Ephemeral Source via the sentinel init command."""
    view.set_scratch(True)
    if name:
        view.set_name(name)
    if syntax:
        view.assign_syntax(syntax)
    if read_only:
        view.set_read_only(False)

    view.run_command(INIT_COMMAND, {"text": text})
    settings = view.settings()
    settings.set(INIT_GUARD_SETTING, True)
    settings.set(BRIDGE_PROXY_SETTING, bool(is_bridge_proxy))
    settings.set(EPHEMERAL_SETTING, bool(is_ephemeral))

    if line_endings:
        view.set_line_endings(line_endings)
    if encoding and encoding != "Undefined":
        view.set_encoding(encoding)
    view.set_read_only(bool(read_only))

    sel = view.sel()
    sel.clear()
    sel.add(sublime.Region(0, 0))
    view.set_viewport_position((0.0, 0.0), animate=False)


def init_bridge_proxy_state(
    origin_view: sublime.View,
    is_saved_snapshot_session: bool = False,
) -> BridgeProxyState:
    """Create initial BridgeProxyState capturing origin baseline change_count and hash."""
    origin_text = _read_text(origin_view)
    return BridgeProxyState(
        origin_view_id=int(origin_view.id()),
        origin_file_name=origin_view.file_name(),
        baseline_change_count=int(origin_view.change_count()),
        baseline_hash=compute_content_hash(origin_text),
        origin_modified=False,
        local_dirty=False,
        orphaned=False,
        is_saved_snapshot_session=is_saved_snapshot_session,
    )


def should_block_undo_command(view: sublime.View, command_name: str) -> bool:
    """Return True if an undo/soft_undo command would cross the init sentinel."""
    if command_name not in ("undo", "soft_undo"):
        return False
    if not bool(view.settings().get(INIT_GUARD_SETTING, False)):
        return False
    cmd_name, _cmd_args, _cmd_cnt = view.command_history(0, True)
    if cmd_name is None or cmd_name == "" or cmd_name == INIT_COMMAND:
        sublime.status_message("Already at initial diff buffer state.")
        return True
    return False


def handle_post_undo_safety_net(
    view: sublime.View,
    handle: Optional[DiffSessionHandle] = None,
) -> bool:
    """Invoke redo if a programmatic undo stepped past the sentinel init command."""
    if not bool(view.settings().get(INIT_GUARD_SETTING, False)):
        return False
    vid = int(view.id())
    if vid in _redoing_views:
        return False
    redo_cmd, _redo_args, _redo_cnt = view.command_history(1, True)
    if redo_cmd != INIT_COMMAND:
        return False

    _redoing_views.add(vid)
    if handle is not None:
        handle.controller.is_undo_guarding = True
    try:
        view.run_command("redo")
    finally:
        if handle is not None:
            handle.controller.is_undo_guarding = False
        _redoing_views.discard(vid)
    sublime.status_message("Restored initial diff buffer (undo-past-init blocked).")
    return True


def _update_proxy_status(proxy_view: sublime.View, proxy: BridgeProxyState) -> None:
    if not proxy_view.is_valid():
        return
    if proxy.orphaned:
        proxy_view.set_status(PROXY_STATUS_KEY, ORPHANED_NOTICE)
    elif proxy.origin_modified:
        proxy_view.set_status(PROXY_STATUS_KEY, "Bridge: Origin modified")
    elif proxy.local_dirty:
        proxy_view.set_status(PROXY_STATUS_KEY, "Bridge: Unsaved edits (Ctrl+S writes back)")
    else:
        proxy_view.erase_status(PROXY_STATUS_KEY)


def mark_proxy_modified(handle: DiffSessionHandle, side: str) -> None:
    """Update local_dirty state when a Bridge Proxy buffer changes."""
    proxy = handle.proxy_for_side(side)
    if proxy is None or handle.controller.is_writing_back:
        return
    proxy_view = handle.view_for_side(side)
    if not proxy_view.is_valid():
        return
    proxy_text = _read_text(proxy_view)
    proxy.local_dirty = compute_content_hash(proxy_text) != proxy.baseline_hash
    _update_proxy_status(proxy_view, proxy)


def mark_origin_modified(handle: DiffSessionHandle, origin_view: sublime.View) -> None:
    """Flag [Origin Modified] when Window A's origin buffer diverges from baseline."""
    if handle.controller.is_writing_back:
        return
    origin_id = int(origin_view.id())
    origin_text = _read_text(origin_view)
    origin_cc = int(origin_view.change_count())

    updated = False
    for side in ("left", "right"):
        proxy = handle.proxy_for_side(side)
        if proxy is None or proxy.orphaned or proxy.origin_view_id != origin_id:
            continue
        diverged = check_origin_divergence(proxy, origin_cc, origin_text)
        proxy.origin_modified = diverged
        handle.controller.origin_modified = diverged
        _update_proxy_status(handle.view_for_side(side), proxy)
        updated = True

    if updated and handle.controller.last_diff_result is not None:
        handle.controller.schedule_diff(immediate=False)


def _handle_orphaned_file_save(
    proxy_view: sublime.View,
    proxy: BridgeProxyState,
    proxy_text: str,
) -> str:
    path = proxy.origin_file_name or ""
    label = os.path.basename(path) or "file"
    choice = sublime.yes_no_cancel_dialog(
        f"Origin view for '{label}' is closed.\n\n"
        f"Write changes directly to '{path}'?\n"
        "No = Save As..., Cancel = Keep editing",
        f"Write to {label}",
        "Save As...",
    )
    if choice == sublime.DIALOG_YES:
        try:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(proxy_text)
        except OSError as exc:
            sublime.error_message(f"Failed to write '{path}': {exc}")
            return "cancelled"
        proxy.baseline_hash = compute_content_hash(proxy_text)
        proxy.local_dirty = False
        _update_proxy_status(proxy_view, proxy)
        sublime.status_message(f"Wrote orphaned proxy changes to {label}.")
        return "written_to_disk"
    if choice == sublime.DIALOG_NO:
        proxy_view.set_scratch(False)
        proxy_view.run_command("prompt_save_as")
        return "save_as"
    return "cancelled"


def _handle_orphaned_untitled_save(proxy_view: sublime.View, proxy: BridgeProxyState) -> str:
    proxy_view.set_scratch(False)
    proxy.orphaned = True
    _update_proxy_status(proxy_view, proxy)
    sublime.status_message(ORPHANED_NOTICE)
    proxy_view.run_command("prompt_save_as")
    return "unlocked_save_as"


def commit_proxy_to_origin(
    handle: DiffSessionHandle,
    side: str,
    allow_overwrite: bool = False,
    on_open_conflict: Optional[ConflictOpener] = None,
) -> str:
    """Commit local Bridge Proxy edits back to Window A origin on explicit save."""
    proxy = handle.proxy_for_side(side)
    if proxy is None:
        return "not_proxy"
    proxy_view = handle.view_for_side(side)
    if not proxy_view.is_valid():
        return "invalid_proxy"

    proxy_text = _read_text(proxy_view)
    origin_view = _find_view_by_id(proxy.origin_view_id)
    origin_valid = origin_view is not None and origin_view.is_valid()
    origin_text = _read_text(origin_view) if origin_valid and origin_view is not None else None
    origin_cc = int(origin_view.change_count()) if origin_valid and origin_view is not None else 0

    decision = decide_write_back(
        state=proxy,
        proxy_text=proxy_text,
        origin_valid=origin_valid,
        origin_change_count=origin_cc,
        origin_text=origin_text,
    )

    if decision == "orphaned_file":
        return _handle_orphaned_file_save(proxy_view, proxy, proxy_text)

    if decision == "orphaned_untitled":
        return _handle_orphaned_untitled_save(proxy_view, proxy)

    if decision == "conflict" and not allow_overwrite:
        assert origin_view is not None
        label = _display_name(proxy, origin_view)
        choice = sublime.yes_no_cancel_dialog(
            f"Origin view '{label}' was modified since this diff opened.\n\n"
            "Yes = Overwrite Origin, No = Diff Proxy vs Origin, Cancel = Abort",
            "Overwrite Origin",
            "Diff Proxy vs Origin",
        )
        if choice == sublime.DIALOG_CANCEL:
            return "cancelled"
        if choice == sublime.DIALOG_NO:
            if on_open_conflict is not None:
                on_open_conflict(handle, side, origin_view, proxy_text)
            else:
                _open_conflict_session(handle, side, origin_view, proxy_text)
            return "conflict_diff_opened"
        # DIALOG_YES falls through to write-back overwrite.

    if decision == "noop":
        return "noop"

    assert origin_view is not None
    handle.controller.is_writing_back = True
    try:
        origin_was_ro = bool(origin_view.is_read_only())
        if origin_was_ro:
            sublime.status_message("Origin view is read-only; cannot write back.")
            return "read_only"

        _replace_preserving_view_state(origin_view, proxy_text)
        proxy_eol = proxy_view.line_endings()
        if proxy_eol:
            origin_view.set_line_endings(proxy_eol)
        proxy_enc = proxy_view.encoding()
        if proxy_enc and proxy_enc != "Undefined":
            origin_view.set_encoding(proxy_enc)

        if origin_view.file_name():
            origin_view.run_command("save")

        post_save_text = _read_text(origin_view)
        post_save_cc = int(origin_view.change_count())
        hook_mutated = update_after_write_back(
            state=proxy,
            post_save_change_count=post_save_cc,
            post_save_text=post_save_text,
            submitted_text=proxy_text,
        )
        if hook_mutated and proxy_view.is_valid():
            was_ro = bool(proxy_view.is_read_only())
            if was_ro:
                proxy_view.set_read_only(False)
            _replace_preserving_view_state(proxy_view, post_save_text)
            if was_ro:
                proxy_view.set_read_only(True)
    finally:
        handle.controller.is_writing_back = False

    handle.controller.origin_modified = False
    _update_proxy_status(proxy_view, proxy)

    if handle.is_saved_snapshot_session:
        refresh_saved_snapshot(handle)

    handle.controller.schedule_diff(immediate=True)
    label = _display_name(proxy, origin_view)
    if hook_mutated:
        sublime.status_message(f"Wrote back to {label} (pulled save-hook changes).")
        return "pulled_back"
    sublime.status_message(f"Wrote back to {label}.")
    return "written_back"


def _open_conflict_session(
    handle: DiffSessionHandle,
    side: str,
    origin_view: sublime.View,
    proxy_text: str,
) -> None:
    """Open a conflict Diff Session: Left = fresh origin proxy, Right = diverged proxy text."""
    from .host import SourceSpec, create_diff_session

    proxy_view = handle.view_for_side(side)
    label = os.path.basename(origin_view.file_name() or origin_view.name() or "untitled")
    syntax = str(origin_view.settings().get("syntax") or "")
    left_spec = SourceSpec(
        kind="origin_view",
        origin_view=origin_view,
        label=f"[Origin] {label}",
    )
    right_spec = SourceSpec(
        kind="ephemeral",
        text=proxy_text,
        syntax=syntax,
        line_endings=proxy_view.line_endings() if proxy_view.is_valid() else None,
        encoding=proxy_view.encoding() if proxy_view.is_valid() else None,
        read_only=True,
        label=f"[Diverged Proxy] {label}",
    )
    create_diff_session(handle.window, left_spec, right_spec)


def reload_proxy_from_origin(
    handle: DiffSessionHandle,
    side: str,
    confirm_if_dirty: bool = True,
) -> bool:
    """Reload a Bridge Proxy from its live origin view, resetting baseline and badges."""
    proxy = handle.proxy_for_side(side)
    if proxy is None or proxy.orphaned:
        sublime.status_message("Origin view is unavailable.")
        return False
    origin_view = _find_view_by_id(proxy.origin_view_id)
    if origin_view is None or not origin_view.is_valid():
        if proxy.origin_view_id is not None:
            transition_to_orphaned(handle, proxy.origin_view_id)
        return False
    proxy_view = handle.view_for_side(side)
    if not proxy_view.is_valid():
        return False

    if confirm_if_dirty and proxy.local_dirty:
        label = _display_name(proxy, origin_view)
        if not sublime.ok_cancel_dialog(
            f"Discard unsaved edits in Bridge Proxy and reload '{label}' from origin?",
            "Reload",
        ):
            return False

    origin_text = _read_text(origin_view)
    was_ro = bool(proxy_view.is_read_only())
    handle.controller.is_writing_back = True
    try:
        if was_ro:
            proxy_view.set_read_only(False)
        _replace_preserving_view_state(proxy_view, origin_text)
        proxy_eol = origin_view.line_endings()
        if proxy_eol:
            proxy_view.set_line_endings(proxy_eol)
        proxy_enc = origin_view.encoding()
        if proxy_enc and proxy_enc != "Undefined":
            proxy_view.set_encoding(proxy_enc)
        proxy_view.set_read_only(bool(origin_view.is_read_only()))
    finally:
        handle.controller.is_writing_back = False

    proxy.baseline_change_count = int(origin_view.change_count())
    proxy.baseline_hash = compute_content_hash(origin_text)
    proxy.origin_modified = False
    proxy.local_dirty = False
    handle.controller.origin_modified = False
    _update_proxy_status(proxy_view, proxy)
    handle.controller.schedule_diff(immediate=True)
    return True


def refresh_saved_snapshot(handle: DiffSessionHandle) -> bool:
    """Refresh the read-only Saved-on-Disk Ephemeral Source from disk."""
    if not handle.is_saved_snapshot_session:
        return False
    path = handle.saved_snapshot_path
    if not path:
        for proxy in (handle.left_proxy, handle.right_proxy):
            if proxy is not None and proxy.origin_file_name:
                path = proxy.origin_file_name
                break
    if not path or not os.path.isfile(path):
        sublime.status_message("Saved file is missing on disk.")
        return False

    snap_side = handle.saved_snapshot_side or "left"
    snap_view = handle.view_for_side(snap_side)
    if not snap_view.is_valid():
        return False

    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as fh:
            raw_text = fh.read()
    except OSError as exc:
        sublime.status_message(f"Failed to read '{os.path.basename(path)}': {exc}")
        return False

    normalized_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    handle.controller.is_writing_back = True
    try:
        snap_view.set_read_only(False)
        _replace_preserving_view_state(snap_view, normalized_text)
        snap_view.set_read_only(True)
    finally:
        handle.controller.is_writing_back = False

    handle.controller.schedule_diff(immediate=True)
    return True


def prompt_dirty_proxy_on_close(
    handle: DiffSessionHandle,
    side: str,
    can_cancel: bool = True,
) -> str:
    """Prompt Write Back / Discard (/ Cancel) when closing a dirty Bridge Proxy."""
    proxy = handle.proxy_for_side(side)
    if proxy is None:
        return "clean"
    proxy_view = handle.view_for_side(side)
    if not proxy.local_dirty:
        return "clean"

    label = _display_name(proxy, proxy_view)
    if not can_cancel:
        if proxy.orphaned and not proxy.origin_file_name:
            if sublime.ok_cancel_dialog(
                f"Origin view for '{label}' is closed and this proxy has unsaved edits.\n\n"
                "Save As before closing?",
                "Save As...",
            ):
                _handle_orphaned_untitled_save(proxy_view, proxy)
                return "save_as"
            return "discard"

        if sublime.ok_cancel_dialog(
            f"Write unsaved diff edits back to '{label}' before closing?",
            "Write Back",
        ):
            result = commit_proxy_to_origin(handle, side)
            if result in ("cancelled", "read_only"):
                return "discard"
            return "written_back"
        return "discard"

    if proxy.orphaned and not proxy.origin_file_name:
        choice = sublime.yes_no_cancel_dialog(
            f"Origin view for '{label}' is closed and this proxy has unsaved edits.\n\n"
            "Yes = Save As..., No = Discard, Cancel = Abort",
            "Save As...",
            "Discard",
        )
        if choice == sublime.DIALOG_YES:
            _handle_orphaned_untitled_save(proxy_view, proxy)
            return "cancelled"
        if choice == sublime.DIALOG_NO:
            return "discard"
        return "cancelled"

    choice = sublime.yes_no_cancel_dialog(
        f"Write unsaved diff edits back to '{label}' before closing?\n\n"
        "Yes = Write Back, No = Discard, Cancel = Abort",
        "Write Back",
        "Discard",
    )
    if choice == sublime.DIALOG_YES:
        result = commit_proxy_to_origin(handle, side)
        if result in ("cancelled", "read_only"):
            return "cancelled"
        return "written_back"
    if choice == sublime.DIALOG_NO:
        return "discard"
    return "cancelled"


def transition_to_orphaned(handle: DiffSessionHandle, origin_view_id: int) -> None:
    """Mark any Bridge Proxy linked to ``origin_view_id`` as orphaned."""
    changed = False
    for side in ("left", "right"):
        proxy = handle.proxy_for_side(side)
        if proxy is None or proxy.origin_view_id != origin_view_id:
            continue
        mark_orphaned(proxy)
        proxy_view = handle.view_for_side(side)
        if not proxy.origin_file_name and proxy_view.is_valid():
            # Unlock native Save As for orphaned untitled buffers so edits are never trapped.
            proxy_view.set_scratch(False)
        _update_proxy_status(proxy_view, proxy)
        changed = True

    if changed:
        handle.controller.transient_notice = ORPHANED_NOTICE
        get_registry().reindex_origin(handle)
        if handle.controller.last_diff_result is not None:
            handle.controller.schedule_diff(immediate=True)


__all__ = [
    "APPLY_EDITS_COMMAND",
    "BRIDGE_PROXY_SETTING",
    "EPHEMERAL_SETTING",
    "INIT_COMMAND",
    "INIT_GUARD_SETTING",
    "ORPHANED_NOTICE",
    "PROXY_STATUS_KEY",
    "commit_proxy_to_origin",
    "handle_post_undo_safety_net",
    "init_bridge_proxy_state",
    "mark_origin_modified",
    "mark_proxy_modified",
    "populate_initial_buffer",
    "prompt_dirty_proxy_on_close",
    "refresh_saved_snapshot",
    "reload_proxy_from_origin",
    "should_block_undo_command",
    "transition_to_orphaned",
]
