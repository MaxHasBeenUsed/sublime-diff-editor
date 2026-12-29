"""Layer 2 integration tests for SessionController lifecycle, scheduling, and commits."""

from dataclasses import replace
from typing import List, Optional, Tuple

import pytest

from plugin.core.diff_engine.cancel import CancelToken
from plugin.core.diff_engine.pipeline import compute_diff
from plugin.core.diff_engine.types import DiffOptions, DiffResult, Hunk, LineSpan
from plugin.core.session_state import (
    SESSION_METADATA_KEY,
    SOURCE_KIND_BRIDGE_PROXY,
    SOURCE_KIND_FILE,
    SOURCE_KIND_SAVED_SNAPSHOT,
    DiffPipelineState,
    SessionController,
    SessionLifecycleState,
    Settings,
    decide_single_pane_close,
)

from .fakes import (
    FakeView,
    FakeWindow,
    ManualTimerQueue,
    ManualWorkerQueue,
    RecordingRenderer,
)

pytestmark = pytest.mark.integration


def _make_session(
    left_text: str = "a\nb\nc\n",
    right_text: str = "a\nB\nc\n",
    left_loading: bool = False,
    right_loading: bool = False,
    settings: Optional[Settings] = None,
    diff_fn=compute_diff,
    left_source_kind: str = SOURCE_KIND_FILE,
    right_source_kind: str = SOURCE_KIND_FILE,
    unload_epoch: int = 1,
    session_id: str = "sess-1",
    same_buffer: bool = False,
) -> Tuple[
    SessionController,
    FakeView,
    FakeView,
    FakeWindow,
    ManualTimerQueue,
    ManualWorkerQueue,
    RecordingRenderer,
]:
    left = FakeView(10, text=left_text, is_loading=left_loading, file_name="/tmp/left.py")
    right = FakeView(20, text=right_text, is_loading=right_loading, file_name="/tmp/right.py")
    if same_buffer:
        left.link_same_buffer(right)
    window = FakeWindow(window_id=1, folders=["/tmp"])
    window.set_view_index(left, 0, 0)
    window.set_view_index(right, 1, 0)
    timer = ManualTimerQueue()
    worker = ManualWorkerQueue()
    renderer = RecordingRenderer()
    cfg = settings if settings is not None else Settings()
    controller = SessionController(
        session_id=session_id,
        left_view=left,
        right_view=right,
        window=window,
        timer=timer,
        worker=worker,
        renderer=renderer,
        settings=cfg,
        diff_fn=diff_fn,
        left_source_kind=left_source_kind,
        right_source_kind=right_source_kind,
        unload_epoch=unload_epoch,
    )
    return controller, left, right, window, timer, worker, renderer


def test_lifecycle_stays_loading_until_both_views_ready_then_closes_cleanly() -> None:
    controller, left, right, _window, timer, worker, renderer = _make_session(
        left_loading=True, right_loading=True
    )
    left.set_setting(SESSION_METADATA_KEY, {"session_id": "sess-1", "role": "left"})
    right.set_setting(SESSION_METADATA_KEY, {"session_id": "sess-1", "role": "right"})

    assert controller.lifecycle_state == SessionLifecycleState.LOADING
    assert controller.activate(unload_epoch=1) is False
    assert controller.lifecycle_state == SessionLifecycleState.LOADING
    assert worker.pending_count() == 0

    left.set_loading(False)
    assert controller.activate(unload_epoch=1) is False
    assert controller.lifecycle_state == SessionLifecycleState.LOADING

    right.set_loading(False)
    assert controller.activate(unload_epoch=1) is True
    assert controller.lifecycle_state == SessionLifecycleState.ACTIVE
    assert controller.pipeline_state == DiffPipelineState.COMPUTING
    # Initial open dispatches immediately (0 ms), bypassing debounce timer queue.
    assert timer.pending_count() == 0
    assert worker.pending_count() == 1

    # Queue an extra debounced edit before closing to verify cleanup cancels both timer & worker.
    right.apply_edit("a\nBB\nc\n")
    controller.on_buffer_modified(right.view_id())
    assert timer.pending_count() == 1

    controller.close(reason="user_closed")
    assert controller.lifecycle_state == SessionLifecycleState.CLOSED
    assert controller.pipeline_state == DiffPipelineState.IDLE
    assert timer.pending_count() == 0
    assert renderer.cleared is True
    assert "sess-1" in worker.cancelled_sessions
    assert left.get_setting(SESSION_METADATA_KEY) is None
    assert right.get_setting(SESSION_METADATA_KEY) is None


def test_pipeline_state_transitions_idle_debouncing_computing_committing_idle() -> None:
    controller, _left, right, _window, timer, worker, renderer = _make_session()
    observed_states: List[DiffPipelineState] = []

    def _hook(event_name: str) -> None:
        if event_name == "apply_regions_and_annotations":
            observed_states.append(controller.pipeline_state)
            assert controller.is_committing is True

    renderer.commit_hook = _hook

    assert controller.pipeline_state == DiffPipelineState.IDLE
    assert controller.activate(unload_epoch=1) is True
    assert controller.pipeline_state == DiffPipelineState.COMPUTING
    assert worker.complete_next() is True
    assert observed_states == [DiffPipelineState.COMMITTING]
    assert controller.pipeline_state == DiffPipelineState.IDLE
    assert controller.is_committing is False

    # Typing edit goes IDLE -> DEBOUNCING -> COMPUTING -> COMMITTING -> IDLE.
    right.apply_edit("a\nBBB\nc\n")
    assert controller.on_buffer_modified(right.view_id()) is True
    assert controller.pipeline_state == DiffPipelineState.DEBOUNCING
    assert worker.pending_count() == 0

    timer.advance(149)
    assert controller.pipeline_state == DiffPipelineState.DEBOUNCING
    timer.advance(1)
    assert controller.pipeline_state == DiffPipelineState.COMPUTING
    assert worker.pending_count() == 1

    assert worker.complete_next() is True
    assert observed_states == [DiffPipelineState.COMMITTING, DiffPipelineState.COMMITTING]
    assert controller.pipeline_state == DiffPipelineState.IDLE


def test_adaptive_debounce_escalates_from_150_to_400_after_slow_diff() -> None:
    elapsed_box = [25.0]

    def _timed_diff(
        left_text: str,
        right_text: str,
        options: DiffOptions,
        token: CancelToken,
        left_eol: str,
        right_eol: str,
    ) -> DiffResult:
        res = compute_diff(left_text, right_text, options, token, left_eol, right_eol)
        return replace(res, elapsed_ms=elapsed_box[0])

    controller, _left, right, _window, timer, worker, _renderer = _make_session(
        settings=Settings(live_diff_debounce_ms=150),
        diff_fn=_timed_diff,
    )
    controller.activate(unload_epoch=1)
    assert worker.complete_next() is True
    assert controller.last_elapsed_ms == 25.0
    assert controller.compute_debounce_ms() == 150

    right.apply_edit("a\nB1\nc\n")
    controller.on_buffer_modified(right.view_id())
    assert timer.scheduled_delays[-1] == 150

    # Make the next diff finish in > 100 ms -> debounce escalates to 400 ms.
    elapsed_box[0] = 140.0
    timer.advance(150)
    assert worker.complete_next() is True
    assert controller.last_elapsed_ms == 140.0
    assert controller.compute_debounce_ms() == 400

    right.apply_edit("a\nB2\nc\n")
    controller.on_buffer_modified(right.view_id())
    assert timer.scheduled_delays[-1] == 400
    assert timer.advance(399) == 0
    assert worker.pending_count() == 0
    assert timer.advance(1) == 1
    assert worker.pending_count() == 1


def test_immediate_zero_ms_triggers_bypass_debounce() -> None:
    controller, _left, right, _window, timer, worker, _renderer = _make_session()
    controller.activate(unload_epoch=1)
    assert timer.pending_count() == 0
    assert worker.pending_count() == 1
    worker.complete_next()

    # Pending typing debounce is cancelled immediately when a toggle fires.
    right.apply_edit("a\n B \nc\n")
    controller.on_buffer_modified(right.view_id())
    assert timer.pending_count() == 1

    controller.toggle("ignore_whitespace")
    assert timer.pending_count() == 0
    assert worker.pending_count() == 1
    worker.complete_next()

    # Copy/revert immediate trigger also dispatches synchronously with zero timer wait.
    right.apply_edit("a\nb\nc\n")
    gen = controller.schedule_diff(immediate=True)
    assert gen is not None
    assert timer.pending_count() == 0
    assert worker.pending_count() == 1


def test_stale_change_count_drops_worker_result_without_rendering() -> None:
    controller, _left, right, _window, _timer, worker, renderer = _make_session()
    controller.activate(unload_epoch=1)
    assert worker.pending_count() == 1

    # Buffer mutates after snapshot was captured but before worker delivers result.
    right.apply_edit("a\nchanged_after_dispatch\nc\n")
    assert worker.complete_next() is True
    assert renderer.events == []
    assert controller.last_diff_result is None


def test_mid_flight_cancel_token_preemption_on_supersede() -> None:
    controller, _left, right, _window, timer, worker, renderer = _make_session()
    controller.activate(unload_epoch=1)
    gen1_job = worker.jobs[0]
    assert gen1_job.cancel_token.is_cancelled() is False

    # A new edit schedules a debounce; controller cancels gen 1's CancelToken immediately.
    right.apply_edit("a\nB2\nc\n")
    controller.on_buffer_modified(right.view_id())
    assert gen1_job.cancel_token.is_cancelled() is True

    # Fire debounce -> gen 2 submitted; worker slot preempts uncompleted gen 1.
    timer.advance(150)
    gen2_job = worker.jobs[1]
    assert gen2_job.generation == 2
    assert gen2_job.cancel_token.is_cancelled() is False
    assert (controller.session_id, 1) in worker.cancelled_generations

    controller.schedule_diff(immediate=True)
    assert gen2_job.cancel_token.is_cancelled() is True
    assert (controller.session_id, 2) in worker.cancelled_generations

    # Completing gen 1 (cancelled) must not render.
    assert worker.complete_by_index(0) is True
    assert renderer.events == []

    # Completing gen 3 (latest) renders cleanly.
    assert worker.complete_by_index(2) is True
    assert renderer.last_plan is not None
    assert renderer.last_plan.right_snapshot.text == "a\nB2\nc\n"


def test_out_of_order_worker_completion_rejects_older_generation() -> None:
    controller, _left, right, _window, _timer, worker, renderer = _make_session()
    controller.activate(unload_epoch=1)
    gen1_snapshot_text = right.text()

    # Precompute gen 1 result before it is cancelled, simulating a worker thread already done.
    stale_result = DiffResult(
        hunks=(Hunk(hunk_id=0, kind="modify", left=LineSpan(1, 2), right=LineSpan(1, 2)),),
        moved_blocks=(),
        left_line_count=3,
        right_line_count=3,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )

    right.apply_edit("a\nb\nc\n")
    controller.schedule_diff(immediate=True)
    assert len(worker.jobs) == 2

    # Newer gen 2 completes FIRST with 0 hunks.
    assert worker.complete_by_index(1) is True
    assert controller.last_diff_result is not None
    assert len(controller.last_diff_result.hunks) == 0
    assert len(renderer.plans) == 1
    renderer.reset_events()

    # Older gen 1 finishes AFTER gen 2 with a non-cancelled stale result; must be rejected.
    assert worker.complete_with_result(0, stale_result) is True
    assert renderer.events == []
    assert controller.last_diff_result is not None
    assert len(controller.last_diff_result.hunks) == 0
    assert gen1_snapshot_text != right.text()


def test_unload_epoch_mismatch_drops_stale_commit_and_timer() -> None:
    controller, _left, right, _window, timer, worker, renderer = _make_session(unload_epoch=5)
    controller.activate(unload_epoch=5)
    assert worker.pending_count() == 1

    # Simulate plugin_unloaded() incrementing global unload epoch.
    controller.unload_epoch = 6
    assert worker.complete_next() is True
    assert renderer.events == []
    assert controller.last_diff_result is None

    # A debounced timer queued under epoch 6 must also abort if epoch bumps to 7.
    right.apply_edit("a\nX\nc\n")
    controller.on_buffer_modified(right.view_id())
    assert timer.pending_count() == 1
    controller.unload_epoch = 7
    timer.advance(150)
    assert worker.pending_count() == 0
    assert len(worker.jobs) == 1
    assert renderer.events == []


def test_atomic_eight_step_commit_ordering_and_status_cache() -> None:
    controller, left, _right, _window, _timer, worker, renderer = _make_session()
    left.set_caret_line(2)
    left.set_line_height(18.0)

    controller.activate(unload_epoch=1)
    # Clear pre-commit dispatch geometry reads (viewport-first intraline hint).
    left.geometry_events.clear()
    assert worker.complete_next() is True

    assert renderer.events == [
        "apply_regions_and_annotations",
        "reconcile_folds",
        "update_alignment_gaps",
        "rebuild_anchor_map",
        "sync_viewport_and_peer",
        "update_status_bar",
    ]
    # Step 2 captured caret line & pre-commit layout y before calling renderer step 3.
    assert left.geometry_events == ["caret_line", "text_to_layout:2"]
    assert renderer.sync_calls == [("left", 2, 36.0)]

    # Re-running an identical diff suppresses duplicate update_status_bar IPC (Step 8 cache).
    renderer.reset_events()
    controller.schedule_diff(immediate=True)
    assert worker.complete_next() is True
    assert renderer.events == [
        "apply_regions_and_annotations",
        "reconcile_folds",
        "update_alignment_gaps",
        "rebuild_anchor_map",
        "sync_viewport_and_peer",
    ]


def test_same_buffer_deduplicates_modified_events_and_shows_badge() -> None:
    controller, left, right, _window, timer, worker, renderer = _make_session(
        left_text="line1\nline2\n",
        right_text="line1\nline2\n",
        same_buffer=True,
    )
    assert left.buffer_id() == right.buffer_id()

    controller.activate(unload_epoch=1)
    worker.complete_next()
    assert renderer.last_plan is not None
    assert "[Same Buffer]" in renderer.last_plan.left_status
    assert "[Same Buffer]" in renderer.last_plan.right_status

    # Editing left updates linked right's change_count identically.
    left.apply_edit("line1\nline2_edited\n")
    assert left.change_count() == right.change_count()
    assert left.text() == right.text()

    # First notification schedules one debounced diff; peer notification for same cc is ignored.
    assert controller.on_buffer_modified(left.view_id()) is True
    assert controller.on_buffer_modified(right.view_id()) is False
    assert timer.pending_count() == 1

    # A new edit advances change_count and schedules again.
    right.apply_edit("line1\nline2_edited_2\n")
    assert controller.on_buffer_modified(right.view_id()) is True
    assert controller.on_buffer_modified(left.view_id()) is False
    assert timer.pending_count() == 1


def test_smart_single_pane_teardown_decisions_and_layout_collapse() -> None:
    controller, left, _right, window, _timer, _worker, _renderer = _make_session()
    controller.activate(unload_epoch=1)

    # Real file remaining -> collapse dedicated window to 1 column.
    action = decide_single_pane_close(SOURCE_KIND_FILE, remaining_is_dirty_proxy=False)
    assert action == "collapse_to_single"
    controller.close(reason="peer_closed")
    window.set_layout({"cols": [0.0, 1.0], "rows": [0.0, 1.0], "cells": [[0, 0, 1, 1]]})
    assert window.layout["cols"] == [0.0, 1.0]
    assert window.closed is False
    assert left.is_valid() is True

    # Dirty Bridge Proxy remaining -> prompt before closing window.
    assert decide_single_pane_close(SOURCE_KIND_BRIDGE_PROXY, remaining_is_dirty_proxy=True) == (
        "prompt_dirty_proxy_and_close"
    )
    # Clean Bridge Proxy or Ephemeral Source remaining -> close window directly.
    assert decide_single_pane_close(SOURCE_KIND_BRIDGE_PROXY, remaining_is_dirty_proxy=False) == (
        "close_window"
    )
    assert decide_single_pane_close(SOURCE_KIND_SAVED_SNAPSHOT, remaining_is_dirty_proxy=False) == (
        "close_window"
    )


def test_reentrancy_guard_ignores_on_buffer_modified_while_committing() -> None:
    controller, _left, right, _window, timer, worker, renderer = _make_session()
    hook_results: List[bool] = []

    def _reentrant_hook(event_name: str) -> None:
        if event_name == "reconcile_folds":
            assert controller.is_committing is True
            hook_results.append(controller.on_buffer_modified(right.view_id()))

    renderer.commit_hook = _reentrant_hook

    controller.activate(unload_epoch=1)
    assert worker.complete_next() is True
    assert hook_results == [False]
    assert timer.pending_count() == 0
    assert controller.is_committing is False

    # After commit exits, normal buffer modifications are accepted again.
    right.apply_edit("a\nB_after\nc\n")
    assert controller.on_buffer_modified(right.view_id()) is True
    assert timer.pending_count() == 1
