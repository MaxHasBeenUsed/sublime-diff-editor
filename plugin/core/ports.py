"""Pure-Python 3.8 hexagonal port protocols decoupling core logic from ST4."""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from core.diff_engine.cancel import CancelToken
from core.diff_engine.types import DiffResult


@dataclass(frozen=True)
class BufferSnapshot:
    """Immutable snapshot of one Pane's buffer captured on the UI thread."""

    view_id: int
    buffer_id: int
    change_count: int
    text: str
    line_endings: str = "Unix"
    encoding: str = "UTF-8"
    is_read_only: bool = False
    file_name: Optional[str] = None
    size_bytes: int = 0


@dataclass(frozen=True)
class CommitPlan:
    """Atomic render payload passed to RendererPort during UI-thread commit."""

    diff: DiffResult
    left_snapshot: BufferSnapshot
    right_snapshot: BufferSnapshot
    active_hunk_id: Optional[int]
    left_status: str
    right_status: str
    collapse_unchanged: bool
    show_moves: bool
    gaps_paused: bool
    alignment_gaps: Tuple[Any, ...] = ()
    folds: Tuple[Any, ...] = ()
    extra_metadata: Dict[str, Any] = field(default_factory=dict)


class TimerHandle(Protocol):
    """Handle representing a scheduled timer that can be cancelled."""

    def cancel(self) -> None: ...


class TimerPort(Protocol):
    """UI-thread timer scheduling seam."""

    def schedule(self, delay_ms: int, callback: Callable[[], None]) -> TimerHandle: ...


class WorkerPort(Protocol):
    """Background worker pool seam with latest-wins slot semantics."""

    def submit(
        self,
        session_id: str,
        generation: int,
        cancel_token: CancelToken,
        job: Callable[[CancelToken], DiffResult],
        on_complete: Callable[[int, DiffResult], None],
    ) -> None: ...

    def cancel_session(self, session_id: str) -> None: ...


class ViewPort(Protocol):
    """Minimal read/write abstraction over a Sublime Text View."""

    def view_id(self) -> int: ...

    def buffer_id(self) -> int: ...

    def change_count(self) -> int: ...

    def text(self) -> str: ...

    def line_endings(self) -> str: ...

    def encoding(self) -> str: ...

    def is_read_only(self) -> bool: ...

    def is_loading(self) -> bool: ...

    def is_valid(self) -> bool: ...

    def is_dirty(self) -> bool: ...

    def is_scratch(self) -> bool: ...

    def file_name(self) -> Optional[str]: ...

    def size_bytes(self) -> int: ...

    def get_setting(self, key: str, default: Any = None) -> Any: ...

    def set_setting(self, key: str, value: Any) -> None: ...

    def erase_setting(self, key: str) -> None: ...

    def viewport_position(self) -> Tuple[float, float]: ...

    def set_viewport_position(self, xy: Tuple[float, float], animate: bool = False) -> None: ...

    def text_to_layout(self, line: int) -> Tuple[float, float]: ...

    def layout_extent(self) -> Tuple[float, float]: ...

    def viewport_extent(self) -> Tuple[float, float]: ...

    def line_height(self) -> float: ...

    def caret_line(self) -> int: ...

    def snapshot(self) -> BufferSnapshot: ...

    def set_status(self, key: str, value: str) -> None: ...

    def erase_status(self, key: str) -> None: ...

    def folded_line_ranges(self) -> List[Tuple[int, int]]: ...

    def fold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None: ...

    def unfold_line_ranges(self, ranges: Sequence[Tuple[int, int]]) -> None: ...


class WindowPort(Protocol):
    """Minimal abstraction over a dedicated 2-column Diff Session window."""

    def window_id(self) -> int: ...

    def is_valid(self) -> bool: ...

    def folders(self) -> List[str]: ...

    def active_view_in_group(self, group: int) -> Optional[ViewPort]: ...

    def set_layout(self, layout: Dict[str, Any]) -> None: ...

    def set_view_index(self, view: ViewPort, group: int, index: int) -> None: ...

    def close(self) -> None: ...


class RendererPort(Protocol):
    """UI-thread rendering seam executed inside the 8-step atomic commit."""

    def apply_regions_and_annotations(self, plan: CommitPlan) -> None: ...

    def reconcile_folds(self, plan: CommitPlan) -> None: ...

    def update_alignment_gaps(self, plan: CommitPlan) -> None: ...

    def rebuild_anchor_map(self, plan: CommitPlan) -> None: ...

    def sync_viewport_and_peer(
        self,
        focused_side: Optional[str],
        anchor_line: Optional[int],
        old_anchor_y: Optional[float],
    ) -> None: ...

    def update_status_bar(self, left_status: str, right_status: str) -> None: ...

    def clear(self) -> None: ...
