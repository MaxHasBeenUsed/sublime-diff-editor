"""Unit tests for core.hunk_actions."""

import json
from pathlib import Path
from typing import List, Tuple

import pytest

from plugin.core.diff_engine.types import (
    DiffResult,
    Hunk,
    IntralineSpan,
    LineSpan,
    MovedBlock,
    PairedLine,
)
from plugin.core.hunk_actions import (
    LineEdit,
    apply_line_edits_to_text,
    build_moved_diff_preview,
    build_nav_stops,
    counterpart_target_line,
    find_active_hunk,
    line_edits_to_char_edits,
    navigate_hunk,
    plan_copy_all,
    plan_hunk_copy,
    plan_move_action,
    plan_multi_hunk_copy,
    plan_partial_copy,
)

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "hunk_actions"


def _apply_char_edits(text: str, edits: List[Tuple[int, int, str]]) -> str:
    """Apply descending (start, end, replacement) character edits like ST4."""
    result = text
    for start, end, repl in edits:
        assert 0 <= start <= end <= len(result)
        result = result[:start] + repl + result[end:]
    return result


def _simple_diff(
    hunks: Tuple[Hunk, ...],
    left_count: int,
    right_count: int,
    left_eof: bool = True,
    right_eof: bool = True,
    moved_blocks: Tuple[MovedBlock, ...] = (),
) -> DiffResult:
    return DiffResult(
        hunks=hunks,
        moved_blocks=moved_blocks,
        left_line_count=left_count,
        right_line_count=right_count,
        left_trailing_newline=left_eof,
        right_trailing_newline=right_eof,
    )


def _fixture_move_diff() -> Tuple[str, str, DiffResult, MovedBlock]:
    left_text = (FIXTURE_DIR / "left.py").read_text(encoding="utf-8")
    right_text = (FIXTURE_DIR / "right.py").read_text(encoding="utf-8")
    expected = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))
    ls, le = expected["left_move_span"]
    rs, re = expected["right_move_span"]
    paired = tuple(
        PairedLine(
            left_line=ls + i,
            right_line=rs + i,
            left_spans=(IntralineSpan(14, 15),) if ls + i == 5 else (),
            right_spans=(IntralineSpan(14, 15),) if rs + i == 13 else (),
        )
        for i in range(le - ls)
    )
    src_hunk = Hunk(
        hunk_id=1,
        kind="delete",
        left=LineSpan(ls, le),
        right=LineSpan(expected["right_insert_anchor"], expected["right_insert_anchor"]),
        paired_lines=paired,
        move_id=1,
        move_role="src",
    )
    dst_hunk = Hunk(
        hunk_id=2,
        kind="insert",
        left=LineSpan(expected["left_insert_anchor"], expected["left_insert_anchor"]),
        right=LineSpan(rs, re),
        paired_lines=paired,
        move_id=1,
        move_role="dst",
    )
    mb = MovedBlock(
        move_id=1,
        src_hunk_id=1,
        dst_hunk_id=2,
        left=LineSpan(ls, le),
        right=LineSpan(rs, re),
        paired_lines=paired,
        added_count=1,
        deleted_count=1,
        is_exact=False,
        is_reindented_only=False,
    )
    diff = _simple_diff((src_hunk, dst_hunk), 15, 15, moved_blocks=(mb,))
    return left_text, right_text, diff, mb


@pytest.mark.unit
class TestLineAndCharEdits:
    def test_preserves_literal_cr_and_eof_newline(self) -> None:
        text = "a\rb\r\nc\nd"
        edits = (LineEdit(start_line=1, end_line=2, replacement_lines=("X\r",)),)
        expected = "a\rb\r\nc\nd".replace("c", "X\r")
        out = apply_line_edits_to_text(text, edits)
        assert out == expected
        char_edits = line_edits_to_char_edits(text, edits)
        assert _apply_char_edits(text, char_edits) == out

    def test_empty_file_and_single_newline(self) -> None:
        e1 = (LineEdit(0, 0, ("",), touches_eof_newline=True, new_trailing_newline=True),)
        assert apply_line_edits_to_text("", e1) == "\n"
        assert _apply_char_edits("", line_edits_to_char_edits("", e1)) == "\n"

        e2 = (LineEdit(0, 1, (), touches_eof_newline=True, new_trailing_newline=False),)
        assert apply_line_edits_to_text("\n", e2) == ""
        assert _apply_char_edits("\n", line_edits_to_char_edits("\n", e2)) == ""

    def test_insert_at_eof_without_trailing_newline(self) -> None:
        text = "a\nb"
        edits = (LineEdit(start_line=2, end_line=2, replacement_lines=("c",)),)
        out = apply_line_edits_to_text(text, edits)
        assert out == "a\nb\nc"
        assert _apply_char_edits(text, line_edits_to_char_edits(text, edits)) == out

    def test_delete_final_line_without_trailing_newline(self) -> None:
        text = "a\nb\nc"
        edits = (LineEdit(start_line=2, end_line=3, replacement_lines=()),)
        out = apply_line_edits_to_text(text, edits)
        assert out == "a\nb"
        assert _apply_char_edits(text, line_edits_to_char_edits(text, edits)) == out

    def test_eof_newline_toggle_only(self) -> None:
        add_eof = (LineEdit(1, 1, (), touches_eof_newline=True, new_trailing_newline=True),)
        assert apply_line_edits_to_text("foo", add_eof) == "foo\n"
        assert _apply_char_edits("foo", line_edits_to_char_edits("foo", add_eof)) == "foo\n"

        rm_eof = (LineEdit(1, 1, (), touches_eof_newline=True, new_trailing_newline=False),)
        assert apply_line_edits_to_text("foo\n", rm_eof) == "foo"
        assert _apply_char_edits("foo\n", line_edits_to_char_edits("foo\n", rm_eof)) == "foo"

    def test_touching_replace_and_delete_last_line_no_overlap(self) -> None:
        text = "a\nb\nc"
        edits = (
            LineEdit(start_line=2, end_line=3, replacement_lines=()),
            LineEdit(start_line=1, end_line=2, replacement_lines=("B",)),
        )
        out = apply_line_edits_to_text(text, edits)
        assert out == "a\nB"
        char_edits = line_edits_to_char_edits(text, edits)
        # Ensure strictly descending and non-overlapping
        for i in range(len(char_edits) - 1):
            assert char_edits[i][0] >= char_edits[i + 1][1]
        assert _apply_char_edits(text, char_edits) == out

    def test_delete_entire_file(self) -> None:
        text = "a\nb\n"
        edits = (LineEdit(0, 2, ()),)
        assert apply_line_edits_to_text(text, edits) == ""
        assert _apply_char_edits(text, line_edits_to_char_edits(text, edits)) == ""


@pytest.mark.unit
class TestNavStopsAndNavigation:
    def test_build_nav_stops_includes_regular_and_both_move_ends(self) -> None:
        h0 = Hunk(0, "modify", LineSpan(0, 1), LineSpan(0, 2))
        h1 = Hunk(1, "delete", LineSpan(5, 8), LineSpan(6, 6), move_id=10, move_role="src")
        h2 = Hunk(2, "insert", LineSpan(15, 15), LineSpan(12, 15), move_id=10, move_role="dst")
        h3 = Hunk(3, "delete", LineSpan(20, 23), LineSpan(18, 18), move_id=20, move_role="src")
        h4 = Hunk(4, "insert", LineSpan(25, 25), LineSpan(20, 23), move_id=20, move_role="dst")
        mb1 = MovedBlock(10, 1, 2, LineSpan(5, 8), LineSpan(12, 15), added_count=2, deleted_count=1)
        mb2 = MovedBlock(20, 3, 4, LineSpan(20, 23), LineSpan(20, 23), is_reindented_only=True)
        diff = _simple_diff((h0, h1, h2, h3, h4), 30, 30, moved_blocks=(mb1, mb2))

        stops = build_nav_stops(diff)
        assert len(stops) == 5
        assert [s.hunk_id for s in stops] == [0, 1, 2, 3, 4]
        assert "+2/-1" in stops[0].summary
        assert "#1" in stops[1].summary and "⇄ Move" in stops[1].summary
        assert "L13" in stops[1].summary  # 1-based target line
        assert "(+2/-1)" in stops[1].summary
        assert "#1" in stops[2].summary and "L6" in stops[2].summary
        assert "#2" in stops[3].summary and "re-indented" in stops[3].summary

    def test_single_move_omits_hash_index(self) -> None:
        _, _, diff, _ = _fixture_move_diff()
        stops = build_nav_stops(diff)
        assert len(stops) == 2
        assert stops[0].summary.startswith("⇄ Move")
        assert "#1" not in stops[0].summary

    def test_navigate_wrap_and_anchor_memory(self) -> None:
        h0 = Hunk(0, "insert", LineSpan(5, 5), LineSpan(5, 7))  # 0-line on left at line 5
        h1 = Hunk(1, "modify", LineSpan(10, 12), LineSpan(12, 14))
        diff = _simple_diff((h0, h1), 15, 17)

        r1 = navigate_hunk(diff, "left", current_line=0, direction="next")
        assert r1.hunk_id == 0
        assert r1.target_line == 5
        assert r1.wrapped_notice is None
        assert r1.remembered_anchor_hunk_id == 0

        # Active hunk remembers 0-line anchor while caret stays on line 5
        assert find_active_hunk(diff, "left", 5, remembered_anchor_hunk_id=0) == h0
        assert find_active_hunk(diff, "left", 6, remembered_anchor_hunk_id=0) is None

        # Next from anchor advances to h1 (does not stick on h0)
        r2 = navigate_hunk(diff, "left", current_line=5, direction="next", active_anchor_hunk_id=0)
        assert r2.hunk_id == 1
        assert r2.target_line == 10
        assert r2.remembered_anchor_hunk_id is None

        # Next from h1 wraps to h0 with notice
        r3 = navigate_hunk(diff, "left", current_line=11, direction="next", wrap=True)
        assert r3.hunk_id == 0
        assert r3.target_line == 5
        assert r3.wrapped_notice == "Wrapped to first hunk"
        assert r3.remembered_anchor_hunk_id == 0

        # Prev from anchor wraps to h1 with notice
        r4 = navigate_hunk(
            diff, "left", current_line=5, direction="prev", wrap=True, active_anchor_hunk_id=0
        )
        assert r4.hunk_id == 1
        assert r4.target_line == 10
        assert r4.wrapped_notice == "Wrapped to last hunk"

    def test_navigate_no_wrap_and_empty_diff(self) -> None:
        empty = _simple_diff((), 10, 10)
        res = navigate_hunk(empty, "left", 3, "next")
        assert res.hunk_id is None
        assert res.target_line == 3
        assert res.wrapped_notice is None

        h0 = Hunk(0, "modify", LineSpan(2, 4), LineSpan(2, 4))
        diff = _simple_diff((h0,), 10, 10)
        res2 = navigate_hunk(diff, "left", 2, "next", wrap=False)
        assert res2.wrapped_notice is None
        assert res2.target_line == 2

    def test_navigate_clamps_eof_zero_line_anchor(self) -> None:
        h0 = Hunk(0, "insert", LineSpan(5, 5), LineSpan(5, 8))
        diff = _simple_diff((h0,), left_count=5, right_count=8)
        r = navigate_hunk(diff, "left", 0, "first")
        assert r.hunk_id == 0
        assert r.target_line == 4  # clamped to max valid line index
        assert r.remembered_anchor_hunk_id == 0
        assert find_active_hunk(diff, "left", 4, remembered_anchor_hunk_id=0) == h0
        assert find_active_hunk(diff, "left", 3, remembered_anchor_hunk_id=0) is None

    def test_counterpart_target_line_bounces_back(self) -> None:
        _, _, diff, _ = _fixture_move_diff()
        target = counterpart_target_line(diff, move_id=1, from_side="left", current_line=5)
        assert target == ("right", 13)
        bounce = counterpart_target_line(diff, move_id=1, from_side="right", current_line=13)
        assert bounce == ("left", 5)

        # Unknown move id returns None
        assert counterpart_target_line(diff, move_id=999, from_side="left", current_line=0) is None

    def test_counterpart_target_line_unpaired_clamped_offset(self) -> None:
        mb = MovedBlock(1, 0, 1, LineSpan(2, 7), LineSpan(10, 13))
        h0 = Hunk(0, "delete", LineSpan(2, 7), LineSpan(2, 2), move_id=1, move_role="src")
        h1 = Hunk(1, "insert", LineSpan(10, 10), LineSpan(10, 13), move_id=1, move_role="dst")
        diff = _simple_diff((h0, h1), 20, 20, moved_blocks=(mb,))
        assert counterpart_target_line(diff, 1, "left", 6) == ("right", 12)
        assert counterpart_target_line(diff, 1, "left", 3) == ("right", 11)


@pytest.mark.unit
class TestCopyAndRevertPlanning:
    def test_plan_hunk_copy_exact_raw_whitespace(self) -> None:
        left = "a\n  foo  \tc\nd\n"
        right = "a\nfoo c\nd\n"
        h = Hunk(0, "modify", LineSpan(1, 2), LineSpan(1, 2))
        diff = _simple_diff((h,), 3, 3)

        plan_r = plan_hunk_copy(diff, left, right, 0, "left_to_right")
        assert plan_r.target_side == "right"
        assert not plan_r.is_noop
        assert apply_line_edits_to_text(right, plan_r.edits) == left

    def test_interior_hunk_does_not_alter_eof_newline_final_hunk_does(self) -> None:
        left = "OLD\nmid\nend\n"
        right = "NEW\nmid\nend"
        h0 = Hunk(0, "modify", LineSpan(0, 1), LineSpan(0, 1))
        h_eof = Hunk(1, "modify", LineSpan(3, 3), LineSpan(3, 3), includes_eof_newline=True)
        diff = _simple_diff((h0, h_eof), 3, 3, left_eof=True, right_eof=False)

        p0 = plan_hunk_copy(diff, left, right, 0, "left_to_right")
        after0 = apply_line_edits_to_text(right, p0.edits)
        assert after0 == "OLD\nmid\nend"  # EOF newline untouched!

        p1 = plan_hunk_copy(diff, left, after0, 1, "left_to_right")
        after1 = apply_line_edits_to_text(after0, p1.edits)
        assert after1 == left  # Final hunk restores trailing newline!

        p_rm = plan_hunk_copy(diff, left, right, 1, "right_to_left")
        assert apply_line_edits_to_text(left, p_rm.edits) == "OLD\nmid\nend"

    def test_plan_hunk_copy_exact_move_is_noop_with_hint(self) -> None:
        left = "a\nM1\nM2\nM3\nb\n"
        right = "a\nb\nM1\nM2\nM3\n"
        h0 = Hunk(0, "delete", LineSpan(1, 4), LineSpan(1, 1), move_id=1, move_role="src")
        h1 = Hunk(1, "insert", LineSpan(5, 5), LineSpan(2, 5), move_id=1, move_role="dst")
        mb = MovedBlock(1, 0, 1, LineSpan(1, 4), LineSpan(2, 5), is_exact=True)
        diff = _simple_diff((h0, h1), 5, 5, moved_blocks=(mb,))

        plan = plan_hunk_copy(diff, left, right, 0, "left_to_right")
        assert plan.is_noop
        assert plan.edits == ()
        assert plan.hint == "Use Apply Move / Revert Move to relocate this moved block"

    def test_plan_hunk_copy_edited_move_syncs_in_place(self) -> None:
        left_text, right_text, diff, _ = _fixture_move_diff()
        plan = plan_hunk_copy(diff, left_text, right_text, 1, "left_to_right")
        assert not plan.is_noop
        updated_right = apply_line_edits_to_text(right_text, plan.edits)
        # Function stays below footer (in place), only line 13 changes x + 2 -> x + 1
        assert updated_right.splitlines()[13] == "    val = x + 1"
        assert updated_right.splitlines()[4] == "def body():"

    def test_plan_move_action_atomic_two_site_relocation(self) -> None:
        left_text, right_text, diff, _ = _fixture_move_diff()

        apply_plan = plan_move_action(diff, left_text, right_text, 1, "apply_move_left")
        assert apply_plan.target_side == "left"
        assert len(apply_plan.edits) == 2
        assert apply_line_edits_to_text(left_text, apply_plan.edits) == right_text
        char_edits_l = line_edits_to_char_edits(left_text, apply_plan.edits)
        assert _apply_char_edits(left_text, char_edits_l) == right_text

        revert_plan = plan_move_action(diff, left_text, right_text, 1, "revert_move_right")
        assert revert_plan.target_side == "right"
        assert len(revert_plan.edits) == 2
        assert apply_line_edits_to_text(right_text, revert_plan.edits) == left_text
        char_edits_r = line_edits_to_char_edits(right_text, revert_plan.edits)
        assert _apply_char_edits(right_text, char_edits_r) == left_text

    def test_plan_move_action_reindented_only_copies_leading_ws(self) -> None:
        left = "a\nfn():\n    x = 1\n    y = 2\nb\n"
        right = "a\nb\n    fn():\n        x = 1\n        y = 2\n"
        h0 = Hunk(0, "delete", LineSpan(1, 4), LineSpan(1, 1), move_id=1, move_role="src")
        h1 = Hunk(1, "insert", LineSpan(5, 5), LineSpan(2, 5), move_id=1, move_role="dst")
        paired = (
            PairedLine(1, 2),
            PairedLine(2, 3),
            PairedLine(3, 4),
        )
        mb = MovedBlock(
            1, 0, 1, LineSpan(1, 4), LineSpan(2, 5), paired_lines=paired, is_reindented_only=True
        )
        diff = _simple_diff((h0, h1), 5, 5, moved_blocks=(mb,))

        plan = plan_move_action(diff, left, right, 1, "copy_inner_right")
        assert not plan.is_noop
        assert apply_line_edits_to_text(right, plan.edits) == (
            "a\nb\nfn():\n    x = 1\n    y = 2\n"
        )

    def test_plan_partial_copy_paired_and_unpaired_lines(self) -> None:
        left = "h\nL0\nL1_extra\nL2\nt\n"
        right = "h\nR0\nR1_extra\nR2_extra\nR3\nt\n"
        paired = (PairedLine(1, 1), PairedLine(3, 4))
        h = Hunk(0, "modify", LineSpan(1, 4), LineSpan(1, 5), paired_lines=paired)
        diff = _simple_diff((h,), 5, 6)

        # Select only paired L0 on left -> replaces R0 only
        p1 = plan_partial_copy(diff, left, right, 0, "left", 1, 1, "left_to_right")
        assert apply_line_edits_to_text(right, p1.edits) == "h\nL0\nR1_extra\nR2_extra\nR3\nt\n"

        # Select L0 and unpaired L1_extra on left -> replaces R0 and inserts L1_extra after R0
        p2 = plan_partial_copy(diff, left, right, 0, "left", 1, 2, "left_to_right")
        assert apply_line_edits_to_text(right, p2.edits) == (
            "h\nL0\nL1_extra\nR1_extra\nR2_extra\nR3\nt\n"
        )

        # Select unpaired R2_extra on right and revert from left -> deletes R2_extra
        p3 = plan_partial_copy(diff, left, right, 0, "right", 3, 3, "left_to_right")
        assert apply_line_edits_to_text(right, p3.edits) == "h\nR0\nR1_extra\nR3\nt\n"

    def test_plan_multi_hunk_copy_merges_atomic_descending(self) -> None:
        left = "a\nL1\nc\nL3\ne\nL5\ng\n"
        right = "a\nR1\nc\nR3\ne\nR5\ng\n"
        h0 = Hunk(0, "modify", LineSpan(1, 2), LineSpan(1, 2))
        h1 = Hunk(1, "modify", LineSpan(3, 4), LineSpan(3, 4))
        h2 = Hunk(2, "modify", LineSpan(5, 6), LineSpan(5, 6))
        diff = _simple_diff((h0, h1, h2), 7, 7)

        plan = plan_multi_hunk_copy(diff, left, right, "left", [(1, 1), (5, 5)], "left_to_right")
        assert plan.hunk_count == 2
        assert plan.edits[0].start_line > plan.edits[1].start_line
        assert apply_line_edits_to_text(right, plan.edits) == "a\nL1\nc\nR3\ne\nL5\ng\n"

    def test_plan_copy_all(self) -> None:
        left = "a\nb\nc\n"
        right = "x\ny"
        h0 = Hunk(0, "modify", LineSpan(0, 3), LineSpan(0, 2), includes_eof_newline=True)
        diff = _simple_diff((h0,), 3, 2, left_eof=True, right_eof=False)

        p_r = plan_copy_all(diff, left, right, "left_to_right")
        assert p_r.hunk_count == 1
        assert apply_line_edits_to_text(right, p_r.edits) == left
        assert _apply_char_edits(right, line_edits_to_char_edits(right, p_r.edits)) == left

        p_l = plan_copy_all(diff, left, right, "right_to_left")
        assert apply_line_edits_to_text(left, p_l.edits) == right
        assert _apply_char_edits(left, line_edits_to_char_edits(left, p_l.edits)) == right

        p_noop = plan_copy_all(diff, left, left, "left_to_right")
        assert p_noop.is_noop


@pytest.mark.unit
class TestMovedDiffPreview:
    def test_edited_move_preview_with_context_and_intraline(self) -> None:
        left_text, right_text, _, mb = _fixture_move_diff()
        preview = build_moved_diff_preview(left_text, right_text, mb, context_lines=1, max_lines=40)
        assert not preview.is_exact
        assert not preview.is_reindented_only
        assert not preview.truncated
        assert preview.indent_summary is None
        kinds = [r.kind for r in preview.rows]
        assert kinds == ["ctx", "del", "ins", "ctx"]
        assert preview.rows[1].intraline_spans == (IntralineSpan(14, 15),)
        assert preview.rows[2].intraline_spans == (IntralineSpan(14, 15),)

    def test_reindented_move_preview_summary(self) -> None:
        left = "def f():\n    return 1\n"
        right = "    def f():\n        return 1\n"
        mb = MovedBlock(
            1,
            0,
            1,
            LineSpan(0, 2),
            LineSpan(0, 2),
            paired_lines=(PairedLine(0, 0), PairedLine(1, 1)),
            is_reindented_only=True,
        )
        preview = build_moved_diff_preview(left, right, mb)
        assert preview.is_reindented_only
        assert preview.indent_summary == "+4 spaces"
        assert not preview.is_exact
        assert len(preview.rows) == 4

    def test_exact_move_preview(self) -> None:
        text = "a\nb\nc\n"
        mb = MovedBlock(1, 0, 1, LineSpan(0, 3), LineSpan(0, 3), is_exact=True)
        preview = build_moved_diff_preview(text, text, mb)
        assert preview.is_exact
        assert preview.rows == ()
        assert preview.total_rows == 0

    def test_preview_truncation_cap(self) -> None:
        left = "\n".join(f"old_{i}" for i in range(30)) + "\n"
        right = "\n".join(f"new_{i}" for i in range(30)) + "\n"
        paired = tuple(PairedLine(i, i) for i in range(30))
        mb = MovedBlock(1, 0, 1, LineSpan(0, 30), LineSpan(0, 30), paired_lines=paired)
        preview = build_moved_diff_preview(left, right, mb, context_lines=2, max_lines=10)
        assert preview.truncated
        assert preview.total_rows == 60
        assert len(preview.rows) == 10
