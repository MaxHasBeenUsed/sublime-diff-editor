"""Property-based invariant tests for core.alignment and core.folding."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from plugin.core.alignment import (
    build_anchor_map,
    clamp_horizontal,
    compute_alignment_gaps,
    compute_gap_padding,
    compute_viewport_pin,
)
from plugin.core.diff_engine.types import DiffResult, Hunk, LineSpan
from plugin.core.folding import plan_unchanged_folds, reconcile_user_and_plugin_folds


@st.composite
def _synthetic_diffs(draw):
    """Generate non-overlapping ordered Hunks with valid raw coordinates."""
    num_hunks = draw(st.integers(min_value=0, max_value=12))
    left_cursor = draw(st.integers(min_value=0, max_value=15))
    right_cursor = left_cursor
    hunks = []
    for idx in range(num_hunks):
        l_len = draw(st.integers(min_value=0, max_value=8))
        r_len = draw(st.integers(min_value=0, max_value=8))
        if l_len == 0 and r_len == 0:
            r_len = 1
        kind = "insert" if l_len == 0 else ("delete" if r_len == 0 else "modify")
        hunks.append(
            Hunk(
                hunk_id=idx + 1,
                kind=kind,
                left=LineSpan(left_cursor, left_cursor + l_len),
                right=LineSpan(right_cursor, right_cursor + r_len),
            )
        )
        gap_l = draw(st.integers(min_value=1, max_value=20))
        gap_r = draw(st.integers(min_value=1, max_value=20))
        left_cursor += l_len + gap_l
        right_cursor += r_len + gap_r
    left_total = left_cursor + draw(st.integers(min_value=0, max_value=20))
    right_total = right_cursor + draw(st.integers(min_value=0, max_value=20))
    return DiffResult(
        hunks=tuple(hunks),
        moved_blocks=(),
        left_line_count=left_total,
        right_line_count=right_total,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )


@pytest.mark.property
@given(
    anchors=st.lists(
        st.tuples(
            st.floats(min_value=-10.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=-10.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
        ),
        max_size=40,
    ),
    queries=st.lists(
        st.floats(min_value=-50.0, max_value=12000.0, allow_nan=False, allow_infinity=False),
        min_size=2,
        max_size=20,
    ),
)
def test_anchor_map_is_monotonic_and_non_negative(anchors, queries):
    amap = build_anchor_map(anchors)
    assert amap.anchors[0].left_y == 0.0
    assert amap.anchors[0].right_y == 0.0
    for i in range(1, len(amap.anchors)):
        assert amap.anchors[i].left_y >= amap.anchors[i - 1].left_y
        assert amap.anchors[i].right_y >= amap.anchors[i - 1].right_y

    sorted_q = sorted(queries)
    l2r = [amap.map_left_to_right(q) for q in sorted_q]
    r2l = [amap.map_right_to_left(q) for q in sorted_q]
    assert all(v >= 0.0 for v in l2r)
    assert all(v >= 0.0 for v in r2l)
    assert all(l2r[i] >= l2r[i - 1] for i in range(1, len(l2r)))
    assert all(r2l[i] >= r2l[i - 1] for i in range(1, len(r2l)))


@pytest.mark.property
@given(
    diff=_synthetic_diffs(),
    line_height=st.floats(min_value=1.0, max_value=64.0, allow_nan=False, allow_infinity=False),
    max_gaps=st.integers(min_value=0, max_value=20),
)
def test_alignment_gaps_respect_line_zero_and_cap(diff, line_height, max_gaps):
    gaps, paused = compute_alignment_gaps(
        diff, line_height=line_height, max_alignment_gaps=max_gaps
    )
    if max_gaps == 0:
        assert gaps == ()
        assert paused is False
    elif paused:
        assert gaps == ()
    else:
        assert len(gaps) <= max_gaps
        for gap in gaps:
            assert gap.side in ("left", "right")
            assert gap.anchor_line > 0
            assert gap.height_dip > 0.0


@pytest.mark.property
@given(
    height=st.floats(min_value=0.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    overhead=st.floats(min_value=-20.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    border=st.floats(min_value=0.0, max_value=20.0, allow_nan=False, allow_infinity=False),
)
def test_gap_padding_symmetric_and_non_negative(height, overhead, border):
    top, bottom = compute_gap_padding(height, overhead, border)
    assert top >= 0.0
    assert bottom == top


@pytest.mark.property
@given(
    x=st.floats(min_value=-100.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
    lw=st.floats(min_value=0.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
    vw=st.floats(min_value=0.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
)
def test_clamp_horizontal_within_bounds(x, lw, vw):
    res = clamp_horizontal(x, lw, vw)
    assert 0.0 <= res <= max(0.0, lw - vw)


@pytest.mark.property
@given(
    old_a=st.floats(min_value=0.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    new_a=st.floats(min_value=0.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    cur_y=st.floats(min_value=0.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
    lh=st.floats(min_value=0.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
    vh=st.floats(min_value=0.0, max_value=5000.0, allow_nan=False, allow_infinity=False),
)
def test_viewport_pin_within_bounds(old_a, new_a, cur_y, lh, vh):
    res = compute_viewport_pin(old_a, new_a, cur_y, lh, vh)
    assert 0.0 <= res <= max(0.0, lh - vh)


@pytest.mark.property
@given(
    diff=_synthetic_diffs(),
    ctx=st.integers(min_value=0, max_value=5),
    min_hidden=st.integers(min_value=1, max_value=5),
)
def test_planned_folds_never_overlap_hunks_and_meet_min_hidden(diff, ctx, min_hidden):
    folds = plan_unchanged_folds(diff, context_lines=ctx, min_hidden_lines=min_hidden)
    if not diff.hunks and not diff.moved_blocks:
        assert folds == ()
        return

    for f in folds:
        assert 0 <= f.left_start <= f.left_end < diff.left_line_count
        assert 0 <= f.right_start <= f.right_end < diff.right_line_count
        assert f.left_count >= min_hidden
        assert f.right_count >= min_hidden
        assert f.kind in ("leading", "interior", "trailing")
        for h in diff.hunks:
            # Inclusive fold must not intersect half-open [h.start, h.end)
            assert f.left_end < h.left.start or f.left_start >= h.left.end or h.left.is_empty
            assert f.right_end < h.right.start or f.right_start >= h.right.end or h.right.is_empty


@pytest.mark.property
@given(
    user_folds=st.sets(st.tuples(st.integers(0, 100), st.integers(0, 100)), max_size=10),
    prev_plugin=st.sets(st.tuples(st.integers(200, 300), st.integers(200, 300)), max_size=10),
    desired_plugin=st.sets(st.tuples(st.integers(200, 300), st.integers(200, 300)), max_size=10),
)
def test_reconcile_never_unfolds_user_folds(user_folds, prev_plugin, desired_plugin):
    current = list(user_folds | prev_plugin)
    to_unfold, to_fold = reconcile_user_and_plugin_folds(
        current, list(prev_plugin), list(desired_plugin)
    )
    assert set(to_unfold).isdisjoint(user_folds)
    assert set(to_fold).isdisjoint(set(current))
