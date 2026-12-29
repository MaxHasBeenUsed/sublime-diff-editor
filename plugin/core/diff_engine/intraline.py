"""Subword-aware intraline tokenization, monotonic Dice line pairing, and token Myers."""

import re
from collections import Counter
from typing import Counter as CounterType
from typing import Dict, List, Optional, Sequence, Tuple

from core.diff_engine.cancel import CancelToken, TimeoutExceeded
from core.diff_engine.line_diff import myers_diff_ids
from core.diff_engine.types import DiffOptions, Hunk, IntralineSpan, PairedLine

DICE_THRESHOLD = 0.40
DP_AREA_LIMIT = 400
WINDOW_SIZE = 3
SHORT_BRIDGE_MAX_CHARS = 2

Token = Tuple[str, int, int, str]  # (text, start_col, end_col, kind)

_HWS_RE = re.compile(r"[^\S\r\n]+")
_SUBWORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+|_")
_WORD_RUN_RE = re.compile(r"[A-Za-z0-9_]+")
_UNI_WORD_RE = re.compile(r"\w+")


def tokenize_line(line: str) -> List[Token]:
    """Split a line into subword, horizontal whitespace, and punctuation tokens with offsets."""
    tokens: List[Token] = []
    pos = 0
    length = len(line)

    while pos < length:
        m = _HWS_RE.match(line, pos)
        if m is not None:
            end = m.end()
            tokens.append((line[pos:end], pos, end, "ws"))
            pos = end
            continue

        m = _WORD_RUN_RE.match(line, pos)
        if m is not None:
            run_end = m.end()
            sub_pos = pos
            while sub_pos < run_end:
                sm = _SUBWORD_RE.match(line, sub_pos)
                if sm is not None and sm.end() <= run_end:
                    s_end = sm.end()
                    text = line[sub_pos:s_end]
                    kind = "punct" if text == "_" else "word"
                    tokens.append((text, sub_pos, s_end, kind))
                    sub_pos = s_end
                else:
                    tokens.append((line[sub_pos : sub_pos + 1], sub_pos, sub_pos + 1, "punct"))
                    sub_pos += 1
            pos = run_end
            continue

        m = _UNI_WORD_RE.match(line, pos)
        if m is not None:
            end = m.end()
            tokens.append((line[pos:end], pos, end, "word"))
            pos = end
            continue

        tokens.append((line[pos : pos + 1], pos, pos + 1, "punct"))
        pos += 1

    return tokens


def _line_token_counts(line: str) -> Tuple[CounterType[str], int]:
    """Compute multiset of non-whitespace subword/punctuation tokens for Dice similarity."""
    counts: CounterType[str] = Counter()
    total = 0
    for text, _, _, kind in tokenize_line(line):
        if kind != "ws":
            counts[text] += 1
            total += 1
    return counts, total


def _dice_similarity(
    left_counts: CounterType[str],
    left_total: int,
    right_counts: CounterType[str],
    right_total: int,
) -> float:
    """Return Sørensen–Dice similarity in [0.0, 1.0]."""
    denom = left_total + right_total
    if denom == 0:
        return 0.0
    common = 0
    if len(left_counts) <= len(right_counts):
        for tok, cnt in left_counts.items():
            other = right_counts.get(tok)
            if other:
                common += cnt if cnt < other else other
    else:
        for tok, cnt in right_counts.items():
            other = left_counts.get(tok)
            if other:
                common += cnt if cnt < other else other
    return (2.0 * common) / denom


def pair_modified_lines(
    left_lines: Sequence[str],
    right_lines: Sequence[str],
    threshold: float = DICE_THRESHOLD,
) -> List[Tuple[int, int]]:
    """Monotonically pair similar deleted and inserted lines using token-multiset Dice."""
    m = len(left_lines)
    n = len(right_lines)
    if m == 0 or n == 0:
        return []

    left_feats = [_line_token_counts(line) for line in left_lines]
    right_feats = [_line_token_counts(line) for line in right_lines]

    if m * n <= DP_AREA_LIMIT:
        dp: List[List[float]] = [[0.0] * (n + 1) for _ in range(m + 1)]
        choice: List[List[int]] = [[0] * (n + 1) for _ in range(m + 1)]  # 1=skipL, 2=skipR, 3=pair

        for i in range(1, m + 1):
            lc, lt = left_feats[i - 1]
            row = dp[i]
            prev_row = dp[i - 1]
            crow = choice[i]
            for j in range(1, n + 1):
                best = prev_row[j]
                pick = 1
                if row[j - 1] > best:
                    best = row[j - 1]
                    pick = 2
                rc, rt = right_feats[j - 1]
                sim = _dice_similarity(lc, lt, rc, rt)
                if sim >= threshold:
                    score = prev_row[j - 1] + (sim - threshold) + 1e-6
                    if score > best:
                        best = score
                        pick = 3
                row[j] = best
                crow[j] = pick

        pairs: List[Tuple[int, int]] = []
        i, j = m, n
        while i > 0 and j > 0:
            pick = choice[i][j]
            if pick == 3:
                pairs.append((i - 1, j - 1))
                i -= 1
                j -= 1
            elif pick == 1:
                i -= 1
            else:
                j -= 1
        pairs.reverse()
        return pairs

    # Large hunk: windowed linear scan (W = 3).
    pairs = []
    i = 0
    j = 0
    while i < m and j < n:
        lc, lt = left_feats[i]
        rc, rt = right_feats[j]
        direct = _dice_similarity(lc, lt, rc, rt)
        if direct >= threshold:
            pairs.append((i, j))
            i += 1
            j += 1
            continue

        best_sim = threshold
        best_pair: Optional[Tuple[int, int]] = None
        for di in range(WINDOW_SIZE + 1):
            ni = i + di
            if ni >= m:
                break
            nlc, nlt = left_feats[ni]
            for dj in range(WINDOW_SIZE + 1):
                if di == 0 and dj == 0:
                    continue
                nj = j + dj
                if nj >= n:
                    break
                nrc, nrt = right_feats[nj]
                sim = _dice_similarity(nlc, nlt, nrc, nrt)
                if sim >= best_sim:
                    best_sim = sim
                    best_pair = (ni, nj)

        if best_pair is not None:
            pi, pj = best_pair
            pairs.append((pi, pj))
            i = pi + 1
            j = pj + 1
        else:
            i += 1
            j += 1

    return pairs


def _filter_ws_tokens(tokens: List[Token], ignore_whitespace: str) -> List[Token]:
    """Drop ignored whitespace tokens while preserving exact raw character offsets."""
    if ignore_whitespace == "all":
        return [tok for tok in tokens if tok[3] != "ws"]
    if ignore_whitespace == "trim":
        start = 0
        end = len(tokens)
        while start < end and tokens[start][3] == "ws":
            start += 1
        while end > start and tokens[end - 1][3] == "ws":
            end -= 1
        return tokens[start:end]
    return tokens


def _intern_tokens(
    left_tokens: Sequence[Token],
    right_tokens: Sequence[Token],
) -> Tuple[List[int], List[int]]:
    """Map token texts to dense integer IDs for Myers diff."""
    table: Dict[str, int] = {}
    setdefault = table.setdefault
    l_ids = [setdefault(tok[0], len(table)) for tok in left_tokens]
    r_ids = [setdefault(tok[0], len(table)) for tok in right_tokens]
    return l_ids, r_ids


def _bridge_short_token_matches(
    blocks: Sequence[Tuple[int, int, int, int]],
    left_tokens: Sequence[Token],
    right_tokens: Sequence[Token],
) -> List[Tuple[int, int, int, int]]:
    """Bridge 1-2 char unchanged ws/punct runs sandwiched between adjacent edits."""
    if len(blocks) < 2:
        return list(blocks)

    merged: List[Tuple[int, int, int, int]] = [blocks[0]]
    for a0, a1, b0, b1 in blocks[1:]:
        pa0, pa1, pb0, pb1 = merged[-1]
        l_gap = left_tokens[pa1:a0]
        r_gap = right_tokens[pb1:b0]
        if (
            l_gap
            and r_gap
            and all(tok[3] in ("ws", "punct") for tok in l_gap)
            and all(tok[3] in ("ws", "punct") for tok in r_gap)
            and sum(len(tok[0]) for tok in l_gap) <= SHORT_BRIDGE_MAX_CHARS
            and sum(len(tok[0]) for tok in r_gap) <= SHORT_BRIDGE_MAX_CHARS
        ):
            merged[-1] = (pa0, a1, pb0, b1)
        else:
            merged.append((a0, a1, b0, b1))
    return merged


def _tokens_to_spans(tokens: Sequence[Token], start: int, end: int) -> Optional[IntralineSpan]:
    """Convert a non-empty token index slice into a raw character IntralineSpan."""
    if end <= start:
        return None
    s_col = tokens[start][1]
    e_col = tokens[end - 1][2]
    if e_col <= s_col:
        return None
    return IntralineSpan(s_col, e_col)


def _coalesce_spans(spans: List[IntralineSpan]) -> Tuple[IntralineSpan, ...]:
    """Sort and merge adjacent/overlapping IntralineSpans."""
    if not spans:
        return ()
    out: List[IntralineSpan] = [spans[0]]
    for sp in spans[1:]:
        prev = out[-1]
        if sp.start_col <= prev.end_col:
            out[-1] = IntralineSpan(prev.start_col, max(prev.end_col, sp.end_col))
        else:
            out.append(sp)
    return tuple(out)


def diff_line_pair(
    left_line: str,
    right_line: str,
    options: DiffOptions,
    cancel_token: Optional[CancelToken] = None,
) -> Optional[Tuple[Tuple[IntralineSpan, ...], Tuple[IntralineSpan, ...]]]:
    """Compute intraline spans for a single paired line, or None when skipped by limits."""
    max_len = options.max_intraline_line_length
    max_tokens = options.max_intraline_tokens
    if max_len <= 0 or max_tokens <= 0:
        return None
    if len(left_line) > max_len or len(right_line) > max_len:
        return None

    left_tokens = _filter_ws_tokens(tokenize_line(left_line), options.ignore_whitespace)
    right_tokens = _filter_ws_tokens(tokenize_line(right_line), options.ignore_whitespace)
    if len(left_tokens) > max_tokens or len(right_tokens) > max_tokens:
        return None

    l_ids, r_ids = _intern_tokens(left_tokens, right_tokens)
    blocks = myers_diff_ids(l_ids, r_ids, cancel_token=cancel_token)
    if not blocks:
        return (), ()

    blocks = _bridge_short_token_matches(blocks, left_tokens, right_tokens)

    left_spans: List[IntralineSpan] = []
    right_spans: List[IntralineSpan] = []
    for a0, a1, b0, b1 in blocks:
        ls = _tokens_to_spans(left_tokens, a0, a1)
        rs = _tokens_to_spans(right_tokens, b0, b1)
        if ls is not None:
            left_spans.append(ls)
        if rs is not None:
            right_spans.append(rs)

    return _coalesce_spans(left_spans), _coalesce_spans(right_spans)


def compute_paired_lines(
    left_raw_lines: Sequence[str],
    right_raw_lines: Sequence[str],
    left_start: int,
    left_end: int,
    right_start: int,
    right_end: int,
    options: DiffOptions,
    cancel_token: Optional[CancelToken] = None,
) -> Tuple[PairedLine, ...]:
    """Pair modified lines inside [left_start, left_end) x [right_start, right_end)."""
    l_slice = left_raw_lines[left_start:left_end]
    r_slice = right_raw_lines[right_start:right_end]
    pairs = pair_modified_lines(l_slice, r_slice)
    if not pairs:
        return ()

    paired: List[PairedLine] = []
    for l_off, r_off in pairs:
        if cancel_token is not None:
            cancel_token.check()
        l_idx = left_start + l_off
        r_idx = right_start + r_off
        span_res = diff_line_pair(
            left_raw_lines[l_idx],
            right_raw_lines[r_idx],
            options,
            cancel_token=cancel_token,
        )
        if span_res is None:
            paired.append(PairedLine(left_line=l_idx, right_line=r_idx))
        else:
            l_spans, r_spans = span_res
            paired.append(
                PairedLine(
                    left_line=l_idx,
                    right_line=r_idx,
                    left_spans=l_spans,
                    right_spans=r_spans,
                )
            )
    return tuple(paired)


def _hunk_viewport_distance(
    hunk: Hunk,
    viewport_left: Optional[int],
    viewport_right: Optional[int],
) -> int:
    """Compute minimum distance from a hunk to the active visible viewport lines."""
    distances: List[int] = []
    if viewport_left is not None:
        if hunk.left.start <= viewport_left < max(hunk.left.end, hunk.left.start + 1):
            distances.append(0)
        else:
            distances.append(
                min(abs(viewport_left - hunk.left.start), abs(viewport_left - hunk.left.end))
            )
    if viewport_right is not None:
        if hunk.right.start <= viewport_right < max(hunk.right.end, hunk.right.start + 1):
            distances.append(0)
        else:
            distances.append(
                min(abs(viewport_right - hunk.right.start), abs(viewport_right - hunk.right.end))
            )
    return min(distances) if distances else hunk.hunk_id


def refine_hunks_intraline(
    hunks: Sequence[Hunk],
    left_raw_lines: Sequence[str],
    right_raw_lines: Sequence[str],
    options: DiffOptions,
    cancel_token: Optional[CancelToken] = None,
) -> Tuple[List[Hunk], bool]:
    """Refine modified hunks with intraline changes, prioritized by viewport proximity."""
    result: List[Hunk] = list(hunks)
    modified_indices = [
        idx for idx, h in enumerate(result) if not h.left.is_empty and not h.right.is_empty
    ]
    if not modified_indices:
        return result, False

    if options.viewport_left_line is not None or options.viewport_right_line is not None:
        modified_indices.sort(
            key=lambda idx: (
                _hunk_viewport_distance(
                    result[idx], options.viewport_left_line, options.viewport_right_line
                ),
                idx,
            )
        )

    hit_timeout = False
    for idx in modified_indices:
        if cancel_token is not None:
            try:
                cancel_token.check()
            except TimeoutExceeded:
                hit_timeout = True
                break
        h = result[idx]
        try:
            paired = compute_paired_lines(
                left_raw_lines,
                right_raw_lines,
                h.left.start,
                h.left.end,
                h.right.start,
                h.right.end,
                options,
                cancel_token=cancel_token,
            )
        except TimeoutExceeded:
            hit_timeout = True
            break
        result[idx] = Hunk(
            hunk_id=h.hunk_id,
            kind=h.kind,
            left=h.left,
            right=h.right,
            paired_lines=paired,
            move_id=h.move_id,
            move_role=h.move_role,
            is_reindented_only=h.is_reindented_only,
            includes_eof_newline=h.includes_eof_newline,
        )

    return result, hit_timeout
