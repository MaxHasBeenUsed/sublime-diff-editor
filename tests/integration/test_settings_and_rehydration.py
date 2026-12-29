"""Layer 2 integration tests for hot-reload rehydration and settings isolation."""

from typing import Tuple

import pytest

from plugin.core.diff_engine.pipeline import compute_diff
from plugin.core.session_state import (
    SESSION_METADATA_KEY,
    SOURCE_KIND_BRIDGE_PROXY,
    SOURCE_KIND_FILE,
    BridgeProxyState,
    SessionController,
    SessionToggles,
    Settings,
    compute_content_hash,
    decide_write_back,
    find_rehydratable_pairs,
    mark_orphaned,
    serialize_session_metadata,
)

from .fakes import (
    FakeView,
    FakeWindow,
    ManualTimerQueue,
    ManualWorkerQueue,
    RecordingRenderer,
)

pytestmark = pytest.mark.integration


def _make_pair(
    session_id: str,
    left_id: int,
    right_id: int,
    left_text: str,
    right_text: str,
    settings: Settings,
) -> Tuple[
    SessionController,
    FakeView,
    FakeView,
    ManualTimerQueue,
    ManualWorkerQueue,
    RecordingRenderer,
]:
    left = FakeView(left_id, text=left_text, file_name=f"/tmp/{session_id}_l.py")
    right = FakeView(right_id, text=right_text, file_name=f"/tmp/{session_id}_r.py")
    window = FakeWindow(window_id=left_id)
    window.set_view_index(left, 0, 0)
    window.set_view_index(right, 1, 0)
    timer = ManualTimerQueue()
    worker = ManualWorkerQueue()
    renderer = RecordingRenderer()
    controller = SessionController(
        session_id=session_id,
        left_view=left,
        right_view=right,
        window=window,
        timer=timer,
        worker=worker,
        renderer=renderer,
        settings=settings,
        diff_fn=compute_diff,
    )
    return controller, left, right, timer, worker, renderer


def test_metadata_serialization_and_rehydration_pairing_rules() -> None:
    toggles = SessionToggles(ignore_whitespace="trim", show_moves=False, collapse_unchanged=True)

    valid_left = FakeView(1, text="a\n", file_name="/tmp/a.py")
    valid_right = FakeView(2, text="b\n", is_scratch=True)
    valid_left.set_setting(
        SESSION_METADATA_KEY,
        serialize_session_metadata(
            session_id="s-valid",
            role="left",
            source_kind=SOURCE_KIND_FILE,
            origin_view_id=None,
            origin_file_name="/tmp/a.py",
            toggles=toggles,
        ),
    )
    valid_right.set_setting(
        SESSION_METADATA_KEY,
        serialize_session_metadata(
            session_id="s-valid",
            role="right",
            source_kind=SOURCE_KIND_BRIDGE_PROXY,
            origin_view_id=999,  # missing after ST4 restart -> orphaned proxy
            origin_file_name="/tmp/orig.py",
            toggles=toggles,
        ),
    )

    # Incomplete single view (no right pane).
    single = FakeView(3, text="only\n")
    single.set_setting(
        SESSION_METADATA_KEY,
        serialize_session_metadata(
            "s-single", "left", SOURCE_KIND_FILE, None, "/tmp/s.py", toggles
        ),
    )

    # Duplicate role: two left panes and one right pane for the same session.
    dup_l1 = FakeView(4, text="l1\n")
    dup_l2 = FakeView(5, text="l2\n")
    dup_r = FakeView(6, text="r\n")
    dup_l1.set_setting(
        SESSION_METADATA_KEY,
        serialize_session_metadata("s-dup", "left", SOURCE_KIND_FILE, None, None, SessionToggles()),
    )
    dup_l2.set_setting(
        SESSION_METADATA_KEY,
        serialize_session_metadata("s-dup", "left", SOURCE_KIND_FILE, None, None, SessionToggles()),
    )
    dup_r.set_setting(
        SESSION_METADATA_KEY,
        serialize_session_metadata(
            "s-dup", "right", SOURCE_KIND_FILE, None, None, SessionToggles()
        ),
    )

    # Self-pair: same view_id passed twice with opposite roles.
    self_left_meta = serialize_session_metadata(
        "s-self", "left", SOURCE_KIND_FILE, None, None, SessionToggles()
    )
    self_right_meta = serialize_session_metadata(
        "s-self", "right", SOURCE_KIND_FILE, None, None, SessionToggles()
    )

    entries = [
        (valid_left.view_id(), valid_left.get_setting(SESSION_METADATA_KEY)),
        (valid_right.view_id(), valid_right.get_setting(SESSION_METADATA_KEY)),
        (single.view_id(), single.get_setting(SESSION_METADATA_KEY)),
        (dup_l1.view_id(), dup_l1.get_setting(SESSION_METADATA_KEY)),
        (dup_l2.view_id(), dup_l2.get_setting(SESSION_METADATA_KEY)),
        (dup_r.view_id(), dup_r.get_setting(SESSION_METADATA_KEY)),
        (77, self_left_meta),
        (77, self_right_meta),
    ]

    pairs = find_rehydratable_pairs(entries)
    assert [(lv, rv, lm["session_id"]) for lv, rv, lm, _rm in pairs] == [
        (1, 2, "s-valid"),
        (4, 6, "s-dup"),
    ]

    # Restored toggles match serialized payload.
    _lv, _rv, _lm, rm = pairs[0]
    restored = SessionToggles.from_dict(rm["toggles"])
    assert restored == toggles

    # Missing origin_view_id after restart transitions rehydrated Bridge Proxy to orphaned mode.
    open_view_ids = {1, 2, 3, 4, 5, 6}
    assert rm["source_kind"] == SOURCE_KIND_BRIDGE_PROXY
    assert rm["origin_view_id"] not in open_view_ids
    proxy_state = BridgeProxyState(
        origin_view_id=rm["origin_view_id"],
        origin_file_name=rm["origin_file_name"],
        baseline_change_count=0,
        baseline_hash=compute_content_hash(valid_right.text()),
    )
    mark_orphaned(proxy_state)
    assert proxy_state.orphaned is True
    assert decide_write_back(proxy_state, valid_right.text(), False, 0, None) == "orphaned_file"


def test_live_settings_reload_updates_live_fields_without_overwriting_toggles() -> None:
    initial_settings = Settings(
        max_alignment_gaps=10,
        live_diff_debounce_ms=150,
        ignore_whitespace="off",
        show_moves=True,
        collapse_unchanged=False,
    )
    # Construct 3 unequal non-line-0 hunks (>4-char separators avoid short-match bridging).
    left_text = "header_line\nX1\nseparator_one\nX2\nseparator_two\nX3\nfooter_line\n"
    right_text = "header_line\nY1\nZ1\nseparator_one\nY2\nZ2\nseparator_two\nY3\nZ3\nfooter_line\n"

    controller, _left, right, timer, worker, renderer = _make_pair(
        "s-live", 10, 20, left_text, right_text, initial_settings
    )
    controller.toggle("ignore_whitespace")  # "off" -> "trim"
    controller.toggle("collapse_unchanged")  # False -> True
    controller.activate(unload_epoch=1)
    worker.complete_next()
    assert renderer.last_plan is not None
    assert renderer.last_plan.gaps_paused is False

    # Reload global settings changing both live keys and new-session keys.
    updated_settings = Settings(
        max_alignment_gaps=2,
        live_diff_debounce_ms=300,
        ignore_whitespace="all",
        ignore_blank_lines=True,
        show_moves=False,
        collapse_unchanged=False,
    )
    controller.apply_live_settings(updated_settings)

    # Live settings updated immediately and triggered 0 ms re-diff.
    assert controller.settings is updated_settings
    assert timer.pending_count() == 0
    assert worker.pending_count() == 1
    worker.complete_next()
    assert renderer.last_plan is not None
    assert renderer.last_plan.gaps_paused is True
    assert "Alignment gaps paused (large diff)" in renderer.last_plan.left_status

    # Per-session toggles preserved (NOT overwritten by updated new-session settings).
    assert controller.toggles.ignore_whitespace == "trim"
    assert controller.toggles.ignore_blank_lines is False
    assert controller.toggles.show_moves is True
    assert controller.toggles.collapse_unchanged is True

    # Subsequent debounced edit uses new live_diff_debounce_ms = 300.
    right.apply_edit(right_text + "extra\n")
    controller.on_buffer_modified(right.view_id())
    assert timer.scheduled_delays[-1] == 300

    # A brand-new session opened after reload inherits updated new-session settings.
    new_controller, _nl, _nr, _nt, _nw, _nrend = _make_pair(
        "s-new", 30, 40, "a\n", "a\n", updated_settings
    )
    assert new_controller.toggles.ignore_whitespace == "all"
    assert new_controller.toggles.ignore_blank_lines is True
    assert new_controller.toggles.show_moves is False
    assert new_controller.toggles.collapse_unchanged is False


def test_per_session_toggle_isolated_across_concurrent_sessions() -> None:
    shared_settings = Settings(ignore_whitespace="off", show_moves=True, collapse_unchanged=False)
    s1, _l1, _r1, t1, w1, rend1 = _make_pair("s-1", 10, 20, "foo\n", "  foo  \n", shared_settings)
    s2, _l2, _r2, t2, w2, rend2 = _make_pair("s-2", 30, 40, "foo\n", "  foo  \n", shared_settings)

    s1.activate(unload_epoch=1)
    s2.activate(unload_epoch=1)
    w1.complete_next()
    w2.complete_next()
    assert rend1.last_plan is not None and len(rend1.last_plan.diff.hunks) == 1
    assert rend2.last_plan is not None and len(rend2.last_plan.diff.hunks) == 1

    # Toggle ignore_whitespace on s1 only -> immediate 0 ms re-diff resolves s1 to 0 hunks.
    s1.toggle("ignore_whitespace")
    assert s1.toggles.ignore_whitespace == "trim"
    assert s2.toggles.ignore_whitespace == "off"
    assert t1.pending_count() == 0
    assert t2.pending_count() == 0
    assert w1.pending_count() == 1
    assert w2.pending_count() == 0

    w1.complete_next()
    assert rend1.last_plan is not None
    assert len(rend1.last_plan.diff.hunks) == 0
    assert "[WS:Trim]" in rend1.last_plan.left_status
    # s2 remains untouched with 1 hunk and no [WS:Trim] badge.
    assert rend2.last_plan is not None
    assert len(rend2.last_plan.diff.hunks) == 1
    assert "[WS:Trim]" not in rend2.last_plan.left_status
