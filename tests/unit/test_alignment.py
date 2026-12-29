"""Unit tests for core.alignment."""

import pytest

from plugin.core.alignment import (
    AlignmentGap,
    AnchorMap,
    AnchorPoint,
    arbitrate_leader,
    build_anchor_map,
    clamp_horizontal,
    compute_alignment_gaps,
    compute_gap_padding,
    compute_viewport_pin,
)
from plugin.core.diff_engine.types import DiffResult, Hunk, LineSpan


def _make_diff(hunks, left_lines=100, right_lines=100):
    return DiffResult(
        hunks=tuple(hunks),
        moved_blocks=(),
        left_line_count=left_lines,
        right_line_count=right_lines,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )


@pytest.mark.unit
class TestComputeAlignmentGaps:
    def test_empty_diff_produces_no_gaps(self):
        diff = _make_diff([])
        gaps, paused = compute_alignment_gaps(diff, line_height=22.0)
        assert gaps == ()
        assert paused is False

    def test_equal_height_hunk_produces_no_gap(self):
        hunk = Hunk(1, "modify", LineSpan(5, 8), LineSpan(5, 8))
        gaps, paused = compute_alignment_gaps(_make_diff([hunk]), line_height=22.0)
        assert gaps == ()
        assert paused is False

    def test_pure_insert_places_gap_on_left_below_prev_line(self):
        hunk = Hunk(1, "insert", LineSpan(10, 10), LineSpan(10, 14))
        gaps, paused = compute_alignment_gaps(_make_diff([hunk]), line_height=22.0)
        assert paused is False
        assert gaps == (
            AlignmentGap(
                side="left",
                anchor_line=9,
                height_dip=88.0,
                extra_lines=4,
                hunk_id=1,
            ),
        )

    def test_pure_delete_places_gap_on_right_below_prev_line(self):
        hunk = Hunk(2, "delete", LineSpan(10, 13), LineSpan(10, 10))
        gaps, paused = compute_alignment_gaps(_make_diff([hunk]), line_height=22.0)
        assert paused is False
        assert gaps == (
            AlignmentGap(
                side="right",
                anchor_line=9,
                height_dip=66.0,
                extra_lines=3,
                hunk_id=2,
            ),
        )

    def test_unequal_modify_places_gap_on_shorter_end_minus_one(self):
        hunk = Hunk(3, "modify", LineSpan(10, 12), LineSpan(10, 15))
        gaps, paused = compute_alignment_gaps(_make_diff([hunk]), line_height=20.0)
        assert paused is False
        assert gaps == (
            AlignmentGap(
                side="left",
                anchor_line=11,
                height_dip=60.0,
                extra_lines=3,
                hunk_id=3,
            ),
        )

    def test_line_zero_rules_skip_anchor_lte_zero(self):
        hunks = [
            # Pure insert at line 0 -> anchor_line = -1
            Hunk(1, "insert", LineSpan(0, 0), LineSpan(0, 3)),
            # Pure insert at line 1 -> anchor_line = 0
            Hunk(2, "insert", LineSpan(1, 1), LineSpan(4, 7)),
            # Leading modify with 1 line on shorter side -> anchor_line = 0
            Hunk(3, "modify", LineSpan(0, 1), LineSpan(0, 4)),
            # Leading modify with 2 lines on shorter side -> anchor_line = 1 (safe)
            Hunk(4, "modify", LineSpan(0, 2), LineSpan(0, 5)),
        ]
        gaps, paused = compute_alignment_gaps(_make_diff(hunks), line_height=22.0)
        assert paused is False
        assert [g.hunk_id for g in gaps] == [4]
        assert gaps[0].anchor_line == 1

    def test_soft_wrap_height_dicts_override_line_counts(self):
        # Equal line counts, but left wraps taller by 22 DIP
        h1 = Hunk(1, "modify", LineSpan(5, 7), LineSpan(5, 7))
        # Equal line counts, wrap delta <= 0.5 DIP -> ignored
        h2 = Hunk(2, "modify", LineSpan(20, 22), LineSpan(20, 22))
        # Unequal line counts, but wrap makes visual heights equal -> ignored
        h3 = Hunk(3, "modify", LineSpan(30, 32), LineSpan(30, 31))
        gaps, paused = compute_alignment_gaps(
            _make_diff([h1, h2, h3]),
            line_height=22.0,
            left_hunk_heights_dip={1: 66.0, 2: 44.4, 3: 44.0},
            right_hunk_heights_dip={1: 44.0, 2: 44.0, 3: 44.0},
        )
        assert paused is False
        assert gaps == (
            AlignmentGap(
                side="right",
                anchor_line=6,
                height_dip=22.0,
                extra_lines=0,
                hunk_id=1,
            ),
        )

    def test_small_line_height_without_wrap_dicts_still_emits_gap(self):
        hunk = Hunk(1, "insert", LineSpan(5, 5), LineSpan(5, 6))
        gaps, paused = compute_alignment_gaps(_make_diff([hunk]), line_height=0.4)
        assert paused is False
        assert len(gaps) == 1
        assert gaps[0].height_dip == pytest.approx(0.4)

    def test_moved_block_endpoint_hunks_receive_alignment_gaps(self):
        src_hunk = Hunk(10, "delete", LineSpan(5, 9), LineSpan(5, 5), move_id=1, move_role="src")
        dst_hunk = Hunk(
            11, "insert", LineSpan(40, 40), LineSpan(36, 40), move_id=1, move_role="dst"
        )
        gaps, paused = compute_alignment_gaps(_make_diff([src_hunk, dst_hunk]), line_height=22.0)
        assert paused is False
        assert gaps == (
            AlignmentGap("right", 4, 88.0, 4, 10),
            AlignmentGap("left", 39, 88.0, 4, 11),
        )

    def test_max_alignment_gaps_disabled_when_zero(self):
        hunk = Hunk(1, "insert", LineSpan(5, 5), LineSpan(5, 8))
        gaps, paused = compute_alignment_gaps(
            _make_diff([hunk]), line_height=22.0, max_alignment_gaps=0
        )
        assert gaps == ()
        assert paused is False

    def test_max_alignment_gaps_cap_pauses_when_exceeded(self):
        hunks = [
            Hunk(i, "insert", LineSpan(i + 2, i + 2), LineSpan(i + 2, i + 3)) for i in range(6)
        ]
        gaps_ok, paused_ok = compute_alignment_gaps(
            _make_diff(hunks), line_height=22.0, max_alignment_gaps=6
        )
        assert len(gaps_ok) == 6
        assert paused_ok is False

        gaps_paused, paused = compute_alignment_gaps(
            _make_diff(hunks), line_height=22.0, max_alignment_gaps=5
        )
        assert gaps_paused == ()
        assert paused is True


@pytest.mark.unit
class TestComputeGapPadding:
    def test_calibrated_overhead_subtraction(self):
        # Probe 4: 3 lines at 22 DIP = 66 DIP, overhead 4 DIP, border 2 DIP -> 60 / 2 = 30 each
        top, bottom = compute_gap_padding(66.0, overhead_dip=4.0, border_dip=2.0)
        assert top == pytest.approx(30.0)
        assert bottom == pytest.approx(30.0)

    def test_clamps_to_zero_when_overhead_exceeds_height(self):
        top, bottom = compute_gap_padding(4.0, overhead_dip=10.0, border_dip=2.0)
        assert top == 0.0
        assert bottom == 0.0

    def test_negative_overhead_clamped_to_zero(self):
        top, bottom = compute_gap_padding(22.0, overhead_dip=-5.0, border_dip=2.0)
        assert top == pytest.approx(10.0)
        assert bottom == pytest.approx(10.0)


@pytest.mark.unit
class TestAnchorMap:
    def test_empty_anchor_map_is_identity(self):
        amap = build_anchor_map([])
        assert isinstance(amap, AnchorMap)
        assert amap.anchors == (AnchorPoint(0.0, 0.0),)
        assert amap.map_left_to_right(0.0) == 0.0
        assert amap.map_left_to_right(120.0) == pytest.approx(120.0)
        assert amap.map_right_to_left(85.0) == pytest.approx(85.0)
        assert amap.map_left_to_right(-10.0) == 0.0

    def test_piecewise_linear_interpolation_and_extrapolation(self):
        amap = build_anchor_map([(200.0, 150.0), (100.0, 50.0)])
        assert amap.map_left_to_right(50.0) == pytest.approx(25.0)
        assert amap.map_left_to_right(150.0) == pytest.approx(100.0)
        assert amap.map_left_to_right(250.0) == pytest.approx(200.0)
        assert amap.map_right_to_left(25.0) == pytest.approx(50.0)
        assert amap.map_right_to_left(100.0) == pytest.approx(150.0)
        assert amap.map_right_to_left(200.0) == pytest.approx(250.0)

    def test_enforces_monotonicity_and_handles_flat_vertical_segments(self):
        amap = build_anchor_map(
            [
                (100.0, 80.0),
                (100.0, 140.0),
                (150.0, 100.0),  # non-monotonic right_y -> clamped to 140.0
                (250.0, 140.0),  # flat right_y segment
            ]
        )
        assert amap.anchors[0] == AnchorPoint(0.0, 0.0)
        # No division by zero on vertical segment at left=100
        assert amap.map_left_to_right(100.0) >= 80.0
        # No division by zero on flat segment at right=140
        assert amap.map_right_to_left(140.0) >= 100.0
        # Non-decreasing across dense samples
        prev_r = -1.0
        for y in range(0, 300, 5):
            r = amap.map_left_to_right(float(y))
            assert r >= prev_r
            prev_r = r


@pytest.mark.unit
class TestScrollHelpers:
    def test_clamp_horizontal(self):
        assert clamp_horizontal(-10.0, 500.0, 300.0) == 0.0
        assert clamp_horizontal(100.0, 500.0, 300.0) == 100.0
        assert clamp_horizontal(250.0, 500.0, 300.0) == 200.0
        assert clamp_horizontal(50.0, 200.0, 300.0) == 0.0

    def test_arbitrate_leader(self):
        assert arbitrate_leader((0.0, 10.0), (0.0, 10.0), (0.0, 20.0), (0.0, 20.0), "left") is None
        # Within epsilon
        assert arbitrate_leader((0.0, 10.2), (0.0, 10.0), (0.0, 20.0), (0.0, 20.0), "left") is None
        # Only left moved
        assert (
            arbitrate_leader((0.0, 11.0), (0.0, 10.0), (0.0, 20.0), (0.0, 20.0), "right") == "left"
        )
        # Only right moved (horizontal)
        assert (
            arbitrate_leader((0.0, 10.0), (0.0, 10.0), (5.0, 20.0), (0.0, 20.0), "left") == "right"
        )
        # Simultaneous tie favors focused side
        assert (
            arbitrate_leader((0.0, 15.0), (0.0, 10.0), (0.0, 25.0), (0.0, 20.0), "right") == "right"
        )
        assert (
            arbitrate_leader((0.0, 15.0), (0.0, 10.0), (0.0, 25.0), (0.0, 20.0), "invalid")
            == "left"
        )

    def test_compute_viewport_pin(self):
        assert compute_viewport_pin(
            old_anchor_y=100.0,
            new_anchor_y=144.0,
            current_viewport_y=80.0,
            layout_height=1000.0,
            viewport_height=400.0,
        ) == pytest.approx(124.0)
        # Clamps lower bound
        assert compute_viewport_pin(200.0, 50.0, 40.0, 1000.0, 400.0) == 0.0
        # Clamps upper bound
        assert compute_viewport_pin(100.0, 500.0, 300.0, 1000.0, 400.0) == pytest.approx(600.0)
        # Layout shorter than viewport
        assert compute_viewport_pin(0.0, 20.0, 0.0, 200.0, 400.0) == 0.0
