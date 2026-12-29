"""Orchestrator for the pure-Python 3.8 diff engine pipeline."""

from typing import List, Optional, Tuple

from core.diff_engine.cancel import CancelledError, CancelToken
from core.diff_engine.heuristics import compact_and_shift_blocks, merge_short_matches
from core.diff_engine.intraline import refine_hunks_intraline
from core.diff_engine.line_diff import align_lines, intern_lines
from core.diff_engine.moves import detect_moves
from core.diff_engine.normalize import (
    normalize_eol_label,
    normalize_side,
    project_edit_ranges_to_raw,
    split_lines_with_eof,
)
from core.diff_engine.types import DiffOptions, DiffResult, Hunk, LineSpan, MovedBlock

LINE_BUDGET_FRACTION = 0.60
INTRALINE_BUDGET_FRACTION = 0.85
MOVE_MIN_REMAINING_FRACTION = 0.25


def _hunk_kind(left: LineSpan, right: LineSpan) -> str:
    if left.is_empty:
        return "insert"
    if right.is_empty:
        return "delete"
    return "modify"


def _exceeds_size_threshold(text: str, limit_bytes: int) -> bool:
    """Check UTF-8 byte length against limit without unnecessary encoding on tiny strings."""
    if limit_bytes <= 0:
        return False
    if len(text) > limit_bytes:
        return True
    if len(text) * 4 <= limit_bytes:
        return False
    return len(text.encode("utf-8")) > limit_bytes


def _apply_eof_newline_hunk(
    blocks: List[Tuple[LineSpan, LineSpan]],
    left_count: int,
    right_count: int,
    left_trailing: bool,
    right_trailing: bool,
) -> List[Hunk]:
    """Convert raw blocks to Hunks and mark or emit a final EOF-newline mismatch Hunk."""
    hunks: List[Hunk] = []
    eof_mismatch = left_trailing != right_trailing

    for idx, (ls, rs) in enumerate(blocks):
        is_last = idx == len(blocks) - 1
        includes_eof = eof_mismatch and is_last and ls.end == left_count and rs.end == right_count
        hunks.append(
            Hunk(
                hunk_id=idx,
                kind=_hunk_kind(ls, rs),
                left=ls,
                right=rs,
                includes_eof_newline=includes_eof,
            )
        )

    if eof_mismatch and not any(h.includes_eof_newline for h in hunks):
        # Files match on the final line text; emit or widen a final hunk for EOF newline.
        l_start = max(0, left_count - 1)
        r_start = max(0, right_count - 1)
        if hunks and (hunks[-1].left.end > l_start or hunks[-1].right.end > r_start):
            last = hunks[-1]
            hunks[-1] = Hunk(
                hunk_id=last.hunk_id,
                kind=last.kind,
                left=last.left,
                right=last.right,
                paired_lines=last.paired_lines,
                move_id=last.move_id,
                move_role=last.move_role,
                is_reindented_only=last.is_reindented_only,
                includes_eof_newline=True,
            )
        else:
            ls = LineSpan(l_start, left_count)
            rs = LineSpan(r_start, right_count)
            hunks.append(
                Hunk(
                    hunk_id=len(hunks),
                    kind=_hunk_kind(ls, rs),
                    left=ls,
                    right=rs,
                    includes_eof_newline=True,
                )
            )

    return hunks


def _elapsed_ms(token: CancelToken, start: float) -> float:
    return max(0.0, (token.now() - start) * 1000.0)


def compute_diff(
    left_text: str,
    right_text: str,
    options: Optional[DiffOptions] = None,
    cancel_token: Optional[CancelToken] = None,
    left_eol: str = "\n",
    right_eol: str = "\n",
) -> DiffResult:
    """Compute a complete DiffResult in raw 0-based coordinates."""
    opts = options if options is not None else DiffOptions()
    token = (
        cancel_token
        if cancel_token is not None
        else CancelToken.with_budget(0, opts.max_computation_time_ms)
    )
    start_time = token.now()
    total_budget_ms = token.remaining_ms()

    left_lines, left_trailing = split_lines_with_eof(left_text)
    right_lines, right_trailing = split_lines_with_eof(right_text)

    size_limit = opts.large_file_size_mb * 1024 * 1024
    large_file_warning = (
        len(left_lines) > opts.large_file_line_threshold
        or len(right_lines) > opts.large_file_line_threshold
        or _exceeds_size_threshold(left_text, size_limit)
        or _exceeds_size_threshold(right_text, size_limit)
    )

    if token.is_cancelled():
        return DiffResult(
            hunks=(),
            moved_blocks=(),
            left_line_count=len(left_lines),
            right_line_count=len(right_lines),
            left_trailing_newline=left_trailing,
            right_trailing_newline=right_trailing,
            cancelled=True,
            large_file_warning=large_file_warning,
            elapsed_ms=_elapsed_ms(token, start_time),
        )

    norm_left_eol = normalize_eol_label(left_eol)
    norm_right_eol = normalize_eol_label(right_eol)

    # O(N) identical-content fast path.
    if (
        left_trailing == right_trailing
        and (opts.ignore_line_endings or norm_left_eol == norm_right_eol)
        and left_lines == right_lines
    ):
        return DiffResult(
            hunks=(),
            moved_blocks=(),
            left_line_count=len(left_lines),
            right_line_count=len(right_lines),
            left_trailing_newline=left_trailing,
            right_trailing_newline=right_trailing,
            large_file_warning=large_file_warning,
            elapsed_ms=_elapsed_ms(token, start_time),
        )

    # Pre-compute phase deadlines from the total starting budget.
    if token.deadline is not None and total_budget_ms is not None:
        total_sec = max(0.0, total_budget_ms / 1000.0)
        line_token = token.with_deadline(start_time + total_sec * LINE_BUDGET_FRACTION)
        intra_token = token.with_deadline(start_time + total_sec * INTRALINE_BUDGET_FRACTION)
        move_token = token
    else:
        line_token = token
        intra_token = token
        move_token = token

    try:
        left_side = normalize_side(left_lines, left_trailing, opts, eol=norm_left_eol)
        right_side = normalize_side(right_lines, right_trailing, opts, eol=norm_right_eol)

        left_ids, right_ids = intern_lines(left_side.norm_lines, right_side.norm_lines)
        norm_blocks, hit_timeout = align_lines(left_ids, right_ids, cancel_token=line_token)

        norm_blocks = compact_and_shift_blocks(
            norm_blocks, left_side.norm_lines, right_side.norm_lines
        )
        norm_blocks = merge_short_matches(norm_blocks, left_side.norm_lines, right_side.norm_lines)

        raw_blocks = project_edit_ranges_to_raw(
            norm_blocks,
            left_side.norm_to_raw,
            right_side.norm_to_raw,
            len(left_lines),
            len(right_lines),
        )
        hunks = _apply_eof_newline_hunk(
            raw_blocks,
            len(left_lines),
            len(right_lines),
            left_trailing,
            right_trailing,
        )

        moved_blocks: List[MovedBlock] = []
        moves_skipped = False

        if not opts.coarse_only and not hit_timeout:
            hunks, intra_timeout = refine_hunks_intraline(
                hunks,
                left_lines,
                right_lines,
                opts,
                cancel_token=intra_token,
            )
            if intra_timeout:
                hit_timeout = True

            if opts.show_moves and not hit_timeout:
                rem = token.remaining_ms()
                if (
                    total_budget_ms is not None
                    and total_budget_ms > 0.0
                    and rem is not None
                    and rem < total_budget_ms * MOVE_MIN_REMAINING_FRACTION
                ):
                    moves_skipped = True
                else:
                    hunks, moved_blocks, moves_skipped, move_timeout = detect_moves(
                        hunks,
                        left_lines,
                        right_lines,
                        opts,
                        cancel_token=move_token,
                    )
                    if move_timeout:
                        hit_timeout = True
        elif opts.show_moves and (opts.coarse_only or hit_timeout):
            moves_skipped = True

    except CancelledError:
        return DiffResult(
            hunks=(),
            moved_blocks=(),
            left_line_count=len(left_lines),
            right_line_count=len(right_lines),
            left_trailing_newline=left_trailing,
            right_trailing_newline=right_trailing,
            cancelled=True,
            large_file_warning=large_file_warning,
            elapsed_ms=_elapsed_ms(token, start_time),
        )

    return DiffResult(
        hunks=tuple(hunks),
        moved_blocks=tuple(moved_blocks),
        left_line_count=len(left_lines),
        right_line_count=len(right_lines),
        left_trailing_newline=left_trailing,
        right_trailing_newline=right_trailing,
        hit_timeout=hit_timeout,
        cancelled=False,
        moves_skipped=moves_skipped,
        large_file_warning=large_file_warning,
        elapsed_ms=_elapsed_ms(token, start_time),
    )
