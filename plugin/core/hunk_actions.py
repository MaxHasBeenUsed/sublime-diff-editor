"""Pure-Python hunk navigation, active-hunk tracking, and atomic edit planning."""

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from core.diff_engine.types import (
    DiffResult,
    Hunk,
    IntralineSpan,
    LineSpan,
    MovedBlock,
    PairedLine,
)

MOVE_RELOCATE_HINT = "Use Apply Move / Revert Move to relocate this moved block"
WRAPPED_FIRST_NOTICE = "Wrapped to first hunk"
WRAPPED_LAST_NOTICE = "Wrapped to last hunk"


@dataclass(frozen=True)
class NavStop:
    """A single navigable entry representing a Hunk or one end of a Moved Block."""

    hunk_id: int
    left_line: int
    right_line: int
    kind: str
    move_id: Optional[int]
    move_role: Optional[str]
    summary: str


@dataclass(frozen=True)
class NavigationResult:
    """Outcome of stepping through Hunks relative to the focused Pane."""

    hunk_id: Optional[int]
    target_line: int
    wrapped_notice: Optional[str]
    remembered_anchor_hunk_id: Optional[int]


@dataclass(frozen=True)
class LineEdit:
    """A 0-based half-open line replacement [start_line, end_line) on one Pane."""

    start_line: int
    end_line: int
    replacement_lines: Tuple[str, ...]
    touches_eof_newline: bool = False
    new_trailing_newline: Optional[bool] = None


@dataclass(frozen=True)
class EditPlan:
    """Atomic sequence of non-overlapping descending edits for one target Pane."""

    edits: Tuple[LineEdit, ...]
    target_side: str
    hunk_count: int = 0
    hint: Optional[str] = None
    is_noop: bool = False


@dataclass(frozen=True)
class MovedDiffRow:
    """One rendered line in a compact Moved Block unified diff preview."""

    kind: str  # "ctx" | "del" | "ins"
    text: str
    intraline_spans: Tuple[IntralineSpan, ...] = ()


@dataclass(frozen=True)
class MovedDiffPreview:
    """Compact inner-diff preview for an on-demand Moved Block popup."""

    move_id: int
    rows: Tuple[MovedDiffRow, ...]
    truncated: bool
    is_exact: bool
    is_reindented_only: bool
    indent_summary: Optional[str]
    total_rows: int


def _split_lines_with_eof(text: str) -> Tuple[Tuple[str, ...], bool]:
    """Split text strictly on '\\n', preserving literal '\\r' and EOF newline state."""
    if not text:
        return (), False
    if text.endswith("\n"):
        return tuple(text[:-1].split("\n")), True
    return tuple(text.split("\n")), False


def _join_lines_with_eof(lines: Sequence[str], trailing_newline: bool) -> str:
    """Rejoin lines with '\\n' and optional trailing EOF newline."""
    if not lines:
        return ""
    body = "\n".join(lines)
    return body + "\n" if trailing_newline else body


def _line_start_offsets(lines: Sequence[str], has_eof: bool) -> List[int]:
    """Return byte/char start offset for each line plus sentinel total length."""
    offsets: List[int] = [0]
    pos = 0
    count = len(lines)
    for idx, line in enumerate(lines):
        pos += len(line)
        if idx < count - 1 or has_eof:
            pos += 1
        offsets.append(pos)
    return offsets


def _validate_side(side: str) -> None:
    if side not in ("left", "right"):
        raise ValueError(f"side must be 'left' or 'right', got {side!r}")


def _validate_direction(direction: str) -> None:
    if direction not in ("left_to_right", "right_to_left"):
        raise ValueError(f"direction must be 'left_to_right' or 'right_to_left', got {direction!r}")


def _span_for_side(hunk: Hunk, side: str) -> LineSpan:
    return hunk.left if side == "left" else hunk.right


def _line_count_for_side(diff: DiffResult, side: str) -> int:
    return diff.left_line_count if side == "left" else diff.right_line_count


def _clamp_anchor_line(start_line: int, line_count: int) -> int:
    max_line = max(0, line_count - 1)
    return max(0, min(start_line, max_line))


def _leading_ws(line: str) -> str:
    stripped = line.lstrip(" \t")
    return line[: len(line) - len(stripped)]


def _move_by_id(diff: DiffResult, move_id: int) -> Optional[MovedBlock]:
    for mb in diff.moved_blocks:
        if mb.move_id == move_id:
            return mb
    return None


def _hunk_by_id(diff: DiffResult, hunk_id: int) -> Optional[Hunk]:
    for hunk in diff.hunks:
        if hunk.hunk_id == hunk_id:
            return hunk
    return None


def _sort_edits_descending(edits: Sequence[LineEdit]) -> List[LineEdit]:
    return sorted(edits, key=lambda e: (e.start_line, e.end_line), reverse=True)


def _merge_touching_edits_descending(edits: Sequence[LineEdit]) -> List[LineEdit]:
    """Sort edits descending and merge touching or overlapping line spans."""
    if not edits:
        return []
    ordered = _sort_edits_descending(edits)
    merged: List[LineEdit] = [ordered[0]]
    for low in ordered[1:]:
        high = merged[-1]
        if low.end_line >= high.start_line:
            combined_eof = high.touches_eof_newline or low.touches_eof_newline
            new_eof: Optional[bool]
            if low.touches_eof_newline and low.new_trailing_newline is not None:
                new_eof = low.new_trailing_newline
            elif high.touches_eof_newline:
                new_eof = high.new_trailing_newline
            else:
                new_eof = None
            merged[-1] = LineEdit(
                start_line=min(low.start_line, high.start_line),
                end_line=max(low.end_line, high.end_line),
                replacement_lines=low.replacement_lines + high.replacement_lines,
                touches_eof_newline=combined_eof,
                new_trailing_newline=new_eof,
            )
        else:
            merged.append(low)
    return merged


def _coalesce_forward(edits: Sequence[LineEdit]) -> List[LineEdit]:
    """Coalesce forward-ordered adjacent line edits preserving monotonic order."""
    if not edits:
        return []
    out: List[LineEdit] = [edits[0]]
    for curr in edits[1:]:
        prev = out[-1]
        if prev.end_line >= curr.start_line:
            out[-1] = LineEdit(
                start_line=prev.start_line,
                end_line=max(prev.end_line, curr.end_line),
                replacement_lines=prev.replacement_lines + curr.replacement_lines,
                touches_eof_newline=prev.touches_eof_newline or curr.touches_eof_newline,
                new_trailing_newline=(
                    curr.new_trailing_newline
                    if curr.touches_eof_newline
                    else prev.new_trailing_newline
                ),
            )
        else:
            out.append(curr)
    return out


def _is_exact_move(mb: MovedBlock) -> bool:
    return (
        mb.is_exact and not mb.is_reindented_only and mb.added_count == 0 and mb.deleted_count == 0
    )


def build_nav_stops(diff: DiffResult) -> Tuple[NavStop, ...]:
    """Return all Hunks (including both ends of Moved Blocks) in document order."""
    ordered_moves = sorted(
        diff.moved_blocks,
        key=lambda mb: (mb.left.start, mb.right.start, mb.move_id),
    )
    move_map: Dict[int, Tuple[int, MovedBlock]] = {
        mb.move_id: (idx + 1, mb) for idx, mb in enumerate(ordered_moves)
    }
    show_index = len(ordered_moves) >= 2

    ordered_hunks = sorted(
        diff.hunks,
        key=lambda h: (h.left.start, h.right.start, h.hunk_id),
    )
    stops: List[NavStop] = []
    for hunk in ordered_hunks:
        summary = _format_hunk_summary(hunk, move_map, show_index)
        stops.append(
            NavStop(
                hunk_id=hunk.hunk_id,
                left_line=hunk.left.start,
                right_line=hunk.right.start,
                kind=hunk.kind,
                move_id=hunk.move_id,
                move_role=hunk.move_role,
                summary=summary,
            )
        )
    return tuple(stops)


def _format_hunk_summary(
    hunk: Hunk,
    move_map: Dict[int, Tuple[int, MovedBlock]],
    show_index: bool,
) -> str:
    if hunk.move_id is not None and hunk.move_id in move_map:
        move_idx, mb = move_map[hunk.move_id]
        prefix = f"#{move_idx} ⇄ Move" if show_index else "⇄ Move"
        if hunk.move_role == "src":
            direction = f"to R:L{mb.right.start + 1}"
        else:
            direction = f"from L:L{mb.left.start + 1}"
        if mb.is_reindented_only:
            detail = "(re-indented)"
        elif _is_exact_move(mb) or (mb.added_count == 0 and mb.deleted_count == 0):
            detail = "(exact)"
        else:
            detail = f"(+{mb.added_count}/-{mb.deleted_count})"
        return f"{prefix} {direction} {detail}"

    if hunk.kind == "delete":
        count = hunk.left.count
        noun = "line" if count == 1 else "lines"
        return f"-{count} {noun}"
    if hunk.kind == "insert":
        count = hunk.right.count
        noun = "line" if count == 1 else "lines"
        return f"+{count} {noun}"
    return f"+{hunk.right.count}/-{hunk.left.count}"


def navigate_hunk(
    diff: DiffResult,
    side: str,
    current_line: int,
    direction: str,
    wrap: bool = True,
    active_anchor_hunk_id: Optional[int] = None,
) -> NavigationResult:
    """Navigate to next/prev/first/last Hunk keeping focus on ``side``."""
    _validate_side(side)
    if direction not in ("next", "prev", "first", "last"):
        raise ValueError(f"direction must be 'next', 'prev', 'first', or 'last', got {direction!r}")

    if not diff.hunks:
        return NavigationResult(
            hunk_id=None,
            target_line=max(0, current_line),
            wrapped_notice=None,
            remembered_anchor_hunk_id=None,
        )

    line_count = _line_count_for_side(diff, side)
    ordered = sorted(
        diff.hunks,
        key=lambda h: (_span_for_side(h, side).start, _span_for_side(h, side).end, h.hunk_id),
    )

    def _result(hunk: Hunk, notice: Optional[str] = None) -> NavigationResult:
        span = _span_for_side(hunk, side)
        target = _clamp_anchor_line(span.start, line_count)
        remembered = hunk.hunk_id if span.is_empty else None
        return NavigationResult(
            hunk_id=hunk.hunk_id,
            target_line=target,
            wrapped_notice=notice,
            remembered_anchor_hunk_id=remembered,
        )

    if direction == "first":
        return _result(ordered[0])
    if direction == "last":
        return _result(ordered[-1])

    current_idx = _find_current_hunk_index(
        ordered, side, line_count, current_line, active_anchor_hunk_id
    )

    if direction == "next":
        if current_idx is not None:
            if current_idx + 1 < len(ordered):
                return _result(ordered[current_idx + 1])
            if wrap:
                return _result(ordered[0], WRAPPED_FIRST_NOTICE)
            return NavigationResult(
                hunk_id=ordered[current_idx].hunk_id,
                target_line=max(0, current_line),
                wrapped_notice=None,
                remembered_anchor_hunk_id=active_anchor_hunk_id,
            )

        for hunk in ordered:
            target = _clamp_anchor_line(_span_for_side(hunk, side).start, line_count)
            if target > current_line:
                return _result(hunk)
        if wrap:
            return _result(ordered[0], WRAPPED_FIRST_NOTICE)
        return NavigationResult(
            hunk_id=None,
            target_line=max(0, current_line),
            wrapped_notice=None,
            remembered_anchor_hunk_id=None,
        )

    # direction == "prev"
    if current_idx is not None:
        if current_idx > 0:
            return _result(ordered[current_idx - 1])
        if wrap:
            return _result(ordered[-1], WRAPPED_LAST_NOTICE)
        return NavigationResult(
            hunk_id=ordered[current_idx].hunk_id,
            target_line=max(0, current_line),
            wrapped_notice=None,
            remembered_anchor_hunk_id=active_anchor_hunk_id,
        )

    for hunk in reversed(ordered):
        target = _clamp_anchor_line(_span_for_side(hunk, side).start, line_count)
        if target < current_line:
            return _result(hunk)
    if wrap:
        return _result(ordered[-1], WRAPPED_LAST_NOTICE)
    return NavigationResult(
        hunk_id=None,
        target_line=max(0, current_line),
        wrapped_notice=None,
        remembered_anchor_hunk_id=None,
    )


def _find_current_hunk_index(
    ordered: Sequence[Hunk],
    side: str,
    line_count: int,
    current_line: int,
    active_anchor_hunk_id: Optional[int],
) -> Optional[int]:
    if active_anchor_hunk_id is not None:
        for idx, hunk in enumerate(ordered):
            if hunk.hunk_id != active_anchor_hunk_id:
                continue
            span = _span_for_side(hunk, side)
            if span.is_empty and _clamp_anchor_line(span.start, line_count) == current_line:
                return idx
            break
    for idx, hunk in enumerate(ordered):
        span = _span_for_side(hunk, side)
        if not span.is_empty and span.start <= current_line < span.end:
            return idx
    return None


def find_active_hunk(
    diff: DiffResult,
    side: str,
    caret_line: int,
    remembered_anchor_hunk_id: Optional[int] = None,
) -> Optional[Hunk]:
    """Return the active Hunk at ``caret_line`` on ``side``, honoring 0-line anchor memory."""
    _validate_side(side)
    line_count = _line_count_for_side(diff, side)
    for hunk in diff.hunks:
        span = _span_for_side(hunk, side)
        if not span.is_empty and span.start <= caret_line < span.end:
            return hunk

    if remembered_anchor_hunk_id is not None:
        for hunk in diff.hunks:
            if hunk.hunk_id != remembered_anchor_hunk_id:
                continue
            span = _span_for_side(hunk, side)
            if span.is_empty and _clamp_anchor_line(span.start, line_count) == caret_line:
                return hunk
            break
    return None


def counterpart_target_line(
    diff: DiffResult,
    move_id: int,
    from_side: str,
    current_line: int,
) -> Optional[Tuple[str, int]]:
    """Return ``(target_side, target_0based_line)`` on the opposite end of a Moved Block."""
    _validate_side(from_side)
    mb = _move_by_id(diff, move_id)
    if mb is None:
        return None

    target_side = "right" if from_side == "left" else "left"
    src_span = mb.left if from_side == "left" else mb.right
    dst_span = mb.right if from_side == "left" else mb.left
    if dst_span.is_empty:
        return (target_side, max(0, dst_span.start))

    for pair in mb.paired_lines:
        if from_side == "left" and pair.left_line == current_line:
            return (target_side, pair.right_line)
        if from_side == "right" and pair.right_line == current_line:
            return (target_side, pair.left_line)

    offset = max(0, current_line - src_span.start)
    target_line = min(dst_span.start + offset, dst_span.end - 1)
    return (target_side, target_line)


def apply_line_edits_to_text(target_text: str, edits: Sequence[LineEdit]) -> str:
    """Apply line edits to ``target_text`` preserving literal '\\r' and EOF newline state."""
    if not edits:
        return target_text
    lines, has_eof = _split_lines_with_eof(target_text)
    mutable = list(lines)
    result_eof = has_eof
    for edit in _sort_edits_descending(edits):
        n = len(mutable)
        s = max(0, min(edit.start_line, n))
        e = max(s, min(edit.end_line, n))
        mutable[s:e] = list(edit.replacement_lines)
        if edit.touches_eof_newline and edit.new_trailing_newline is not None:
            result_eof = edit.new_trailing_newline
    if not mutable:
        return ""
    return _join_lines_with_eof(mutable, result_eof)


def line_edits_to_char_edits(
    target_text: str,
    edits: Sequence[LineEdit],
) -> List[Tuple[int, int, str]]:
    """Convert LineEdits into descending non-overlapping ``(start, end, text)`` char edits."""
    if not edits:
        return []
    lines, has_eof = _split_lines_with_eof(target_text)
    n = len(lines)
    offsets = _line_start_offsets(lines, has_eof)
    text_len = len(target_text)

    merged = _merge_touching_edits_descending(edits)
    char_edits: List[Tuple[int, int, str]] = []
    for edit in merged:
        s = max(0, min(edit.start_line, n))
        e = max(s, min(edit.end_line, n))
        repl = edit.replacement_lines

        if s == 0 and e == n and not repl:
            result_eof = False
        elif edit.touches_eof_newline and edit.new_trailing_newline is not None:
            result_eof = edit.new_trailing_newline
        else:
            result_eof = has_eof

        char_start, char_end, repl_text = _single_line_edit_to_char(
            n=n,
            has_eof=has_eof,
            offsets=offsets,
            text_len=text_len,
            s=s,
            e=e,
            repl=repl,
            result_eof=result_eof,
        )
        if char_start == char_end and repl_text == "":
            continue
        char_edits.append((char_start, char_end, repl_text))
    return char_edits


def _single_line_edit_to_char(
    n: int,
    has_eof: bool,
    offsets: Sequence[int],
    text_len: int,
    s: int,
    e: int,
    repl: Tuple[str, ...],
    result_eof: bool,
) -> Tuple[int, int, str]:
    if n == 0:
        return (0, 0, _join_lines_with_eof(repl, result_eof))

    if e < n:
        repl_text = "".join(line + "\n" for line in repl)
        return (offsets[s], offsets[e], repl_text)

    # e == n (reaches EOF)
    if repl:
        body = _join_lines_with_eof(repl, result_eof)
        if s == n and not has_eof and s > 0:
            return (text_len, text_len, "\n" + body)
        return (offsets[s], text_len, body)

    # repl is empty and e == n
    if s == 0:
        return (0, text_len, "")
    if s == n:
        if has_eof and not result_eof:
            return (text_len - 1, text_len, "")
        if not has_eof and result_eof:
            return (text_len, text_len, "\n")
        return (text_len, text_len, "")
    return (offsets[s] - 1, text_len, "\n" if result_eof else "")


def plan_hunk_copy(
    diff: DiffResult,
    left_text: str,
    right_text: str,
    hunk_id: int,
    direction: str,
) -> EditPlan:
    """Plan an edit copying one Hunk in raw source fidelity across Panes."""
    _validate_direction(direction)
    src_side = "left" if direction == "left_to_right" else "right"
    dst_side = "right" if direction == "left_to_right" else "left"

    hunk = _hunk_by_id(diff, hunk_id)
    if hunk is None:
        return EditPlan(
            edits=(), target_side=dst_side, hunk_count=0, hint="Hunk not found", is_noop=True
        )

    if hunk.move_id is not None:
        move_action = "copy_inner_right" if direction == "left_to_right" else "copy_inner_left"
        return plan_move_action(diff, left_text, right_text, hunk.move_id, move_action)

    src_text = left_text if src_side == "left" else right_text
    dst_text = right_text if dst_side == "right" else left_text
    src_lines, src_eof = _split_lines_with_eof(src_text)
    dst_lines, dst_eof = _split_lines_with_eof(dst_text)

    src_span = _span_for_side(hunk, src_side)
    dst_span = _span_for_side(hunk, dst_side)
    replacement = src_lines[src_span.start : src_span.end]

    final_hunk = _final_hunk(diff)
    touches_eof = False
    new_eof: Optional[bool] = None
    is_final_eof_eligible = hunk.includes_eof_newline or (
        final_hunk is not None
        and hunk.hunk_id == final_hunk.hunk_id
        and src_span.end == len(src_lines)
        and dst_span.end == len(dst_lines)
    )
    if is_final_eof_eligible and src_eof != dst_eof:
        touches_eof = True
        new_eof = src_eof

    current_dst = dst_lines[dst_span.start : dst_span.end]
    if current_dst == replacement and not touches_eof:
        return EditPlan(edits=(), target_side=dst_side, hunk_count=0, is_noop=True)

    edit = LineEdit(
        start_line=dst_span.start,
        end_line=dst_span.end,
        replacement_lines=replacement,
        touches_eof_newline=touches_eof,
        new_trailing_newline=new_eof,
    )
    return EditPlan(edits=(edit,), target_side=dst_side, hunk_count=1, is_noop=False)


def _final_hunk(diff: DiffResult) -> Optional[Hunk]:
    if not diff.hunks:
        return None
    return max(diff.hunks, key=lambda h: (h.left.end, h.right.end, h.hunk_id))


def _paired_line_endpoints(pair: PairedLine, src_side: str) -> Tuple[int, int]:
    if src_side == "left":
        return (pair.left_line, pair.right_line)
    return (pair.right_line, pair.left_line)


def plan_partial_copy(
    diff: DiffResult,
    left_text: str,
    right_text: str,
    hunk_id: int,
    selected_side: str,
    selected_start_line: int,
    selected_end_line: int,
    direction: str,
) -> EditPlan:
    """Plan a line-granular subset copy inside one Hunk using ``paired_lines``."""
    _validate_side(selected_side)
    _validate_direction(direction)
    src_side = "left" if direction == "left_to_right" else "right"
    dst_side = "right" if direction == "left_to_right" else "left"

    hunk = _hunk_by_id(diff, hunk_id)
    if hunk is None:
        return EditPlan(
            edits=(), target_side=dst_side, hunk_count=0, hint="Hunk not found", is_noop=True
        )

    sel_span = _span_for_side(hunk, selected_side)
    if sel_span.is_empty:
        return EditPlan(edits=(), target_side=dst_side, hunk_count=0, is_noop=True)

    lo = max(sel_span.start, min(selected_start_line, selected_end_line))
    hi = min(sel_span.end - 1, max(selected_start_line, selected_end_line))
    if lo > hi:
        return EditPlan(edits=(), target_side=dst_side, hunk_count=0, is_noop=True)

    if lo == sel_span.start and hi == sel_span.end - 1:
        return plan_hunk_copy(diff, left_text, right_text, hunk_id, direction)

    selected_set = set(range(lo, hi + 1))
    src_lines, _ = _split_lines_with_eof(left_text if src_side == "left" else right_text)
    dst_lines, _ = _split_lines_with_eof(right_text if dst_side == "right" else left_text)

    src_span = _span_for_side(hunk, src_side)
    dst_span = _span_for_side(hunk, dst_side)
    pairs = hunk.paired_lines
    if not pairs and hunk.move_id is not None:
        mb = _move_by_id(diff, hunk.move_id)
        if mb is not None:
            pairs = mb.paired_lines

    forward_edits: List[LineEdit] = []
    if selected_side == src_side:
        forward_edits = _partial_edits_from_source_selection(
            src_lines, src_span, dst_span, pairs, src_side, selected_set
        )
    else:
        forward_edits = _partial_edits_from_dest_selection(
            src_lines, dst_lines, dst_span, pairs, src_side, selected_set
        )

    if not forward_edits:
        return EditPlan(edits=(), target_side=dst_side, hunk_count=0, is_noop=True)

    coalesced = _coalesce_forward(forward_edits)
    descending = tuple(_merge_touching_edits_descending(coalesced))
    return EditPlan(edits=descending, target_side=dst_side, hunk_count=1, is_noop=False)


def _partial_edits_from_source_selection(
    src_lines: Sequence[str],
    src_span: LineSpan,
    dst_span: LineSpan,
    pairs: Sequence[PairedLine],
    src_side: str,
    selected_set: Set[int],
) -> List[LineEdit]:
    edits: List[LineEdit] = []
    s_cur = src_span.start
    d_cur = dst_span.start

    ordered_pairs = sorted(
        (_paired_line_endpoints(p, src_side) for p in pairs),
        key=lambda item: (item[0], item[1]),
    )
    for p_s, p_d in ordered_pairs:
        if not (src_span.start <= p_s < src_span.end and dst_span.start <= p_d < dst_span.end):
            continue
        gap_chosen = [sl for sl in range(s_cur, p_s) if sl in selected_set]
        if gap_chosen:
            edits.append(LineEdit(d_cur, d_cur, tuple(src_lines[sl] for sl in gap_chosen)))
        if p_s in selected_set:
            edits.append(LineEdit(p_d, p_d + 1, (src_lines[p_s],)))
        s_cur = p_s + 1
        d_cur = p_d + 1

    tail_chosen = [sl for sl in range(s_cur, src_span.end) if sl in selected_set]
    if tail_chosen:
        edits.append(LineEdit(d_cur, d_cur, tuple(src_lines[sl] for sl in tail_chosen)))
    return edits


def _partial_edits_from_dest_selection(
    src_lines: Sequence[str],
    dst_lines: Sequence[str],
    dst_span: LineSpan,
    pairs: Sequence[PairedLine],
    src_side: str,
    selected_set: Set[int],
) -> List[LineEdit]:
    pair_by_dst: Dict[int, int] = {}
    for pair in pairs:
        p_s, p_d = _paired_line_endpoints(pair, src_side)
        if dst_span.start <= p_d < dst_span.end:
            pair_by_dst[p_d] = p_s

    edits: List[LineEdit] = []
    for dl in range(dst_span.start, dst_span.end):
        if dl not in selected_set:
            continue
        if dl in pair_by_dst:
            repl = (src_lines[pair_by_dst[dl]],)
            if dst_lines[dl : dl + 1] != repl:
                edits.append(LineEdit(dl, dl + 1, repl))
        else:
            edits.append(LineEdit(dl, dl + 1, ()))
    return edits


def plan_multi_hunk_copy(
    diff: DiffResult,
    left_text: str,
    right_text: str,
    selected_side: str,
    selected_ranges: Sequence[Tuple[int, int]],
    direction: str,
) -> EditPlan:
    """Merge edits for all Hunks intersecting ``selected_ranges`` into one atomic plan."""
    _validate_side(selected_side)
    _validate_direction(direction)
    dst_side = "right" if direction == "left_to_right" else "left"
    line_count = _line_count_for_side(diff, selected_side)

    norm_ranges = [(min(s, e), max(s, e)) for s, e in selected_ranges]
    matched_hunks: List[Hunk] = []
    seen_ids: Set[int] = set()
    for hunk in diff.hunks:
        span = _span_for_side(hunk, selected_side)
        intersects = False
        for r_lo, r_hi in norm_ranges:
            if span.is_empty:
                anchor = _clamp_anchor_line(span.start, line_count)
                if r_lo <= anchor <= r_hi or r_lo <= span.start <= r_hi:
                    intersects = True
                    break
            elif span.start <= r_hi and r_lo < span.end:
                intersects = True
                break
        if intersects and hunk.hunk_id not in seen_ids:
            seen_ids.add(hunk.hunk_id)
            matched_hunks.append(hunk)

    if not matched_hunks:
        return EditPlan(edits=(), target_side=dst_side, hunk_count=0, is_noop=True)

    all_edits: List[LineEdit] = []
    applied_hunks = 0
    first_hint: Optional[str] = None
    for hunk in matched_hunks:
        sub = plan_hunk_copy(diff, left_text, right_text, hunk.hunk_id, direction)
        if sub.is_noop:
            if first_hint is None and sub.hint is not None:
                first_hint = sub.hint
            continue
        all_edits.extend(sub.edits)
        applied_hunks += sub.hunk_count

    if not all_edits:
        return EditPlan(
            edits=(),
            target_side=dst_side,
            hunk_count=0,
            hint=first_hint,
            is_noop=True,
        )

    merged = tuple(_merge_touching_edits_descending(all_edits))
    return EditPlan(edits=merged, target_side=dst_side, hunk_count=applied_hunks, is_noop=False)


def plan_move_action(
    diff: DiffResult,
    left_text: str,
    right_text: str,
    move_id: int,
    action: str,
) -> EditPlan:
    """Plan an in-place inner-change sync or atomic 2-site relocation for a Moved Block."""
    if action not in (
        "copy_inner_right",
        "copy_inner_left",
        "apply_move_left",
        "revert_move_right",
    ):
        raise ValueError(f"Invalid move action: {action!r}")

    target_side = "right" if action in ("copy_inner_right", "revert_move_right") else "left"
    mb = _move_by_id(diff, move_id)
    if mb is None:
        return EditPlan(
            edits=(),
            target_side=target_side,
            hunk_count=0,
            hint="Moved block not found",
            is_noop=True,
        )

    left_lines, _ = _split_lines_with_eof(left_text)
    right_lines, _ = _split_lines_with_eof(right_text)

    if action in ("copy_inner_right", "copy_inner_left"):
        src_side = "left" if action == "copy_inner_right" else "right"
        src_lines = left_lines if src_side == "left" else right_lines
        dst_lines = right_lines if target_side == "right" else left_lines
        src_span = mb.left if src_side == "left" else mb.right
        dst_span = mb.right if target_side == "right" else mb.left
        return _plan_move_inner_sync(
            mb, src_side, target_side, src_lines, dst_lines, src_span, dst_span
        )

    # Atomic 2-site relocation: remove at old position + insert at peer position
    if action == "apply_move_left":
        remove_span = mb.left
        insert_lines = right_lines[mb.right.start : mb.right.end]
        peer_hunk = _hunk_by_id(diff, mb.dst_hunk_id)
        if peer_hunk is not None:
            insert_line = _clamp_span_pos(peer_hunk.left.start, len(left_lines))
        else:
            insert_line = _clamp_span_pos(mb.right.start, len(left_lines))
    else:
        remove_span = mb.right
        insert_lines = left_lines[mb.left.start : mb.left.end]
        peer_hunk = _hunk_by_id(diff, mb.src_hunk_id)
        if peer_hunk is not None:
            insert_line = _clamp_span_pos(peer_hunk.right.start, len(right_lines))
        else:
            insert_line = _clamp_span_pos(mb.left.start, len(right_lines))

    remove_edit = LineEdit(
        start_line=remove_span.start,
        end_line=remove_span.end,
        replacement_lines=(),
    )
    insert_edit = LineEdit(
        start_line=insert_line,
        end_line=insert_line,
        replacement_lines=insert_lines,
    )
    edits = tuple(_merge_touching_edits_descending([remove_edit, insert_edit]))
    return EditPlan(edits=edits, target_side=target_side, hunk_count=2, is_noop=False)


def _clamp_span_pos(pos: int, line_count: int) -> int:
    return max(0, min(pos, line_count))


def _plan_move_inner_sync(
    mb: MovedBlock,
    src_side: str,
    dst_side: str,
    src_lines: Sequence[str],
    dst_lines: Sequence[str],
    src_span: LineSpan,
    dst_span: LineSpan,
) -> EditPlan:
    if _is_exact_move(mb):
        return EditPlan(
            edits=(),
            target_side=dst_side,
            hunk_count=0,
            hint=MOVE_RELOCATE_HINT,
            is_noop=True,
        )

    if mb.is_reindented_only:
        indent_edits = _plan_reindent_edits(mb, src_side, src_lines, dst_lines, src_span, dst_span)
        if not indent_edits:
            return EditPlan(
                edits=(),
                target_side=dst_side,
                hunk_count=0,
                hint=MOVE_RELOCATE_HINT,
                is_noop=True,
            )
        return EditPlan(
            edits=tuple(indent_edits), target_side=dst_side, hunk_count=1, is_noop=False
        )

    src_slice = tuple(src_lines[src_span.start : src_span.end])
    dst_slice = tuple(dst_lines[dst_span.start : dst_span.end])
    if src_slice == dst_slice:
        return EditPlan(
            edits=(),
            target_side=dst_side,
            hunk_count=0,
            hint=MOVE_RELOCATE_HINT,
            is_noop=True,
        )

    if not mb.paired_lines:
        edit = LineEdit(dst_span.start, dst_span.end, src_slice)
        return EditPlan(edits=(edit,), target_side=dst_side, hunk_count=1, is_noop=False)

    forward_edits = _plan_paired_inner_edits(
        mb.paired_lines, src_side, src_lines, dst_lines, src_span, dst_span
    )
    if not forward_edits:
        indent_edits = _plan_reindent_edits(mb, src_side, src_lines, dst_lines, src_span, dst_span)
        if not indent_edits:
            return EditPlan(
                edits=(),
                target_side=dst_side,
                hunk_count=0,
                hint=MOVE_RELOCATE_HINT,
                is_noop=True,
            )
        return EditPlan(
            edits=tuple(indent_edits), target_side=dst_side, hunk_count=1, is_noop=False
        )

    coalesced = _coalesce_forward(forward_edits)
    merged = tuple(_merge_touching_edits_descending(coalesced))
    return EditPlan(edits=merged, target_side=dst_side, hunk_count=1, is_noop=False)


def _plan_reindent_edits(
    mb: MovedBlock,
    src_side: str,
    src_lines: Sequence[str],
    dst_lines: Sequence[str],
    src_span: LineSpan,
    dst_span: LineSpan,
) -> List[LineEdit]:
    pairs: List[Tuple[int, int]]
    if mb.paired_lines:
        pairs = sorted(
            (_paired_line_endpoints(p, src_side) for p in mb.paired_lines),
            key=lambda item: (item[0], item[1]),
        )
    elif src_span.count == dst_span.count:
        pairs = [(src_span.start + i, dst_span.start + i) for i in range(src_span.count)]
    else:
        return []

    forward: List[LineEdit] = []
    for p_s, p_d in pairs:
        if not (0 <= p_s < len(src_lines) and 0 <= p_d < len(dst_lines)):
            continue
        dst_line = dst_lines[p_d]
        dst_body = dst_line[len(_leading_ws(dst_line)) :]
        new_line = _leading_ws(src_lines[p_s]) + dst_body
        if new_line != dst_line:
            forward.append(LineEdit(p_d, p_d + 1, (new_line,)))
    if not forward:
        return []
    return _merge_touching_edits_descending(_coalesce_forward(forward))


def _plan_paired_inner_edits(
    pairs: Sequence[PairedLine],
    src_side: str,
    src_lines: Sequence[str],
    dst_lines: Sequence[str],
    src_span: LineSpan,
    dst_span: LineSpan,
) -> List[LineEdit]:
    ordered_pairs = sorted(
        (_paired_line_endpoints(p, src_side) for p in pairs),
        key=lambda item: (item[0], item[1]),
    )
    edits: List[LineEdit] = []
    s_cur = src_span.start
    d_cur = dst_span.start
    for p_s, p_d in ordered_pairs:
        if not (src_span.start <= p_s < src_span.end and dst_span.start <= p_d < dst_span.end):
            continue
        if s_cur < p_s or d_cur < p_d:
            edits.append(LineEdit(d_cur, p_d, tuple(src_lines[s_cur:p_s])))
        s_line = src_lines[p_s]
        d_line = dst_lines[p_d]
        if s_line != d_line and s_line.lstrip(" \t") != d_line.lstrip(" \t"):
            edits.append(LineEdit(p_d, p_d + 1, (s_line,)))
        s_cur = p_s + 1
        d_cur = p_d + 1
    if s_cur < src_span.end or d_cur < dst_span.end:
        edits.append(LineEdit(d_cur, dst_span.end, tuple(src_lines[s_cur : src_span.end])))
    return edits


def plan_copy_all(
    diff: DiffResult,
    left_text: str,
    right_text: str,
    direction: str,
) -> EditPlan:
    """Plan a full-document raw replacement including trailing EOF newline state."""
    _validate_direction(direction)
    src_text = left_text if direction == "left_to_right" else right_text
    dst_text = right_text if direction == "left_to_right" else left_text
    dst_side = "right" if direction == "left_to_right" else "left"

    if src_text == dst_text:
        return EditPlan(edits=(), target_side=dst_side, hunk_count=0, is_noop=True)

    src_lines, src_eof = _split_lines_with_eof(src_text)
    dst_lines, _ = _split_lines_with_eof(dst_text)
    edit = LineEdit(
        start_line=0,
        end_line=len(dst_lines),
        replacement_lines=src_lines,
        touches_eof_newline=True,
        new_trailing_newline=src_eof,
    )
    return EditPlan(
        edits=(edit,),
        target_side=dst_side,
        hunk_count=len(diff.hunks),
        is_noop=False,
    )


def build_moved_diff_preview(
    left_text: str,
    right_text: str,
    moved_block: MovedBlock,
    context_lines: int = 2,
    max_lines: int = 40,
) -> MovedDiffPreview:
    """Build a compact unified inner-diff preview for a Moved Block."""
    left_lines, _ = _split_lines_with_eof(left_text)
    right_lines, _ = _split_lines_with_eof(right_text)
    l_slice = left_lines[moved_block.left.start : moved_block.left.end]
    r_slice = right_lines[moved_block.right.start : moved_block.right.end]

    is_reindented_only = moved_block.is_reindented_only
    is_exact = (moved_block.is_exact and not is_reindented_only) or (
        l_slice == r_slice and not is_reindented_only
    )
    if is_exact:
        return MovedDiffPreview(
            move_id=moved_block.move_id,
            rows=(),
            truncated=False,
            is_exact=True,
            is_reindented_only=False,
            indent_summary=None,
            total_rows=0,
        )

    indent_summary = _compute_indent_summary(moved_block, left_lines, right_lines)
    all_rows = _build_moved_diff_rows(moved_block, left_lines, right_lines, is_reindented_only)

    ctx = max(0, context_lines)
    changed_indices = [idx for idx, row in enumerate(all_rows) if row.kind != "ctx"]
    if not changed_indices:
        filtered = all_rows
    else:
        keep_indices: Set[int] = set()
        for c_idx in changed_indices:
            lo = max(0, c_idx - ctx)
            hi = min(len(all_rows), c_idx + ctx + 1)
            for k in range(lo, hi):
                keep_indices.add(k)
        filtered = [row for idx, row in enumerate(all_rows) if idx in keep_indices]

    total_rows = len(filtered)
    cap = max(0, max_lines)
    truncated = total_rows > cap
    return MovedDiffPreview(
        move_id=moved_block.move_id,
        rows=tuple(filtered[:cap]),
        truncated=truncated,
        is_exact=False,
        is_reindented_only=is_reindented_only,
        indent_summary=indent_summary,
        total_rows=total_rows,
    )


def _compute_indent_summary(
    mb: MovedBlock,
    left_lines: Sequence[str],
    right_lines: Sequence[str],
) -> Optional[str]:
    pairs: List[Tuple[int, int]]
    if mb.paired_lines:
        pairs = [(p.left_line, p.right_line) for p in mb.paired_lines]
    elif mb.left.count == mb.right.count:
        pairs = [(mb.left.start + i, mb.right.start + i) for i in range(mb.left.count)]
    else:
        return None

    deltas: List[Tuple[str, int]] = []
    saw_space_tab_switch: Optional[str] = None
    for ll, rl in pairs:
        if not (0 <= ll < len(left_lines) and 0 <= rl < len(right_lines)):
            continue
        l_ws = _leading_ws(left_lines[ll])
        r_ws = _leading_ws(right_lines[rl])
        if l_ws == r_ws:
            continue
        if "\t" in l_ws and " " not in l_ws and " " in r_ws and "\t" not in r_ws:
            saw_space_tab_switch = "tabs -> spaces"
        elif " " in l_ws and "\t" not in l_ws and "\t" in r_ws and " " not in r_ws:
            saw_space_tab_switch = "spaces -> tabs"
        elif "\t" not in l_ws and "\t" not in r_ws:
            deltas.append(("space", len(r_ws) - len(l_ws)))
        elif " " not in l_ws and " " not in r_ws:
            deltas.append(("tab", len(r_ws) - len(l_ws)))
        else:
            return "mixed indentation change"

    if saw_space_tab_switch is not None and not deltas:
        return saw_space_tab_switch
    if not deltas:
        return None
    unique_deltas = set(deltas)
    if len(unique_deltas) == 1:
        unit, amount = deltas[0]
        noun = unit if abs(amount) == 1 else unit + "s"
        return f"{amount:+d} {noun}"
    return "mixed indentation change"


def _build_moved_diff_rows(
    mb: MovedBlock,
    left_lines: Sequence[str],
    right_lines: Sequence[str],
    is_reindented_only: bool,
) -> List[MovedDiffRow]:
    rows: List[MovedDiffRow] = []
    pairs = sorted(mb.paired_lines, key=lambda p: (p.left_line, p.right_line))
    if not pairs and is_reindented_only and mb.left.count == mb.right.count:
        pairs = [PairedLine(mb.left.start + i, mb.right.start + i) for i in range(mb.left.count)]

    l_cur = mb.left.start
    r_cur = mb.right.start
    for pair in pairs:
        if not (
            mb.left.start <= pair.left_line < mb.left.end
            and mb.right.start <= pair.right_line < mb.right.end
        ):
            continue
        for ll in range(l_cur, pair.left_line):
            rows.append(MovedDiffRow(kind="del", text=left_lines[ll]))
        for rl in range(r_cur, pair.right_line):
            rows.append(MovedDiffRow(kind="ins", text=right_lines[rl]))

        l_line = left_lines[pair.left_line]
        r_line = right_lines[pair.right_line]
        if l_line == r_line:
            rows.append(MovedDiffRow(kind="ctx", text=l_line))
        else:
            l_spans = pair.left_spans
            r_spans = pair.right_spans
            if is_reindented_only and not l_spans and not r_spans:
                l_ws_len = len(_leading_ws(l_line))
                r_ws_len = len(_leading_ws(r_line))
                l_spans = (IntralineSpan(0, l_ws_len),) if l_ws_len > 0 else ()
                r_spans = (IntralineSpan(0, r_ws_len),) if r_ws_len > 0 else ()
            rows.append(MovedDiffRow(kind="del", text=l_line, intraline_spans=l_spans))
            rows.append(MovedDiffRow(kind="ins", text=r_line, intraline_spans=r_spans))

        l_cur = pair.left_line + 1
        r_cur = pair.right_line + 1

    for ll in range(l_cur, mb.left.end):
        rows.append(MovedDiffRow(kind="del", text=left_lines[ll]))
    for rl in range(r_cur, mb.right.end):
        rows.append(MovedDiffRow(kind="ins", text=right_lines[rl]))
    return rows
