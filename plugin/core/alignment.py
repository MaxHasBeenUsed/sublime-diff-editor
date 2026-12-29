"""Pure-Python 3.8 alignment gap planning, anchor scroll map, and scroll helpers."""

from bisect import bisect_right
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from core.diff_engine.types import DiffResult

_WRAP_HEIGHT_EPSILON_DIP = 0.5


@dataclass(frozen=True)
class AlignmentGap:
    """Visual Alignment Gap placed on the shorter Pane below a Hunk anchor line."""

    side: str  # "left" | "right"
    anchor_line: int
    height_dip: float
    extra_lines: int
    hunk_id: int


@dataclass(frozen=True)
class AnchorPoint:
    """Synchronized vertical DIP coordinate pair across Left and Right Panes."""

    left_y: float
    right_y: float


class AnchorMap:
    """Piecewise-linear monotonic scroll mapping between Left and Right Panes."""

    def __init__(self, anchors: Sequence[AnchorPoint]) -> None:
        self._anchors: Tuple[AnchorPoint, ...] = tuple(anchors)
        self._left_ys: Tuple[float, ...] = tuple(p.left_y for p in self._anchors)
        self._right_ys: Tuple[float, ...] = tuple(p.right_y for p in self._anchors)

    @property
    def anchors(self) -> Tuple[AnchorPoint, ...]:
        """Return the normalized non-decreasing anchor points."""
        return self._anchors

    def map_left_to_right(self, y: float) -> float:
        """Map a Left Pane vertical DIP coordinate to the Right Pane."""
        return _interpolate(self._left_ys, self._right_ys, y)

    def map_right_to_left(self, y: float) -> float:
        """Map a Right Pane vertical DIP coordinate to the Left Pane."""
        return _interpolate(self._right_ys, self._left_ys, y)


def _interpolate(xs: Tuple[float, ...], ys: Tuple[float, ...], val: float) -> float:
    """Piecewise-linear interpolation safe on flat/vertical segments, clamped >= 0.0."""
    if val <= 0.0 or not xs:
        return 0.0
    idx = bisect_right(xs, val)
    if idx == 0:
        return max(0.0, ys[0])
    if idx == len(xs):
        return max(0.0, ys[-1] + (val - xs[-1]))
    x0 = xs[idx - 1]
    x1 = xs[idx]
    y0 = ys[idx - 1]
    y1 = ys[idx]
    span = x1 - x0
    if span <= 0.0:
        return max(0.0, y0)
    t = (val - x0) / span
    return max(0.0, y0 + t * (y1 - y0))


def build_anchor_map(raw_anchors: Sequence[Tuple[float, float]]) -> AnchorMap:
    """Build a monotonic AnchorMap containing (0.0, 0.0) from raw DIP pairs."""
    cleaned: List[Tuple[float, float]] = [(0.0, 0.0)]
    for ly, ry in raw_anchors:
        cleaned.append((max(0.0, float(ly)), max(0.0, float(ry))))
    cleaned.sort(key=lambda pair: (pair[0], pair[1]))

    monotonic: List[AnchorPoint] = []
    max_l = 0.0
    max_r = 0.0
    for ly, ry in cleaned:
        clamped_l = ly if ly >= max_l else max_l
        clamped_r = ry if ry >= max_r else max_r
        max_l = clamped_l
        max_r = clamped_r
        if monotonic and monotonic[-1].left_y == clamped_l and monotonic[-1].right_y == clamped_r:
            continue
        monotonic.append(AnchorPoint(left_y=clamped_l, right_y=clamped_r))

    return AnchorMap(monotonic)


def compute_alignment_gaps(
    diff: DiffResult,
    line_height: float,
    max_alignment_gaps: int = 500,
    left_hunk_heights_dip: Optional[Dict[int, float]] = None,
    right_hunk_heights_dip: Optional[Dict[int, float]] = None,
) -> Tuple[Tuple[AlignmentGap, ...], bool]:
    """Compute Alignment Gaps for unequal Hunks and Moved Block endpoints.

    Returns ``(gaps, gaps_paused)``. When ``max_alignment_gaps == 0``, gaps are
    disabled and ``((), False)`` is returned. When the required gap count exceeds
    ``max_alignment_gaps``, ``((), True)`` is returned.
    """
    if max_alignment_gaps <= 0:
        return ((), False)

    has_wrap_dicts = (left_hunk_heights_dip is not None) or (right_hunk_heights_dip is not None)
    gaps: List[AlignmentGap] = []

    for hunk in diff.hunks:
        if left_hunk_heights_dip is not None and hunk.hunk_id in left_hunk_heights_dip:
            left_h = float(left_hunk_heights_dip[hunk.hunk_id])
        else:
            left_h = hunk.left.count * line_height

        if right_hunk_heights_dip is not None and hunk.hunk_id in right_hunk_heights_dip:
            right_h = float(right_hunk_heights_dip[hunk.hunk_id])
        else:
            right_h = hunk.right.count * line_height

        diff_dip = abs(left_h - right_h)
        if has_wrap_dicts:
            if diff_dip <= _WRAP_HEIGHT_EPSILON_DIP:
                continue
        else:
            if hunk.left.count == hunk.right.count or diff_dip <= 0.0:
                continue

        if left_h > right_h:
            side = "right"
            shorter = hunk.right
            longer = hunk.left
        else:
            side = "left"
            shorter = hunk.left
            longer = hunk.right

        anchor_line = shorter.end - 1 if shorter.count > 0 else shorter.start - 1
        # Spec §7.1: ST4 lacks LAYOUT_ABOVE; never attach LAYOUT_BLOCK to line 0.
        if anchor_line <= 0:
            continue

        extra_lines = max(0, longer.count - shorter.count)
        gaps.append(
            AlignmentGap(
                side=side,
                anchor_line=anchor_line,
                height_dip=diff_dip,
                extra_lines=extra_lines,
                hunk_id=hunk.hunk_id,
            )
        )

        if len(gaps) > max_alignment_gaps:
            return ((), True)

    return (tuple(gaps), False)


def compute_gap_padding(
    height_dip: float,
    overhead_dip: float,
    border_dip: float = 2.0,
) -> Tuple[float, float]:
    """Return symmetric (padding_top, padding_bottom) compensating phantom overhead."""
    inner = max(0.0, height_dip - border_dip - max(0.0, overhead_dip))
    half = inner / 2.0
    return (half, half)


def clamp_horizontal(x: float, layout_width: float, viewport_width: float) -> float:
    """Clamp horizontal scroll offset to [0.0, max(0.0, layout_width - viewport_width)]."""
    max_x = max(0.0, layout_width - viewport_width)
    if x < 0.0:
        return 0.0
    if x > max_x:
        return max_x
    return float(x)


def arbitrate_leader(
    left_pos: Tuple[float, float],
    last_left_pos: Tuple[float, float],
    right_pos: Tuple[float, float],
    last_right_pos: Tuple[float, float],
    focused_side: str,
    epsilon_dip: float = 0.25,
) -> Optional[str]:
    """Determine which Pane leads scroll sync; break ties using focused_side."""
    left_moved = (
        abs(left_pos[0] - last_left_pos[0]) > epsilon_dip
        or abs(left_pos[1] - last_left_pos[1]) > epsilon_dip
    )
    right_moved = (
        abs(right_pos[0] - last_right_pos[0]) > epsilon_dip
        or abs(right_pos[1] - last_right_pos[1]) > epsilon_dip
    )
    if left_moved and right_moved:
        return focused_side if focused_side in ("left", "right") else "left"
    if left_moved:
        return "left"
    if right_moved:
        return "right"
    return None


def compute_viewport_pin(
    old_anchor_y: float,
    new_anchor_y: float,
    current_viewport_y: float,
    layout_height: float,
    viewport_height: float,
) -> float:
    """Adjust viewport y for upstream Alignment Gap delta and clamp to scrollable range."""
    max_y = max(0.0, layout_height - viewport_height)
    target_y = current_viewport_y + (new_anchor_y - old_anchor_y)
    if target_y < 0.0:
        return 0.0
    if target_y > max_y:
        return max_y
    return float(target_y)
