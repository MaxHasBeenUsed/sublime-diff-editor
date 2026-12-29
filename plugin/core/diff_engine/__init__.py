"""Pure-Python 3.8 diff engine package for Sublime Diff Editor."""

from .cancel import CancelledError, CancelToken, TimeoutExceeded
from .pipeline import compute_diff
from .types import (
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
