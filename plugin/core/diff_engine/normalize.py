"""Offset-preserving line normalization and raw coordinate projection."""

import re
from dataclasses import dataclass
from typing import List, Sequence, Tuple

from core.diff_engine.types import DiffOptions, LineSpan

_TRIM_HWS_RE = re.compile(r"^[^\S\r\n]+|[^\S\r\n]+$")
_ALL_HWS_RE = re.compile(r"[^\S\r\n]+")

_EOL_MAP = {
    "Windows": "\r\n",
    "Unix": "\n",
    "CR": "\r",
}


@dataclass(frozen=True)
class NormalizedSide:
    """Normalized comparison lines paired with their raw 0-based line map."""

    raw_lines: List[str]
    norm_lines: List[str]
    norm_to_raw: List[int]
    trailing_newline: bool
    eol_token: str


def split_lines_with_eof(text: str) -> Tuple[List[str], bool]:
    """Split text on LF only, preserving literal CR and trailing EOF newline presence."""
    if not text:
        return [], False
    trailing_newline = text.endswith("\n")
    body = text[:-1] if trailing_newline else text
    return body.split("\n"), trailing_newline


def normalize_eol_label(eol: str) -> str:
    """Map Sublime Text EOL labels or literal tokens to canonical EOL strings."""
    return _EOL_MAP.get(eol, eol)


def normalize_line(line: str, ignore_whitespace: str = "off") -> str:
    """Apply horizontal whitespace normalization without altering literal CR."""
    if ignore_whitespace == "trim":
        return _TRIM_HWS_RE.sub("", line)
    if ignore_whitespace == "all":
        return _ALL_HWS_RE.sub("", line)
    return line


def normalize_side(
    raw_lines: Sequence[str],
    trailing_newline: bool,
    options: DiffOptions,
    eol: str = "\n",
) -> NormalizedSide:
    """Build normalized lines and norm_to_raw index map for one Comparison Source."""
    raw_list = list(raw_lines)
    eol_token = normalize_eol_label(eol)
    append_eol = not options.ignore_line_endings
    ignore_blank = options.ignore_blank_lines
    ws_mode = options.ignore_whitespace

    norm_lines: List[str] = []
    norm_to_raw: List[int] = []

    for raw_idx, line in enumerate(raw_list):
        if ignore_blank and line.strip() == "":
            continue
        norm = normalize_line(line, ws_mode)
        if append_eol:
            norm = norm + eol_token
        norm_lines.append(norm)
        norm_to_raw.append(raw_idx)

    return NormalizedSide(
        raw_lines=raw_list,
        norm_lines=norm_lines,
        norm_to_raw=norm_to_raw,
        trailing_newline=trailing_newline,
        eol_token=eol_token,
    )


def _project_span(
    span: LineSpan,
    norm_to_raw: Sequence[int],
    raw_count: int,
) -> LineSpan:
    """Map a normalized LineSpan back to raw 0-based coordinates."""
    if span.is_empty:
        if span.start < len(norm_to_raw):
            anchor = norm_to_raw[span.start]
        elif norm_to_raw:
            anchor = norm_to_raw[-1] + 1
        else:
            anchor = 0
        return LineSpan(anchor, anchor)
    raw_start = norm_to_raw[span.start]
    raw_end = norm_to_raw[span.end - 1] + 1
    if raw_end > raw_count:
        raw_end = raw_count
    return LineSpan(raw_start, raw_end)


def project_edit_ranges_to_raw(
    norm_blocks: Sequence[Tuple[LineSpan, LineSpan]],
    norm_to_raw_left: Sequence[int],
    norm_to_raw_right: Sequence[int],
    raw_left_count: int,
    raw_right_count: int,
) -> List[Tuple[LineSpan, LineSpan]]:
    """Project normalized changed blocks back into raw 0-based LineSpans."""
    if len(norm_to_raw_left) == raw_left_count and len(norm_to_raw_right) == raw_right_count:
        return list(norm_blocks)

    projected: List[Tuple[LineSpan, LineSpan]] = []
    for l_span, r_span in norm_blocks:
        raw_l = _project_span(l_span, norm_to_raw_left, raw_left_count)
        raw_r = _project_span(r_span, norm_to_raw_right, raw_right_count)
        projected.append((raw_l, raw_r))
    return projected
