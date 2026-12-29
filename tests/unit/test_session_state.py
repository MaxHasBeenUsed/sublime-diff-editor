"""Unit tests for core.session_state."""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from plugin.core.diff_engine.cancel import CancelToken
from plugin.core.diff_engine.types import DiffOptions, DiffResult, Hunk, LineSpan, MovedBlock
from plugin.core.ports import BufferSnapshot, CommitPlan, TimerHandle
from plugin.core.session_state import (
    BINARY_COMPARE_MAX_BYTES,
    BINARY_SNIFF_BYTES,
    DEFAULT_SETTINGS_DICT,
    LIVE_RELOAD_KEYS,
    NEW_SESSION_KEYS,
    SESSION_METADATA_KEY,
    SOURCE_KIND_BRIDGE_PROXY,
    SOURCE_KIND_FILE,
    SOURCE_KIND_SAVED_SNAPSHOT,
    SOURCE_KIND_SELECTION,
    VALID_SCOPE_OVERRIDE_KEYS,
    BridgeProxyState,
    DiffPipelineState,
    SessionController,
    SessionLifecycleState,
    SessionToggles,
    Settings,
    StatusCache,
    check_origin_divergence,
    compare_binary_files,
    compute_content_hash,
    decide_single_pane_close,
    decide_write_back,
    find_rehydratable_pairs,
    format_eol_label,
    format_status_bar,
    is_binary_bytes,
    is_binary_file,
    mark_orphaned,
    serialize_session_metadata,
    update_after_write_back,
    validate_settings,
)

# ---------------------------------------------------------------------------
# Minimal in-memory fakes implementing core.ports protocols
# ---------------------------------------------------------------------------


class FakeTimerHandle:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeTimer:
    def __init__(self) -> None:
        self.scheduled: List[Tuple[int, Callable[[], None], FakeTimerHandle]] = []

    def schedule(self, delay_ms: int, callback: Callable[[], None]) -> TimerHandle:
        handle = FakeTimerHandle()
        self.scheduled.append((delay_ms, callback, handle))
        return handle

    def fire_all(self) -> int:
        pending = list(self.scheduled)
        self.scheduled.clear()
        fired = 0
        for _delay, cb, handle in pending:
            if not handle.cancelled:
                cb()
                fired += 1
        return fired


class FakeWorker:
    def __init__(self) -> None:
        self.jobs: List[
            Tuple[
                str,
                int,
                CancelToken,
                Callable[[CancelToken], DiffResult],
                Callable[[int, DiffResult], None],
            ]
        ] = []
        self.cancelled_sessions: List[str] = []

    def submit(
        self,
        session_id: str,
        generation: int,
        cancel_token: CancelToken,
        job: Callable[[CancelToken], DiffResult],
        on_complete: Callable[[int, DiffResult], None],
    ) -> None:
        self.jobs.append((session_id, generation, cancel_token, job, on_complete))

    def cancel_session(self, session_id: str) -> None:
        self.cancelled_sessions.append(session_id)

    def run_latest(self) -> Optional[Tuple[int, DiffResult]]:
        if not self.jobs:
            return None
        _sid, gen, token, job, on_complete = self.jobs.pop()
        self.jobs.clear()
        res = job(token)
        on_complete(gen, res)
        return gen, res

    def run_job_at(self, index: int) -> Tuple[int, DiffResult]:
        _sid, gen, token, job, on_complete = self.jobs[index]
        res = job(token)
        on_complete(gen, res)
        return gen, res


class FakeView:
    def __init__(
        self,
        vid: int,
        text: str = "hello\n",
        buf_id: Optional[int] = None,
        line_endings: str = "Unix",
        encoding: str = "UTF-8",
        read_only: bool = False,
        loading: bool = False,
        valid: bool = True,
        caret: int = 0,
    ) -> None:
        self._vid = vid
        self._buf_id = vid if buf_id is None else buf_id
        self._text = text
        self._cc = 1
        self._line_endings = line_endings
        self._encoding = encoding
        self._read_only = read_only
        self._loading = loading
        self._valid = valid
        self._dirty = False
        self._scratch = False
        self._file_name: Optional[str] = None
        self._settings: Dict[str, Any] = {}
        self._status: Dict[str, str] = {}
        self._caret = caret

    def view_id(self) -> int:
        return self._vid

    def buffer_id(self) -> int:
        return self._buf_id

    def change_count(self) -> int:
        return self._cc

    def set_text_and_bump(self, text: str) -> None:
        self._text = text
        self._cc += 1

    def text(self) -> str:
        return self._text

    def line_endings(self) -> str:
        return self._line_endings

    def encoding(self) -> str:
        return self._encoding

    def is_read_only(self) -> bool:
        return self._read_only

    def is_loading(self) -> bool:
        return self._loading

    def is_valid(self) -> bool:
        return self._valid

    def is_dirty(self) -> bool:
        return self._dirty

    def is_scratch(self) -> bool:
        return self._scratch

    def file_name(self) -> Optional[str]:
        return self._file_name

    def size_bytes(self) -> int:
        return len(self._text.encode("utf-8"))

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self._settings.get(key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self._settings[key] = value

    def erase_setting(self, key: str) -> None:
        self._settings.pop(key, None)

    def viewport_position(self) -> Tuple[float, float]:
        return (0.0, 0.0)

    def set_viewport_position(self, xy: Tuple[float, float], animate: bool = False) -> None:
        pass

    def text_to_layout(self, line: int) -> Tuple[float, float]:
        return (0.0, float(line) * 20.0)

    def layout_extent(self) -> Tuple[float, float]:
        return (800.0, float(max(1, len(self._text.splitlines()))) * 20.0)

    def viewport_extent(self) -> Tuple[float, float]:
        return (800.0, 400.0)

    def line_height(self) -> float:
        return 20.0

    def caret_line(self) -> int:
        return self._caret

    def snapshot(self) -> BufferSnapshot:
        return BufferSnapshot(
            view_id=self._vid,
            buffer_id=self._buf_id,
            change_count=self._cc,
            text=self._text,
            line_endings=self._line_endings,
            encoding=self._encoding,
            is_read_only=self._read_only,
            file_name=self._file_name,
            size_bytes=self.size_bytes(),
        )

    def set_status(self, key: str, value: str) -> None:
        self._status[key] = value

    def erase_status(self, key: str) -> None:
        self._status.pop(key, None)

    def folded_line_ranges(self) -> List[Tuple[int, int]]:
        return []

    def fold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None:
        pass

    def unfold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None:
        pass


class FakeWindow:
    def __init__(self, wid: int = 1) -> None:
        self._wid = wid

    def window_id(self) -> int:
        return self._wid

    def is_valid(self) -> bool:
        return True

    def folders(self) -> List[str]:
        return []

    def active_view_in_group(self, group: int) -> Optional[FakeView]:
        return None

    def set_layout(self, layout: Dict[str, Any]) -> None:
        pass

    def set_view_index(self, view: Any, group: int, index: int) -> None:
        pass

    def close(self) -> None:
        pass


class FakeRenderer:
    def __init__(self, on_step: Optional[Callable[[str], None]] = None) -> None:
        self.events: List[str] = []
        self.plans: List[CommitPlan] = []
        self.status_updates: List[Tuple[str, str]] = []
        self.cleared = False
        self._on_step = on_step

    def _record(self, name: str) -> None:
        self.events.append(name)
        if self._on_step is not None:
            self._on_step(name)

    def apply_regions_and_annotations(self, plan: CommitPlan) -> None:
        self.plans.append(plan)
        self._record("apply_regions_and_annotations")

    def reconcile_folds(self, plan: CommitPlan) -> None:
        self._record("reconcile_folds")

    def update_alignment_gaps(self, plan: CommitPlan) -> None:
        self._record("update_alignment_gaps")

    def rebuild_anchor_map(self, plan: CommitPlan) -> None:
        self._record("rebuild_anchor_map")

    def sync_viewport_and_peer(
        self,
        focused_side: Optional[str],
        anchor_line: Optional[int],
        old_anchor_y: Optional[float],
    ) -> None:
        self._record("sync_viewport_and_peer")

    def update_status_bar(self, left_status: str, right_status: str) -> None:
        self.status_updates.append((left_status, right_status))
        self._record("update_status_bar")

    def clear(self) -> None:
        self.cleared = True
        self._record("clear")


def _empty_diff(
    left: str,
    right: str,
    opts: DiffOptions,
    token: CancelToken,
    left_eol: str,
    right_eol: str,
) -> DiffResult:
    return DiffResult(
        hunks=(),
        moved_blocks=(),
        left_line_count=len(left.splitlines()),
        right_line_count=len(right.splitlines()),
        left_trailing_newline=left.endswith("\n"),
        right_trailing_newline=right.endswith("\n"),
        elapsed_ms=5.0,
    )


def _make_controller(
    left_text: str = "a\n",
    right_text: str = "b\n",
    settings: Optional[Settings] = None,
    diff_fn: Optional[Callable[[str, str, DiffOptions, CancelToken, str, str], DiffResult]] = None,
    left_buf_id: Optional[int] = None,
    right_buf_id: Optional[int] = None,
    renderer: Optional[FakeRenderer] = None,
) -> Tuple[SessionController, FakeView, FakeView, FakeTimer, FakeWorker, FakeRenderer]:
    left = FakeView(1, text=left_text, buf_id=left_buf_id)
    right = FakeView(2, text=right_text, buf_id=right_buf_id)
    window = FakeWindow()
    timer = FakeTimer()
    worker = FakeWorker()
    rend = renderer if renderer is not None else FakeRenderer()
    ctrl = SessionController(
        session_id="sess-1",
        left_view=left,
        right_view=right,
        window=window,
        timer=timer,
        worker=worker,
        renderer=rend,
        settings=settings if settings is not None else Settings(),
        diff_fn=diff_fn if diff_fn is not None else _empty_diff,
    )
    return ctrl, left, right, timer, worker, rend


# ---------------------------------------------------------------------------
# 1. Settings schema & validation
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_settings_has_exact_33_keys_and_partition() -> None:
    assert len(DEFAULT_SETTINGS_DICT) == 33
    assert len(LIVE_RELOAD_KEYS) == 21
    assert len(NEW_SESSION_KEYS) == 12
    assert LIVE_RELOAD_KEYS.isdisjoint(NEW_SESSION_KEYS)
    assert LIVE_RELOAD_KEYS | NEW_SESSION_KEYS == set(DEFAULT_SETTINGS_DICT.keys())
    assert VALID_SCOPE_OVERRIDE_KEYS == frozenset(
        {"deleted", "inserted", "deleted_char", "inserted_char", "moved", "active_hunk"}
    )


@pytest.mark.unit
def test_validate_settings_defaults_clean() -> None:
    settings, warnings = validate_settings({})
    assert warnings == []
    assert settings == Settings()
    assert settings.show_sidebar is False
    assert settings.scroll_poll_active_ms == 4
    assert settings.live_diff_debounce_ms == 150
    assert settings.max_alignment_gaps == 500
    assert settings.ignore_line_endings is True
    assert settings.show_moves is True
    assert settings.scope_overrides == {}


@pytest.mark.unit
def test_validate_settings_clamps_and_rejects_booleans_for_ints() -> None:
    raw: Dict[str, Any] = {
        "scroll_poll_active_ms": 1,
        "live_diff_debounce_ms": 5000,
        "max_alignment_gaps": -5,
        "max_computation_time_ms": True,
        "max_intraline_line_length": -1,
        "max_intraline_tokens": False,
        "large_file_line_threshold": 10,
        "large_file_size_mb": 0,
        "unchanged_context_lines": -2,
        "unchanged_min_hidden_lines": 0,
        "unchanged_expand_step": -10,
    }
    settings, warnings = validate_settings(raw)
    assert settings.scroll_poll_active_ms == 4
    assert settings.live_diff_debounce_ms == 1000
    assert settings.max_alignment_gaps == 0
    assert settings.max_computation_time_ms == 5000
    assert settings.max_intraline_line_length == 0
    assert settings.max_intraline_tokens == 512
    assert settings.large_file_line_threshold == 1000
    assert settings.large_file_size_mb == 1
    assert settings.unchanged_context_lines == 0
    assert settings.unchanged_min_hidden_lines == 1
    assert settings.unchanged_expand_step == 1
    assert len(warnings) == len(raw)
    assert all(w.startswith("[SublimeDiffEditor] Invalid setting") for w in warnings)


@pytest.mark.unit
def test_validate_settings_enums_and_scope_overrides() -> None:
    raw: Dict[str, Any] = {
        "word_wrap": "sometimes",
        "gutter_icons": "emoji",
        "intraline_style": "glow",
        "ignore_whitespace": "tabs",
        "inline_hunk_actions": "hover",
        "scope_overrides": {
            "deleted": "markup.deleted.custom",
            "inserted": "   ",
            "unknown_key": "region.redish",
            "moved": 123,
        },
    }
    settings, warnings = validate_settings(raw)
    assert settings.word_wrap == "inherit"
    assert settings.gutter_icons == "bars"
    assert settings.intraline_style == "auto"
    assert settings.ignore_whitespace == "off"
    assert settings.inline_hunk_actions == "active"
    assert settings.scope_overrides == {"deleted": "markup.deleted.custom"}
    assert len(warnings) == 8


@pytest.mark.unit
def test_validate_settings_word_wrap_accepts_booleans_and_inherit() -> None:
    for val in (True, False, "inherit"):
        s, warnings = validate_settings({"word_wrap": val})
        assert warnings == []
        assert s.word_wrap == val


@pytest.mark.unit
def test_validate_settings_non_mapping_does_not_raise() -> None:
    s, warnings = validate_settings(["bad"])  # type: ignore[arg-type]
    assert s == Settings()
    assert len(warnings) == 1


# ---------------------------------------------------------------------------
# 2. SessionToggles & metadata rehydration
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_session_toggles_round_trip() -> None:
    settings = Settings(
        ignore_whitespace="trim",
        ignore_blank_lines=True,
        ignore_line_endings=False,
        show_moves=False,
        collapse_unchanged=True,
        sync_horizontal_scroll=False,
    )
    toggles = SessionToggles.from_settings(settings)
    data = toggles.to_dict()
    assert SessionToggles.from_dict(data) == toggles


@pytest.mark.unit
def test_serialize_metadata_and_find_rehydratable_pairs() -> None:
    toggles = SessionToggles(ignore_whitespace="all")
    left_meta = serialize_session_metadata(
        session_id="s1",
        role="left",
        source_kind=SOURCE_KIND_FILE,
        origin_view_id=None,
        origin_file_name="/a.py",
        toggles=toggles,
    )
    right_meta = serialize_session_metadata(
        session_id="s1",
        role="right",
        source_kind=SOURCE_KIND_BRIDGE_PROXY,
        origin_view_id=42,
        origin_file_name="/b.py",
        toggles=toggles,
    )
    assert SESSION_METADATA_KEY == "sublime_diff_editor.session"
    entries: List[Tuple[int, Dict[str, Any]]] = [
        (10, left_meta),
        (11, right_meta),
        (12, dict(left_meta)),  # duplicate left role ignored
        (13, {"session_id": "s_incomplete", "role": "left"}),  # incomplete
        (14, {"session_id": "", "role": "right"}),  # invalid session_id
        (15, {"session_id": "s_badrole", "role": "middle"}),  # invalid role
    ]
    pairs = find_rehydratable_pairs(entries)
    assert len(pairs) == 1
    assert pairs[0] == (10, 11, left_meta, right_meta)


# ---------------------------------------------------------------------------
# 3. Bridge Proxy helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_bridge_proxy_divergence_and_write_back_decisions() -> None:
    base = "line1\nline2\n"
    state = BridgeProxyState(
        origin_view_id=7,
        origin_file_name="/tmp/file.py",
        baseline_change_count=10,
        baseline_hash=compute_content_hash(base),
    )
    assert not check_origin_divergence(state, 10, base)
    assert not check_origin_divergence(state, 12, base)  # edited then undone back to base
    assert check_origin_divergence(state, 12, "changed\n")

    assert decide_write_back(state, base, True, 10, base) == "noop"
    state.local_dirty = True
    assert decide_write_back(state, "edited\n", True, 10, base) == "write_back"
    assert decide_write_back(state, "edited\n", True, 11, "origin changed\n") == "conflict"
    assert decide_write_back(state, "edited\n", False, 11, None) == "orphaned_file"

    untitled = BridgeProxyState(
        origin_view_id=8,
        origin_file_name=None,
        baseline_change_count=1,
        baseline_hash=compute_content_hash(base),
    )
    mark_orphaned(untitled)
    assert untitled.orphaned is True
    assert untitled.origin_view_id is None
    assert decide_write_back(untitled, "edited\n", True, 1, base) == "orphaned_untitled"


@pytest.mark.unit
def test_update_after_write_back_detects_save_hook_mutation() -> None:
    state = BridgeProxyState(
        origin_view_id=7,
        origin_file_name="/tmp/file.py",
        baseline_change_count=10,
        baseline_hash=compute_content_hash("old\n"),
        origin_modified=True,
        local_dirty=True,
    )
    mutated = update_after_write_back(state, 15, "trimmed\n", "trimmed  \n")
    assert mutated is True
    assert state.baseline_change_count == 15
    assert state.baseline_hash == compute_content_hash("trimmed\n")
    assert state.origin_modified is False
    assert state.local_dirty is False

    mutated2 = update_after_write_back(state, 16, "same\n", "same\n")
    assert mutated2 is False


# ---------------------------------------------------------------------------
# 4. Status bar formatting & caching
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_format_eol_label() -> None:
    assert format_eol_label("Windows") == "CRLF"
    assert format_eol_label("Unix") == "LF"
    assert format_eol_label("CR") == "CR"
    assert format_eol_label("Custom") == "Custom"


@pytest.mark.unit
def test_format_status_bar_segments_and_move_index_rule() -> None:
    assert format_status_bar(hunk_count=0) == "No differences"
    assert format_status_bar(hunk_count=3) == "–/3 Hunks"

    s_single_move = format_status_bar(
        hunk_count=2,
        active_hunk_index=0,
        move_count=1,
        active_move_index=0,
        active_move_target_side="right",
        active_move_target_line=142,
    )
    assert "Hunk 1/2" in s_single_move
    assert "· 1 move" in s_single_move
    assert "⇄ Move -> R:L142" in s_single_move
    assert "#1" not in s_single_move

    toggles = SessionToggles(
        ignore_whitespace="trim",
        ignore_blank_lines=True,
        show_moves=False,
        collapse_unchanged=True,
    )
    s_full = format_status_bar(
        hunk_count=4,
        active_hunk_index=1,
        move_count=2,
        active_move_index=0,
        active_move_target_side="right",
        active_move_target_line=88,
        toggles=toggles,
        left_eol="Windows",
        right_eol="Unix",
        left_encoding="UTF-8",
        right_encoding="ISO-8859-1",
        is_read_only=True,
        is_os_read_only=True,
        same_buffer=True,
        origin_modified=True,
        missing_on_disk=True,
        notice="Wrapped to first hunk",
    )
    for token in (
        "Hunk 2/4",
        "· 2 moves",
        "⇄ Move #1 -> R:L88",
        "[WS:Trim]",
        "[NoBlank]",
        "[Moves:Off]",
        "[Folded]",
        "[EOL:CRLF!=LF]",
        "[Enc:UTF-8!=ISO-8859-1]",
        "[RO]",
        "[OS:RO]",
        "[Same Buffer]",
        "[Origin Modified]",
        "[Missing on Disk]",
        "Wrapped to first hunk",
    ):
        assert token in s_full


@pytest.mark.unit
def test_status_cache_suppresses_duplicates() -> None:
    cache = StatusCache()
    assert cache.update("No differences") == "No differences"
    assert cache.update("No differences") is None
    assert cache.update("Hunk 1/2") == "Hunk 1/2"
    cache.reset()
    assert cache.update("Hunk 1/2") == "Hunk 1/2"


# ---------------------------------------------------------------------------
# 5. Binary guards
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_binary_sniff_and_chunk_compare(tmp_path: Path) -> None:
    assert is_binary_bytes(b"abc\x00def") is True
    assert is_binary_bytes(b"plain text") is False
    assert is_binary_bytes(b"a" * BINARY_SNIFF_BYTES + b"\x00") is False

    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    c = tmp_path / "c.bin"
    txt = tmp_path / "t.txt"
    a.write_bytes(b"\x00\x01\x02\x03")
    b.write_bytes(b"\x00\x01\x02\x03")
    c.write_bytes(b"\x00\x01\x99\x03")
    txt.write_bytes(b"hello world\n")

    assert is_binary_file(str(a)) is True
    assert is_binary_file(str(txt)) is False
    assert compare_binary_files(str(a), str(b)) == "identical"
    assert compare_binary_files(str(a), str(c)) == "different"
    assert compare_binary_files(str(a), str(txt)) == "size_mismatch"
    assert compare_binary_files(str(a), str(b), max_bytes=2) == "skipped_too_large"
    assert BINARY_COMPARE_MAX_BYTES == 50 * 1024 * 1024


# ---------------------------------------------------------------------------
# 6. Smart single-Pane close decision
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_decide_single_pane_close() -> None:
    assert decide_single_pane_close(SOURCE_KIND_FILE, False) == "collapse_to_single"
    assert (
        decide_single_pane_close(SOURCE_KIND_BRIDGE_PROXY, True) == "prompt_dirty_proxy_and_close"
    )
    assert decide_single_pane_close(SOURCE_KIND_BRIDGE_PROXY, False) == "close_window"
    assert decide_single_pane_close(SOURCE_KIND_SAVED_SNAPSHOT, False) == "close_window"
    assert decide_single_pane_close(SOURCE_KIND_SELECTION, False) == "close_window"


# ---------------------------------------------------------------------------
# 7. SessionController lifecycle, debounce, staleness, 8-step commit, toggles
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_controller_activate_and_atomic_commit_order() -> None:
    seen_committing: List[bool] = []
    ctrl_holder: List[SessionController] = []

    def on_step(name: str) -> None:
        if ctrl_holder and name != "clear":
            seen_committing.append(ctrl_holder[0].is_committing)

    renderer = FakeRenderer(on_step=on_step)
    ctrl, left, right, timer, worker, rend = _make_controller(renderer=renderer)
    ctrl_holder.append(ctrl)

    assert ctrl.lifecycle_state == SessionLifecycleState.LOADING
    assert ctrl.activate(unload_epoch=1) is True
    assert ctrl.lifecycle_state == SessionLifecycleState.ACTIVE
    assert ctrl.pipeline_state == DiffPipelineState.COMPUTING
    assert len(worker.jobs) == 1

    worker.run_latest()
    assert ctrl.pipeline_state == DiffPipelineState.IDLE
    assert ctrl.is_committing is False
    assert seen_committing and all(seen_committing)
    assert rend.events == [
        "apply_regions_and_annotations",
        "reconcile_folds",
        "update_alignment_gaps",
        "rebuild_anchor_map",
        "sync_viewport_and_peer",
        "update_status_bar",
    ]


@pytest.mark.unit
def test_controller_adaptive_debounce_and_same_buffer_dedup() -> None:
    ctrl, left, right, timer, worker, rend = _make_controller(left_buf_id=99, right_buf_id=99)
    assert ctrl.activate(unload_epoch=0) is True
    worker.run_latest()

    assert ctrl.compute_debounce_ms() == 150
    ctrl.last_elapsed_ms = 120.0
    assert ctrl.compute_debounce_ms() == 400

    left.set_text_and_bump("x\n")
    right._cc = left.change_count()
    assert ctrl.on_buffer_modified(left.view_id()) is True
    assert ctrl.on_buffer_modified(right.view_id()) is False
    assert ctrl.pipeline_state == DiffPipelineState.DEBOUNCING
    assert len(timer.scheduled) == 1
    assert timer.scheduled[0][0] == 400

    assert timer.fire_all() == 1
    assert ctrl.pipeline_state == DiffPipelineState.COMPUTING


@pytest.mark.unit
def test_controller_drops_stale_worker_results() -> None:
    ctrl, left, right, timer, worker, rend = _make_controller()
    ctrl.activate(unload_epoch=3)
    gen1 = ctrl.generation

    # 1. Wrong unload epoch
    dummy = _empty_diff("a\n", "b\n", DiffOptions(), CancelToken(), "Unix", "Unix")
    assert ctrl.on_worker_result(gen1, dummy, (1, 1), expected_unload_epoch=999) is False

    # 2. Cancelled result
    cancelled = DiffResult((), (), 1, 1, True, True, cancelled=True)
    assert ctrl.on_worker_result(gen1, cancelled, (1, 1), expected_unload_epoch=3) is False

    # 3. Generation mismatch
    ctrl.schedule_diff(immediate=True)
    assert ctrl.on_worker_result(gen1, dummy, (1, 1), expected_unload_epoch=3) is False

    # 4. change_count mismatch
    gen2 = ctrl.generation
    left.set_text_and_bump("changed\n")
    assert ctrl.on_worker_result(gen2, dummy, (1, 1), expected_unload_epoch=3) is False
    assert rend.plans == []


@pytest.mark.unit
def test_controller_toggle_and_live_settings_isolation() -> None:
    ctrl, left, right, timer, worker, rend = _make_controller()
    ctrl.activate(unload_epoch=0)
    worker.run_latest()

    ctrl.toggle("ignore_whitespace")
    assert ctrl.toggles.ignore_whitespace == "trim"
    assert ctrl.settings.ignore_whitespace == "off"
    assert len(worker.jobs) == 1
    worker.run_latest()

    new_settings = Settings(ignore_whitespace="all", live_diff_debounce_ms=250)
    ctrl.apply_live_settings(new_settings)
    assert ctrl.settings.live_diff_debounce_ms == 250
    assert ctrl.toggles.ignore_whitespace == "trim"  # session toggle preserved
    assert len(worker.jobs) == 1


@pytest.mark.unit
def test_controller_close_cleans_up_metadata_and_renderer() -> None:
    ctrl, left, right, timer, worker, rend = _make_controller()
    left.set_setting(SESSION_METADATA_KEY, {"session_id": "sess-1"})
    right.set_setting(SESSION_METADATA_KEY, {"session_id": "sess-1"})
    ctrl.activate(unload_epoch=0)

    ctrl.close(reason="user")
    assert ctrl.lifecycle_state == SessionLifecycleState.CLOSED
    assert rend.cleared is True
    assert worker.cancelled_sessions == ["sess-1"]
    assert left.get_setting(SESSION_METADATA_KEY) is None
    assert right.get_setting(SESSION_METADATA_KEY) is None
    assert ctrl.on_buffer_modified(left.view_id()) is False


@pytest.mark.unit
def test_controller_active_move_status_and_cache() -> None:
    hunk = Hunk(
        hunk_id=1,
        kind="delete",
        left=LineSpan(2, 5),
        right=LineSpan(2, 2),
        move_id=10,
        move_role="src",
    )
    move = MovedBlock(
        move_id=10,
        src_hunk_id=1,
        dst_hunk_id=2,
        left=LineSpan(2, 5),
        right=LineSpan(20, 23),
        is_exact=True,
    )
    result = DiffResult(
        hunks=(hunk,),
        moved_blocks=(move,),
        left_line_count=30,
        right_line_count=30,
        left_trailing_newline=True,
        right_trailing_newline=True,
        elapsed_ms=2.0,
    )

    def diff_fn(
        l_text: str,
        r_text: str,
        opts: DiffOptions,
        tok: CancelToken,
        l_eol: str,
        r_eol: str,
    ) -> DiffResult:
        return result

    ctrl, left, right, timer, worker, rend = _make_controller(diff_fn=diff_fn)
    ctrl.active_hunk_id = 1
    ctrl.activate(unload_epoch=0)
    worker.run_latest()
    assert len(rend.status_updates) == 1
    left_status = rend.status_updates[0][0]
    assert "Hunk 1/1" in left_status
    assert "⇄ Move -> R:L21" in left_status

    # Re-running identical result hits StatusCache and skips redundant update_status_bar
    ctrl.schedule_diff(immediate=True)
    worker.run_latest()
    assert len(rend.status_updates) == 1


def test_dispatch_worker_passes_viewport_caret_lines() -> None:
    seen_opts: List[DiffOptions] = []
    empty_result = DiffResult(
        hunks=(),
        moved_blocks=(),
        left_line_count=1,
        right_line_count=1,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )

    def diff_fn(
        l_text: str,
        r_text: str,
        opts: DiffOptions,
        tok: CancelToken,
        l_eol: str,
        r_eol: str,
    ) -> DiffResult:
        seen_opts.append(opts)
        return empty_result

    ctrl, left, right, _timer, worker, _rend = _make_controller(diff_fn=diff_fn)
    left._caret = 12
    right._caret = 34
    ctrl.activate(unload_epoch=0)
    worker.run_latest()

    assert len(seen_opts) == 1
    assert seen_opts[0].viewport_left_line == 12
    assert seen_opts[0].viewport_right_line == 34


def test_gaps_paused_skips_line_zero_anchors_matching_alignment() -> None:
    # Two unequal Hunks: first has shorter anchor at line 0 (skipped), second at line 5 (counted).
    h0 = Hunk(hunk_id=0, kind="modify", left=LineSpan(0, 1), right=LineSpan(0, 3))
    h1 = Hunk(hunk_id=1, kind="modify", left=LineSpan(5, 6), right=LineSpan(7, 10))
    result = DiffResult(
        hunks=(h0, h1),
        moved_blocks=(),
        left_line_count=10,
        right_line_count=12,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )
    settings = Settings(max_alignment_gaps=1)
    ctrl, _left, _right, _timer, worker, rend = _make_controller(
        settings=settings,
        diff_fn=lambda lt, rt, o, t, le, re: result,
    )
    ctrl.activate(unload_epoch=0)
    worker.run_latest()
    assert rend.plans[-1].gaps_paused is False


def test_large_file_warning_surfaces_status_notice() -> None:
    result = DiffResult(
        hunks=(),
        moved_blocks=(),
        left_line_count=60000,
        right_line_count=60000,
        left_trailing_newline=True,
        right_trailing_newline=True,
        large_file_warning=True,
    )
    ctrl, _left, _right, _timer, worker, rend = _make_controller(
        diff_fn=lambda lt, rt, o, t, le, re: result,
    )
    ctrl.activate(unload_epoch=0)
    worker.run_latest()
    assert "Large file detected" in rend.status_updates[-1][0]
