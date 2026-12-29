"""Immutable data structures shared across the diff engine and core modules."""

from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True)
class DiffOptions:
    """Configuration controlling a single diff engine computation."""

    ignore_whitespace: str = "off"
    ignore_blank_lines: bool = False
    ignore_line_endings: bool = True
    show_moves: bool = True
    max_computation_time_ms: int = 5000
    max_intraline_line_length: int = 4000
    max_intraline_tokens: int = 512
    large_file_line_threshold: int = 50000
    large_file_size_mb: int = 10
    coarse_only: bool = False
    viewport_left_line: Optional[int] = None
    viewport_right_line: Optional[int] = None


@dataclass(frozen=True)
class LineSpan:
    """Half-open 0-based line range [start, end) in raw source coordinates."""

    start: int
    end: int

    @property
    def count(self) -> int:
        """Number of lines in this span."""
        return max(0, self.end - self.start)

    @property
    def is_empty(self) -> bool:
        """Return True when the span contains zero lines."""
        return self.end <= self.start


@dataclass(frozen=True)
class IntralineSpan:
    """Half-open 0-based character offset range [start_col, end_col) inside a raw line."""

    start_col: int
    end_col: int

    @property
    def is_empty(self) -> bool:
        """Return True when the span contains zero characters."""
        return self.end_col <= self.start_col


@dataclass(frozen=True)
class PairedLine:
    """A matched pair of modified lines with intraline change spans."""

    left_line: int
    right_line: int
    left_spans: Tuple[IntralineSpan, ...] = ()
    right_spans: Tuple[IntralineSpan, ...] = ()


@dataclass(frozen=True)
class Hunk:
    """A contiguous changed region pairing raw line spans across both Panes."""

    hunk_id: int
    kind: str  # "delete" | "insert" | "modify"
    left: LineSpan
    right: LineSpan
    paired_lines: Tuple[PairedLine, ...] = ()
    move_id: Optional[int] = None
    move_role: Optional[str] = None  # "src" | "dst" | None
    is_reindented_only: bool = False
    includes_eof_newline: bool = False


@dataclass(frozen=True)
class MovedBlock:
    """A contiguous line sequence relocated from Left to Right (possibly edited)."""

    move_id: int
    src_hunk_id: int
    dst_hunk_id: int
    left: LineSpan
    right: LineSpan
    paired_lines: Tuple[PairedLine, ...] = ()
    added_count: int = 0
    deleted_count: int = 0
    is_exact: bool = False
    is_reindented_only: bool = False


@dataclass(frozen=True)
class DiffResult:
    """Complete output of one diff engine pass in raw 0-based coordinates."""

    hunks: Tuple[Hunk, ...]
    moved_blocks: Tuple[MovedBlock, ...]
    left_line_count: int
    right_line_count: int
    left_trailing_newline: bool
    right_trailing_newline: bool
    hit_timeout: bool = False
    cancelled: bool = False
    moves_skipped: bool = False
    large_file_warning: bool = False
    elapsed_ms: float = 0.0
