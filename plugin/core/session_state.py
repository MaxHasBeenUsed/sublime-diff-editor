"""Pure-Python 3.8 session state machines, settings schema, Bridge Proxy helpers, and controller."""

import hashlib
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import (
    Any,
    Callable,
    Dict,
    FrozenSet,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
)

from .diff_engine.cancel import CancelToken
from .diff_engine.types import DiffOptions, DiffResult
from .ports import (
    BufferSnapshot,
    CommitPlan,
    RendererPort,
    TimerHandle,
    TimerPort,
    ViewPort,
    WindowPort,
    WorkerPort,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SESSION_METADATA_KEY = "sublime_diff_editor.session"

SOURCE_KIND_FILE = "file"
SOURCE_KIND_BRIDGE_PROXY = "bridge_proxy"
SOURCE_KIND_SAVED_SNAPSHOT = "saved_snapshot"
SOURCE_KIND_SELECTION = "selection"

BINARY_SNIFF_BYTES = 8192
BINARY_COMPARE_MAX_BYTES = 50 * 1024 * 1024
BINARY_COMPARE_CHUNK_SIZE = 65536

VALID_SCOPE_OVERRIDE_KEYS: FrozenSet[str] = frozenset(
    {"deleted", "inserted", "deleted_char", "inserted_char", "moved", "active_hunk"}
)
VALID_GUTTER_ICONS: FrozenSet[str] = frozenset({"bars", "symbols", "none"})
VALID_INTRALINE_STYLES: FrozenSet[str] = frozenset({"auto", "fill", "underline", "outline", "off"})
VALID_IGNORE_WHITESPACE: FrozenSet[str] = frozenset({"off", "trim", "all"})
VALID_INLINE_HUNK_ACTIONS: FrozenSet[str] = frozenset({"active", "all", "off"})

LIVE_RELOAD_KEYS: FrozenSet[str] = frozenset(
    {
        "confirm_close_last_workspace_window",
        "sync_horizontal_scroll",
        "max_alignment_gaps",
        "scroll_poll_active_ms",
        "gutter_icons",
        "intraline_style",
        "highlight_empty_intraline",
        "scope_overrides",
        "live_diff_debounce_ms",
        "max_computation_time_ms",
        "max_intraline_line_length",
        "max_intraline_tokens",
        "large_file_line_threshold",
        "large_file_size_mb",
        "unchanged_context_lines",
        "unchanged_min_hidden_lines",
        "unchanged_expand_step",
        "inline_hunk_actions",
        "advance_after_copy",
        "confirm_copy_all",
        "wrap_hunk_navigation",
    }
)

NEW_SESSION_KEYS: FrozenSet[str] = frozenset(
    {
        "show_sidebar",
        "show_minimap",
        "show_status_bar",
        "show_tabs",
        "show_menu",
        "inherit_project_folders",
        "word_wrap",
        "ignore_whitespace",
        "ignore_blank_lines",
        "ignore_line_endings",
        "show_moves",
        "collapse_unchanged",
    }
)

DEFAULT_SETTINGS_DICT: Dict[str, Any] = {
    "show_sidebar": False,
    "show_minimap": True,
    "show_status_bar": True,
    "show_tabs": True,
    "show_menu": True,
    "inherit_project_folders": True,
    "word_wrap": "inherit",
    "confirm_close_last_workspace_window": True,
    "sync_horizontal_scroll": True,
    "max_alignment_gaps": 500,
    "scroll_poll_active_ms": 4,
    "gutter_icons": "bars",
    "intraline_style": "auto",
    "highlight_empty_intraline": False,
    "scope_overrides": {},
    "ignore_whitespace": "off",
    "ignore_blank_lines": False,
    "ignore_line_endings": True,
    "show_moves": True,
    "live_diff_debounce_ms": 150,
    "max_computation_time_ms": 5000,
    "max_intraline_line_length": 4000,
    "max_intraline_tokens": 512,
    "large_file_line_threshold": 50000,
    "large_file_size_mb": 10,
    "collapse_unchanged": False,
    "unchanged_context_lines": 3,
    "unchanged_min_hidden_lines": 3,
    "unchanged_expand_step": 20,
    "inline_hunk_actions": "active",
    "advance_after_copy": False,
    "confirm_copy_all": True,
    "wrap_hunk_navigation": True,
}

# ---------------------------------------------------------------------------
# Settings schema and validation (Spec §11.1)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    """Validated plugin settings covering all 33 keys from Spec §11.1."""

    show_sidebar: bool = False
    show_minimap: bool = True
    show_status_bar: bool = True
    show_tabs: bool = True
    show_menu: bool = True
    inherit_project_folders: bool = True
    word_wrap: Union[str, bool] = "inherit"
    confirm_close_last_workspace_window: bool = True
    sync_horizontal_scroll: bool = True
    max_alignment_gaps: int = 500
    scroll_poll_active_ms: int = 4
    gutter_icons: str = "bars"
    intraline_style: str = "auto"
    highlight_empty_intraline: bool = False
    scope_overrides: Dict[str, str] = field(default_factory=dict)
    ignore_whitespace: str = "off"
    ignore_blank_lines: bool = False
    ignore_line_endings: bool = True
    show_moves: bool = True
    live_diff_debounce_ms: int = 150
    max_computation_time_ms: int = 5000
    max_intraline_line_length: int = 4000
    max_intraline_tokens: int = 512
    large_file_line_threshold: int = 50000
    large_file_size_mb: int = 10
    collapse_unchanged: bool = False
    unchanged_context_lines: int = 3
    unchanged_min_hidden_lines: int = 3
    unchanged_expand_step: int = 20
    inline_hunk_actions: str = "active"
    advance_after_copy: bool = False
    confirm_copy_all: bool = True
    wrap_hunk_navigation: bool = True


def _validate_bool(raw: Mapping[str, Any], key: str, default: bool, warnings: List[str]) -> bool:
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool):
        return value
    warnings.append(
        f"[SublimeDiffEditor] Invalid setting '{key}': expected bool, got {value!r}; "
        f"using default {default}"
    )
    return default


def _validate_int(
    raw: Mapping[str, Any],
    key: str,
    default: int,
    min_value: int,
    max_value: Optional[int],
    warnings: List[str],
) -> int:
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int):
        warnings.append(
            f"[SublimeDiffEditor] Invalid setting '{key}': expected int, got {value!r}; "
            f"using default {default}"
        )
        return default
    if value < min_value:
        warnings.append(
            f"[SublimeDiffEditor] Invalid setting '{key}': {value} < {min_value}; "
            f"clamping to {min_value}"
        )
        return min_value
    if max_value is not None and value > max_value:
        warnings.append(
            f"[SublimeDiffEditor] Invalid setting '{key}': {value} > {max_value}; "
            f"clamping to {max_value}"
        )
        return max_value
    return value


def _validate_enum(
    raw: Mapping[str, Any],
    key: str,
    default: str,
    allowed: FrozenSet[str],
    warnings: List[str],
) -> str:
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, str) and value in allowed:
        return value
    warnings.append(
        f"[SublimeDiffEditor] Invalid setting '{key}': got {value!r}, "
        f"expected one of {sorted(allowed)}; using default {default!r}"
    )
    return default


def _validate_word_wrap(raw: Mapping[str, Any], warnings: List[str]) -> Union[str, bool]:
    key = "word_wrap"
    default = "inherit"
    if key not in raw:
        return default
    value = raw[key]
    if isinstance(value, bool):
        return value
    if value == "inherit":
        return "inherit"
    warnings.append(
        f"[SublimeDiffEditor] Invalid setting '{key}': got {value!r}, "
        "expected 'inherit', true, or false; using default 'inherit'"
    )
    return default


def _validate_scope_overrides(raw: Mapping[str, Any], warnings: List[str]) -> Dict[str, str]:
    key = "scope_overrides"
    if key not in raw:
        return {}
    value = raw[key]
    if not isinstance(value, Mapping):
        warnings.append(
            f"[SublimeDiffEditor] Invalid setting '{key}': expected object, got {value!r}; "
            "using default {}"
        )
        return {}
    result: Dict[str, str] = {}
    for override_key, override_val in value.items():
        if not isinstance(override_key, str) or override_key not in VALID_SCOPE_OVERRIDE_KEYS:
            warnings.append(
                f"[SublimeDiffEditor] Invalid setting '{key}.{override_key}': unknown scope key; "
                "ignoring"
            )
            continue
        if not isinstance(override_val, str) or not override_val.strip():
            warnings.append(
                f"[SublimeDiffEditor] Invalid setting '{key}.{override_key}': "
                f"expected non-empty string, got {override_val!r}; ignoring"
            )
            continue
        result[override_key] = override_val
    return result


def validate_settings(raw: Mapping[str, Any]) -> Tuple[Settings, List[str]]:
    """Validate and clamp raw settings into a Settings object without ever raising."""
    warnings: List[str] = []
    if not isinstance(raw, Mapping):
        warnings.append(
            "[SublimeDiffEditor] Invalid setting payload: expected object, "
            f"got {type(raw).__name__}; using defaults"
        )
        return Settings(), warnings

    settings = Settings(
        show_sidebar=_validate_bool(raw, "show_sidebar", False, warnings),
        show_minimap=_validate_bool(raw, "show_minimap", True, warnings),
        show_status_bar=_validate_bool(raw, "show_status_bar", True, warnings),
        show_tabs=_validate_bool(raw, "show_tabs", True, warnings),
        show_menu=_validate_bool(raw, "show_menu", True, warnings),
        inherit_project_folders=_validate_bool(raw, "inherit_project_folders", True, warnings),
        word_wrap=_validate_word_wrap(raw, warnings),
        confirm_close_last_workspace_window=_validate_bool(
            raw, "confirm_close_last_workspace_window", True, warnings
        ),
        sync_horizontal_scroll=_validate_bool(raw, "sync_horizontal_scroll", True, warnings),
        max_alignment_gaps=_validate_int(raw, "max_alignment_gaps", 500, 0, None, warnings),
        scroll_poll_active_ms=_validate_int(raw, "scroll_poll_active_ms", 4, 4, 32, warnings),
        gutter_icons=_validate_enum(raw, "gutter_icons", "bars", VALID_GUTTER_ICONS, warnings),
        intraline_style=_validate_enum(
            raw, "intraline_style", "auto", VALID_INTRALINE_STYLES, warnings
        ),
        highlight_empty_intraline=_validate_bool(raw, "highlight_empty_intraline", False, warnings),
        scope_overrides=_validate_scope_overrides(raw, warnings),
        ignore_whitespace=_validate_enum(
            raw, "ignore_whitespace", "off", VALID_IGNORE_WHITESPACE, warnings
        ),
        ignore_blank_lines=_validate_bool(raw, "ignore_blank_lines", False, warnings),
        ignore_line_endings=_validate_bool(raw, "ignore_line_endings", True, warnings),
        show_moves=_validate_bool(raw, "show_moves", True, warnings),
        live_diff_debounce_ms=_validate_int(raw, "live_diff_debounce_ms", 150, 50, 1000, warnings),
        max_computation_time_ms=_validate_int(
            raw, "max_computation_time_ms", 5000, 0, None, warnings
        ),
        max_intraline_line_length=_validate_int(
            raw, "max_intraline_line_length", 4000, 0, None, warnings
        ),
        max_intraline_tokens=_validate_int(raw, "max_intraline_tokens", 512, 0, None, warnings),
        large_file_line_threshold=_validate_int(
            raw, "large_file_line_threshold", 50000, 1000, None, warnings
        ),
        large_file_size_mb=_validate_int(raw, "large_file_size_mb", 10, 1, None, warnings),
        collapse_unchanged=_validate_bool(raw, "collapse_unchanged", False, warnings),
        unchanged_context_lines=_validate_int(raw, "unchanged_context_lines", 3, 0, None, warnings),
        unchanged_min_hidden_lines=_validate_int(
            raw, "unchanged_min_hidden_lines", 3, 1, None, warnings
        ),
        unchanged_expand_step=_validate_int(raw, "unchanged_expand_step", 20, 1, None, warnings),
        inline_hunk_actions=_validate_enum(
            raw, "inline_hunk_actions", "active", VALID_INLINE_HUNK_ACTIONS, warnings
        ),
        advance_after_copy=_validate_bool(raw, "advance_after_copy", False, warnings),
        confirm_copy_all=_validate_bool(raw, "confirm_copy_all", True, warnings),
        wrap_hunk_navigation=_validate_bool(raw, "wrap_hunk_navigation", True, warnings),
    )
    return settings, warnings


# ---------------------------------------------------------------------------
# Session toggles, state machines, and metadata rehydration (Spec §3.5, §4.4)
# ---------------------------------------------------------------------------


@dataclass
class SessionToggles:
    """Per-session diff filter and display toggles isolated from global settings."""

    ignore_whitespace: str = "off"
    ignore_blank_lines: bool = False
    ignore_line_endings: bool = True
    show_moves: bool = True
    collapse_unchanged: bool = False
    sync_horizontal_scroll: bool = True

    @classmethod
    def from_settings(cls, settings: Settings) -> "SessionToggles":
        """Initialize session toggles from a Settings snapshot."""
        return cls(
            ignore_whitespace=settings.ignore_whitespace,
            ignore_blank_lines=settings.ignore_blank_lines,
            ignore_line_endings=settings.ignore_line_endings,
            show_moves=settings.show_moves,
            collapse_unchanged=settings.collapse_unchanged,
            sync_horizontal_scroll=settings.sync_horizontal_scroll,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Serialize toggles to a plain JSON-compatible dict."""
        return {
            "ignore_whitespace": self.ignore_whitespace,
            "ignore_blank_lines": self.ignore_blank_lines,
            "ignore_line_endings": self.ignore_line_endings,
            "show_moves": self.show_moves,
            "collapse_unchanged": self.collapse_unchanged,
            "sync_horizontal_scroll": self.sync_horizontal_scroll,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SessionToggles":
        """Restore toggles defensively from serialized metadata."""
        ws = data.get("ignore_whitespace", "off")
        if not isinstance(ws, str) or ws not in VALID_IGNORE_WHITESPACE:
            ws = "off"

        def _bool(key: str, default: bool) -> bool:
            val = data.get(key, default)
            return val if isinstance(val, bool) else default

        return cls(
            ignore_whitespace=ws,
            ignore_blank_lines=_bool("ignore_blank_lines", False),
            ignore_line_endings=_bool("ignore_line_endings", True),
            show_moves=_bool("show_moves", True),
            collapse_unchanged=_bool("collapse_unchanged", False),
            sync_horizontal_scroll=_bool("sync_horizontal_scroll", True),
        )

    def to_diff_options(
        self,
        settings: Settings,
        coarse_only: bool = False,
        viewport_left_line: Optional[int] = None,
        viewport_right_line: Optional[int] = None,
    ) -> DiffOptions:
        """Build a DiffOptions payload combining session toggles and live settings."""
        return DiffOptions(
            ignore_whitespace=self.ignore_whitespace,
            ignore_blank_lines=self.ignore_blank_lines,
            ignore_line_endings=self.ignore_line_endings,
            show_moves=self.show_moves,
            max_computation_time_ms=settings.max_computation_time_ms,
            max_intraline_line_length=settings.max_intraline_line_length,
            max_intraline_tokens=settings.max_intraline_tokens,
            large_file_line_threshold=settings.large_file_line_threshold,
            large_file_size_mb=settings.large_file_size_mb,
            coarse_only=coarse_only,
            viewport_left_line=viewport_left_line,
            viewport_right_line=viewport_right_line,
        )


class SessionLifecycleState(Enum):
    """Lifecycle state machine for a Diff Session."""

    LOADING = "loading"
    ACTIVE = "active"
    CLOSING = "closing"
    CLOSED = "closed"


class DiffPipelineState(Enum):
    """Orthogonal diff computation state machine for a Diff Session."""

    IDLE = "idle"
    DEBOUNCING = "debouncing"
    COMPUTING = "computing"
    COMMITTING = "committing"


def serialize_session_metadata(
    session_id: str,
    role: str,
    source_kind: str,
    origin_view_id: Optional[int],
    origin_file_name: Optional[str],
    toggles: SessionToggles,
) -> Dict[str, Any]:
    """Serialize per-Pane Diff Session metadata matching Spec §3.5."""
    return {
        "session_id": session_id,
        "role": role,
        "source_kind": source_kind,
        "origin_view_id": origin_view_id,
        "origin_file_name": origin_file_name,
        "toggles": toggles.to_dict(),
    }


def find_rehydratable_pairs(
    view_entries: Sequence[Tuple[int, Dict[str, Any]]],
) -> List[Tuple[int, int, Dict[str, Any], Dict[str, Any]]]:
    """Pair valid left/right view metadata sharing a session_id for hot-reload rehydration."""
    by_session: Dict[str, Dict[str, Tuple[int, Dict[str, Any]]]] = {}
    session_order: List[str] = []
    seen_views: Set[int] = set()

    for view_id, meta in view_entries:
        if view_id in seen_views or not isinstance(meta, dict):
            continue
        session_id = meta.get("session_id")
        role = meta.get("role")
        if not isinstance(session_id, str) or not session_id:
            continue
        if role not in ("left", "right"):
            continue
        roles = by_session.get(session_id)
        if roles is None:
            roles = {}
            by_session[session_id] = roles
            session_order.append(session_id)
        if role in roles:
            # Ignore duplicate role entry for the same session_id.
            continue
        roles[role] = (view_id, meta)
        seen_views.add(view_id)

    pairs: List[Tuple[int, int, Dict[str, Any], Dict[str, Any]]] = []
    for session_id in session_order:
        roles = by_session[session_id]
        if "left" in roles and "right" in roles:
            left_vid, left_meta = roles["left"]
            right_vid, right_meta = roles["right"]
            if left_vid != right_vid:
                pairs.append((left_vid, right_vid, left_meta, right_meta))
    return pairs


# ---------------------------------------------------------------------------
# Bridge Proxy state and pure decision helpers (Spec §10.2)
# ---------------------------------------------------------------------------


def compute_content_hash(text: str) -> str:
    """Return the SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


@dataclass
class BridgeProxyState:
    """Tracks origin baseline and divergence state for a Bridge Proxy."""

    origin_view_id: Optional[int]
    origin_file_name: Optional[str]
    baseline_change_count: int
    baseline_hash: str
    origin_modified: bool = False
    local_dirty: bool = False
    orphaned: bool = False
    is_saved_snapshot_session: bool = False


def check_origin_divergence(
    state: BridgeProxyState,
    origin_change_count: int,
    origin_text: str,
) -> bool:
    """Return True if the origin content differs from the recorded baseline hash."""
    _ = origin_change_count
    return compute_content_hash(origin_text) != state.baseline_hash


def decide_write_back(
    state: BridgeProxyState,
    proxy_text: str,
    origin_valid: bool,
    origin_change_count: int,
    origin_text: Optional[str],
) -> str:
    """Decide the action on Bridge Proxy save or dirty close."""
    if state.orphaned or not origin_valid or origin_text is None:
        return "orphaned_file" if state.origin_file_name else "orphaned_untitled"
    if check_origin_divergence(state, origin_change_count, origin_text):
        return "conflict"
    if not state.local_dirty and compute_content_hash(proxy_text) == state.baseline_hash:
        return "noop"
    return "write_back"


def update_after_write_back(
    state: BridgeProxyState,
    post_save_change_count: int,
    post_save_text: str,
    submitted_text: str,
) -> bool:
    """Update baseline after write-back; return True if save hooks mutated origin text."""
    post_hash = compute_content_hash(post_save_text)
    submitted_hash = compute_content_hash(submitted_text)
    state.baseline_change_count = post_save_change_count
    state.baseline_hash = post_hash
    state.origin_modified = False
    state.local_dirty = False
    return post_hash != submitted_hash


def mark_orphaned(state: BridgeProxyState) -> None:
    """Transition a Bridge Proxy state into orphaned mode."""
    state.orphaned = True
    state.origin_view_id = None


# ---------------------------------------------------------------------------
# Status-bar formatting and caching (Spec §6.5)
# ---------------------------------------------------------------------------


def format_eol_label(st4_eol: str) -> str:
    """Map Sublime Text line ending names to compact display labels."""
    if st4_eol == "Windows":
        return "CRLF"
    if st4_eol == "Unix":
        return "LF"
    if st4_eol == "CR":
        return "CR"
    return st4_eol


def format_status_bar(
    hunk_count: int,
    active_hunk_index: Optional[int] = None,
    move_count: int = 0,
    active_move_index: Optional[int] = None,
    active_move_target_side: Optional[str] = None,
    active_move_target_line: Optional[int] = None,
    toggles: Optional[SessionToggles] = None,
    left_eol: Optional[str] = None,
    right_eol: Optional[str] = None,
    left_encoding: Optional[str] = None,
    right_encoding: Optional[str] = None,
    is_folded: Optional[bool] = None,
    is_read_only: bool = False,
    is_os_read_only: bool = False,
    same_buffer: bool = False,
    origin_modified: bool = False,
    missing_on_disk: bool = False,
    notice: Optional[str] = None,
) -> str:
    """Format compact status-bar segments for one Pane per Spec §6.5."""
    parts: List[str] = []

    if hunk_count <= 0:
        parts.append("No differences")
    elif active_hunk_index is not None and 0 <= active_hunk_index < hunk_count:
        parts.append(f"Hunk {active_hunk_index + 1}/{hunk_count}")
    else:
        parts.append(f"–/{hunk_count} Hunks")

    if move_count > 0:
        move_word = "move" if move_count == 1 else "moves"
        parts.append(f"· {move_count} {move_word}")
        if active_move_target_line is not None:
            if active_move_target_side == "right":
                side_prefix = "R:"
            elif active_move_target_side == "left":
                side_prefix = "L:"
            elif active_move_target_side:
                side_prefix = f"{active_move_target_side}:"
            else:
                side_prefix = ""
            if move_count == 1 or active_move_index is None:
                parts.append(f"⇄ Move -> {side_prefix}L{active_move_target_line}")
            else:
                parts.append(
                    f"⇄ Move #{active_move_index + 1} -> {side_prefix}L{active_move_target_line}"
                )

    if toggles is not None:
        if toggles.ignore_whitespace == "trim":
            parts.append("[WS:Trim]")
        elif toggles.ignore_whitespace == "all":
            parts.append("[WS:All]")
        if toggles.ignore_blank_lines:
            parts.append("[NoBlank]")
        if not toggles.show_moves:
            parts.append("[Moves:Off]")

    folded = (
        is_folded
        if is_folded is not None
        else (toggles.collapse_unchanged if toggles is not None else False)
    )
    if folded:
        parts.append("[Folded]")

    if left_eol is not None and right_eol is not None and left_eol != right_eol:
        parts.append(f"[EOL:{format_eol_label(left_eol)}!={format_eol_label(right_eol)}]")

    if left_encoding is not None and right_encoding is not None and left_encoding != right_encoding:
        parts.append(f"[Enc:{left_encoding}!={right_encoding}]")

    if is_read_only:
        parts.append("[RO]")
    if is_os_read_only:
        parts.append("[OS:RO]")
    if same_buffer:
        parts.append("[Same Buffer]")
    if origin_modified:
        parts.append("[Origin Modified]")
    if missing_on_disk:
        parts.append("[Missing on Disk]")

    if notice:
        parts.append(notice)

    return " ".join(parts)


class StatusCache:
    """Caches the last rendered status-bar string to suppress redundant IPC writes."""

    def __init__(self) -> None:
        self._last: Optional[str] = None

    def update(self, new_value: str) -> Optional[str]:
        """Return new_value when it changed from the cached value, else None."""
        if new_value == self._last:
            return None
        self._last = new_value
        return new_value

    def reset(self) -> None:
        """Clear the cached value."""
        self._last = None


# ---------------------------------------------------------------------------
# Binary and non-text guards (Spec §10.5)
# ---------------------------------------------------------------------------


def is_binary_bytes(sample: bytes) -> bool:
    """Return True if a NUL byte occurs within the first BINARY_SNIFF_BYTES bytes."""
    return b"\x00" in sample[:BINARY_SNIFF_BYTES]


def is_binary_file(path: str, sniff_bytes: int = BINARY_SNIFF_BYTES) -> bool:
    """Sniff the start of an on-disk file for NUL bytes."""
    with open(path, "rb") as handle:
        sample = handle.read(sniff_bytes)
    return b"\x00" in sample


def compare_binary_files(
    path_a: str,
    path_b: str,
    max_bytes: int = BINARY_COMPARE_MAX_BYTES,
    chunk_size: int = BINARY_COMPARE_CHUNK_SIZE,
) -> str:
    """Compare two on-disk binary files using size check and bounded chunked streaming."""
    size_a = os.path.getsize(path_a)
    size_b = os.path.getsize(path_b)
    if size_a != size_b:
        return "size_mismatch"
    if size_a > max_bytes:
        return "skipped_too_large"
    with open(path_a, "rb") as fa, open(path_b, "rb") as fb:
        while True:
            chunk_a = fa.read(chunk_size)
            chunk_b = fb.read(chunk_size)
            if chunk_a != chunk_b:
                return "different"
            if not chunk_a:
                return "identical"


# ---------------------------------------------------------------------------
# Smart single-Pane close decision (Spec §4.5)
# ---------------------------------------------------------------------------


def decide_single_pane_close(
    remaining_source_kind: str,
    remaining_is_dirty_proxy: bool,
) -> str:
    """Choose teardown action when one Pane of a Diff Session closes."""
    if remaining_source_kind == SOURCE_KIND_FILE:
        return "collapse_to_single"
    if remaining_source_kind == SOURCE_KIND_BRIDGE_PROXY and remaining_is_dirty_proxy:
        return "prompt_dirty_proxy_and_close"
    return "close_window"


# ---------------------------------------------------------------------------
# SessionController orchestrator over core.ports (Spec §4.4, §5.3, §7.4)
# ---------------------------------------------------------------------------

DiffFn = Callable[[str, str, DiffOptions, CancelToken, str, str], DiffResult]


class SessionController:
    """Pure-Python orchestrator driving a Diff Session through core.ports seams."""

    def __init__(
        self,
        session_id: str,
        left_view: ViewPort,
        right_view: ViewPort,
        window: WindowPort,
        timer: TimerPort,
        worker: WorkerPort,
        renderer: RendererPort,
        settings: Settings,
        diff_fn: DiffFn,
        left_source_kind: str = SOURCE_KIND_FILE,
        right_source_kind: str = SOURCE_KIND_FILE,
        toggles: Optional[SessionToggles] = None,
        unload_epoch: int = 0,
        origin_view_id: Optional[int] = None,
        origin_file_name: Optional[str] = None,
        active_hunk_id: Optional[int] = None,
        focused_side: Optional[str] = "left",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.session_id = session_id
        self.left_view = left_view
        self.right_view = right_view
        self.window = window
        self.timer = timer
        self.worker = worker
        self.renderer = renderer
        self.settings = settings
        self._diff_fn = diff_fn
        self._clock = clock

        self.left_source_kind = left_source_kind
        self.right_source_kind = right_source_kind
        self.toggles = toggles if toggles is not None else SessionToggles.from_settings(settings)
        self.unload_epoch = unload_epoch
        self.origin_view_id = origin_view_id
        self.origin_file_name = origin_file_name
        self.active_hunk_id = active_hunk_id
        self.focused_side = focused_side

        self.lifecycle_state = SessionLifecycleState.LOADING
        self.pipeline_state = DiffPipelineState.IDLE

        self.is_swapping = False
        self.is_committing = False
        self.is_undo_guarding = False
        self.is_writing_back = False

        self.generation = 0
        self.active_cancel_token: Optional[CancelToken] = None
        self.last_diff_result: Optional[DiffResult] = None
        self.last_elapsed_ms = 0.0

        self.status_cache_left = StatusCache()
        self.status_cache_right = StatusCache()

        self.coarse_only = False
        self.transient_notice: Optional[str] = None
        self.origin_modified = False
        self.left_missing_on_disk = False
        self.right_missing_on_disk = False

        self._debounce_handle: Optional[TimerHandle] = None
        self._last_same_buffer_cc: Optional[int] = None

    def activate(self, unload_epoch: int) -> bool:
        """Transition LOADING -> ACTIVE when both views are valid and loaded."""
        if self.lifecycle_state != SessionLifecycleState.LOADING:
            return False
        if not (self.left_view.is_valid() and self.right_view.is_valid()):
            return False
        if self.left_view.is_loading() or self.right_view.is_loading():
            return False
        self.unload_epoch = unload_epoch
        self.lifecycle_state = SessionLifecycleState.ACTIVE
        self.schedule_diff(immediate=True)
        return True

    def compute_debounce_ms(self) -> int:
        """Return adaptive debounce delay scaled up to 400 ms after slow diffs."""
        base = self.settings.live_diff_debounce_ms
        if self.last_elapsed_ms > 100.0:
            return min(400, max(base, 400))
        return base

    def _cancel_debounce_timer(self) -> None:
        if self._debounce_handle is not None:
            handle = self._debounce_handle
            self._debounce_handle = None
            handle.cancel()

    def _cancel_in_flight(self) -> None:
        if self.active_cancel_token is not None:
            self.active_cancel_token.cancel()
            self.active_cancel_token = None

    def schedule_diff(self, immediate: bool = False) -> Optional[int]:
        """Cancel prior work and schedule either a debounced or immediate diff pass."""
        if self.lifecycle_state != SessionLifecycleState.ACTIVE:
            return None
        if not (self.left_view.is_valid() and self.right_view.is_valid()):
            return None

        self._cancel_debounce_timer()
        self._cancel_in_flight()

        self.generation += 1
        generation = self.generation
        token = CancelToken.with_budget(
            generation=generation,
            budget_ms=self.settings.max_computation_time_ms,
            clock=self._clock,
        )
        self.active_cancel_token = token

        if immediate:
            self._dispatch_worker(generation, token)
        else:
            self.pipeline_state = DiffPipelineState.DEBOUNCING
            delay_ms = self.compute_debounce_ms()
            expected_epoch = self.unload_epoch

            def _on_timer() -> None:
                self._debounce_handle = None
                if (
                    self.unload_epoch != expected_epoch
                    or self.lifecycle_state != SessionLifecycleState.ACTIVE
                    or self.generation != generation
                ):
                    return
                self._dispatch_worker(generation, token)

            self._debounce_handle = self.timer.schedule(delay_ms, _on_timer)

        return generation

    def _dispatch_worker(self, generation: int, token: CancelToken) -> None:
        if not (self.left_view.is_valid() and self.right_view.is_valid()):
            return
        left_snap = self.left_view.snapshot()
        right_snap = self.right_view.snapshot()
        snapshot_cc = (left_snap.change_count, right_snap.change_count)
        expected_epoch = self.unload_epoch

        options = self.toggles.to_diff_options(self.settings, coarse_only=self.coarse_only)
        options = DiffOptions(
            ignore_whitespace=options.ignore_whitespace,
            ignore_blank_lines=options.ignore_blank_lines,
            ignore_line_endings=options.ignore_line_endings,
            show_moves=options.show_moves,
            max_computation_time_ms=options.max_computation_time_ms,
            max_intraline_line_length=options.max_intraline_line_length,
            max_intraline_tokens=options.max_intraline_tokens,
            large_file_line_threshold=options.large_file_line_threshold,
            large_file_size_mb=options.large_file_size_mb,
            coarse_only=options.coarse_only,
            viewport_left_line=self.left_view.caret_line(),
            viewport_right_line=self.right_view.caret_line(),
        )
        left_text = left_snap.text
        right_text = right_snap.text
        left_eol = left_snap.line_endings
        right_eol = right_snap.line_endings
        diff_fn = self._diff_fn

        self.pipeline_state = DiffPipelineState.COMPUTING

        def _job(cancel_token: CancelToken) -> DiffResult:
            return diff_fn(left_text, right_text, options, cancel_token, left_eol, right_eol)

        def _on_complete(done_generation: int, result: DiffResult) -> None:
            self.on_worker_result(done_generation, result, snapshot_cc, expected_epoch)

        self.worker.submit(self.session_id, generation, token, _job, _on_complete)

    def on_buffer_modified(self, source_view_id: int) -> bool:
        """Schedule a debounced diff when a session Pane buffer changes."""
        if self.is_committing or self.lifecycle_state != SessionLifecycleState.ACTIVE:
            return False
        if source_view_id not in (self.left_view.view_id(), self.right_view.view_id()):
            return False
        if self.left_view.buffer_id() == self.right_view.buffer_id():
            cc = self.left_view.change_count()
            if self._last_same_buffer_cc == cc:
                return False
            self._last_same_buffer_cc = cc
        self.schedule_diff(immediate=False)
        return True

    def _compute_gaps_paused(self, result: DiffResult) -> bool:
        cap = self.settings.max_alignment_gaps
        if cap <= 0:
            return False
        unequal_count = 0
        for hunk in result.hunks:
            if hunk.left.count == hunk.right.count:
                continue
            shorter = hunk.left if hunk.left.count < hunk.right.count else hunk.right
            anchor_line = shorter.end - 1 if shorter.count > 0 else shorter.start - 1
            if anchor_line > 0:
                unequal_count += 1
        return unequal_count > cap

    def _resolve_active_move_status(
        self,
        result: DiffResult,
    ) -> Tuple[Optional[int], Optional[int], Optional[str], Optional[int]]:
        if self.active_hunk_id is None:
            return None, None, None, None
        active_hunk_idx: Optional[int] = None
        active_hunk = None
        for idx, hunk in enumerate(result.hunks):
            if hunk.hunk_id == self.active_hunk_id:
                active_hunk_idx = idx
                active_hunk = hunk
                break
        if active_hunk is None or active_hunk.move_id is None:
            return active_hunk_idx, None, None, None
        for move_idx, move in enumerate(result.moved_blocks):
            if move.move_id == active_hunk.move_id:
                if active_hunk.move_role == "src":
                    return active_hunk_idx, move_idx, "right", move.right.start + 1
                if active_hunk.move_role == "dst":
                    return active_hunk_idx, move_idx, "left", move.left.start + 1
                return active_hunk_idx, move_idx, None, None
        return active_hunk_idx, None, None, None

    def _build_status_strings(
        self,
        result: DiffResult,
        left_snap: BufferSnapshot,
        right_snap: BufferSnapshot,
        gaps_paused: bool,
    ) -> Tuple[str, str]:
        active_hunk_idx, active_move_idx, target_side, target_line = (
            self._resolve_active_move_status(result)
        )
        same_buffer = left_snap.buffer_id == right_snap.buffer_id
        notice = self.transient_notice
        if result.hit_timeout:
            notice = "Diff timed out (partial result)"
        elif gaps_paused and not notice:
            notice = "Alignment gaps paused (large diff)"
        elif result.large_file_warning and not self.coarse_only and not notice:
            notice = "Large file detected"

        left_status = format_status_bar(
            hunk_count=len(result.hunks),
            active_hunk_index=active_hunk_idx,
            move_count=len(result.moved_blocks),
            active_move_index=active_move_idx,
            active_move_target_side=target_side,
            active_move_target_line=target_line,
            toggles=self.toggles,
            left_eol=left_snap.line_endings,
            right_eol=right_snap.line_endings,
            left_encoding=left_snap.encoding,
            right_encoding=right_snap.encoding,
            is_read_only=left_snap.is_read_only,
            same_buffer=same_buffer,
            origin_modified=self.origin_modified,
            missing_on_disk=self.left_missing_on_disk,
            notice=notice,
        )
        right_status = format_status_bar(
            hunk_count=len(result.hunks),
            active_hunk_index=active_hunk_idx,
            move_count=len(result.moved_blocks),
            active_move_index=active_move_idx,
            active_move_target_side=target_side,
            active_move_target_line=target_line,
            toggles=self.toggles,
            left_eol=left_snap.line_endings,
            right_eol=right_snap.line_endings,
            left_encoding=left_snap.encoding,
            right_encoding=right_snap.encoding,
            is_read_only=right_snap.is_read_only,
            same_buffer=same_buffer,
            origin_modified=self.origin_modified,
            missing_on_disk=self.right_missing_on_disk,
            notice=notice,
        )
        return left_status, right_status

    def on_worker_result(
        self,
        generation: int,
        result: DiffResult,
        snapshot_cc: Tuple[int, int],
        expected_unload_epoch: int,
    ) -> bool:
        """Execute the 8-step atomic UI-thread commit if the worker result is fresh."""
        # Step 1: Staleness and validity guard.
        if expected_unload_epoch != self.unload_epoch:
            return False
        if self.lifecycle_state != SessionLifecycleState.ACTIVE:
            return False
        if generation != self.generation:
            return False
        if result.cancelled:
            return False
        if not (self.left_view.is_valid() and self.right_view.is_valid()):
            return False
        current_cc = (self.left_view.change_count(), self.right_view.change_count())
        if current_cc != snapshot_cc:
            return False

        left_snap = self.left_view.snapshot()
        right_snap = self.right_view.snapshot()
        gaps_paused = self._compute_gaps_paused(result)
        left_status, right_status = self._build_status_strings(
            result, left_snap, right_snap, gaps_paused
        )
        plan = CommitPlan(
            diff=result,
            left_snapshot=left_snap,
            right_snapshot=right_snap,
            active_hunk_id=self.active_hunk_id,
            left_status=left_status,
            right_status=right_status,
            collapse_unchanged=self.toggles.collapse_unchanged,
            show_moves=self.toggles.show_moves,
            gaps_paused=gaps_paused,
        )

        self.pipeline_state = DiffPipelineState.COMMITTING
        self.is_committing = True
        try:
            # Step 2: Capture viewport pin reference.
            anchor_line: Optional[int] = None
            old_anchor_y: Optional[float] = None
            focused_view: Optional[ViewPort] = None
            if self.focused_side == "left":
                focused_view = self.left_view
            elif self.focused_side == "right":
                focused_view = self.right_view
            if focused_view is not None:
                anchor_line = focused_view.caret_line()
                old_anchor_y = focused_view.text_to_layout(anchor_line)[1]

            # Step 3: Reconcile regions and annotations.
            self.renderer.apply_regions_and_annotations(plan)

            # Step 4: Reconcile symmetric Unchanged Folds.
            self.renderer.reconcile_folds(plan)

            # Step 5: Reconcile Alignment Gaps.
            self.renderer.update_alignment_gaps(plan)

            # Step 6: Rebuild anchor map.
            self.renderer.rebuild_anchor_map(plan)

            # Step 7: Apply live-edit viewport pin and peer sync.
            self.renderer.sync_viewport_and_peer(self.focused_side, anchor_line, old_anchor_y)

            # Step 8: Update cached status bar.
            changed_left = self.status_cache_left.update(left_status)
            changed_right = self.status_cache_right.update(right_status)
            if changed_left is not None or changed_right is not None:
                self.renderer.update_status_bar(left_status, right_status)

            self.last_diff_result = result
            self.last_elapsed_ms = result.elapsed_ms
            self.pipeline_state = DiffPipelineState.IDLE
        finally:
            self.is_committing = False

        return True

    def toggle(self, name: str) -> None:
        """Toggle a per-session setting without mutating global settings."""
        if name == "ignore_whitespace":
            order = ("off", "trim", "all")
            idx = (
                order.index(self.toggles.ignore_whitespace)
                if (self.toggles.ignore_whitespace in order)
                else 0
            )
            self.toggles.ignore_whitespace = order[(idx + 1) % len(order)]
        elif name == "ignore_blank_lines":
            self.toggles.ignore_blank_lines = not self.toggles.ignore_blank_lines
        elif name == "ignore_line_endings":
            self.toggles.ignore_line_endings = not self.toggles.ignore_line_endings
        elif name == "show_moves":
            self.toggles.show_moves = not self.toggles.show_moves
        elif name == "collapse_unchanged":
            self.toggles.collapse_unchanged = not self.toggles.collapse_unchanged
        elif name == "sync_horizontal_scroll":
            self.toggles.sync_horizontal_scroll = not self.toggles.sync_horizontal_scroll
        else:
            raise ValueError(f"Unknown session toggle: {name}")

        if self.lifecycle_state == SessionLifecycleState.ACTIVE:
            self.schedule_diff(immediate=True)

    def apply_live_settings(self, new_settings: Settings) -> None:
        """Apply updated global settings without overwriting per-session toggles."""
        self.settings = new_settings
        if self.lifecycle_state == SessionLifecycleState.ACTIVE:
            self.schedule_diff(immediate=True)

    def begin_closing(self) -> None:
        """Transition to CLOSING and cancel timers/workers without touching views."""
        if self.lifecycle_state in (SessionLifecycleState.CLOSING, SessionLifecycleState.CLOSED):
            return
        self.lifecycle_state = SessionLifecycleState.CLOSING
        self._cancel_debounce_timer()
        self._cancel_in_flight()
        self.worker.cancel_session(self.session_id)
        self.pipeline_state = DiffPipelineState.IDLE

    def close(self, reason: str = "") -> None:
        """Transition CLOSING -> CLOSED, cancelling work and clearing UI state."""
        _ = reason
        if self.lifecycle_state == SessionLifecycleState.CLOSED:
            return
        self.begin_closing()
        self.renderer.clear()
        self.status_cache_left.reset()
        self.status_cache_right.reset()
        if self.left_view.is_valid():
            self.left_view.erase_setting(SESSION_METADATA_KEY)
        if self.right_view.is_valid():
            self.right_view.erase_setting(SESSION_METADATA_KEY)
        self.pipeline_state = DiffPipelineState.IDLE
        self.lifecycle_state = SessionLifecycleState.CLOSED
