"""Line interning, Histogram diff, and linear-space Myers/Hirschberg fallback."""

from typing import Dict, List, Optional, Sequence, Tuple

from core.diff_engine.cancel import CancelToken, TimeoutExceeded
from core.diff_engine.types import LineSpan

MAX_CHAIN_LENGTH = 64
HISTOGRAM_CHECK_INTERVAL = 64
MYERS_CHECK_INTERVAL = 1024

RawBlock = Tuple[int, int, int, int]


def intern_lines(left: Sequence[str], right: Sequence[str]) -> Tuple[List[int], List[int]]:
    """Map normalized lines to dense integer IDs for fast equality checks."""
    table: Dict[str, int] = {}
    left_ids: List[int] = []
    right_ids: List[int] = []
    setdefault = table.setdefault
    for line in left:
        left_ids.append(setdefault(line, len(table)))
    for line in right:
        right_ids.append(setdefault(line, len(table)))
    return left_ids, right_ids


def _merge_raw_blocks(blocks: List[RawBlock]) -> List[RawBlock]:
    """Sort and coalesce adjacent or overlapping changed blocks."""
    if not blocks:
        return []
    blocks.sort(key=lambda b: (b[0], b[2]))
    merged: List[RawBlock] = [blocks[0]]
    for a0, a1, b0, b1 in blocks[1:]:
        pa0, pa1, pb0, pb1 = merged[-1]
        if a0 <= pa1 and b0 <= pb1:
            merged[-1] = (pa0, max(pa1, a1), pb0, max(pb1, b1))
        else:
            merged.append((a0, a1, b0, b1))
    return merged


def _find_middle_snake(
    seq_a: Sequence[int],
    seq_b: Sequence[int],
    a0: int,
    a1: int,
    b0: int,
    b1: int,
    cancel_token: Optional[CancelToken],
    step_counter: List[int],
) -> Tuple[int, int, int, int]:
    """Find a middle matching snake using linear-space bidirectional Myers (1986)."""
    n = a1 - a0
    m = b1 - b0
    delta = n - m
    odd = (delta & 1) != 0
    max_d = (n + m + 1) // 2
    offset = max_d + 2
    size = 2 * max_d + 5
    vf = [0] * size
    vb = [0] * size

    for d in range(max_d + 1):
        for k in range(-d, d + 1, 2):
            step_counter[0] += 1
            if cancel_token is not None and step_counter[0] % MYERS_CHECK_INTERVAL == 0:
                cancel_token.check()

            if k == -d or (k != d and vf[k - 1 + offset] < vf[k + 1 + offset]):
                x = vf[k + 1 + offset]
            else:
                x = vf[k - 1 + offset] + 1
            y = x - k
            x0, y0 = x, y
            while x < n and y < m and seq_a[a0 + x] == seq_b[b0 + y]:
                x += 1
                y += 1
            vf[k + offset] = x

            if odd and 0 <= x <= n and 0 <= y <= m:
                c = delta - k
                if -(d - 1) <= c <= d - 1 and x + vb[c + offset] >= n:
                    u_rev = vb[c + offset]
                    x_rev = n - u_rev
                    if x_rev <= x and (x0 <= x_rev or x > x0 or x_rev <= x0):
                        return (a0 + x0, b0 + y0, a0 + x, b0 + y)

        for c in range(-d, d + 1, 2):
            step_counter[0] += 1
            if cancel_token is not None and step_counter[0] % MYERS_CHECK_INTERVAL == 0:
                cancel_token.check()

            if c == -d or (c != d and vb[c - 1 + offset] < vb[c + 1 + offset]):
                u = vb[c + 1 + offset]
            else:
                u = vb[c - 1 + offset] + 1
            v = u - c
            u0, v0 = u, v
            while u < n and v < m and seq_a[a0 + n - 1 - u] == seq_b[b0 + m - 1 - v]:
                u += 1
                v += 1
            vb[c + offset] = u

            if not odd and 0 <= u <= n and 0 <= v <= m:
                k = delta - c
                if -d <= k <= d and vf[k + offset] + u >= n:
                    return (a0 + n - u, b0 + m - v, a0 + n - u0, b0 + m - v0)

    return (a0, b0, a0, b0)


def _myers_hirschberg(
    seq_a: Sequence[int],
    seq_b: Sequence[int],
    a0: int,
    a1: int,
    b0: int,
    b1: int,
    out_blocks: List[RawBlock],
    cancel_token: Optional[CancelToken],
    step_counter: List[int],
) -> bool:
    """Iterative linear-space Myers/Hirschberg alignment over [a0, a1) x [b0, b1)."""
    stack: List[Tuple[int, int, int, int]] = [(a0, a1, b0, b1)]
    hit_timeout = False

    while stack:
        lo_a, hi_a, lo_b, hi_b = stack.pop()
        while lo_a < hi_a and lo_b < hi_b and seq_a[lo_a] == seq_b[lo_b]:
            lo_a += 1
            lo_b += 1
        while lo_a < hi_a and lo_b < hi_b and seq_a[hi_a - 1] == seq_b[hi_b - 1]:
            hi_a -= 1
            hi_b -= 1

        if lo_a == hi_a and lo_b == hi_b:
            continue
        if lo_a == hi_a or lo_b == hi_b:
            out_blocks.append((lo_a, hi_a, lo_b, hi_b))
            continue

        if hit_timeout:
            out_blocks.append((lo_a, hi_a, lo_b, hi_b))
            continue

        try:
            sa, sb, ea, eb = _find_middle_snake(
                seq_a, seq_b, lo_a, hi_a, lo_b, hi_b, cancel_token, step_counter
            )
        except TimeoutExceeded:
            hit_timeout = True
            out_blocks.append((lo_a, hi_a, lo_b, hi_b))
            continue

        # Guard against degenerate non-shrinking split.
        if (sa == lo_a and sb == lo_b and ea == lo_a and eb == lo_b) or (
            sa == hi_a and sb == hi_b and ea == hi_a and eb == hi_b
        ):
            out_blocks.append((lo_a, hi_a, lo_b, hi_b))
            continue

        if ea < hi_a or eb < hi_b:
            stack.append((ea, hi_a, eb, hi_b))
        if sa > lo_a or sb > lo_b:
            stack.append((lo_a, sa, lo_b, sb))

    return hit_timeout


def myers_diff_ids(
    seq_a: Sequence[int],
    seq_b: Sequence[int],
    cancel_token: Optional[CancelToken] = None,
) -> List[RawBlock]:
    """Compute exact shortest-edit-script changed blocks over integer sequences."""
    blocks: List[RawBlock] = []
    step_counter = [0]
    _myers_hirschberg(
        seq_a, seq_b, 0, len(seq_a), 0, len(seq_b), blocks, cancel_token, step_counter
    )
    return _merge_raw_blocks(blocks)


def _find_histogram_anchor(
    seq_a: Sequence[int],
    seq_b: Sequence[int],
    a0: int,
    a1: int,
    b0: int,
    b1: int,
) -> Optional[Tuple[int, int, int]]:
    """Find longest common region containing a lowest-frequency element in A[a0:a1]."""
    positions: Dict[int, List[int]] = {}
    overflow: Dict[int, bool] = {}

    for a_idx in range(a0, a1):
        val = seq_a[a_idx]
        if val in overflow:
            continue
        lst = positions.get(val)
        if lst is None:
            positions[val] = [a_idx]
        elif len(lst) >= MAX_CHAIN_LENGTH:
            overflow[val] = True
            del positions[val]
        else:
            lst.append(a_idx)

    if not positions:
        return None

    best_cnt = MAX_CHAIN_LENGTH + 1
    best_len = 0
    best_a = -1
    best_b = -1

    b_idx = b0
    while b_idx < b1:
        val = seq_b[b_idx]
        occ = positions.get(val)
        if occ is None:
            b_idx += 1
            continue

        occ_len = len(occ)
        if occ_len > best_cnt:
            b_idx += 1
            continue

        b_next = b_idx + 1
        for a_pos in occ:
            la = a_pos
            lb = b_idx
            while la > a0 and lb > b0 and seq_a[la - 1] == seq_b[lb - 1]:
                la -= 1
                lb -= 1
            ra = a_pos + 1
            rb = b_idx + 1
            local_min = occ_len
            while ra < a1 and rb < b1 and seq_a[ra] == seq_b[rb]:
                r_occ = positions.get(seq_a[ra])
                if r_occ is not None and len(r_occ) < local_min:
                    local_min = len(r_occ)
                ra += 1
                rb += 1

            match_len = ra - la
            if match_len > best_len or (match_len == best_len and local_min < best_cnt):
                best_len = match_len
                best_cnt = local_min
                best_a = la
                best_b = lb
            if rb > b_next:
                b_next = rb

        b_idx = b_next

    if best_len <= 0:
        return None
    return (best_a, best_b, best_len)


def align_lines(
    left_ids: Sequence[int],
    right_ids: Sequence[int],
    cancel_token: Optional[CancelToken] = None,
) -> Tuple[List[Tuple[LineSpan, LineSpan]], bool]:
    """Align interned line sequences using Histogram diff with Myers/Hirschberg fallback."""
    n = len(left_ids)
    m = len(right_ids)
    if n == 0 and m == 0:
        return [], False

    # O(min(N, M)) common prefix and suffix strip.
    prefix = 0
    limit = min(n, m)
    while prefix < limit and left_ids[prefix] == right_ids[prefix]:
        prefix += 1

    if prefix == n and prefix == m:
        return [], False

    suffix = 0
    while (
        suffix < n - prefix
        and suffix < m - prefix
        and left_ids[n - 1 - suffix] == right_ids[m - 1 - suffix]
    ):
        suffix += 1

    a0, a1 = prefix, n - suffix
    b0, b1 = prefix, m - suffix
    if a0 == a1 or b0 == b1:
        return [(LineSpan(a0, a1), LineSpan(b0, b1))], False

    raw_blocks: List[RawBlock] = []
    stack: List[Tuple[int, int, int, int]] = [(a0, a1, b0, b1)]
    hist_counter = 0
    myers_counter = [0]
    hit_timeout = False

    while stack:
        lo_a, hi_a, lo_b, hi_b = stack.pop()
        while lo_a < hi_a and lo_b < hi_b and left_ids[lo_a] == right_ids[lo_b]:
            lo_a += 1
            lo_b += 1
        while lo_a < hi_a and lo_b < hi_b and left_ids[hi_a - 1] == right_ids[hi_b - 1]:
            hi_a -= 1
            hi_b -= 1

        if lo_a == hi_a and lo_b == hi_b:
            continue
        if lo_a == hi_a or lo_b == hi_b:
            raw_blocks.append((lo_a, hi_a, lo_b, hi_b))
            continue

        if hit_timeout:
            raw_blocks.append((lo_a, hi_a, lo_b, hi_b))
            continue

        hist_counter += 1
        if cancel_token is not None and hist_counter % HISTOGRAM_CHECK_INTERVAL == 0:
            try:
                cancel_token.check()
            except TimeoutExceeded:
                hit_timeout = True
                raw_blocks.append((lo_a, hi_a, lo_b, hi_b))
                continue

        anchor = _find_histogram_anchor(left_ids, right_ids, lo_a, hi_a, lo_b, hi_b)
        if anchor is None:
            timed_out = _myers_hirschberg(
                left_ids,
                right_ids,
                lo_a,
                hi_a,
                lo_b,
                hi_b,
                raw_blocks,
                cancel_token,
                myers_counter,
            )
            if timed_out:
                hit_timeout = True
            continue

        anc_a, anc_b, anc_len = anchor
        right_a = anc_a + anc_len
        right_b = anc_b + anc_len
        if right_a < hi_a or right_b < hi_b:
            stack.append((right_a, hi_a, right_b, hi_b))
        if anc_a > lo_a or anc_b > lo_b:
            stack.append((lo_a, anc_a, lo_b, anc_b))

    merged = _merge_raw_blocks(raw_blocks)
    return [(LineSpan(a, b), LineSpan(c, d)) for a, b, c, d in merged], hit_timeout
