"""Unit tests for the pure-Python 3.8 diff engine."""

from pathlib import Path
from typing import List

from plugin.core.diff_engine import (
    CancelToken,
    DiffOptions,
    DiffResult,
    Hunk,
    LineSpan,
    compute_diff,
)
from plugin.core.diff_engine.heuristics import (
    END_OF_FILE_PENALTY,
    POST_BLANK_WEIGHT,
    RELATIVE_INDENT_PENALTY,
    RELATIVE_INDENT_WITH_BLANK_PENALTY,
    START_OF_FILE_PENALTY,
    TOTAL_BLANK_WEIGHT,
    compact_and_shift_blocks,
    merge_short_matches,
)
from plugin.core.diff_engine.intraline import (
    diff_line_pair,
    pair_modified_lines,
    tokenize_line,
)
from plugin.core.diff_engine.line_diff import align_lines, intern_lines, myers_diff_ids
from plugin.core.diff_engine.normalize import (
    normalize_eol_label,
    normalize_side,
    split_lines_with_eof,
)

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def _apply_hunks(left_text: str, result: DiffResult, right_text: str) -> str:
    """Reconstruct right_text from left_text using exact-mode result hunks."""
    left_lines, left_trailing = split_lines_with_eof(left_text)
    right_lines, right_trailing = split_lines_with_eof(right_text)
    out: List[str] = []
    cursor = 0
    saw_eof_hunk = False
    for hunk in result.hunks:
        if hunk.includes_eof_newline:
            saw_eof_hunk = True
        assert hunk.left.start >= cursor
        out.extend(left_lines[cursor : hunk.left.start])
        out.extend(right_lines[hunk.right.start : hunk.right.end])
        cursor = hunk.left.end
    out.extend(left_lines[cursor:])
    trailing = right_trailing if saw_eof_hunk else left_trailing
    if not out and not trailing:
        return ""
    return "\n".join(out) + ("\n" if trailing else "")


def _assert_result_invariants(result: DiffResult) -> None:
    """Check strict ordering, non-overlap, bounds, and ID linkage."""
    prev_l = 0
    prev_r = 0
    hunks_by_id = {}
    for expected_id, hunk in enumerate(result.hunks):
        assert hunk.hunk_id == expected_id
        assert hunk.kind in ("delete", "insert", "modify")
        assert 0 <= hunk.left.start <= hunk.left.end <= result.left_line_count
        assert 0 <= hunk.right.start <= hunk.right.end <= result.right_line_count
        assert hunk.left.start >= prev_l
        assert hunk.right.start >= prev_r
        prev_l = hunk.left.end
        prev_r = hunk.right.end
        hunks_by_id[hunk.hunk_id] = hunk
        for pl in hunk.paired_lines:
            assert hunk.left.start <= pl.left_line < hunk.left.end
            assert hunk.right.start <= pl.right_line < hunk.right.end
            prev_col = 0
            for sp in pl.left_spans:
                assert prev_col <= sp.start_col < sp.end_col
                prev_col = sp.end_col
            prev_col = 0
            for sp in pl.right_spans:
                assert prev_col <= sp.start_col < sp.end_col
                prev_col = sp.end_col

    prev_move_left = 0
    for expected_mid, mb in enumerate(result.moved_blocks):
        assert mb.move_id == expected_mid
        assert mb.src_hunk_id in hunks_by_id
        assert mb.dst_hunk_id in hunks_by_id
        src = hunks_by_id[mb.src_hunk_id]
        dst = hunks_by_id[mb.dst_hunk_id]
        assert src.move_id == mb.move_id and src.move_role == "src"
        assert dst.move_id == mb.move_id and dst.move_role == "dst"
        assert src.left == mb.left
        assert dst.right == mb.right
        assert mb.left.start >= prev_move_left
        prev_move_left = mb.left.end


class TestNormalize:
    def test_split_lines_with_eof_cases(self) -> None:
        assert split_lines_with_eof("") == ([], False)
        assert split_lines_with_eof("\n") == ([""], True)
        assert split_lines_with_eof("foo\n") == (["foo"], True)
        assert split_lines_with_eof("foo") == (["foo"], False)
        assert split_lines_with_eof("a\nb\n") == (["a", "b"], True)
        assert split_lines_with_eof("a\nb") == (["a", "b"], False)
        assert split_lines_with_eof("a\r\nb\r\n") == (["a\r", "b\r"], True)
        assert split_lines_with_eof("a\vb\f\x1c\u2028c\n") == (["a\vb\f\x1c\u2028c"], True)

    def test_normalize_eol_label(self) -> None:
        assert normalize_eol_label("Windows") == "\r\n"
        assert normalize_eol_label("Unix") == "\n"
        assert normalize_eol_label("CR") == "\r"
        assert normalize_eol_label("\r\n") == "\r\n"
        assert normalize_eol_label("\n") == "\n"
        assert normalize_eol_label("\r") == "\r"

    def test_ignore_whitespace_modes(self) -> None:
        left = (FIXTURES_DIR / "whitespace_eol" / "ws_left.txt").read_text(encoding="utf-8")
        right = (FIXTURES_DIR / "whitespace_eol" / "ws_right.txt").read_text(encoding="utf-8")

        res_off = compute_diff(left, right, DiffOptions(ignore_whitespace="off"))
        assert len(res_off.hunks) > 0
        assert _apply_hunks(left, res_off, right) == right

        res_trim = compute_diff(
            left,
            right,
            DiffOptions(ignore_whitespace="trim", ignore_blank_lines=True),
        )
        # Only `def greet(name):` vs `def greet( name ):` differs after trim + no-blank.
        assert len(res_trim.hunks) == 1
        assert res_trim.hunks[0].left == LineSpan(0, 1)
        assert res_trim.hunks[0].right == LineSpan(0, 1)

        res_all = compute_diff(
            left,
            right,
            DiffOptions(ignore_whitespace="all", ignore_blank_lines=True),
        )
        assert res_all.hunks == ()

    def test_ignore_blank_lines_norm_to_raw_projection(self) -> None:
        raw = ["", "alpha", "", "", "beta", ""]
        side = normalize_side(raw, True, DiffOptions(ignore_blank_lines=True))
        assert side.norm_lines == ["alpha", "beta"]
        assert side.norm_to_raw == [1, 4]

        left = "alpha\nbeta\n"
        right = "\nalpha\n\n\nbeta\n\n"
        res = compute_diff(left, right, DiffOptions(ignore_blank_lines=True))
        assert res.hunks == ()
        _assert_result_invariants(res)

    def test_ignore_line_endings_toggle(self) -> None:
        text = "alpha\nbeta\n"
        res_ignored = compute_diff(
            text,
            text,
            DiffOptions(ignore_line_endings=True),
            left_eol="Windows",
            right_eol="Unix",
        )
        assert res_ignored.hunks == ()

        res_exact = compute_diff(
            text,
            text,
            DiffOptions(ignore_line_endings=False),
            left_eol="Windows",
            right_eol="Unix",
        )
        assert len(res_exact.hunks) == 1
        assert res_exact.hunks[0].kind == "modify"
        assert res_exact.hunks[0].left == LineSpan(0, 2)
        assert res_exact.hunks[0].right == LineSpan(0, 2)

    def test_trailing_eof_newline_mismatch(self) -> None:
        left = (FIXTURES_DIR / "edge_cases" / "no_eof_left.txt").read_text(encoding="utf-8")
        right = (FIXTURES_DIR / "edge_cases" / "eof_right.txt").read_text(encoding="utf-8")
        res = compute_diff(left, right)
        assert len(res.hunks) == 1
        assert res.hunks[0].includes_eof_newline is True
        assert res.left_trailing_newline is False
        assert res.right_trailing_newline is True
        assert _apply_hunks(left, res, right) == right

        res_empty = compute_diff("", "\n")
        assert len(res_empty.hunks) == 1
        assert res_empty.hunks[0].includes_eof_newline is True
        assert _apply_hunks("", res_empty, "\n") == "\n"


class TestLineDiffAndHeuristics:
    def test_verified_git_xdiff_constants(self) -> None:
        assert START_OF_FILE_PENALTY == 1
        assert END_OF_FILE_PENALTY == 21
        assert TOTAL_BLANK_WEIGHT == -30
        assert POST_BLANK_WEIGHT == 6
        assert RELATIVE_INDENT_PENALTY == -4
        assert RELATIVE_INDENT_WITH_BLANK_PENALTY == 10

    def test_histogram_handles_repetitive_chain_overflow(self) -> None:
        # > 64 identical repeated lines trigger chain overflow fallback to Myers/Hirschberg.
        left_lines = ["same"] * 80 + ["unique_a"] + ["same"] * 80
        right_lines = ["same"] * 80 + ["unique_b"] + ["same"] * 80
        a_ids, b_ids = intern_lines(left_lines, right_lines)
        blocks, hit_timeout = align_lines(a_ids, b_ids)
        assert not hit_timeout
        assert blocks == [(LineSpan(80, 81), LineSpan(80, 81))]

    def test_myers_diff_ids_exact_small(self) -> None:
        a = [1, 2, 3, 4, 5]
        b = [1, 9, 3, 5, 6]
        blocks = myers_diff_ids(a, b)
        assert blocks == [(1, 2, 1, 2), (3, 4, 3, 3), (5, 5, 4, 5)]

    def test_indent_heuristic_aligns_inserted_method_cleanly(self) -> None:
        left = (FIXTURES_DIR / "alignment_indent" / "insert_method_left.py").read_text(
            encoding="utf-8"
        )
        right = (FIXTURES_DIR / "alignment_indent" / "insert_method_right.py").read_text(
            encoding="utf-8"
        )
        res = compute_diff(left, right)
        assert len(res.hunks) == 1
        h = res.hunks[0]
        assert h.kind == "insert"
        r_lines, _ = split_lines_with_eof(right)
        inserted = r_lines[h.right.start : h.right.end]
        # Clean boundary keeps the entire new method together (starting at def or its blank line).
        assert any("def middle(self):" in line for line in inserted)
        assert inserted[-1].strip() in ("return value", "")
        assert _apply_hunks(left, res, right) == right

    def test_compact_and_shift_blocks_preserves_equality(self) -> None:
        left = ["a", "", "b", "c"]
        right = ["a", "", "x", "y", "", "b", "c"]
        blocks = [(LineSpan(1, 1), LineSpan(1, 4))]
        shifted = compact_and_shift_blocks(blocks, left, right)
        assert len(shifted) == 1
        ls, rs = shifted[0]
        assert left[: ls.start] + right[rs.start : rs.end] + left[ls.end :] == right

    def test_short_match_bridging_merges_single_short_line(self) -> None:
        left = ["old1", "}", "old2"]
        right = ["new1", "}", "new2"]
        blocks = [
            (LineSpan(0, 1), LineSpan(0, 1)),
            (LineSpan(2, 3), LineSpan(2, 3)),
        ]
        merged = merge_short_matches(blocks, left, right)
        assert merged == [(LineSpan(0, 3), LineSpan(0, 3))]

        # Unchanged line with > 4 non-whitespace chars stays separate.
        left_long = ["old1", "return", "old2"]
        right_long = ["new1", "return", "new2"]
        unmerged = merge_short_matches(blocks, left_long, right_long)
        assert unmerged == blocks


class TestIntraline:
    def test_subword_tokenizer_covers_full_line(self) -> None:
        line = "  processUserData(user_profile_id, 42);\t"
        tokens = tokenize_line(line)
        assert "".join(t[0] for t in tokens) == line
        texts = [t[0] for t in tokens]
        assert "process" in texts
        assert "User" in texts
        assert "Data" in texts
        assert "user" in texts
        assert "profile" in texts
        assert "id" in texts

    def test_camel_and_snake_intraline_fixture(self) -> None:
        left = (FIXTURES_DIR / "intraline" / "camel_snake_left.py").read_text(encoding="utf-8")
        right = (FIXTURES_DIR / "intraline" / "camel_snake_right.py").read_text(encoding="utf-8")
        res = compute_diff(left, right)
        assert len(res.hunks) == 1
        assert len(res.hunks[0].paired_lines) == 2
        pl0, pl1 = res.hunks[0].paired_lines
        l_lines = left.splitlines()
        r_lines = right.splitlines()
        assert [l_lines[0][s.start_col : s.end_col] for s in pl0.left_spans] == ["User", "user"]
        assert [r_lines[0][s.start_col : s.end_col] for s in pl0.right_spans] == [
            "Account",
            "account",
        ]
        assert [l_lines[1][s.start_col : s.end_col] for s in pl1.left_spans] == ["user"]
        assert [r_lines[1][s.start_col : s.end_col] for s in pl1.right_spans] == ["account"]

    def test_dissimilar_lines_stay_unpaired(self) -> None:
        pairs = pair_modified_lines(
            ["completely unrelated alpha beta gamma"],
            ["12345 67890 !@#$% ^&*()"],
        )
        assert pairs == []

    def test_large_hunk_windowed_pairing(self) -> None:
        # 25 x 25 = 625 > 400 -> windowed scan (W=3)
        left = [f"item_{i} = compute_value({i})" for i in range(25)]
        right = [f"item_{i} = compute_other({i})" for i in range(25)]
        pairs = pair_modified_lines(left, right)
        assert len(pairs) == 25
        assert pairs == [(i, i) for i in range(25)]

    def test_intraline_skips_long_line_and_token_limit(self) -> None:
        long_a = "a" * 4001
        long_b = "b" * 4001
        assert diff_line_pair(long_a, long_b, DiffOptions()) is None

        many_a = " ".join(["tok"] * 300)  # 599 tokens (> 512)
        many_b = " ".join(["tox"] * 300)
        assert diff_line_pair(many_a, many_b, DiffOptions()) is None

        assert (
            diff_line_pair("hello world", "hello earth", DiffOptions(max_intraline_line_length=0))
            is None
        )
        assert (
            diff_line_pair("hello world", "hello earth", DiffOptions(max_intraline_tokens=0))
            is None
        )

    def test_intraline_suppresses_ignored_whitespace(self) -> None:
        assert diff_line_pair("  foo  ", "foo", DiffOptions(ignore_whitespace="trim")) == ((), ())
        assert diff_line_pair("a  +  b", "a+b", DiffOptions(ignore_whitespace="all")) == ((), ())

    def test_short_match_bridge_inside_intraline(self) -> None:
        # Single punctuation char '.' between two edited identifiers gets bridged.
        res = diff_line_pair("alpha.beta", "gamma.delta", DiffOptions())
        assert res is not None
        l_spans, r_spans = res
        assert len(l_spans) == 1
        assert len(r_spans) == 1
        assert l_spans[0].start_col == 0 and l_spans[0].end_col == len("alpha.beta")
        assert r_spans[0].start_col == 0 and r_spans[0].end_col == len("gamma.delta")


class TestMoves:
    def test_exact_moved_function_fixture(self) -> None:
        left = (FIXTURES_DIR / "moved_blocks" / "move_func_left.py").read_text(encoding="utf-8")
        right = (FIXTURES_DIR / "moved_blocks" / "move_func_right.py").read_text(encoding="utf-8")
        res = compute_diff(left, right)
        _assert_result_invariants(res)
        assert len(res.moved_blocks) == 1
        mb = res.moved_blocks[0]
        assert mb.is_exact is True
        assert mb.is_reindented_only is False
        assert mb.added_count == 0
        assert mb.deleted_count == 0
        assert _apply_hunks(left, res, right) == right

    def test_reindented_moved_block(self) -> None:
        left = (
            "def moved_helper(param):\n"
            "    first = param * 2\n"
            "    second = first + 10\n"
            "    return second\n"
            "\n"
            "def keep_one():\n"
            "    return 1\n"
            "\n"
            "def keep_two():\n"
            "    return 2\n"
        )
        right = (
            "def keep_one():\n"
            "    return 1\n"
            "\n"
            "def keep_two():\n"
            "    return 2\n"
            "\n"
            "    def moved_helper(param):\n"
            "        first = param * 2\n"
            "        second = first + 10\n"
            "        return second\n"
        )
        res = compute_diff(left, right)
        _assert_result_invariants(res)
        assert len(res.moved_blocks) == 1
        mb = res.moved_blocks[0]
        assert mb.is_exact is False
        assert mb.is_reindented_only is True

    def test_edited_moved_block_with_inner_diff(self) -> None:
        left = (
            "def compute_total(items):\n"
            "    running_sum = 0\n"
            "    for element in items:\n"
            "        running_sum += element.price\n"
            "    return running_sum\n"
            "\n"
            "def anchor_alpha():\n"
            "    return 'alpha'\n"
            "\n"
            "def anchor_beta():\n"
            "    return 'beta'\n"
        )
        right = (
            "def anchor_alpha():\n"
            "    return 'alpha'\n"
            "\n"
            "def anchor_beta():\n"
            "    return 'beta'\n"
            "\n"
            "def compute_total(items):\n"
            "    running_sum = 0\n"
            "    for element in items:\n"
            "        running_sum += element.amount\n"
            "    return running_sum\n"
        )
        res = compute_diff(left, right)
        _assert_result_invariants(res)
        assert len(res.moved_blocks) == 1
        mb = res.moved_blocks[0]
        assert mb.is_exact is False
        assert mb.is_reindented_only is False
        assert len(mb.paired_lines) == 1

    def test_ambiguous_triple_duplicate_suppressed(self) -> None:
        block = "def duplicate_fn(value):\n    computed = value + 100\n    return computed * 2\n"
        left = (
            f"{block}\n"
            "def sep_1(): return 1\n\n"
            "def sep_2(): return 2\n\n"
            "def sep_3(): return 3\n\n"
            "def sep_4(): return 4\n"
        )
        right = (
            "def sep_1(): return 1\n\n"
            f"{block}\n"
            "def sep_2(): return 2\n\n"
            f"{block}\n"
            "def sep_3(): return 3\n\n"
            f"{block}\n"
            "def sep_4(): return 4\n"
        )
        res = compute_diff(left, right)
        _assert_result_invariants(res)
        assert res.moved_blocks == ()

    def test_moves_skipped_over_5000_unmatched_lines(self) -> None:
        left = "".join(f"left_line_{i} = {i}\n" for i in range(2600))
        right = "".join(f"right_line_{i} = {i}\n" for i in range(2600))
        res = compute_diff(left, right, DiffOptions(show_moves=True, max_computation_time_ms=0))
        assert res.moves_skipped is True
        assert res.moved_blocks == ()


class TestPipelineBudgetsAndControls:
    def test_identical_fast_path(self) -> None:
        text = "line\n" * 500
        res = compute_diff(text, text)
        assert res.hunks == ()
        assert res.moved_blocks == ()
        assert res.hit_timeout is False
        assert res.cancelled is False

    def test_coarse_only_skips_intraline_and_moves(self) -> None:
        left = (FIXTURES_DIR / "moved_blocks" / "move_func_left.py").read_text(encoding="utf-8")
        right = (FIXTURES_DIR / "moved_blocks" / "move_func_right.py").read_text(encoding="utf-8")
        res = compute_diff(left, right, DiffOptions(coarse_only=True))
        assert res.moved_blocks == ()
        for h in res.hunks:
            assert h.paired_lines == ()

    def test_deterministic_injected_clock_timeout(self) -> None:
        ticks = [0.0]

        def fake_clock() -> float:
            ticks[0] += 0.5
            return ticks[0]

        token = CancelToken.with_budget(generation=1, budget_ms=100, clock=fake_clock)
        left = "".join(f"alpha_{i} = {i}\n" for i in range(120))
        right = "".join(f"beta_{i} = {i}\n" for i in range(120))
        res = compute_diff(
            left, right, DiffOptions(max_computation_time_ms=100), cancel_token=token
        )
        assert res.hit_timeout is True
        assert res.cancelled is False
        _assert_result_invariants(res)

    def test_cancel_token_aborts_cleanly(self) -> None:
        token = CancelToken(generation=7)
        token.cancel()
        res = compute_diff("a\nb\n", "c\nd\n", cancel_token=token)
        assert res.cancelled is True
        assert res.hunks == ()
        assert res.moved_blocks == ()

    def test_viewport_first_intraline_refinement(self) -> None:
        # Build many separated modified hunks; with a tight injected clock after 1st hunk,
        # viewport-centered hunk near line 160 must be refined first.
        left_lines: List[str] = []
        right_lines: List[str] = []
        for idx in range(20):
            left_lines.extend([f"def anchor_{idx}():", f"    return {idx}", ""])
            right_lines.extend([f"def anchor_{idx}():", f"    return {idx}", ""])
            left_lines.append(f"value_{idx} = computeAlpha({idx})")
            right_lines.append(f"value_{idx} = computeBravo({idx})")
            left_lines.append("")
            right_lines.append("")
        left = "\n".join(left_lines) + "\n"
        right = "\n".join(right_lines) + "\n"

        # Viewport points at hunk around line 53; allow ticks for coarse + 1st intraline hunk.
        target_line = 53
        calls = [0]

        def clock() -> float:
            calls[0] += 1
            # Advance rapidly only after coarse pass completes and intraline runs 1 hunk.
            if calls[0] <= 20:
                return 0.0
            return 10.0

        token = CancelToken(generation=1, deadline=5.0, clock=clock)
        res = compute_diff(
            left,
            right,
            DiffOptions(
                viewport_left_line=target_line,
                viewport_right_line=target_line,
                show_moves=False,
            ),
            cancel_token=token,
        )
        refined = [h for h in res.hunks if h.paired_lines]
        assert len(refined) >= 1
        assert any(h.left.start <= target_line <= h.left.end for h in refined)

    def test_large_file_warning_at_50k_lines(self) -> None:
        left = "same\n" * 50001
        right = "same\n" * 50001
        res = compute_diff(left, right)
        assert res.large_file_warning is True
        assert res.hunks == ()
        assert res.left_line_count == 50001

    def test_exact_roundtrip_on_non_empty_edits(self) -> None:
        left = "a\nb\nc\nd\ne"
        right = "a\nB\nc\nD\nE\nF\n"
        res = compute_diff(left, right)
        _assert_result_invariants(res)
        assert _apply_hunks(left, res, right) == right
        assert isinstance(res.hunks[-1], Hunk)
