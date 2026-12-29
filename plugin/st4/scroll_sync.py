"""Adaptive main-thread scroll synchronization loop for Diff Sessions."""

import time
from typing import Any, Callable, Dict, Optional, Tuple

import sublime

from ..core.alignment import arbitrate_leader, clamp_horizontal
from ..core.folding import FoldKey
from ..core.session_state import SessionController, SessionLifecycleState
from .registry import get_unload_epoch

IDLE_POLL_MS = 16
UNFOCUSED_POLL_MS = 150
ACTIVE_IDLE_AFTER_SEC = 0.30
LEADER_EPSILON_DIP = 0.25


def _clamp_active_poll_ms(raw_ms: int) -> int:
    if raw_ms < 4:
        return 4
    if raw_ms > 32:
        return 32
    return int(raw_ms)


class ScrollSyncLoop:
    """Adaptive ``sublime.set_timeout`` scroll sync with >0.25 DIP leader arbitration."""

    def __init__(
        self,
        window: sublime.Window,
        left_view: sublime.View,
        right_view: sublime.View,
        renderer: Any,
        controller: SessionController,
        on_symmetric_unfold: Optional[Callable[[Tuple[FoldKey, ...]], None]] = None,
        on_resize: Optional[Callable[[], None]] = None,
    ) -> None:
        self._window = window
        self._left_view = left_view
        self._right_view = right_view
        self._renderer = renderer
        self._controller = controller
        self._on_symmetric_unfold = on_symmetric_unfold
        self._on_resize = on_resize

        self._expected_epoch = get_unload_epoch()
        self._running = False
        self._busy = False
        self._last_motion_ts = time.monotonic()
        self._last_left_pos: Tuple[float, float] = (0.0, 0.0)
        self._last_right_pos: Tuple[float, float] = (0.0, 0.0)
        self._last_extents: Dict[int, Tuple[float, float]] = {}

    def set_callbacks(
        self,
        on_symmetric_unfold: Optional[Callable[[Tuple[FoldKey, ...]], None]] = None,
        on_resize: Optional[Callable[[], None]] = None,
    ) -> None:
        """Attach symmetric-unfold and viewport-resize callbacks."""
        self._on_symmetric_unfold = on_symmetric_unfold
        self._on_resize = on_resize

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Start the adaptive polling loop using current positions as baselines."""
        if self._running:
            return
        self._expected_epoch = get_unload_epoch()
        self.record_baselines()
        self._record_extents()
        self._last_motion_ts = time.monotonic()
        self._running = True
        self._schedule(IDLE_POLL_MS)

    def stop(self) -> None:
        """Stop the polling loop immediately."""
        self._running = False

    def swap_views(self, left_view: sublime.View, right_view: sublime.View) -> None:
        """Update tracked Left/Right views after Swap Panes."""
        self._left_view = left_view
        self._right_view = right_view
        self.record_baselines()
        self._record_extents()

    def record_baselines(self) -> None:
        """Record current post-clamp viewport positions as sync baselines."""
        if self._left_view.is_valid():
            lp = self._left_view.viewport_position()
            self._last_left_pos = (float(lp[0]), float(lp[1]))
        if self._right_view.is_valid():
            rp = self._right_view.viewport_position()
            self._last_right_pos = (float(rp[0]), float(rp[1]))

    def _record_extents(self) -> None:
        if self._left_view.is_valid():
            ext = self._left_view.viewport_extent()
            self._last_extents[int(self._left_view.id())] = (float(ext[0]), float(ext[1]))
        if self._right_view.is_valid():
            ext = self._right_view.viewport_extent()
            self._last_extents[int(self._right_view.id())] = (float(ext[0]), float(ext[1]))

    def _is_alive(self) -> bool:
        return (
            self._running
            and get_unload_epoch() == self._expected_epoch
            and self._controller.lifecycle_state == SessionLifecycleState.ACTIVE
            and bool(self._window.is_valid())
            and bool(self._left_view.is_valid())
            and bool(self._right_view.is_valid())
        )

    def _both_panes_active(self) -> bool:
        left_active = self._window.active_view_in_group(0)
        right_active = self._window.active_view_in_group(1)
        if left_active is None or right_active is None:
            return False
        return int(left_active.id()) == int(self._left_view.id()) and int(right_active.id()) == int(
            self._right_view.id()
        )

    def sync_now(self, leader_override: Optional[str] = None) -> bool:
        """Synchronize the follower Pane immediately; return True if motion occurred."""
        if self._busy or not (self._left_view.is_valid() and self._right_view.is_valid()):
            return False
        if self._controller.is_swapping:
            return False

        self._busy = True
        moved = False
        try:
            lp_raw = self._left_view.viewport_position()
            rp_raw = self._right_view.viewport_position()
            left_pos = (float(lp_raw[0]), float(lp_raw[1]))
            right_pos = (float(rp_raw[0]), float(rp_raw[1]))

            focused_side = self._controller.focused_side or "left"
            if leader_override in ("left", "right"):
                leader: Optional[str] = leader_override
            else:
                leader = arbitrate_leader(
                    left_pos=left_pos,
                    last_left_pos=self._last_left_pos,
                    right_pos=right_pos,
                    last_right_pos=self._last_right_pos,
                    focused_side=focused_side,
                    epsilon_dip=LEADER_EPSILON_DIP,
                )

            if leader is not None:
                moved = True
                anchor_map = self._renderer.anchor_map
                sync_horiz = bool(self._controller.toggles.sync_horizontal_scroll)

                if leader == "left":
                    follower = self._right_view
                    src_pos = left_pos
                    cur_fol = right_pos
                    target_y = anchor_map.map_left_to_right(src_pos[1])
                else:
                    follower = self._left_view
                    src_pos = right_pos
                    cur_fol = left_pos
                    target_y = anchor_map.map_right_to_left(src_pos[1])

                fol_layout = follower.layout_extent()
                fol_viewport = follower.viewport_extent()
                max_y = max(0.0, float(fol_layout[1]) - float(fol_viewport[1]))
                clamped_y = max(0.0, min(float(target_y), max_y))

                target_x = src_pos[0] if sync_horiz else cur_fol[0]
                clamped_x = clamp_horizontal(target_x, float(fol_layout[0]), float(fol_viewport[0]))

                follower.set_viewport_position((clamped_x, clamped_y), animate=False)

                # Record post-clamp follower baseline to prevent ping-pong echo loops.
                post_raw = follower.viewport_position()
                post_pos = (float(post_raw[0]), float(post_raw[1]))
                if leader == "left":
                    self._last_left_pos = src_pos
                    self._last_right_pos = post_pos
                else:
                    self._last_right_pos = src_pos
                    self._last_left_pos = post_pos
                self._last_motion_ts = time.monotonic()
        finally:
            self._busy = False

        return moved

    def _check_wrap_resize(self) -> bool:
        resized = False
        for view in (self._left_view, self._right_view):
            if not view.is_valid():
                continue
            ext = view.viewport_extent()
            cur = (float(ext[0]), float(ext[1]))
            vid = int(view.id())
            prev = self._last_extents.get(vid)
            if prev is not None and abs(cur[0] - prev[0]) > 2.0:
                resized = True
            self._last_extents[vid] = cur
        return resized

    def _tick(self) -> None:
        if not self._is_alive():
            self._running = False
            return

        if self._controller.is_swapping or self._controller.is_committing:
            self._schedule(IDLE_POLL_MS)
            return

        if not self._both_panes_active():
            self._schedule(UNFOCUSED_POLL_MS)
            return

        if self._check_wrap_resize():
            if self._on_resize is not None:
                self._on_resize()

        if self._controller.toggles.collapse_unchanged and self._on_symmetric_unfold is not None:
            unfolded = self._renderer.check_symmetric_unfold()
            if unfolded:
                self._on_symmetric_unfold(unfolded)

        moved = self.sync_now()

        focused_win = sublime.active_window()
        unfocused = focused_win is None or int(focused_win.id()) != int(self._window.id())
        now = time.monotonic()
        if unfocused:
            cadence = UNFOCUSED_POLL_MS
        elif moved or (now - self._last_motion_ts) < ACTIVE_IDLE_AFTER_SEC:
            cadence = _clamp_active_poll_ms(self._controller.settings.scroll_poll_active_ms)
        else:
            cadence = IDLE_POLL_MS

        self._schedule(cadence)

    def _schedule(self, delay_ms: int) -> None:
        expected_epoch = self._expected_epoch

        def _invoke() -> None:
            if not self._running or get_unload_epoch() != expected_epoch:
                self._running = False
                return
            self._tick()

        sublime.set_timeout(_invoke, max(0, int(delay_ms)))


__all__ = [
    "ACTIVE_IDLE_AFTER_SEC",
    "IDLE_POLL_MS",
    "LEADER_EPSILON_DIP",
    "ScrollSyncLoop",
    "UNFOCUSED_POLL_MS",
]
