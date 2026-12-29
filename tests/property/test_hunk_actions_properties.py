"""Property-based invariant tests for core.hunk_actions."""

from typing import List, Tuple

import pytest
from hypothesis import given
from hypothesis import strategies as st

from plugin.core.diff_engine.types import DiffResult, Hunk, LineSpan, MovedBlock
from plugin.core.hunk_actions import (
    LineEdit,
    _split_lines_with_eof,
    apply_line_edits_to_text,
    counterpart_target_line,
    line_edits_to_char_edits,
    navigate_hunk,
    plan_copy_all,
    plan_move_action,
)

# Line alphabet includes literal '\r', spaces, tabs, and unicode characters, never '\n'.
_LINE_TEXT = st.text(
    alphabet=st.characters(blacklist_characters="\n"),
    min_size=0,
    max_size=12,
)
_DOC_TEXT = st.builds(
    lambda lines, trailing: "" if not lines else "\n".join(lines) + ("\n" if trailing else ""),
    lines=st.lists(_LINE_TEXT, min_size=0, max_size=12),
    trailing=st.booleans(),
)


def _apply_char_edits(text: str, edits: List[Tuple[int, int, str]]) -> str:
    result = text
    for start, end, repl in edits:
        assert 0 <= start <= end <= len(result)
        result = result[:start] + repl + result[end:]
    return result


@st.composite
def _non_overlapping_edits(draw: st.DrawFn) -> Tuple[str, List[LineEdit]]:
    text = draw(_DOC_TEXT)
    lines, _ = _split_lines_with_eof(text)
    n = len(lines)
    # Choose non-overlapping half-open spans by picking sorted cut points.
    count = draw(st.integers(min_value=0, max_value=4))
    cuts = sorted(
        draw(
            st.lists(st.integers(min_value=0, max_value=n), min_size=count * 2, max_size=count * 2)
        )
    )
    edits: List[LineEdit] = []
    for i in range(count):
        s = cuts[2 * i]
        e = cuts[2 * i + 1]
        repl = tuple(draw(st.lists(_LINE_TEXT, min_size=0, max_size=3)))
        touches_eof = False
        new_eof = None
        if i == count - 1 and e == n and draw(st.booleans()):
            touches_eof = True
            new_eof = draw(st.booleans())
        edits.append(LineEdit(s, e, repl, touches_eof, new_eof))
    return text, edits


@pytest.mark.property
@given(data=_non_overlapping_edits())
def test_char_edits_match_line_edits_exactly(data: Tuple[str, List[LineEdit]]) -> None:
    text, edits = data
    expected = apply_line_edits_to_text(text, edits)
    char_edits = line_edits_to_char_edits(text, edits)

    # Strictly descending, non-overlapping char spans
    for i in range(len(char_edits) - 1):
        assert char_edits[i][0] >= char_edits[i + 1][1]

    assert _apply_char_edits(text, char_edits) == expected


@pytest.mark.property
@given(left=_DOC_TEXT, right=_DOC_TEXT)
def test_plan_copy_all_round_trips_exact_bytes(left: str, right: str) -> None:
    l_lines, l_eof = _split_lines_with_eof(left)
    r_lines, r_eof = _split_lines_with_eof(right)
    hunks = (
        (Hunk(0, "modify", LineSpan(0, len(l_lines)), LineSpan(0, len(r_lines))),)
        if left != right
        else ()
    )
    diff = DiffResult(
        hunks=hunks,
        moved_blocks=(),
        left_line_count=len(l_lines),
        right_line_count=len(r_lines),
        left_trailing_newline=l_eof,
        right_trailing_newline=r_eof,
    )

    p_r = plan_copy_all(diff, left, right, "left_to_right")
    assert apply_line_edits_to_text(right, p_r.edits) == left
    assert _apply_char_edits(right, line_edits_to_char_edits(right, p_r.edits)) == left

    p_l = plan_copy_all(diff, left, right, "right_to_left")
    assert apply_line_edits_to_text(left, p_l.edits) == right
    assert _apply_char_edits(left, line_edits_to_char_edits(left, p_l.edits)) == right


@pytest.mark.property
@given(
    before=st.lists(_LINE_TEXT, min_size=0, max_size=4),
    moved=st.lists(_LINE_TEXT, min_size=1, max_size=4),
    middle=st.lists(_LINE_TEXT, min_size=1, max_size=4),
    after=st.lists(_LINE_TEXT, min_size=0, max_size=4),
    move_down=st.booleans(),
    trailing=st.booleans(),
)
def test_move_relocation_round_trips_exact(
    before: List[str],
    moved: List[str],
    middle: List[str],
    after: List[str],
    move_down: bool,
    trailing: bool,
) -> None:
    if move_down:
        l_lines = before + moved + middle + after
        r_lines = before + middle + moved + after
        ls, le = len(before), len(before) + len(moved)
        rs, re = len(before) + len(middle), len(before) + len(middle) + len(moved)
        src_h = Hunk(
            0,
            "delete",
            LineSpan(ls, le),
            LineSpan(len(before), len(before)),
            move_id=1,
            move_role="src",
        )
        dst_h = Hunk(
            1,
            "insert",
            LineSpan(
                len(before) + len(moved) + len(middle), len(before) + len(moved) + len(middle)
            ),
            LineSpan(rs, re),
            move_id=1,
            move_role="dst",
        )
    else:
        l_lines = before + middle + moved + after
        r_lines = before + moved + middle + after
        ls, le = len(before) + len(middle), len(before) + len(middle) + len(moved)
        rs, re = len(before), len(before) + len(moved)
        dst_h = Hunk(
            0,
            "insert",
            LineSpan(len(before), len(before)),
            LineSpan(rs, re),
            move_id=1,
            move_role="dst",
        )
        src_h = Hunk(
            1,
            "delete",
            LineSpan(ls, le),
            LineSpan(
                len(before) + len(moved) + len(middle), len(before) + len(moved) + len(middle)
            ),
            move_id=1,
            move_role="src",
        )

    # Without a trailing newline, an empty final line would serialize identically
    # to a trailing newline on the preceding line.
    if not trailing and (l_lines[-1] == "" or r_lines[-1] == ""):
        trailing = True

    left_text = "\n".join(l_lines) + ("\n" if trailing else "")
    right_text = "\n".join(r_lines) + ("\n" if trailing else "")
    mb = MovedBlock(
        1, src_h.hunk_id, dst_h.hunk_id, LineSpan(ls, le), LineSpan(rs, re), is_exact=True
    )
    hunks = (src_h, dst_h) if move_down else (dst_h, src_h)
    diff = DiffResult(
        hunks=hunks,
        moved_blocks=(mb,),
        left_line_count=len(l_lines),
        right_line_count=len(r_lines),
        left_trailing_newline=trailing,
        right_trailing_newline=trailing,
    )

    apply_plan = plan_move_action(diff, left_text, right_text, 1, "apply_move_left")
    assert apply_line_edits_to_text(left_text, apply_plan.edits) == right_text
    assert (
        _apply_char_edits(left_text, line_edits_to_char_edits(left_text, apply_plan.edits))
        == right_text
    )

    revert_plan = plan_move_action(diff, left_text, right_text, 1, "revert_move_right")
    assert apply_line_edits_to_text(right_text, revert_plan.edits) == left_text
    assert (
        _apply_char_edits(right_text, line_edits_to_char_edits(right_text, revert_plan.edits))
        == left_text
    )

    # Counterpart bounce-back invariant for every line in the exact moved block
    for offset in range(len(moved)):
        target = counterpart_target_line(diff, 1, "left", ls + offset)
        assert target == ("right", rs + offset)
        bounce = counterpart_target_line(diff, 1, "right", rs + offset)
        assert bounce == ("left", ls + offset)


@pytest.mark.property
@given(
    left_count=st.integers(min_value=1, max_value=30),
    hunk_pos=st.lists(st.integers(min_value=0, max_value=30), min_size=1, max_size=6, unique=True),
    current_line=st.integers(min_value=0, max_value=30),
    direction=st.sampled_from(["next", "prev", "first", "last"]),
    wrap=st.booleans(),
)
def test_navigate_hunk_clamps_to_valid_line_range(
    left_count: int,
    hunk_pos: List[int],
    current_line: int,
    direction: str,
    wrap: bool,
) -> None:
    positions = sorted(hunk_pos)
    hunks = tuple(
        Hunk(i, "insert", LineSpan(p, p), LineSpan(p, p + 1)) for i, p in enumerate(positions)
    )
    diff = DiffResult(
        hunks=hunks,
        moved_blocks=(),
        left_line_count=left_count,
        right_line_count=left_count + len(positions),
        left_trailing_newline=True,
        right_trailing_newline=True,
    )
    res = navigate_hunk(diff, "left", min(current_line, left_count - 1), direction, wrap=wrap)
    assert 0 <= res.target_line <= left_count - 1
