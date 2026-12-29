"""Hypothesis property-based invariant tests for the diff engine."""

from typing import List

from hypothesis import given, settings
from hypothesis import strategies as st

from plugin.core.diff_engine import CancelToken, DiffOptions, DiffResult, compute_diff
from plugin.core.diff_engine.normalize import normalize_side, split_lines_with_eof

LINE_ATOMS = st.sampled_from(
    [
        "",
        "   ",
        "\t",
        "alpha",
        "  alpha  ",
        "al pha",
        "beta = 1",
        "beta = 2",
        "def foo():",
        "    return 1",
        "    return 2",
        "}",
        "{",
        "gamma_one",
        "gamma_two",
    ]
)

DOC_TEXT = st.lists(LINE_ATOMS, max_size=40).flatmap(
    lambda lines: st.booleans().map(
        lambda trailing: (
            "" if not lines and not trailing else "\n".join(lines) + ("\n" if trailing else "")
        )
    )
)


def _apply_hunks(left_text: str, result: DiffResult, right_text: str) -> str:
    left_lines, left_trailing = split_lines_with_eof(left_text)
    right_lines, right_trailing = split_lines_with_eof(right_text)
    out: List[str] = []
    cursor = 0
    saw_eof = False
    for hunk in result.hunks:
        if hunk.includes_eof_newline:
            saw_eof = True
        assert hunk.left.start >= cursor
        out.extend(left_lines[cursor : hunk.left.start])
        out.extend(right_lines[hunk.right.start : hunk.right.end])
        cursor = hunk.left.end
    out.extend(left_lines[cursor:])
    trailing = right_trailing if saw_eof else left_trailing
    if not out and not trailing:
        return ""
    return "\n".join(out) + ("\n" if trailing else "")


def _assert_structural_invariants(result: DiffResult, left_text: str, right_text: str) -> None:
    left_lines, _ = split_lines_with_eof(left_text)
    right_lines, _ = split_lines_with_eof(right_text)
    assert result.left_line_count == len(left_lines)
    assert result.right_line_count == len(right_lines)

    prev_l = 0
    prev_r = 0
    by_id = {}
    for expected_id, hunk in enumerate(result.hunks):
        assert hunk.hunk_id == expected_id
        assert hunk.kind in ("delete", "insert", "modify")
        assert 0 <= hunk.left.start <= hunk.left.end <= result.left_line_count
        assert 0 <= hunk.right.start <= hunk.right.end <= result.right_line_count
        assert hunk.left.start >= prev_l
        assert hunk.right.start >= prev_r
        prev_l = hunk.left.end
        prev_r = hunk.right.end
        by_id[hunk.hunk_id] = hunk

        for pl in hunk.paired_lines:
            assert hunk.left.start <= pl.left_line < hunk.left.end
            assert hunk.right.start <= pl.right_line < hunk.right.end
            l_len = len(left_lines[pl.left_line])
            r_len = len(right_lines[pl.right_line])
            col = 0
            for sp in pl.left_spans:
                assert col <= sp.start_col < sp.end_col <= l_len
                col = sp.end_col
            col = 0
            for sp in pl.right_spans:
                assert col <= sp.start_col < sp.end_col <= r_len
                col = sp.end_col

    prev_mb_l = 0
    for expected_mid, mb in enumerate(result.moved_blocks):
        assert mb.move_id == expected_mid
        assert mb.src_hunk_id in by_id and mb.dst_hunk_id in by_id
        assert 0 <= mb.left.start < mb.left.end <= result.left_line_count
        assert 0 <= mb.right.start < mb.right.end <= result.right_line_count
        assert mb.left.start >= prev_mb_l
        prev_mb_l = mb.left.end


@settings(max_examples=120, deadline=None)
@given(left=DOC_TEXT, right=DOC_TEXT, show_moves=st.booleans())
def test_exact_mode_roundtrip_and_invariants(left: str, right: str, show_moves: bool) -> None:
    opts = DiffOptions(
        ignore_whitespace="off",
        ignore_blank_lines=False,
        ignore_line_endings=True,
        show_moves=show_moves,
        max_computation_time_ms=0,
    )
    res = compute_diff(left, right, opts)
    _assert_structural_invariants(res, left, right)
    assert _apply_hunks(left, res, right) == right


@settings(max_examples=100, deadline=None)
@given(
    left=DOC_TEXT,
    right=DOC_TEXT,
    ws=st.sampled_from(["off", "trim", "all"]),
    ignore_blank=st.booleans(),
)
def test_norm_to_raw_and_invariants_across_modes(
    left: str, right: str, ws: str, ignore_blank: bool
) -> None:
    opts = DiffOptions(
        ignore_whitespace=ws,
        ignore_blank_lines=ignore_blank,
        max_computation_time_ms=0,
    )
    l_lines, l_nl = split_lines_with_eof(left)
    r_lines, r_nl = split_lines_with_eof(right)
    l_side = normalize_side(l_lines, l_nl, opts)
    r_side = normalize_side(r_lines, r_nl, opts)

    assert len(l_side.norm_lines) == len(l_side.norm_to_raw)
    assert len(r_side.norm_lines) == len(r_side.norm_to_raw)
    assert all(0 <= idx < len(l_lines) for idx in l_side.norm_to_raw)
    assert all(0 <= idx < len(r_lines) for idx in r_side.norm_to_raw)
    assert l_side.norm_to_raw == sorted(set(l_side.norm_to_raw))
    assert r_side.norm_to_raw == sorted(set(r_side.norm_to_raw))

    res = compute_diff(left, right, opts)
    _assert_structural_invariants(res, left, right)


@settings(max_examples=40, deadline=None)
@given(left=DOC_TEXT, right=DOC_TEXT)
def test_early_cancel_returns_valid_cancelled_result(left: str, right: str) -> None:
    token = CancelToken(generation=99)
    token.cancel()
    res = compute_diff(left, right, cancel_token=token)
    assert res.cancelled is True
    _assert_structural_invariants(res, left, right)
