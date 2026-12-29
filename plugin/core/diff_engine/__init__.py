"""Pure-Python 3.8 diff engine package for Sublime Diff Editor."""

from core.diff_engine.cancel import CancelledError, CancelToken, TimeoutExceeded
from core.diff_engine.pipeline import compute_diff
from core.diff_engine.types import (
    DiffOptions,
    DiffResult,
    Hunk,
    IntralineSpan,
    LineSpan,
    MovedBlock,
    PairedLine,
)

__all__ = [
    "CancelToken",
    "CancelledError",
    "DiffOptions",
    "DiffResult",
    "Hunk",
    "IntralineSpan",
    "LineSpan",
    "MovedBlock",
    "PairedLine",
    "TimeoutExceeded",
    "compute_diff",
]
