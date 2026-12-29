"""Top-level Sublime Text 4 plugin entrypoint for Sublime Diff Editor."""

import importlib
import sys
from typing import Any, Dict, Tuple

import sublime

_RELOAD_ORDER: Tuple[str, ...] = (
    # core.* in topological dependency order
    "core",
    "core.version",
    "core.diff_engine.types",
    "core.diff_engine.cancel",
    "core.diff_engine.normalize",
    "core.diff_engine.line_diff",
    "core.diff_engine.heuristics",
    "core.diff_engine.intraline",
    "core.diff_engine.moves",
    "core.diff_engine.pipeline",
    "core.diff_engine",
    "core.ports",
    "core.alignment",
    "core.folding",
    "core.hunk_actions",
    "core.session_state",
    # st4.* in topological dependency order
    "st4",
    "st4.worker",
    "st4.registry",
    "st4.renderer",
    "st4.scroll_sync",
    "st4.bridge",
    "st4.host",
    "st4.listeners",
    "st4.commands",
)

_pkg_prefix = f"{__package__}." if __package__ else ""
for _module_name in _RELOAD_ORDER:
    _full_name = f"{_pkg_prefix}{_module_name}"
    if _full_name in sys.modules:
        importlib.reload(sys.modules[_full_name])

from .core.session_state import DEFAULT_SETTINGS_DICT, Settings, validate_settings  # noqa: E402
from .st4.bridge import PROXY_STATUS_KEY  # noqa: E402
from .st4.commands import (  # noqa: E402
    SublimeDiffEditorApplyEditsCommand,
    SublimeDiffEditorApplyMoveLeftCommand,
    SublimeDiffEditorBridgeSaveCommand,
    SublimeDiffEditorClearStagedCommand,
    SublimeDiffEditorCloseSessionCommand,
    SublimeDiffEditorCompareActiveWithCommand,
    SublimeDiffEditorCompareFilesCommand,
    SublimeDiffEditorCompareSelectionsCommand,
    SublimeDiffEditorCompareWithSavedCommand,
    SublimeDiffEditorCompareWithSelectedCommand,
    SublimeDiffEditorCopyAllLeftCommand,
    SublimeDiffEditorCopyAllRightCommand,
    SublimeDiffEditorCopyHunkLeftCommand,
    SublimeDiffEditorCopyHunkRightCommand,
    SublimeDiffEditorCopyInnerChangesLeftCommand,
    SublimeDiffEditorCopyInnerChangesRightCommand,
    SublimeDiffEditorCopyLineEndingsLeftCommand,
    SublimeDiffEditorCopyLineEndingsRightCommand,
    SublimeDiffEditorExpandAllFoldsCommand,
    SublimeDiffEditorExpandFoldAboveCommand,
    SublimeDiffEditorExpandFoldAtCursorCommand,
    SublimeDiffEditorExpandFoldBelowCommand,
    SublimeDiffEditorFirstHunkCommand,
    SublimeDiffEditorInitBufferCommand,
    SublimeDiffEditorJumpMovedCounterpartCommand,
    SublimeDiffEditorJumpToHunkCommand,
    SublimeDiffEditorLastHunkCommand,
    SublimeDiffEditorMarkSelectionCommand,
    SublimeDiffEditorNextHunkCommand,
    SublimeDiffEditorPrevHunkCommand,
    SublimeDiffEditorRefoldUnchangedCommand,
    SublimeDiffEditorRefreshSavedSnapshotCommand,
    SublimeDiffEditorReloadProxyFromOriginCommand,
    SublimeDiffEditorRevertHunkCommand,
    SublimeDiffEditorRevertMoveRightCommand,
    SublimeDiffEditorSelectForCompareCommand,
    SublimeDiffEditorShowMovedChangesCommand,
    SublimeDiffEditorSwapPanesCommand,
    SublimeDiffEditorTextNoopCommand,
    SublimeDiffEditorToggleCollapseUnchangedCommand,
    SublimeDiffEditorToggleHorizontalSyncCommand,
    SublimeDiffEditorToggleIgnoreBlankLinesCommand,
    SublimeDiffEditorToggleIgnoreLineEndingsCommand,
    SublimeDiffEditorToggleIgnoreWhitespaceCommand,
    SublimeDiffEditorToggleShowMovesCommand,
    SublimeDiffEditorWindowNoopCommand,
    wire_navigation_callbacks,
)
from .st4.host import rehydrate_sessions  # noqa: E402
from .st4.listeners import SublimeDiffEditorEventListener  # noqa: E402
from .st4.registry import (  # noqa: E402
    bump_unload_epoch,
    get_registry,
    set_settings,
    shutdown_worker_pool,
)

_SETTINGS_FILE = "SublimeDiffEditor.sublime-settings"
_SETTINGS_CHANGE_TAG = "sublime_diff_editor"


def _load_validated_settings() -> Settings:
    st_settings = sublime.load_settings(_SETTINGS_FILE)
    raw: Dict[str, Any] = {}
    for key in DEFAULT_SETTINGS_DICT:
        if st_settings.has(key):
            raw[key] = st_settings.get(key)
    validated, warnings = validate_settings(raw)
    for warning in warnings:
        print(warning)
    return validated


def _on_settings_changed() -> None:
    validated = _load_validated_settings()
    set_settings(validated)
    for handle in get_registry().all_sessions():
        if handle.is_closing:
            continue
        handle.renderer.update_settings(validated)
        handle.controller.apply_live_settings(validated)


def plugin_loaded() -> None:
    """Load settings, register live reload listener, and rehydrate open Diff Sessions."""
    validated = _load_validated_settings()
    set_settings(validated)

    st_settings = sublime.load_settings(_SETTINGS_FILE)
    st_settings.clear_on_change(_SETTINGS_CHANGE_TAG)
    st_settings.add_on_change(_SETTINGS_CHANGE_TAG, _on_settings_changed)

    reg = get_registry()
    rehydrated = rehydrate_sessions(registry=reg, settings=validated)
    for handle in rehydrated:
        wire_navigation_callbacks(handle)


def plugin_unloaded() -> None:
    """Tear down timers, workers, overlays, and listeners without closing user views."""
    bump_unload_epoch()

    st_settings = sublime.load_settings(_SETTINGS_FILE)
    st_settings.clear_on_change(_SETTINGS_CHANGE_TAG)

    reg = get_registry()
    for handle in reg.all_sessions():
        handle.scroll_sync.stop()
        token = handle.controller.active_cancel_token
        if token is not None:
            token.cancel()
        handle.renderer.clear()
        if handle.left_view.is_valid():
            handle.left_view.erase_status(PROXY_STATUS_KEY)
        if handle.right_view.is_valid():
            handle.right_view.erase_status(PROXY_STATUS_KEY)

    shutdown_worker_pool(wait=False)
    reg.clear()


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
    "SublimeDiffEditorEventListener",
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
    "plugin_loaded",
    "plugin_unloaded",
]
