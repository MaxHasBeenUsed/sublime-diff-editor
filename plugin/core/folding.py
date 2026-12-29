"""Pure-Python 3.8 Unchanged Fold planning, incremental reveal, and reconciliation."""

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from core.diff_engine.types import DiffResult, LineSpan

FoldKey = Tuple[int, int, int, int]
FoldRange = Tuple[int, int]


@dataclass(frozen=True)
class UnchangedFold:
    """Symmetric paired Unchanged Fold using 0-based inclusive line bounds."""

    fold_id: str
    left_start: int
    left_end: int
    right_start: int
    right_end: int
    kind: str  # "leading" | "interior" | "trailing"
    collapsed: bool = True
    top_revealed: int = 0
    bottom_revealed: int = 0

    @property
    def key(self) -> FoldKey:
        """Original unrevealed bounds used for sticky unfolds and reveal overrides."""
        return (
            self.left_start - self.top_revealed,
            self.left_end + self.bottom_revealed,
            self.right_start - self.top_revealed,
            self.right_end + self.bottom_revealed,
        )

    @property
    def left_count(self) -> int:
        """Number of currently folded lines on the Left Pane."""
        return max(0, self.left_end - self.left_start + 1)

    @property
    def right_count(self) -> int:
        """Number of currently folded lines on the Right Pane."""
        return max(0, self.right_end - self.right_start + 1)


def _merge_change_regions(diff: DiffResult) -> List[Tuple[LineSpan, LineSpan]]:
    """Sort and merge paired Hunk spans into non-overlapping change regions."""
    ordered = sorted(
        ((h.left, h.right) for h in diff.hunks),
        key=lambda pair: (pair[0].start, pair[1].start, pair[0].end, pair[1].end),
    )
    if not ordered:
        return []

    merged: List[Tuple[LineSpan, LineSpan]] = [ordered[0]]
    for left_span, right_span in ordered[1:]:
        prev_l, prev_r = merged[-1]
        if left_span.start <= prev_l.end or right_span.start <= prev_r.end:
            merged[-1] = (
                LineSpan(prev_l.start, max(prev_l.end, left_span.end)),
                LineSpan(prev_r.start, max(prev_r.end, right_span.end)),
            )
        else:
            merged.append((left_span, right_span))
    return merged


def _overlaps_inclusive_half_open(inc_start: int, inc_end: int, span: LineSpan) -> bool:
    """Return True if inclusive [inc_start, inc_end] intersects half-open [span.start, span.end)."""
    if span.is_empty:
        return False
    return inc_start < span.end and inc_end >= span.start


def plan_unchanged_folds(
    diff: DiffResult,
    context_lines: int = 3,
    min_hidden_lines: int = 3,
    collapse_enabled: bool = True,
    sticky_unfolded_keys: Optional[Set[FoldKey]] = None,
    reveal_overrides: Optional[Dict[FoldKey, Tuple[int, int]]] = None,
) -> Tuple[UnchangedFold, ...]:
    """Plan active collapsed Unchanged Folds for a DiffResult.

    Sticky-unfolded stretches and folds shrunk below ``min_hidden_lines`` by
    ``reveal_overrides`` are omitted from the returned tuple.
    """
    if not collapse_enabled:
        return ()
    if not diff.hunks:
        return ()

    ctx = max(0, context_lines)
    min_h = max(1, min_hidden_lines)
    merged = _merge_change_regions(diff)

    hunk_ids = {h.hunk_id for h in diff.hunks}
    uncovered_left = [mb.left for mb in diff.moved_blocks if mb.src_hunk_id not in hunk_ids]
    uncovered_right = [mb.right for mb in diff.moved_blocks if mb.dst_hunk_id not in hunk_ids]

    stretches: List[Tuple[int, int, int, int, str]] = []
    # Leading stretch before first change region
    first_l, first_r = merged[0]
    stretches.append((0, first_l.start, 0, first_r.start, "leading"))

    # Interior stretches between consecutive change regions
    for idx in range(len(merged) - 1):
        prev_l, prev_r = merged[idx]
        next_l, next_r = merged[idx + 1]
        stretches.append((prev_l.end, next_l.start, prev_r.end, next_r.start, "interior"))

    # Trailing stretch after last change region
    last_l, last_r = merged[-1]
    stretches.append(
        (last_l.end, diff.left_line_count, last_r.end, diff.right_line_count, "trailing")
    )

    folds: List[UnchangedFold] = []
    for raw_l_start, raw_l_end, raw_r_start, raw_r_end, kind in stretches:
        if raw_l_end <= raw_l_start or raw_r_end <= raw_r_start:
            continue

        top_ctx = 0 if kind == "leading" else ctx
        bottom_ctx = 0 if kind == "trailing" else ctx

        left_start = raw_l_start + top_ctx
        left_end = raw_l_end - bottom_ctx - 1
        right_start = raw_r_start + top_ctx
        right_end = raw_r_end - bottom_ctx - 1

        left_hidden = left_end - left_start + 1
        right_hidden = right_end - right_start + 1
        if min(left_hidden, right_hidden) < min_h:
            continue

        if any(_overlaps_inclusive_half_open(left_start, left_end, sp) for sp in uncovered_left):
            continue
        if any(_overlaps_inclusive_half_open(right_start, right_end, sp) for sp in uncovered_right):
            continue

        orig_key: FoldKey = (left_start, left_end, right_start, right_end)
        if sticky_unfolded_keys is not None and orig_key in sticky_unfolded_keys:
            continue

        top_rev = 0
        bot_rev = 0
        if reveal_overrides is not None and orig_key in reveal_overrides:
            raw_top, raw_bot = reveal_overrides[orig_key]
            top_rev = max(0, raw_top)
            bot_rev = max(0, raw_bot)
            left_start += top_rev
            right_start += top_rev
            left_end -= bot_rev
            right_end -= bot_rev
            if min(left_end - left_start + 1, right_end - right_start + 1) < min_h:
                continue

        fold_id = f"fold:{orig_key[0]}:{orig_key[1]}:{orig_key[2]}:{orig_key[3]}"
        folds.append(
            UnchangedFold(
                fold_id=fold_id,
                left_start=left_start,
                left_end=left_end,
                right_start=right_start,
                right_end=right_end,
                kind=kind,
                collapsed=True,
                top_revealed=top_rev,
                bottom_revealed=bot_rev,
            )
        )

    return tuple(folds)


def apply_incremental_reveal(
    fold: UnchangedFold,
    direction: str,
    step: int = 20,
    min_hidden_lines: int = 3,
) -> Optional[UnchangedFold]:
    """Reveal lines from an Unchanged Fold or return None to fully expand it."""
    if direction == "expand":
        return None
    if direction not in ("above", "below"):
        raise ValueError(f"Unknown reveal direction: {direction!r}")

    step_val = max(0, step)
    if step_val == 0:
        return fold

    if direction == "above":
        new_left_start = fold.left_start + step_val
        new_right_start = fold.right_start + step_val
        new_left_end = fold.left_end
        new_right_end = fold.right_end
        new_top_rev = fold.top_revealed + step_val
        new_bot_rev = fold.bottom_revealed
    else:
        new_left_start = fold.left_start
        new_right_start = fold.right_start
        new_left_end = fold.left_end - step_val
        new_right_end = fold.right_end - step_val
        new_top_rev = fold.top_revealed
        new_bot_rev = fold.bottom_revealed + step_val

    min_h = max(1, min_hidden_lines)
    rem_left = new_left_end - new_left_start + 1
    rem_right = new_right_end - new_right_start + 1
    if rem_left < min_h or rem_right < min_h:
        return None

    return UnchangedFold(
        fold_id=fold.fold_id,
        left_start=new_left_start,
        left_end=new_left_end,
        right_start=new_right_start,
        right_end=new_right_end,
        kind=fold.kind,
        collapsed=fold.collapsed,
        top_revealed=new_top_rev,
        bottom_revealed=new_bot_rev,
    )


def format_fold_label(
    fold: UnchangedFold,
    side: str = "left",
    expand_step: int = 20,
) -> str:
    """Format the 1-based right-edge annotation label for a collapsed Unchanged Fold."""
    if side == "left":
        start_1 = fold.left_start + 1
        end_1 = fold.left_end + 1
    elif side == "right":
        start_1 = fold.right_start + 1
        end_1 = fold.right_end + 1
    else:
        raise ValueError(f"Unknown side: {side!r}")

    left_count = fold.left_count
    right_count = fold.right_count
    if left_count == right_count:
        noun = "line" if left_count == 1 else "lines"
        count_text = f"{left_count} unchanged {noun}"
    else:
        count_text = f"{left_count}/{right_count} unchanged lines"

    parts = [f"L{start_1}–L{end_1} ({count_text}) [Expand]"]
    if fold.kind == "leading":
        parts.append(f"[↓ +{expand_step}]")
    elif fold.kind == "trailing":
        parts.append(f"[↑ +{expand_step}]")
    else:
        parts.append(f"[↑ +{expand_step}]")
        parts.append(f"[↓ +{expand_step}]")
    return " ".join(parts)


def reconcile_user_and_plugin_folds(
    current_folded: Sequence[FoldRange],
    prev_plugin_folds: Sequence[FoldRange],
    desired_plugin_folds: Sequence[FoldRange],
) -> Tuple[List[FoldRange], List[FoldRange]]:
    """Compute (to_unfold, to_fold) while preserving pre-existing user code folds."""
    current_set = set(current_folded)
    desired_set = set(desired_plugin_folds)

    to_unfold: List[FoldRange] = []
    seen_unfold: Set[FoldRange] = set()
    for rng in prev_plugin_folds:
        if rng in current_set and rng not in desired_set and rng not in seen_unfold:
            to_unfold.append(rng)
            seen_unfold.add(rng)

    to_fold: List[FoldRange] = []
    seen_fold: Set[FoldRange] = set()
    for rng in desired_plugin_folds:
        if rng not in current_set and rng not in seen_fold:
            to_fold.append(rng)
            seen_fold.add(rng)

    return (to_unfold, to_fold)
