"""Hash-indexed Moved Block detection with collinear merge and inner diff refinement."""

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from core.diff_engine.cancel import CancelToken, TimeoutExceeded
from core.diff_engine.intraline import compute_paired_lines
from core.diff_engine.line_diff import align_lines, intern_lines
from core.diff_engine.types import DiffOptions, Hunk, LineSpan, MovedBlock, PairedLine

MAX_HASH_FREQ = 32
MIN_CONTIGUOUS_LINES = 3
MIN_NON_TRIVIAL_LINES = 2
MIN_NON_WS_CHARS = 20
MAX_GAP_LINES = 2
MAX_GAP_RATIO = 0.25
MIN_MERGED_RATIO = 0.65
MAX_UNMATCHED_LINES = 5000
MAX_AMBIGUOUS_TIES = 2


@dataclass(frozen=True)
class _MoveCandidate:
    left_hunk_idx: int
    right_hunk_idx: int
    l_start: int
    l_end: int
    r_start: int
    r_end: int
    matched_lines: int
    non_trivial_lines: int
    non_ws_chars: int


def _is_non_trivial(trimmed: str) -> bool:
    """Return True when a trimmed line carries meaningful content (not lone brace/blank)."""
    return len(trimmed) >= 2 and any(ch.isalnum() for ch in trimmed)


def _count_non_ws(trimmed: str) -> int:
    """Count non-whitespace characters inside a trimmed line."""
    return sum(1 for ch in trimmed if not ch.isspace())


def _collect_runs_and_merge(
    left_hunks: Sequence[Tuple[int, LineSpan]],
    right_hunks: Sequence[Tuple[int, LineSpan]],
    left_trimmed: Sequence[str],
    right_trimmed: Sequence[str],
    right_index: Dict[str, List[Tuple[int, int]]],
    cancel_token: Optional[CancelToken],
) -> List[_MoveCandidate]:
    """Find contiguous trimmed-line matches and merge collinear runs across small gaps."""
    pair_runs: Dict[Tuple[int, int], List[Tuple[int, int, int, int, int]]] = {}
    visited: Set[Tuple[int, int]] = set()

    for l_hidx, l_span in left_hunks:
        if cancel_token is not None:
            cancel_token.check()
        for l_line in range(l_span.start, l_span.end):
            key = left_trimmed[l_line]
            if not key:
                continue
            hits = right_index.get(key)
            if hits is None:
                continue
            for r_hpos, r_line in hits:
                if (l_line, r_line) in visited:
                    continue
                r_hidx, r_span = right_hunks[r_hpos]
                # Extend forward while staying inside both hunk spans.
                le = l_line
                re_ = r_line
                while (
                    le < l_span.end and re_ < r_span.end and left_trimmed[le] == right_trimmed[re_]
                ):
                    visited.add((le, re_))
                    le += 1
                    re_ += 1
                # Count non-blank matched lines inside run.
                run_len = le - l_line
                pair_key = (l_hidx, r_hidx)
                pair_runs.setdefault(pair_key, []).append((l_line, le, r_line, re_, run_len))

    candidates: List[_MoveCandidate] = []
    for (l_hidx, r_hidx), runs in pair_runs.items():
        runs.sort(key=lambda item: (item[0], item[2]))
        merged: List[List[int]] = []
        for ls, le, rs, re_, matched in runs:
            if not merged:
                merged.append([ls, le, rs, re_, matched])
                continue
            prev = merged[-1]
            l_gap = ls - prev[1]
            r_gap = rs - prev[3]
            if l_gap >= 0 and r_gap >= 0:
                max_gap = l_gap if l_gap >= r_gap else r_gap
                combined_span = max(le - prev[0], re_ - prev[2])
                gap_ok = max_gap <= MAX_GAP_LINES or max_gap <= combined_span * MAX_GAP_RATIO
                new_matched = prev[4] + matched
                if gap_ok and (new_matched / combined_span) >= MIN_MERGED_RATIO:
                    prev[1] = le
                    prev[3] = re_
                    prev[4] = new_matched
                    continue
            merged.append([ls, le, rs, re_, matched])

        for ls, le, rs, re_, matched in merged:
            # Trim leading/trailing blank lines from the candidate boundary.
            while ls < le and rs < re_ and not left_trimmed[ls] and not right_trimmed[rs]:
                ls += 1
                rs += 1
            while le > ls and re_ > rs and not left_trimmed[le - 1] and not right_trimmed[re_ - 1]:
                le -= 1
                re_ -= 1

            span_len = min(le - ls, re_ - rs)
            if span_len < MIN_CONTIGUOUS_LINES or matched < MIN_CONTIGUOUS_LINES:
                continue

            # Count non-trivial lines and non-ws chars on the matched left lines.
            non_trivial = 0
            non_ws = 0
            for idx in range(ls, le):
                tr = left_trimmed[idx]
                if _is_non_trivial(tr):
                    non_trivial += 1
                non_ws += _count_non_ws(tr)

            if non_trivial < MIN_NON_TRIVIAL_LINES or non_ws < MIN_NON_WS_CHARS:
                continue

            candidates.append(
                _MoveCandidate(
                    left_hunk_idx=l_hidx,
                    right_hunk_idx=r_hidx,
                    l_start=ls,
                    l_end=le,
                    r_start=rs,
                    r_end=re_,
                    matched_lines=matched,
                    non_trivial_lines=non_trivial,
                    non_ws_chars=non_ws,
                )
            )

    return candidates


def _spans_overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def _select_moves(
    candidates: Sequence[_MoveCandidate],
) -> List[_MoveCandidate]:
    """Greedily pick non-overlapping 1:1 moves; suppress > 2 identical top-score ties."""
    if not candidates:
        return []

    ordered = sorted(
        candidates,
        key=lambda c: (
            -c.matched_lines,
            -c.non_ws_chars,
            abs(c.l_start - c.r_start),
            c.l_start,
            c.r_start,
        ),
    )

    suppressed_left: Set[Tuple[int, int]] = set()
    suppressed_right: Set[Tuple[int, int]] = set()

    # Detect > 2 identical top-score ties sharing the same source or target span.
    left_groups: Dict[Tuple[int, int], List[_MoveCandidate]] = {}
    right_groups: Dict[Tuple[int, int], List[_MoveCandidate]] = {}
    for cand in ordered:
        left_groups.setdefault((cand.l_start, cand.l_end), []).append(cand)
        right_groups.setdefault((cand.r_start, cand.r_end), []).append(cand)

    for l_key, group in left_groups.items():
        top = (group[0].matched_lines, group[0].non_ws_chars)
        tied = sum(1 for c in group if (c.matched_lines, c.non_ws_chars) == top)
        if tied > MAX_AMBIGUOUS_TIES:
            suppressed_left.add(l_key)

    for r_key, group in right_groups.items():
        top = (group[0].matched_lines, group[0].non_ws_chars)
        tied = sum(1 for c in group if (c.matched_lines, c.non_ws_chars) == top)
        if tied > MAX_AMBIGUOUS_TIES:
            suppressed_right.add(r_key)

    selected: List[_MoveCandidate] = []
    used_left: List[Tuple[int, int]] = []
    used_right: List[Tuple[int, int]] = []

    for cand in ordered:
        l_key = (cand.l_start, cand.l_end)
        r_key = (cand.r_start, cand.r_end)
        if l_key in suppressed_left or r_key in suppressed_right:
            continue
        if any(_spans_overlap(cand.l_start, cand.l_end, u0, u1) for u0, u1 in used_left):
            continue
        if any(_spans_overlap(cand.r_start, cand.r_end, u0, u1) for u0, u1 in used_right):
            continue
        selected.append(cand)
        used_left.append(l_key)
        used_right.append(r_key)

    selected.sort(key=lambda c: (c.l_start, c.r_start))
    return selected


def _inner_diff_move(
    cand: _MoveCandidate,
    left_raw: Sequence[str],
    right_raw: Sequence[str],
    left_trimmed: Sequence[str],
    right_trimmed: Sequence[str],
    options: DiffOptions,
    cancel_token: Optional[CancelToken],
) -> Tuple[Tuple[PairedLine, ...], int, int, bool, bool]:
    """Compute inner line pairing, intraline spans, and exact/reindented flags for a move."""
    l_raw_slice = left_raw[cand.l_start : cand.l_end]
    r_raw_slice = right_raw[cand.r_start : cand.r_end]
    l_trim_slice = left_trimmed[cand.l_start : cand.l_end]
    r_trim_slice = right_trimmed[cand.r_start : cand.r_end]

    is_exact = list(l_raw_slice) == list(r_raw_slice)
    is_reindented_only = (not is_exact) and (list(l_trim_slice) == list(r_trim_slice))

    if is_exact or is_reindented_only:
        return (), 0, 0, is_exact, is_reindented_only

    l_ids, r_ids = intern_lines(l_trim_slice, r_trim_slice)
    inner_blocks, _ = align_lines(l_ids, r_ids, cancel_token=cancel_token)
    added = 0
    deleted = 0
    paired_lines: List[PairedLine] = []
    for ls, rs in inner_blocks:
        deleted += ls.count
        added += rs.count
        if not ls.is_empty and not rs.is_empty:
            paired = compute_paired_lines(
                left_raw,
                right_raw,
                cand.l_start + ls.start,
                cand.l_start + ls.end,
                cand.r_start + rs.start,
                cand.r_start + rs.end,
                options,
                cancel_token=cancel_token,
            )
            paired_lines.extend(paired)

    return tuple(paired_lines), added, deleted, False, False


def _kind_for(left: LineSpan, right: LineSpan) -> str:
    if left.is_empty:
        return "insert"
    if right.is_empty:
        return "delete"
    return "modify"


def _subtract_ranges(base: LineSpan, cuts: Sequence[Tuple[int, int]]) -> List[LineSpan]:
    """Return sub-spans of base not covered by sorted non-overlapping cuts."""
    pieces: List[LineSpan] = []
    cursor = base.start
    for c0, c1 in cuts:
        if c0 > cursor:
            pieces.append(LineSpan(cursor, c0))
        if c1 > cursor:
            cursor = c1
    if cursor < base.end:
        pieces.append(LineSpan(cursor, base.end))
    return pieces


def _rebuild_hunks_with_moves(
    hunks: Sequence[Hunk],
    selected: Sequence[_MoveCandidate],
    move_meta: Sequence[Tuple[Tuple[PairedLine, ...], int, int, bool, bool]],
    left_raw: Sequence[str],
    right_raw: Sequence[str],
    options: DiffOptions,
    cancel_token: Optional[CancelToken],
) -> Tuple[List[Hunk], List[MovedBlock]]:
    """Carve src/dst move hunks out of original hunks while preserving sort/non-overlap."""
    left_cuts_by_hunk: Dict[int, List[Tuple[int, int, int]]] = {}
    right_cuts_by_hunk: Dict[int, List[Tuple[int, int, int]]] = {}
    for move_id, cand in enumerate(selected):
        left_cuts_by_hunk.setdefault(cand.left_hunk_idx, []).append(
            (cand.l_start, cand.l_end, move_id)
        )
        right_cuts_by_hunk.setdefault(cand.right_hunk_idx, []).append(
            (cand.r_start, cand.r_end, move_id)
        )

    new_hunks: List[Hunk] = []
    src_hunk_ids: Dict[int, int] = {}
    dst_hunk_ids: Dict[int, int] = {}

    for h_idx, h in enumerate(hunks):
        l_cuts = sorted(left_cuts_by_hunk.get(h_idx, []), key=lambda item: item[0])
        r_cuts = sorted(right_cuts_by_hunk.get(h_idx, []), key=lambda item: item[0])
        if not l_cuts and not r_cuts:
            new_hunks.append(h)
            continue

        # Build residual non-move spans and move entries anchored cleanly inside h.
        l_residuals = _subtract_ranges(h.left, [(a, b) for a, b, _ in l_cuts])
        r_residuals = _subtract_ranges(h.right, [(a, b) for a, b, _ in r_cuts])

        # Emit pure delete/insert hunks cleanly in sorted order.
        if h.right.is_empty:
            anchor_r = LineSpan(h.right.start, h.right.start)
            segments: List[Tuple[int, Optional[int], LineSpan, LineSpan]] = [
                (sp.start, None, sp, anchor_r) for sp in l_residuals
            ]
            for a, b, mid in l_cuts:
                segments.append((a, mid, LineSpan(a, b), anchor_r))
            segments.sort(key=lambda item: item[0])
            for seg_idx, (_, seg_mid, ls, rs) in enumerate(segments):
                hid = len(new_hunks)
                eof_flag = h.includes_eof_newline and seg_idx == len(segments) - 1
                if seg_mid is None:
                    new_hunks.append(Hunk(hid, "delete", ls, rs, includes_eof_newline=eof_flag))
                else:
                    src_hunk_ids[seg_mid] = hid
                    new_hunks.append(
                        Hunk(
                            hid,
                            "delete",
                            ls,
                            rs,
                            move_id=seg_mid,
                            move_role="src",
                            is_reindented_only=move_meta[seg_mid][4],
                            includes_eof_newline=eof_flag,
                        )
                    )
            continue

        if h.left.is_empty:
            anchor_l = LineSpan(h.left.start, h.left.start)
            r_segments: List[Tuple[int, Optional[int], LineSpan, LineSpan]] = [
                (sp.start, None, anchor_l, sp) for sp in r_residuals
            ]
            for a, b, move_mid in r_cuts:
                r_segments.append((a, move_mid, anchor_l, LineSpan(a, b)))
            r_segments.sort(key=lambda item: item[0])
            for seg_idx, (_, r_seg_mid, ls, rs) in enumerate(r_segments):
                hid = len(new_hunks)
                eof_flag = h.includes_eof_newline and seg_idx == len(r_segments) - 1
                if r_seg_mid is None:
                    new_hunks.append(Hunk(hid, "insert", ls, rs, includes_eof_newline=eof_flag))
                else:
                    dst_hunk_ids[r_seg_mid] = hid
                    new_hunks.append(
                        Hunk(
                            hid,
                            "insert",
                            ls,
                            rs,
                            move_id=r_seg_mid,
                            move_role="dst",
                            is_reindented_only=move_meta[r_seg_mid][4],
                            includes_eof_newline=eof_flag,
                        )
                    )
            continue

        # Modify hunk containing carved move slice(s): keep residuals non-overlapping
        # and anchor move-src on right.start / move-dst on left.start.
        l_items: List[Tuple[int, int, Optional[int]]] = [
            (sp.start, sp.end, None) for sp in l_residuals
        ] + [(a, b, mid) for a, b, mid in l_cuts]
        l_items.sort(key=lambda item: item[0])

        r_items: List[Tuple[int, int, Optional[int]]] = [
            (sp.start, sp.end, None) for sp in r_residuals
        ] + [(a, b, mid) for a, b, mid in r_cuts]
        r_items.sort(key=lambda item: item[0])

        r_cursor = h.right.start
        l_cursor = h.left.start
        emitted_start = len(new_hunks)

        li = 0
        ri = 0
        while li < len(l_items) or ri < len(r_items):
            if li < len(l_items) and l_items[li][2] is not None:
                a, b, l_mid = l_items[li]
                assert l_mid is not None
                hid = len(new_hunks)
                src_hunk_ids[l_mid] = hid
                new_hunks.append(
                    Hunk(
                        hid,
                        "delete",
                        LineSpan(a, b),
                        LineSpan(r_cursor, r_cursor),
                        move_id=l_mid,
                        move_role="src",
                        is_reindented_only=move_meta[l_mid][4],
                    )
                )
                l_cursor = b
                li += 1
                continue
            if ri < len(r_items) and r_items[ri][2] is not None:
                a, b, r_mid = r_items[ri]
                assert r_mid is not None
                hid = len(new_hunks)
                dst_hunk_ids[r_mid] = hid
                new_hunks.append(
                    Hunk(
                        hid,
                        "insert",
                        LineSpan(l_cursor, l_cursor),
                        LineSpan(a, b),
                        move_id=r_mid,
                        move_role="dst",
                        is_reindented_only=move_meta[r_mid][4],
                    )
                )
                r_cursor = b
                ri += 1
                continue

            # Both next items (if present) are residuals.
            if li < len(l_items) and ri < len(r_items):
                ls = LineSpan(l_items[li][0], l_items[li][1])
                rs = LineSpan(r_items[ri][0], r_items[ri][1])
                paired = compute_paired_lines(
                    left_raw,
                    right_raw,
                    ls.start,
                    ls.end,
                    rs.start,
                    rs.end,
                    options,
                    cancel_token=cancel_token,
                )
                hid = len(new_hunks)
                new_hunks.append(Hunk(hid, _kind_for(ls, rs), ls, rs, paired_lines=paired))
                l_cursor = ls.end
                r_cursor = rs.end
                li += 1
                ri += 1
            elif li < len(l_items):
                ls = LineSpan(l_items[li][0], l_items[li][1])
                hid = len(new_hunks)
                new_hunks.append(Hunk(hid, "delete", ls, LineSpan(r_cursor, r_cursor)))
                l_cursor = ls.end
                li += 1
            else:
                rs = LineSpan(r_items[ri][0], r_items[ri][1])
                hid = len(new_hunks)
                new_hunks.append(Hunk(hid, "insert", LineSpan(l_cursor, l_cursor), rs))
                r_cursor = rs.end
                ri += 1

        if h.includes_eof_newline and len(new_hunks) > emitted_start:
            last = new_hunks[-1]
            new_hunks[-1] = Hunk(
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

    # Renumber hunks sequentially and patch move src/dst IDs.
    final_hunks: List[Hunk] = []
    for new_id, h in enumerate(new_hunks):
        if h.move_id is not None:
            if h.move_role == "src":
                src_hunk_ids[h.move_id] = new_id
            elif h.move_role == "dst":
                dst_hunk_ids[h.move_id] = new_id
        if h.hunk_id != new_id:
            final_hunks.append(
                Hunk(
                    hunk_id=new_id,
                    kind=h.kind,
                    left=h.left,
                    right=h.right,
                    paired_lines=h.paired_lines,
                    move_id=h.move_id,
                    move_role=h.move_role,
                    is_reindented_only=h.is_reindented_only,
                    includes_eof_newline=h.includes_eof_newline,
                )
            )
        else:
            final_hunks.append(h)

    moved_blocks: List[MovedBlock] = []
    for move_id, cand in enumerate(selected):
        paired_lines, added, deleted, is_exact, is_reindented_only = move_meta[move_id]
        moved_blocks.append(
            MovedBlock(
                move_id=move_id,
                src_hunk_id=src_hunk_ids[move_id],
                dst_hunk_id=dst_hunk_ids[move_id],
                left=LineSpan(cand.l_start, cand.l_end),
                right=LineSpan(cand.r_start, cand.r_end),
                paired_lines=paired_lines,
                added_count=added,
                deleted_count=deleted,
                is_exact=is_exact,
                is_reindented_only=is_reindented_only,
            )
        )

    return final_hunks, moved_blocks


def detect_moves(
    hunks: Sequence[Hunk],
    left_raw_lines: Sequence[str],
    right_raw_lines: Sequence[str],
    options: DiffOptions,
    cancel_token: Optional[CancelToken] = None,
) -> Tuple[List[Hunk], List[MovedBlock], bool, bool]:
    """Detect Moved Blocks among unmatched hunk spans.

    Returns (hunks, moved_blocks, moves_skipped, hit_timeout).
    """
    if not hunks:
        return list(hunks), [], False, False

    total_unmatched = sum(h.left.count + h.right.count for h in hunks if h.move_id is None)
    if total_unmatched > MAX_UNMATCHED_LINES:
        return list(hunks), [], True, False

    left_hunks: List[Tuple[int, LineSpan]] = [
        (idx, h.left) for idx, h in enumerate(hunks) if h.move_id is None and not h.left.is_empty
    ]
    right_hunks: List[Tuple[int, LineSpan]] = [
        (idx, h.right) for idx, h in enumerate(hunks) if h.move_id is None and not h.right.is_empty
    ]
    if not left_hunks or not right_hunks:
        return list(hunks), [], False, False

    # Build trim-normalized lines only once.
    left_trimmed = [line.strip() for line in left_raw_lines]
    right_trimmed = [line.strip() for line in right_raw_lines]

    # Build inverted line index over unmatched Right lines; drop keys with frequency > 32.
    right_index: Dict[str, List[Tuple[int, int]]] = {}
    overflow: Set[str] = set()
    for r_hpos, (_, r_span) in enumerate(right_hunks):
        for r_line in range(r_span.start, r_span.end):
            key = right_trimmed[r_line]
            if not key or key in overflow:
                continue
            bucket = right_index.get(key)
            if bucket is None:
                right_index[key] = [(r_hpos, r_line)]
            elif len(bucket) >= MAX_HASH_FREQ:
                overflow.add(key)
                del right_index[key]
            else:
                bucket.append((r_hpos, r_line))

    if not right_index:
        return list(hunks), [], False, False

    try:
        candidates = _collect_runs_and_merge(
            left_hunks,
            right_hunks,
            left_trimmed,
            right_trimmed,
            right_index,
            cancel_token,
        )
        selected = _select_moves(candidates)
        if not selected:
            return list(hunks), [], False, False

        move_meta: List[Tuple[Tuple[PairedLine, ...], int, int, bool, bool]] = []
        for cand in selected:
            if cancel_token is not None:
                cancel_token.check()
            move_meta.append(
                _inner_diff_move(
                    cand,
                    left_raw_lines,
                    right_raw_lines,
                    left_trimmed,
                    right_trimmed,
                    options,
                    cancel_token,
                )
            )
        rebuilt_hunks, moved_blocks = _rebuild_hunks_with_moves(
            hunks, selected, move_meta, left_raw_lines, right_raw_lines, options, cancel_token
        )
        return rebuilt_hunks, moved_blocks, False, False
    except TimeoutExceeded:
        return list(hunks), [], True, True
