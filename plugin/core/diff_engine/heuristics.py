"""Git xdiff compaction, indent heuristic shifting, and short-match bridging."""

import re
from typing import List, Sequence, Tuple

from core.diff_engine.types import LineSpan

# Verified constants from Git xdiff/xdiffi.c.
START_OF_FILE_PENALTY = 1
END_OF_FILE_PENALTY = 21
TOTAL_BLANK_WEIGHT = -30
POST_BLANK_WEIGHT = 6
RELATIVE_INDENT_PENALTY = -4
RELATIVE_INDENT_WITH_BLANK_PENALTY = 10

# Additional outdent/window constants matching Git xdiffi.c structure.
RELATIVE_OUTDENT_PENALTY = 24
RELATIVE_OUTDENT_WITH_BLANK_PENALTY = 17
MAX_SLIDING = 100
MAX_BRIDGE_NON_WS_CHARS = 4

_NON_WS_RE = re.compile(r"\S")


def _measure_indent(line: str) -> int:
    """Return leading indent width (tabs expand to 8 columns), or -1 if blank."""
    indent = 0
    for ch in line:
        if ch == " ":
            indent += 1
        elif ch == "\t":
            indent += 8 - (indent % 8)
        else:
            return indent
    return -1


def _score_split(lines: Sequence[str], split_idx: int) -> int:
    """Compute Git-style badness score for placing a hunk boundary at split_idx."""
    n = len(lines)
    if split_idx <= 0:
        pre_indent = -1
        pre_blank = 0
    else:
        pre_blank = 0
        i = split_idx - 1
        while i >= 0:
            ind = _measure_indent(lines[i])
            if ind >= 0:
                pre_indent = ind
                break
            pre_blank += 1
            i -= 1
        else:
            pre_indent = -1

    if split_idx >= n:
        indent = -1
        post_blank = 0
    else:
        post_blank = 0
        j = split_idx
        while j < n:
            ind = _measure_indent(lines[j])
            if ind >= 0:
                indent = ind
                break
            post_blank += 1
            j += 1
        else:
            indent = -1

    score = 0
    if pre_indent == -1:
        score += START_OF_FILE_PENALTY
    if indent == -1:
        score += END_OF_FILE_PENALTY

    total_blank = pre_blank + post_blank
    score += TOTAL_BLANK_WEIGHT * total_blank
    score += POST_BLANK_WEIGHT * post_blank

    if indent != -1 and pre_indent != -1:
        if indent > pre_indent:
            score += RELATIVE_INDENT_WITH_BLANK_PENALTY if total_blank else RELATIVE_INDENT_PENALTY
        elif indent < pre_indent:
            score += (
                RELATIVE_OUTDENT_WITH_BLANK_PENALTY if total_blank else RELATIVE_OUTDENT_PENALTY
            )

    return score


def _shift_pure_block(
    lines: Sequence[str],
    start: int,
    end: int,
    min_start: int,
    max_end: int,
) -> Tuple[int, int]:
    """Slide a pure insert or delete span within [min_start, max_end] for best split score."""
    if end <= start:
        return start, end

    # Find lowest valid start position (sliding up).
    earliest_start = start
    earliest_end = end
    steps = 0
    while (
        earliest_start > min_start
        and steps < MAX_SLIDING
        and lines[earliest_start - 1] == lines[earliest_end - 1]
    ):
        earliest_start -= 1
        earliest_end -= 1
        steps += 1

    # Find highest valid end position (sliding down).
    latest_start = start
    latest_end = end
    steps = 0
    while latest_end < max_end and steps < MAX_SLIDING and lines[latest_start] == lines[latest_end]:
        latest_start += 1
        latest_end += 1
        steps += 1

    if earliest_start == latest_start:
        return start, end

    best_s = start
    best_e = end
    best_score = _score_split(lines, start) + _score_split(lines, end)
    span_len = end - start

    # Evaluate every valid shifted placement, preferring later (downward) ties like Git.
    for cand_s in range(earliest_start, latest_start + 1):
        cand_e = cand_s + span_len
        cand_score = _score_split(lines, cand_s) + _score_split(lines, cand_e)
        if cand_score <= best_score:
            best_score = cand_score
            best_s = cand_s
            best_e = cand_e

    return best_s, best_e


def compact_and_shift_blocks(
    blocks: Sequence[Tuple[LineSpan, LineSpan]],
    left_lines: Sequence[str],
    right_lines: Sequence[str],
) -> List[Tuple[LineSpan, LineSpan]]:
    """Slide pure insert/delete hunks to optimal blank/indent boundaries and merge collisions."""
    if not blocks:
        return []

    work: List[Tuple[LineSpan, LineSpan]] = list(blocks)
    n_left = len(left_lines)
    n_right = len(right_lines)

    idx = 0
    while idx < len(work):
        l_span, r_span = work[idx]
        min_l = work[idx - 1][0].end if idx > 0 else 0
        max_l = work[idx + 1][0].start if idx + 1 < len(work) else n_left
        min_r = work[idx - 1][1].end if idx > 0 else 0
        max_r = work[idx + 1][1].start if idx + 1 < len(work) else n_right

        if l_span.is_empty and not r_span.is_empty:
            new_rs, new_re = _shift_pure_block(right_lines, r_span.start, r_span.end, min_r, max_r)
            delta = new_rs - r_span.start
            if delta != 0:
                new_ls = l_span.start + delta
                if min_l <= new_ls <= max_l:
                    l_span = LineSpan(new_ls, new_ls)
                    r_span = LineSpan(new_rs, new_re)
                    work[idx] = (l_span, r_span)
        elif r_span.is_empty and not l_span.is_empty:
            new_ls, new_le = _shift_pure_block(left_lines, l_span.start, l_span.end, min_l, max_l)
            delta = new_ls - l_span.start
            if delta != 0:
                new_rs = r_span.start + delta
                if min_r <= new_rs <= max_r:
                    l_span = LineSpan(new_ls, new_le)
                    r_span = LineSpan(new_rs, new_rs)
                    work[idx] = (l_span, r_span)

        # Coalesce if shifting made this block touch the previous block.
        if idx > 0:
            pl, pr = work[idx - 1]
            if l_span.start <= pl.end and r_span.start <= pr.end:
                work[idx - 1] = (
                    LineSpan(pl.start, max(pl.end, l_span.end)),
                    LineSpan(pr.start, max(pr.end, r_span.end)),
                )
                del work[idx]
                idx = max(0, idx - 1)
                continue

        idx += 1

    return work


def _is_short_line(line: str) -> bool:
    """Return True when line contains <= 4 non-whitespace characters."""
    return len(_NON_WS_RE.findall(line)) <= MAX_BRIDGE_NON_WS_CHARS


def merge_short_matches(
    blocks: Sequence[Tuple[LineSpan, LineSpan]],
    left_lines: Sequence[str],
    right_lines: Sequence[str],
) -> List[Tuple[LineSpan, LineSpan]]:
    """Merge adjacent hunks separated by a single unchanged line of <= 4 non-ws chars."""
    if len(blocks) < 2:
        return list(blocks)

    merged: List[Tuple[LineSpan, LineSpan]] = [blocks[0]]
    for l_span, r_span in blocks[1:]:
        prev_l, prev_r = merged[-1]
        if (
            prev_l.end + 1 == l_span.start
            and prev_r.end + 1 == r_span.start
            and _is_short_line(left_lines[prev_l.end])
            and _is_short_line(right_lines[prev_r.end])
        ):
            merged[-1] = (
                LineSpan(prev_l.start, l_span.end),
                LineSpan(prev_r.start, r_span.end),
            )
        else:
            merged.append((l_span, r_span))
    return merged
