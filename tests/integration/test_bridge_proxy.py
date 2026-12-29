"""Layer 2 integration tests for Bridge Proxy lifecycle and Saved-on-Disk refresh."""

import pytest

from plugin.core.diff_engine.pipeline import compute_diff
from plugin.core.session_state import (
    SOURCE_KIND_BRIDGE_PROXY,
    SOURCE_KIND_SAVED_SNAPSHOT,
    BridgeProxyState,
    SessionController,
    Settings,
    check_origin_divergence,
    compute_content_hash,
    decide_write_back,
    mark_orphaned,
    update_after_write_back,
)

from .fakes import (
    FakeView,
    FakeWindow,
    ManualTimerQueue,
    ManualWorkerQueue,
    RecordingRenderer,
)

pytestmark = pytest.mark.integration


def _init_bridge_proxy(
    origin_text: str = "def f():\n    return 1\n",
    origin_file_name: str = "/tmp/mod.py",
    origin_view_id: int = 100,
    proxy_view_id: int = 200,
):
    origin = FakeView(
        origin_view_id,
        text=origin_text,
        change_count=5,
        is_dirty=True,
        file_name=origin_file_name,
    )
    proxy = FakeView(
        proxy_view_id,
        text=origin_text,
        change_count=1,
        is_dirty=False,
        is_scratch=True,
        file_name=None,
        line_endings=origin.line_endings(),
        encoding=origin.encoding(),
    )
    state = BridgeProxyState(
        origin_view_id=origin.view_id(),
        origin_file_name=origin.file_name(),
        baseline_change_count=origin.change_count(),
        baseline_hash=compute_content_hash(origin.text()),
    )
    return origin, proxy, state


def test_local_proxy_edit_does_not_mutate_origin_and_writes_back_cleanly() -> None:
    origin, proxy, state = _init_bridge_proxy()
    original_text = origin.text()
    original_cc = origin.change_count()

    # Clean proxy write-back is a noop.
    assert (
        decide_write_back(
            state, proxy.text(), origin.is_valid(), origin.change_count(), origin.text()
        )
        == "noop"
    )

    # Local edit modifies only the proxy until explicit write-back.
    edited_text = "def f():\n    return 42\n"
    proxy.apply_edit(edited_text)
    state.local_dirty = True
    assert origin.text() == original_text
    assert origin.change_count() == original_cc
    assert check_origin_divergence(state, origin.change_count(), origin.text()) is False

    # Explicit save triggers write-back.
    assert (
        decide_write_back(
            state, proxy.text(), origin.is_valid(), origin.change_count(), origin.text()
        )
        == "write_back"
    )
    origin.apply_edit(proxy.text(), mark_dirty=False)
    mutated = update_after_write_back(
        state,
        post_save_change_count=origin.change_count(),
        post_save_text=origin.text(),
        submitted_text=proxy.text(),
    )
    assert mutated is False
    assert state.baseline_change_count == origin.change_count()
    assert state.baseline_hash == compute_content_hash(edited_text)
    assert state.local_dirty is False
    assert state.origin_modified is False


def test_origin_edit_surfaces_divergence_badge_and_conflict_decision() -> None:
    origin, proxy, state = _init_bridge_proxy()
    other = FakeView(300, text="def f():\n    return 0\n", file_name="/tmp/other.py")
    window = FakeWindow(window_id=2)
    window.set_view_index(other, 0, 0)
    window.set_view_index(proxy, 1, 0)
    timer = ManualTimerQueue()
    worker = ManualWorkerQueue()
    renderer = RecordingRenderer()
    controller = SessionController(
        session_id="bridge-1",
        left_view=other,
        right_view=proxy,
        window=window,
        timer=timer,
        worker=worker,
        renderer=renderer,
        settings=Settings(),
        diff_fn=compute_diff,
        right_source_kind=SOURCE_KIND_BRIDGE_PROXY,
        origin_view_id=origin.view_id(),
        origin_file_name=origin.file_name(),
    )
    controller.activate(unload_epoch=1)
    worker.complete_next()

    proxy_before = proxy.text()
    # Window A edits origin while Diff Session is open.
    origin.apply_edit("def f():\n    return 999\n")
    diverged = check_origin_divergence(state, origin.change_count(), origin.text())
    assert diverged is True
    state.origin_modified = True
    controller.origin_modified = True

    # Proxy text stays untouched while [Origin Modified] is surfaced in status bar.
    assert proxy.text() == proxy_before
    controller.schedule_diff(immediate=True)
    worker.complete_next()
    assert renderer.last_plan is not None
    assert "[Origin Modified]" in renderer.last_plan.right_status

    # Write-back detects divergence and returns "conflict".
    proxy.apply_edit("def f():\n    return 2\n")
    state.local_dirty = True
    assert (
        decide_write_back(
            state, proxy.text(), origin.is_valid(), origin.change_count(), origin.text()
        )
        == "conflict"
    )


def test_save_hook_formatter_pull_back_clears_origin_modified_and_refreshes_baseline() -> None:
    origin, proxy, state = _init_bridge_proxy()
    submitted = "def f():   \n    return 2"  # trailing whitespace + missing EOF newline
    formatted = "def f():\n    return 2\n"  # formatter trimmed WS and added EOF newline

    proxy.apply_edit(submitted)
    state.local_dirty = True
    assert (
        decide_write_back(
            state, proxy.text(), origin.is_valid(), origin.change_count(), origin.text()
        )
        == "write_back"
    )

    # Simulate write-back followed by origin save-hook formatter mutating origin buffer.
    origin.apply_edit(submitted, mark_dirty=True)
    origin.apply_edit(formatted, mark_dirty=False)
    state.origin_modified = True  # simulate listener flagging before pull-back completes

    needs_pullback = update_after_write_back(
        state,
        post_save_change_count=origin.change_count(),
        post_save_text=origin.text(),
        submitted_text=submitted,
    )
    assert needs_pullback is True
    assert state.origin_modified is False
    assert state.local_dirty is False

    # Pull formatted text back into proxy; origin and baseline now match cleanly.
    proxy.apply_edit(origin.text(), mark_dirty=False)
    assert proxy.text() == formatted
    assert check_origin_divergence(state, origin.change_count(), origin.text()) is False
    assert state.baseline_change_count == origin.change_count()
    assert state.baseline_hash == compute_content_hash(formatted)


def test_reload_proxy_from_origin_resets_baseline_and_clears_divergence() -> None:
    origin, proxy, state = _init_bridge_proxy()
    proxy.apply_edit("def f():\n    return 7\n")
    state.local_dirty = True
    origin.apply_edit("def f():\n    return 100\n")
    state.origin_modified = True
    assert check_origin_divergence(state, origin.change_count(), origin.text()) is True

    # Reload proxy from origin overwrites proxy and resets baseline & flags.
    proxy.apply_edit(origin.text(), mark_dirty=False)
    state.baseline_change_count = origin.change_count()
    state.baseline_hash = compute_content_hash(origin.text())
    state.origin_modified = False
    state.local_dirty = False

    assert proxy.text() == origin.text()
    assert check_origin_divergence(state, origin.change_count(), origin.text()) is False
    assert (
        decide_write_back(
            state, proxy.text(), origin.is_valid(), origin.change_count(), origin.text()
        )
        == "noop"
    )


def test_orphaned_file_backed_and_untitled_proxy_decisions() -> None:
    file_origin, file_proxy, file_state = _init_bridge_proxy(origin_file_name="/tmp/a.py")
    untitled_origin, untitled_proxy, untitled_state = _init_bridge_proxy(
        origin_file_name="", origin_view_id=101, proxy_view_id=201
    )
    untitled_state.origin_file_name = None

    file_origin.set_valid(False)
    mark_orphaned(file_state)
    assert file_state.orphaned is True
    assert file_state.origin_view_id is None
    assert decide_write_back(file_state, file_proxy.text(), False, 0, None) == "orphaned_file"

    untitled_origin.set_valid(False)
    mark_orphaned(untitled_state)
    assert untitled_state.orphaned is True
    assert untitled_state.origin_view_id is None
    assert (
        decide_write_back(untitled_state, untitled_proxy.text(), False, 0, None)
        == "orphaned_untitled"
    )


def test_saved_on_disk_auto_refresh_updates_left_snapshot_to_zero_hunks() -> None:
    disk_text = "alpha\nbeta\n"
    dirty_text = "alpha\nBETA_EDITED\n"
    origin = FakeView(100, text=dirty_text, change_count=3, is_dirty=True, file_name="/tmp/s.py")
    left_snapshot = FakeView(
        201,
        text=disk_text,
        is_read_only=True,
        is_scratch=True,
        file_name="/tmp/s.py",
    )
    right_proxy = FakeView(
        202,
        text=dirty_text,
        is_read_only=False,
        is_scratch=True,
        file_name=None,
    )
    state = BridgeProxyState(
        origin_view_id=origin.view_id(),
        origin_file_name=origin.file_name(),
        baseline_change_count=origin.change_count(),
        baseline_hash=compute_content_hash(origin.text()),
        is_saved_snapshot_session=True,
    )
    window = FakeWindow(window_id=3)
    window.set_view_index(left_snapshot, 0, 0)
    window.set_view_index(right_proxy, 1, 0)
    timer = ManualTimerQueue()
    worker = ManualWorkerQueue()
    renderer = RecordingRenderer()
    controller = SessionController(
        session_id="saved-1",
        left_view=left_snapshot,
        right_view=right_proxy,
        window=window,
        timer=timer,
        worker=worker,
        renderer=renderer,
        settings=Settings(),
        diff_fn=compute_diff,
        left_source_kind=SOURCE_KIND_SAVED_SNAPSHOT,
        right_source_kind=SOURCE_KIND_BRIDGE_PROXY,
        origin_view_id=origin.view_id(),
        origin_file_name=origin.file_name(),
    )

    controller.activate(unload_epoch=1)
    worker.complete_next()
    assert controller.last_diff_result is not None
    assert len(controller.last_diff_result.hunks) == 1
    assert renderer.last_plan is not None
    assert "[RO]" in renderer.last_plan.left_status

    # Simulate Ctrl+S on right_proxy: write-back to origin, save, then auto-refresh left snapshot.
    assert (
        decide_write_back(
            state, right_proxy.text(), origin.is_valid(), origin.change_count(), origin.text()
        )
        == "noop"
    )
    # Now user makes an edit in right_proxy and saves.
    updated_text = "alpha\nBETA_SAVED\n"
    right_proxy.apply_edit(updated_text)
    state.local_dirty = True
    assert (
        decide_write_back(
            state, right_proxy.text(), origin.is_valid(), origin.change_count(), origin.text()
        )
        == "write_back"
    )
    origin.apply_edit(updated_text, mark_dirty=False)
    update_after_write_back(state, origin.change_count(), origin.text(), updated_text)

    # Auto-refresh read-only Left Saved-on-Disk snapshot from newly saved disk content.
    left_snapshot.apply_edit(updated_text, mark_dirty=False)
    controller.schedule_diff(immediate=True)
    worker.complete_next()
    assert controller.last_diff_result is not None
    assert len(controller.last_diff_result.hunks) == 0
    assert renderer.last_plan is not None
    assert "No differences" in renderer.last_plan.left_status
