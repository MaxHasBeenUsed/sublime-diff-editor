"""Unit tests for core.folding."""

import json
from pathlib import Path

import pytest

from plugin.core.diff_engine.types import DiffResult, Hunk, LineSpan, MovedBlock
from plugin.core.folding import (
    UnchangedFold,
    apply_incremental_reveal,
    format_fold_label,
    plan_unchanged_folds,
    reconcile_user_and_plugin_folds,
)

FIXTURE_PATH = Path(__file__).parent.parent / "fixtures" / "folding" / "golden_cases.json"


def _make_diff(hunks, left_lines, right_lines, moved_blocks=()):
    return DiffResult(
        hunks=tuple(hunks),
        moved_blocks=tuple(moved_blocks),
        left_line_count=left_lines,
        right_line_count=right_lines,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )


@pytest.mark.unit
class TestPlanUnchangedFolds:
    def test_disabled_returns_empty(self):
        diff = _make_diff([Hunk(1, "modify", LineSpan(20, 21), LineSpan(20, 21))], 40, 40)
        assert plan_unchanged_folds(diff, collapse_enabled=False) == ()

    def test_identical_zero_hunks_remain_unfolded(self):
        diff = _make_diff([], 100, 100)
        assert plan_unchanged_folds(diff, collapse_enabled=True) == ()

    def test_leading_interior_trailing_thresholds(self):
        # Leading raw [0, 6) -> 3 context + 3 hidden -> folds [0, 2]
        # Hunk 1: [6, 7)
        # Interior raw [7, 16) -> 9 lines = 3+3+3 -> folds [10, 12]
        # Hunk 2: [16, 17)
        # Trailing raw [17, 23) -> 6 lines = 3+3 -> folds [20, 22]
        hunks = [
            Hunk(1, "modify", LineSpan(6, 7), LineSpan(6, 7)),
            Hunk(2, "modify", LineSpan(16, 17), LineSpan(16, 17)),
        ]
        folds = plan_unchanged_folds(_make_diff(hunks, 23, 23))
        assert len(folds) == 3

        assert (folds[0].left_start, folds[0].left_end, folds[0].kind) == (0, 2, "leading")
        assert (folds[1].left_start, folds[1].left_end, folds[1].kind) == (10, 12, "interior")
        assert (folds[2].left_start, folds[2].left_end, folds[2].kind) == (20, 22, "trailing")

    def test_just_below_thresholds_do_not_fold(self):
        # Leading [0, 5), Hunk [5, 6), Interior [6, 14) (8 lines), Hunk [14, 15), Trailing [15, 20)
        hunks = [
            Hunk(1, "modify", LineSpan(5, 6), LineSpan(5, 6)),
            Hunk(2, "modify", LineSpan(14, 15), LineSpan(14, 15)),
        ]
        assert plan_unchanged_folds(_make_diff(hunks, 20, 20)) == ()

    def test_asymmetric_raw_spans_under_ignore_blank_lines(self):
        # Left has 10 leading lines (7 hidden), Right has 6 leading lines (3 hidden)
        hunk = Hunk(1, "modify", LineSpan(10, 11), LineSpan(6, 7))
        folds = plan_unchanged_folds(_make_diff([hunk], 11, 7))
        assert len(folds) == 1
        assert (folds[0].left_start, folds[0].left_end) == (0, 6)
        assert (folds[0].right_start, folds[0].right_end) == (0, 2)

        # If shorter side has only 2 hidden lines (< min_hidden_lines=3), do not fold
        hunk_short = Hunk(1, "modify", LineSpan(10, 11), LineSpan(5, 6))
        assert plan_unchanged_folds(_make_diff([hunk_short], 11, 6)) == ()

    def test_moved_blocks_preserve_context(self):
        src = Hunk(1, "delete", LineSpan(15, 19), LineSpan(15, 15), move_id=1, move_role="src")
        dst = Hunk(2, "insert", LineSpan(35, 35), LineSpan(31, 35), move_id=1, move_role="dst")
        mb = MovedBlock(1, 1, 2, LineSpan(15, 19), LineSpan(31, 35))
        folds = plan_unchanged_folds(_make_diff([src, dst], 50, 50, moved_blocks=(mb,)))
        assert len(folds) == 3
        # Leading fold stops 3 lines before src (15 - 3 = 12 -> end 11)
        assert (folds[0].left_start, folds[0].left_end) == (0, 11)
        assert (folds[0].right_start, folds[0].right_end) == (0, 11)
        # Interior fold respects 3 lines after src and 3 before dst
        assert (folds[1].left_start, folds[1].left_end) == (22, 31)
        assert (folds[1].right_start, folds[1].right_end) == (18, 27)
        # Trailing fold starts 3 lines after dst
        assert (folds[2].left_start, folds[2].left_end) == (38, 49)
        assert (folds[2].right_start, folds[2].right_end) == (38, 49)

    def test_moved_block_only_without_matching_hunks_never_collapses(self):
        mb = MovedBlock(1, 99, 100, LineSpan(10, 14), LineSpan(30, 34))
        folds = plan_unchanged_folds(_make_diff([], 50, 50, moved_blocks=(mb,)))
        assert folds == ()

    def test_sticky_unfolded_keys_omit_fold(self):
        hunk = Hunk(1, "modify", LineSpan(20, 21), LineSpan(20, 21))
        diff = _make_diff([hunk], 40, 40)
        initial = plan_unchanged_folds(diff)
        assert len(initial) == 2
        sticky = {initial[0].key}
        after = plan_unchanged_folds(diff, sticky_unfolded_keys=sticky)
        assert len(after) == 1
        assert after[0].key == initial[1].key

    def test_reveal_overrides_shrink_and_drop_below_min_hidden(self):
        hunk = Hunk(1, "modify", LineSpan(20, 21), LineSpan(20, 21))
        diff = _make_diff([hunk], 40, 40)
        initial = plan_unchanged_folds(diff)
        leading_key = initial[0].key  # (0, 16, 0, 16)
        trailing_key = initial[1].key  # (24, 39, 24, 39)

        # Reveal 5 from top of leading and 14 from bottom of trailing (leaves 2 < 3 -> dropped)
        updated = plan_unchanged_folds(
            diff,
            reveal_overrides={leading_key: (5, 0), trailing_key: (0, 14)},
        )
        assert len(updated) == 1
        assert (updated[0].left_start, updated[0].left_end) == (5, 16)
        assert updated[0].top_revealed == 5
        assert updated[0].key == leading_key

    def test_golden_fixture_cases(self):
        data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        for case in data["cases"]:
            hunks = [
                Hunk(
                    h["hunk_id"],
                    h["kind"],
                    LineSpan(h["left"][0], h["left"][1]),
                    LineSpan(h["right"][0], h["right"][1]),
                )
                for h in case["hunks"]
            ]
            diff = _make_diff(hunks, case["left_line_count"], case["right_line_count"])
            folds = plan_unchanged_folds(
                diff,
                context_lines=case.get("context_lines", 3),
                min_hidden_lines=case.get("min_hidden_lines", 3),
            )
            got = [
                {
                    "left": [f.left_start, f.left_end],
                    "right": [f.right_start, f.right_end],
                    "kind": f.kind,
                }
                for f in folds
            ]
            assert got == case["expected"], f"Case {case['name']} mismatch"


@pytest.mark.unit
class TestIncrementalReveal:
    def test_expand_returns_none(self):
        fold = UnchangedFold("f1", 10, 40, 10, 40, "interior")
        assert apply_incremental_reveal(fold, "expand") is None

    def test_above_and_below_preserve_original_key(self):
        fold = UnchangedFold("f1", 10, 60, 12, 62, "interior")
        orig_key = fold.key

        after_above = apply_incremental_reveal(fold, "above", step=20)
        assert after_above is not None
        assert (after_above.left_start, after_above.left_end) == (30, 60)
        assert (after_above.right_start, after_above.right_end) == (32, 62)
        assert after_above.top_revealed == 20
        assert after_above.key == orig_key

        after_below = apply_incremental_reveal(after_above, "below", step=15)
        assert after_below is not None
        assert (after_below.left_start, after_below.left_end) == (30, 45)
        assert (after_below.right_start, after_below.right_end) == (32, 47)
        assert after_below.bottom_revealed == 15
        assert after_below.key == orig_key

    def test_auto_expands_when_remaining_below_min_hidden_lines(self):
        fold = UnchangedFold("f1", 10, 31, 10, 31, "interior")  # 22 lines
        # Reveal 20 -> 2 remaining < 3 -> returns None
        assert apply_incremental_reveal(fold, "above", step=20, min_hidden_lines=3) is None
        assert apply_incremental_reveal(fold, "below", step=20, min_hidden_lines=3) is None

    def test_auto_expands_when_asymmetric_shorter_side_drops_below_min(self):
        fold = UnchangedFold("f1", 10, 35, 10, 31, "interior")  # left 26, right 22
        assert apply_incremental_reveal(fold, "above", step=20, min_hidden_lines=3) is None

    def test_invalid_direction_raises_value_error(self):
        fold = UnchangedFold("f1", 10, 40, 10, 40, "interior")
        with pytest.raises(ValueError):
            apply_incremental_reveal(fold, "sideways")


@pytest.mark.unit
class TestFormatFoldLabel:
    def test_interior_equal_counts(self):
        fold = UnchangedFold("f1", 3, 22, 3, 22, "interior")
        assert (
            format_fold_label(fold, side="left", expand_step=20)
            == "L4–L23 (20 unchanged lines) [Expand] [↑ +20] [↓ +20]"
        )

    def test_interior_asymmetric_counts_right_side(self):
        fold = UnchangedFold("f1", 3, 22, 5, 26, "interior")
        assert (
            format_fold_label(fold, side="right", expand_step=10)
            == "L6–L27 (20/22 unchanged lines) [Expand] [↑ +10] [↓ +10]"
        )

    def test_leading_omits_up_control(self):
        fold = UnchangedFold("f1", 0, 9, 0, 9, "leading")
        assert (
            format_fold_label(fold, side="left", expand_step=20)
            == "L1–L10 (10 unchanged lines) [Expand] [↓ +20]"
        )

    def test_trailing_omits_down_control(self):
        fold = UnchangedFold("f1", 49, 64, 49, 64, "trailing")
        assert (
            format_fold_label(fold, side="left", expand_step=20)
            == "L50–L65 (16 unchanged lines) [Expand] [↑ +20]"
        )

    def test_invalid_side_raises_value_error(self):
        fold = UnchangedFold("f1", 0, 9, 0, 9, "leading")
        with pytest.raises(ValueError):
            format_fold_label(fold, side="middle")


@pytest.mark.unit
class TestReconcileUserAndPluginFolds:
    def test_preserves_preexisting_user_folds(self):
        user_fold = (100, 150)
        old_plugin = (10, 40)
        new_plugin = (10, 35)
        kept_plugin = (200, 250)

        to_unfold, to_fold = reconcile_user_and_plugin_folds(
            current_folded=[user_fold, old_plugin, kept_plugin],
            prev_plugin_folds=[old_plugin, kept_plugin],
            desired_plugin_folds=[new_plugin, kept_plugin],
        )
        assert to_unfold == [old_plugin]
        assert to_fold == [new_plugin]

    def test_already_unfolded_prev_plugin_fold_not_in_to_unfold(self):
        to_unfold, to_fold = reconcile_user_and_plugin_folds(
            current_folded=[],
            prev_plugin_folds=[(10, 40)],
            desired_plugin_folds=[(50, 80)],
        )
        assert to_unfold == []
        assert to_fold == [(50, 80)]

    def test_toggling_off_unfolds_only_plugin_folds(self):
        user_fold = (5, 25)
        plugin_fold = (40, 80)
        to_unfold, to_fold = reconcile_user_and_plugin_folds(
            current_folded=[user_fold, plugin_fold],
            prev_plugin_folds=[plugin_fold],
            desired_plugin_folds=[],
        )
        assert to_unfold == [plugin_fold]
        assert to_fold == []
