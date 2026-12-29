"""ST4 visual renderer: scope probing, regions, calibrated gaps, folds, and annotations."""

import html
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import sublime

from ..core.alignment import (
    AnchorMap,
    build_anchor_map,
    compute_alignment_gaps,
    compute_gap_padding,
    compute_viewport_pin,
)
from ..core.diff_engine.types import DiffResult, Hunk, IntralineSpan, MovedBlock
from ..core.folding import (
    FoldKey,
    FoldRange,
    UnchangedFold,
    format_fold_label,
    plan_unchanged_folds,
    reconcile_user_and_plugin_folds,
)
from ..core.hunk_actions import MovedDiffPreview, build_moved_diff_preview
from ..core.ports import CommitPlan, RendererPort
from ..core.session_state import Settings, StatusCache

PACKAGE_NAME = "SublimeDiffEditor"

ICON_BAR = f"Packages/{PACKAGE_NAME}/icons/bar.png"
ICON_PLUS = f"Packages/{PACKAGE_NAME}/icons/plus.png"
ICON_MINUS = f"Packages/{PACKAGE_NAME}/icons/minus.png"
ICON_MOVE = f"Packages/{PACKAGE_NAME}/icons/move.png"
ICON_ANCHOR = f"Packages/{PACKAGE_NAME}/icons/anchor.png"

STATUS_KEY = "sublime_diff_editor"
GAP_PHANTOM_KEY = "sublime_diff_editor_gaps"
CALIBRATE_PHANTOM_KEY = "sublime_diff_editor_calibrate"

KEY_DEL_LINES = "sublime_diff_editor_del_lines"
KEY_INS_LINES = "sublime_diff_editor_ins_lines"
KEY_DEL_INTRALINE = "sublime_diff_editor_del_intraline"
KEY_INS_INTRALINE = "sublime_diff_editor_ins_intraline"
KEY_MOVED = "sublime_diff_editor_moved"
KEY_ACTIVE = "sublime_diff_editor_active"
KEY_ANCHOR_ZERO = "sublime_diff_editor_anchor_zero"
KEY_FOLD_ANN = "sublime_diff_editor_fold_annotations"
KEY_MOVE_ANN = "sublime_diff_editor_move_annotations"
KEY_ACTION_ANN = "sublime_diff_editor_action_annotations"

ALL_REGION_KEYS: Tuple[str, ...] = (
    KEY_DEL_LINES,
    KEY_INS_LINES,
    KEY_DEL_INTRALINE,
    KEY_INS_INTRALINE,
    KEY_MOVED,
    KEY_ACTIVE,
    KEY_ANCHOR_ZERO,
    KEY_FOLD_ANN,
    KEY_MOVE_ANN,
    KEY_ACTION_ANN,
)


def _rf(name: str, fallback: int = 0) -> int:
    """Safely look up ``sublime.RegionFlags.<name>`` with legacy fallback."""
    rf = getattr(sublime, "RegionFlags", None)
    if rf is not None and hasattr(rf, name):
        return int(getattr(rf, name))
    return int(getattr(sublime, name, fallback))


FLAG_HIDE_ON_MINIMAP = _rf("HIDE_ON_MINIMAP", 2)
FLAG_DRAW_NO_FILL = _rf("DRAW_NO_FILL", 32)
FLAG_DRAW_NO_OUTLINE = _rf("DRAW_NO_OUTLINE", 256)
FLAG_DRAW_SOLID_UNDERLINE = _rf("DRAW_SOLID_UNDERLINE", 512)
FLAG_HIDDEN = _rf("HIDDEN", 128)
FLAG_NO_UNDO = _rf("NO_UNDO", 8192)


def _parse_hex(color: str) -> Optional[Tuple[int, int, int]]:
    if not color or not isinstance(color, str):
        return None
    stripped = color.strip().lstrip("#")
    if len(stripped) == 3:
        stripped = "".join(ch * 2 for ch in stripped)
    if len(stripped) >= 6:
        try:
            return (
                int(stripped[0:2], 16),
                int(stripped[2:4], 16),
                int(stripped[4:6], 16),
            )
        except ValueError:
            return None
    return None


def _blend_hex(c1: str, c2: str, t: float) -> str:
    p1 = _parse_hex(c1) or (48, 56, 65)
    p2 = _parse_hex(c2) or (200, 204, 210)
    r = max(0, min(255, int(round(p1[0] * (1.0 - t) + p2[0] * t))))
    g = max(0, min(255, int(round(p1[1] * (1.0 - t) + p2[1] * t))))
    b = max(0, min(255, int(round(p1[2] * (1.0 - t) + p2[2] * t))))
    return f"#{r:02x}{g:02x}{b:02x}"


def _colors_distinct(s1: Dict[str, Any], s2: Dict[str, Any]) -> bool:
    bg1 = str(s1.get("background") or "").lower()
    bg2 = str(s2.get("background") or "").lower()
    fg1 = str(s1.get("foreground") or "").lower()
    fg2 = str(s2.get("foreground") or "").lower()
    if bg1 and bg2 and bg1 != bg2:
        return True
    if bg2 and not bg1:
        return True
    if fg1 and fg2 and fg1 != fg2:
        return True
    return False


def _probe_scope(view: sublime.View, candidates: Sequence[str]) -> Tuple[str, Dict[str, Any]]:
    """Probe candidate scopes, accepting auto-synthesized scopes with background.

    On ST4 4215, ``style_for_scope()`` auto-synthesizes ``diff.deleted``,
    ``diff.inserted``, and ``diff.*.char`` with ``source_file == ""``. Never
    gate scope acceptance on ``source_file != ""``.
    """
    last_scope = candidates[-1]
    last_style: Dict[str, Any] = view.style_for_scope(last_scope) or {}
    for scope in candidates:
        style: Dict[str, Any] = view.style_for_scope(scope) or {}
        if bool(style.get("background")) or scope.startswith("region."):
            return (scope, style)
        last_scope = scope
        last_style = style
    return (last_scope, last_style)


def resolve_scopes(
    view: sublime.View,
    scope_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Resolve effective diff scopes and colors from the active color scheme."""
    overrides = scope_overrides if scope_overrides is not None else {}

    def _candidates(override_key: str, defaults: List[str]) -> List[str]:
        ov = overrides.get(override_key)
        if isinstance(ov, str) and ov.strip():
            return [ov.strip()] + defaults
        return defaults

    del_scope, del_style = _probe_scope(
        view,
        _candidates(
            "deleted",
            [
                "diff.deleted.sublime-diff-editor",
                "diff.deleted",
                "markup.deleted",
                "region.redish",
            ],
        ),
    )
    ins_scope, ins_style = _probe_scope(
        view,
        _candidates(
            "inserted",
            [
                "diff.inserted.sublime-diff-editor",
                "diff.inserted",
                "markup.inserted",
                "region.greenish",
            ],
        ),
    )
    del_char_scope, del_char_style = _probe_scope(
        view,
        _candidates(
            "deleted_char",
            [
                "diff.deleted.char.sublime-diff-editor",
                "diff.deleted.char",
                "region.redish",
            ],
        ),
    )
    ins_char_scope, ins_char_style = _probe_scope(
        view,
        _candidates(
            "inserted_char",
            [
                "diff.inserted.char.sublime-diff-editor",
                "diff.inserted.char",
                "region.greenish",
            ],
        ),
    )
    moved_scope, moved_style = _probe_scope(
        view,
        _candidates(
            "moved",
            ["diff.moved.sublime-diff-editor", "region.purplish"],
        ),
    )
    # ST4 auto-synthesizes diff.deleted/diff.inserted with neutral foregrounds,
    # so fall back to region.bluish when diff.active.sublime-diff-editor is absent
    # to keep the active-Hunk outline clearly visible across themes.
    active_scope, active_style = _probe_scope(
        view,
        _candidates(
            "active_hunk",
            ["diff.active.sublime-diff-editor", "region.bluish"],
        ),
    )

    return {
        "del_line": del_scope,
        "ins_line": ins_scope,
        "del_char": del_char_scope,
        "ins_char": ins_char_scope,
        "moved": moved_scope,
        "active": active_scope,
        "del_char_distinct": _colors_distinct(del_style, del_char_style),
        "ins_char_distinct": _colors_distinct(ins_style, ins_char_style),
        "del_fg": str(del_style.get("foreground") or "#e06c75"),
        "ins_fg": str(ins_style.get("foreground") or "#98c379"),
        "moved_fg": str(moved_style.get("foreground") or "#c678dd"),
        "active_fg": str(active_style.get("foreground") or "#61afef"),
    }


def theme_bg_fg(view: sublime.View) -> Tuple[str, str]:
    """Return active theme background and foreground hex colors."""
    st = view.style() or {}
    bg = str(st.get("background") or "#282c34")
    fg = str(st.get("foreground") or "#abb2bf")
    return (bg, fg)


def build_gap_html(
    view: sublime.View,
    height_dip: float,
    overhead_dip: float = 0.0,
    border_dip: float = 2.0,
) -> str:
    """Build scoped minihtml for a calibrated padding-based LAYOUT_BLOCK gap."""
    bg, fg = theme_bg_fg(view)
    tint = _blend_hex(bg, fg, 0.08)
    border = _blend_hex(bg, fg, 0.22)
    half_top, half_bottom = compute_gap_padding(
        height_dip=height_dip,
        overhead_dip=overhead_dip,
        border_dip=border_dip,
    )
    return (
        '<body id="sublime-diff-editor-gap">'
        "<style>"
        f"html, body {{ margin: 0; padding: 0; background-color: {tint}; }}"
        ".gap {"
        " margin: 0;"
        " padding: 0;"
        f" border-top: 1px solid {border};"
        f" border-bottom: 1px solid {border};"
        f" background-color: {tint};"
        " line-height: 0px;"
        " font-size: 0px;"
        "}"
        "</style>"
        f'<div class="gap" style="padding-top: {half_top:.2f}px; '
        f'padding-bottom: {half_bottom:.2f}px;"></div>'
        "</body>"
    )


def _line_count(view: sublime.View) -> int:
    size = view.size()
    if size <= 0:
        return 1
    return int(view.rowcol(size)[0]) + 1


def calibrate_gap_overhead(view: sublime.View) -> float:
    """Measure extra ST4 phantom container DIP height for a padding LAYOUT_BLOCK gap."""
    if not view.is_valid() or _line_count(view) < 2:
        return 0.0
    lh = float(view.line_height())
    if lh <= 0.0:
        return 0.0
    pt_anchor = view.text_point(0, 0)
    pt_next = view.text_point(1, 0)
    ps = sublime.PhantomSet(view, CALIBRATE_PHANTOM_KEY)
    try:
        base_dy = float(view.text_to_layout(pt_next)[1]) - float(view.text_to_layout(pt_anchor)[1])
        html_str = build_gap_html(view, lh, overhead_dip=0.0)
        ps.update(
            [
                sublime.Phantom(
                    sublime.Region(pt_anchor, pt_anchor),
                    html_str,
                    sublime.LAYOUT_BLOCK,
                )
            ]
        )
        actual_dy = float(view.text_to_layout(pt_next)[1]) - float(
            view.text_to_layout(pt_anchor)[1]
        )
        overhead = (actual_dy - base_dy) - lh
        return max(0.0, min(12.0, overhead))
    finally:
        ps.update([])


def line_region(view: sublime.View, start_line: int, end_line: int) -> sublime.Region:
    """Convert inclusive 0-based line range [start_line, end_line] to buffer Region."""
    max_line = _line_count(view) - 1
    s = max(0, min(start_line, max_line))
    e = max(s, min(end_line, max_line))
    a = view.line(view.text_point(s, 0)).a
    b = view.line(view.text_point(e, 0)).b
    return sublime.Region(a, b)


def full_line_region(view: sublime.View, start_line: int, end_line: int) -> sublime.Region:
    """Convert inclusive 0-based line range [start_line, end_line] to full-line Region."""
    max_line = _line_count(view) - 1
    s = max(0, min(start_line, max_line))
    e = max(s, min(end_line, max_line))
    a = view.full_line(view.text_point(s, 0)).a
    b = view.full_line(view.text_point(e, 0)).b
    return sublime.Region(a, b)


def _format_intraline_html(text: str, spans: Sequence[IntralineSpan], bg_color: str) -> str:
    if not spans:
        return html.escape(text)
    ordered = sorted(
        (sp for sp in spans if not sp.is_empty),
        key=lambda sp: (sp.start_col, sp.end_col),
    )
    parts: List[str] = []
    cursor = 0
    length = len(text)
    for sp in ordered:
        start = max(cursor, min(sp.start_col, length))
        end = max(start, min(sp.end_col, length))
        if start > cursor:
            parts.append(html.escape(text[cursor:start]))
        if end > start:
            parts.append(
                f'<span style="background-color: {bg_color};">{html.escape(text[start:end])}</span>'
            )
            cursor = end
    if cursor < length:
        parts.append(html.escape(text[cursor:]))
    return "".join(parts)


def build_moved_popup_html(
    preview: MovedDiffPreview,
    moved_block: MovedBlock,
    scopes: Dict[str, Any],
    from_side: str,
) -> str:
    """Render compact on-demand minihtml inner-diff preview for a Moved Block popup."""
    other_side = "right" if from_side == "left" else "left"
    del_fg = str(scopes.get("del_fg") or "#e06c75")
    ins_fg = str(scopes.get("ins_fg") or "#98c379")
    if preview.is_exact:
        summary = "Moved block is identical"
    elif preview.is_reindented_only:
        summary = (
            f"re-indented ({preview.indent_summary})" if preview.indent_summary else "re-indented"
        )
    else:
        summary = f"+{moved_block.added_count}/-{moved_block.deleted_count}"

    row_html: List[str] = []
    for row in preview.rows:
        if row.kind == "del":
            inner = _format_intraline_html(row.text, row.intraline_spans, "#592525")
            row_html.append(f'<div style="color: {del_fg};">- {inner}</div>')
        elif row.kind == "ins":
            inner = _format_intraline_html(row.text, row.intraline_spans, "#303e29")
            row_html.append(f'<div style="color: {ins_fg};">+ {inner}</div>')
        else:
            row_html.append(f"<div>&nbsp; {html.escape(row.text)}</div>")

    if preview.truncated:
        omitted = max(0, preview.total_rows - len(preview.rows))
        row_html.append(f'<div style="opacity: 0.7;">... ({omitted} more lines)</div>')

    body_rows = "".join(row_html) if row_html else "<div>No inner differences.</div>"
    return (
        '<body id="sublime-diff-editor-move-popup" style="padding: 6px;">'
        f'<div style="margin-bottom: 4px;"><b>Moved Block #{moved_block.move_id} '
        f"{html.escape(summary)}</b> "
        f'<a href="jump:{moved_block.move_id}:{other_side}">[Jump to Counterpart]</a></div>'
        f"{body_rows}</body>"
    )


def _format_fold_annotation_html(fold: UnchangedFold, side: str, expand_step: int) -> str:
    label = format_fold_label(fold, side=side, expand_step=expand_step)
    fid = html.escape(fold.fold_id)
    rendered = html.escape(label)
    rendered = rendered.replace("[Expand]", f'<a href="expand:{fid}">[Expand]</a>')
    rendered = rendered.replace(
        f"[↑ +{expand_step}]", f'<a href="above:{fid}">[&uarr; +{expand_step}]</a>'
    )
    rendered = rendered.replace(
        f"[↓ +{expand_step}]", f'<a href="below:{fid}">[&darr; +{expand_step}]</a>'
    )
    return (
        '<body id="sublime-diff-editor-fold" style="margin:0;padding:0;">'
        f'<span style="font-size:0.9em;">{rendered}</span></body>'
    )


def _move_summary_text(mb: MovedBlock) -> str:
    if mb.is_reindented_only:
        return "(re-indented)"
    if mb.is_exact or (mb.added_count == 0 and mb.deleted_count == 0):
        return "(exact)"
    return f"(+{mb.added_count}/-{mb.deleted_count})"


class ST4Renderer(RendererPort):
    """ST4 implementation of ``RendererPort`` owning regions, phantoms, folds, and status."""

    def __init__(
        self,
        left_view: sublime.View,
        right_view: sublime.View,
        settings: Settings,
        sticky_unfolded_keys: Optional[Set[FoldKey]] = None,
        reveal_overrides: Optional[Dict[FoldKey, Tuple[int, int]]] = None,
        on_fold_navigate: Optional[Callable[[str], None]] = None,
        on_move_navigate: Optional[Callable[[str], None]] = None,
        on_action_navigate: Optional[Callable[[str], None]] = None,
        on_peer_sync: Optional[Callable[[Optional[str]], None]] = None,
    ) -> None:
        self._left = left_view
        self._right = right_view
        self._settings = settings
        self._sticky_unfolded_keys: Set[FoldKey] = (
            sticky_unfolded_keys if sticky_unfolded_keys is not None else set()
        )
        self._reveal_overrides: Dict[FoldKey, Tuple[int, int]] = (
            reveal_overrides if reveal_overrides is not None else {}
        )
        self.on_fold_navigate = on_fold_navigate
        self.on_move_navigate = on_move_navigate
        self.on_action_navigate = on_action_navigate
        self.on_peer_sync = on_peer_sync

        # Strong PhantomSet references prevent ST4 from garbage-collecting phantoms.
        self._ps_left_gaps = sublime.PhantomSet(left_view, GAP_PHANTOM_KEY)
        self._ps_right_gaps = sublime.PhantomSet(right_view, GAP_PHANTOM_KEY)

        self._overhead_left = 0.0
        self._overhead_right = 0.0
        self._calibrated_lh_left = 0.0
        self._calibrated_lh_right = 0.0

        self._plugin_folds_left: Dict[FoldKey, FoldRange] = {}
        self._plugin_folds_right: Dict[FoldKey, FoldRange] = {}
        self._active_folds: Tuple[UnchangedFold, ...] = ()

        self._anchor_map: AnchorMap = build_anchor_map([])
        self._status_cache_left = StatusCache()
        self._status_cache_right = StatusCache()

        self._last_scheme_left: Optional[str] = None
        self._last_scheme_right: Optional[str] = None
        self._scopes_left: Dict[str, Any] = {}
        self._scopes_right: Dict[str, Any] = {}
        self._last_diff: Optional[DiffResult] = None
        self._last_left_text = ""
        self._last_right_text = ""

    @property
    def anchor_map(self) -> AnchorMap:
        return self._anchor_map

    @property
    def active_folds(self) -> Tuple[UnchangedFold, ...]:
        return self._active_folds

    @property
    def plugin_folds_left(self) -> List[FoldRange]:
        return list(self._plugin_folds_left.values())

    @property
    def plugin_folds_right(self) -> List[FoldRange]:
        return list(self._plugin_folds_right.values())

    def update_settings(self, settings: Settings) -> None:
        """Update live settings used for rendering."""
        self._settings = settings
        self._last_scheme_left = None
        self._last_scheme_right = None

    def swap_views(self, left_view: sublime.View, right_view: sublime.View) -> None:
        """Rebind views and recreate strong PhantomSet references on Swap Panes."""
        self._ps_left_gaps.update([])
        self._ps_right_gaps.update([])
        self._left = left_view
        self._right = right_view
        self._ps_left_gaps = sublime.PhantomSet(left_view, GAP_PHANTOM_KEY)
        self._ps_right_gaps = sublime.PhantomSet(right_view, GAP_PHANTOM_KEY)
        self._overhead_left, self._overhead_right = self._overhead_right, self._overhead_left
        self._calibrated_lh_left, self._calibrated_lh_right = (
            self._calibrated_lh_right,
            self._calibrated_lh_left,
        )
        self._plugin_folds_left, self._plugin_folds_right = (
            self._plugin_folds_right,
            self._plugin_folds_left,
        )
        self._status_cache_left.reset()
        self._status_cache_right.reset()
        self._last_scheme_left = None
        self._last_scheme_right = None

    def calibrate_if_needed(self, force: bool = False) -> None:
        """Calibrate per-view LAYOUT_BLOCK phantom overhead if line_height changed."""
        if self._left.is_valid():
            lh_l = float(self._left.line_height())
            if force or abs(lh_l - self._calibrated_lh_left) > 0.01:
                self._overhead_left = calibrate_gap_overhead(self._left)
                self._calibrated_lh_left = lh_l
        if self._right.is_valid():
            lh_r = float(self._right.line_height())
            if force or abs(lh_r - self._calibrated_lh_right) > 0.01:
                self._overhead_right = calibrate_gap_overhead(self._right)
                self._calibrated_lh_right = lh_r

    def _get_scopes(self, view: sublime.View, side: str) -> Dict[str, Any]:
        scheme = str(view.settings().get("color_scheme") or "")
        overrides = self._settings.scope_overrides
        if side == "left":
            if self._last_scheme_left != scheme or not self._scopes_left:
                self._scopes_left = resolve_scopes(view, overrides)
                self._last_scheme_left = scheme
            return self._scopes_left
        if self._last_scheme_right != scheme or not self._scopes_right:
            self._scopes_right = resolve_scopes(view, overrides)
            self._last_scheme_right = scheme
        return self._scopes_right

    def _gutter_icons(self) -> Tuple[str, str, str, str]:
        mode = self._settings.gutter_icons
        if mode == "bars":
            return (ICON_BAR, ICON_BAR, ICON_MOVE, ICON_ANCHOR)
        if mode == "symbols":
            return (ICON_MINUS, ICON_PLUS, ICON_MOVE, ICON_ANCHOR)
        return ("", "", "", "")

    def _intraline_flags(self, distinct: bool) -> int:
        style = self._settings.intraline_style
        base = FLAG_HIDE_ON_MINIMAP | FLAG_NO_UNDO
        if style == "fill":
            return FLAG_DRAW_NO_OUTLINE | base
        if style == "underline":
            return FLAG_DRAW_SOLID_UNDERLINE | FLAG_DRAW_NO_FILL | FLAG_DRAW_NO_OUTLINE | base
        if style == "outline":
            return FLAG_DRAW_NO_FILL | base
        # "auto"
        if distinct:
            return FLAG_DRAW_NO_OUTLINE | base
        return FLAG_DRAW_SOLID_UNDERLINE | FLAG_DRAW_NO_FILL | FLAG_DRAW_NO_OUTLINE | base

    def _collect_intraline_regions(
        self,
        view: sublime.View,
        line_idx: int,
        spans: Sequence[IntralineSpan],
    ) -> List[sublime.Region]:
        if self._settings.intraline_style == "off" or not spans:
            return []
        max_line = _line_count(view) - 1
        if line_idx < 0 or line_idx > max_line:
            return []
        line_base = view.text_point(line_idx, 0)
        line_end = view.line(line_base).b
        include_empty = self._settings.highlight_empty_intraline
        regions: List[sublime.Region] = []
        for sp in spans:
            if sp.is_empty and not include_empty:
                continue
            a = min(line_base + max(0, sp.start_col), line_end)
            b = min(line_base + max(0, sp.end_col), line_end)
            if a == b and not include_empty:
                continue
            regions.append(sublime.Region(a, b))
        return regions

    def _build_inline_action_html(self, side: str, hunk_id: int) -> str:
        if side == "left":
            return (
                '<body id="sublime-diff-editor-action" style="margin:0;padding:0;">'
                f'<a href="copy:right:{hunk_id}">[&rarr;]</a></body>'
            )
        return (
            '<body id="sublime-diff-editor-action" style="margin:0;padding:0;">'
            f'<a href="copy:left:{hunk_id}">[&larr;]</a></body>'
        )

    def _build_move_parts(
        self,
        mb: MovedBlock,
        side: str,
        multi: bool,
        hunk_id: int,
        left_writable: bool,
        right_writable: bool,
        include_actions: bool,
    ) -> List[str]:
        prefix = f"#{mb.move_id} " if multi else ""
        summary = html.escape(_move_summary_text(mb))
        show_changes = not (mb.is_exact and not mb.is_reindented_only)
        if side == "left":
            dst_line = mb.right.start + 1
            parts = [
                f"{prefix}&#8644; Moved to R:L{dst_line} {summary}",
                f'<a href="jump:{mb.move_id}:right">[Jump]</a>',
            ]
            if show_changes:
                parts.append(f'<a href="changes:{mb.move_id}:left">[Changes]</a>')
            if include_actions:
                if right_writable:
                    parts.append(f'<a href="copy:right:{hunk_id}">[&rarr;]</a>')
                if left_writable:
                    parts.append(f'<a href="apply_move:{mb.move_id}:left">[Apply Move]</a>')
            return parts
        src_line = mb.left.start + 1
        parts = [
            f"{prefix}&#8644; Moved from L:L{src_line} {summary}",
            f'<a href="jump:{mb.move_id}:left">[Jump]</a>',
        ]
        if show_changes:
            parts.append(f'<a href="changes:{mb.move_id}:right">[Changes]</a>')
        if include_actions:
            if left_writable:
                parts.append(f'<a href="copy:left:{hunk_id}">[&larr;]</a>')
            if right_writable:
                parts.append(f'<a href="revert_move:{mb.move_id}:right">[Revert Move]</a>')
        return parts

    def apply_regions_and_annotations(self, plan: CommitPlan) -> None:
        """Apply Hunk, Intraline, Moved Block, active outline, and right-edge annotations."""
        if not (self._left.is_valid() and self._right.is_valid()):
            return

        diff = plan.diff
        self._last_diff = diff
        self._last_left_text = plan.left_snapshot.text
        self._last_right_text = plan.right_snapshot.text

        l_scopes = self._get_scopes(self._left, "left")
        r_scopes = self._get_scopes(self._right, "right")
        del_icon, ins_icon, move_icon, anchor_icon = self._gutter_icons()

        left_writable = not self._left.is_read_only()
        right_writable = not self._right.is_read_only()

        l_del: List[sublime.Region] = []
        r_ins: List[sublime.Region] = []
        l_intra: List[sublime.Region] = []
        r_intra: List[sublime.Region] = []
        l_moved: List[sublime.Region] = []
        r_moved: List[sublime.Region] = []
        l_anchor: List[sublime.Region] = []
        r_anchor: List[sublime.Region] = []
        l_active: List[sublime.Region] = []
        r_active: List[sublime.Region] = []

        move_by_id: Dict[int, MovedBlock] = {mb.move_id: mb for mb in diff.moved_blocks}
        active_hunk: Optional[Hunk] = None
        if plan.active_hunk_id is not None:
            for hunk in diff.hunks:
                if hunk.hunk_id == plan.active_hunk_id:
                    active_hunk = hunk
                    break

        active_move_id: Optional[int] = active_hunk.move_id if active_hunk is not None else None

        for hunk in diff.hunks:
            if hunk.move_id is not None and plan.show_moves and hunk.move_id in move_by_id:
                mb = move_by_id[hunk.move_id]
                edited_left_lines: Set[int] = set()
                edited_right_lines: Set[int] = set()
                if not mb.is_reindented_only and not mb.is_exact:
                    for pair in mb.paired_lines:
                        if pair.left_spans:
                            edited_left_lines.add(pair.left_line)
                        if pair.right_spans:
                            edited_right_lines.add(pair.right_line)

                if hunk.move_role == "src" and not hunk.left.is_empty:
                    for ln in range(hunk.left.start, hunk.left.end):
                        reg = full_line_region(self._left, ln, ln)
                        if ln in edited_left_lines:
                            l_del.append(reg)
                        else:
                            l_moved.append(reg)
                    if hunk.right.is_empty:
                        pt = self._right.text_point(
                            max(0, min(hunk.right.start, _line_count(self._right) - 1)), 0
                        )
                        r_anchor.append(sublime.Region(pt, pt))
                elif hunk.move_role == "dst" and not hunk.right.is_empty:
                    for ln in range(hunk.right.start, hunk.right.end):
                        reg = full_line_region(self._right, ln, ln)
                        if ln in edited_right_lines:
                            r_ins.append(reg)
                        else:
                            r_moved.append(reg)
                    if hunk.left.is_empty:
                        pt = self._left.text_point(
                            max(0, min(hunk.left.start, _line_count(self._left) - 1)), 0
                        )
                        l_anchor.append(sublime.Region(pt, pt))

                for pair in mb.paired_lines:
                    l_intra.extend(
                        self._collect_intraline_regions(self._left, pair.left_line, pair.left_spans)
                    )
                    r_intra.extend(
                        self._collect_intraline_regions(
                            self._right, pair.right_line, pair.right_spans
                        )
                    )
            else:
                if not hunk.left.is_empty:
                    l_del.append(full_line_region(self._left, hunk.left.start, hunk.left.end - 1))
                else:
                    pt = self._left.text_point(
                        max(0, min(hunk.left.start, _line_count(self._left) - 1)), 0
                    )
                    l_anchor.append(sublime.Region(pt, pt))

                if not hunk.right.is_empty:
                    r_ins.append(
                        full_line_region(self._right, hunk.right.start, hunk.right.end - 1)
                    )
                else:
                    pt = self._right.text_point(
                        max(0, min(hunk.right.start, _line_count(self._right) - 1)), 0
                    )
                    r_anchor.append(sublime.Region(pt, pt))

                for pair in hunk.paired_lines:
                    l_intra.extend(
                        self._collect_intraline_regions(self._left, pair.left_line, pair.left_spans)
                    )
                    r_intra.extend(
                        self._collect_intraline_regions(
                            self._right, pair.right_line, pair.right_spans
                        )
                    )

        # Active outline (simultaneously outlines both ends of an active Moved Block).
        if active_move_id is not None and active_move_id in move_by_id:
            mb = move_by_id[active_move_id]
            if not mb.left.is_empty:
                l_active.append(full_line_region(self._left, mb.left.start, mb.left.end - 1))
            if not mb.right.is_empty:
                r_active.append(full_line_region(self._right, mb.right.start, mb.right.end - 1))
        elif active_hunk is not None:
            if not active_hunk.left.is_empty:
                l_active.append(
                    full_line_region(self._left, active_hunk.left.start, active_hunk.left.end - 1)
                )
            if not active_hunk.right.is_empty:
                r_active.append(
                    full_line_region(
                        self._right, active_hunk.right.start, active_hunk.right.end - 1
                    )
                )

        # Line Hunks and Moved Blocks omit HIDE_ON_MINIMAP so minimap Overview Markers appear.
        line_flags = FLAG_DRAW_NO_OUTLINE | FLAG_NO_UNDO
        moved_flags = FLAG_NO_UNDO
        intra_del_flags = self._intraline_flags(bool(l_scopes.get("del_char_distinct")))
        intra_ins_flags = self._intraline_flags(bool(r_scopes.get("ins_char_distinct")))
        anchor_flags = FLAG_HIDDEN | FLAG_HIDE_ON_MINIMAP | FLAG_NO_UNDO
        active_flags = FLAG_DRAW_NO_FILL | FLAG_HIDE_ON_MINIMAP | FLAG_NO_UNDO

        self._left.add_regions(KEY_DEL_LINES, l_del, l_scopes["del_line"], del_icon, line_flags)
        self._right.add_regions(KEY_INS_LINES, r_ins, r_scopes["ins_line"], ins_icon, line_flags)
        self._left.add_regions(
            KEY_DEL_INTRALINE, l_intra, l_scopes["del_char"], "", intra_del_flags
        )
        self._right.add_regions(
            KEY_INS_INTRALINE, r_intra, r_scopes["ins_char"], "", intra_ins_flags
        )
        self._left.add_regions(KEY_MOVED, l_moved, l_scopes["moved"], move_icon, moved_flags)
        self._right.add_regions(KEY_MOVED, r_moved, r_scopes["moved"], move_icon, moved_flags)
        self._left.add_regions(
            KEY_ANCHOR_ZERO, l_anchor, l_scopes["ins_line"], anchor_icon, anchor_flags
        )
        self._right.add_regions(
            KEY_ANCHOR_ZERO, r_anchor, r_scopes["del_line"], anchor_icon, anchor_flags
        )
        self._left.add_regions(KEY_ACTIVE, l_active, l_scopes["active"], "", active_flags)
        self._right.add_regions(KEY_ACTIVE, r_active, r_scopes["active"], "", active_flags)

        # Merge Moved Block annotations and active-Hunk controls on identical lines.
        self._apply_move_and_action_annotations(
            diff=diff,
            plan=plan,
            active_hunk=active_hunk,
            left_writable=left_writable,
            right_writable=right_writable,
            l_scopes=l_scopes,
            r_scopes=r_scopes,
        )

    def _apply_move_and_action_annotations(
        self,
        diff: DiffResult,
        plan: CommitPlan,
        active_hunk: Optional[Hunk],
        left_writable: bool,
        right_writable: bool,
        l_scopes: Dict[str, Any],
        r_scopes: Dict[str, Any],
    ) -> None:
        left_move_anns: Dict[int, List[str]] = {}
        right_move_anns: Dict[int, List[str]] = {}
        multi = len(diff.moved_blocks) >= 2

        action_mode = self._settings.inline_hunk_actions
        active_move_id = active_hunk.move_id if active_hunk is not None else None

        if plan.show_moves:
            for mb in diff.moved_blocks:
                is_active_move = active_move_id is not None and mb.move_id == active_move_id
                include_actions = action_mode == "all" or (
                    action_mode == "active" and is_active_move
                )
                if not mb.left.is_empty:
                    l_parts = self._build_move_parts(
                        mb,
                        "left",
                        multi,
                        hunk_id=mb.src_hunk_id,
                        left_writable=left_writable,
                        right_writable=right_writable,
                        include_actions=include_actions,
                    )
                    left_move_anns.setdefault(mb.left.start, []).extend(l_parts)
                if not mb.right.is_empty:
                    r_parts = self._build_move_parts(
                        mb,
                        "right",
                        multi,
                        hunk_id=mb.dst_hunk_id,
                        left_writable=left_writable,
                        right_writable=right_writable,
                        include_actions=include_actions,
                    )
                    right_move_anns.setdefault(mb.right.start, []).extend(r_parts)

        action_hunks: List[Hunk] = []
        if action_mode == "active" and active_hunk is not None:
            action_hunks = [active_hunk]
        elif action_mode == "all":
            action_hunks = list(diff.hunks)

        left_action_anns: Dict[int, str] = {}
        right_action_anns: Dict[int, str] = {}
        for hunk in action_hunks:
            if hunk.move_id is not None and plan.show_moves:
                continue
            if not hunk.left.is_empty and right_writable:
                ln = hunk.left.start
                if ln in left_move_anns:
                    left_move_anns[ln].append(f'<a href="copy:right:{hunk.hunk_id}">[&rarr;]</a>')
                else:
                    left_action_anns[ln] = self._build_inline_action_html("left", hunk.hunk_id)
            if not hunk.right.is_empty and left_writable:
                ln = hunk.right.start
                if ln in right_move_anns:
                    right_move_anns[ln].append(f'<a href="copy:left:{hunk.hunk_id}">[&larr;]</a>')
                else:
                    right_action_anns[ln] = self._build_inline_action_html("right", hunk.hunk_id)

        ann_flags = FLAG_HIDDEN | FLAG_HIDE_ON_MINIMAP | FLAG_NO_UNDO

        self._write_line_annotations(
            view=self._left,
            key=KEY_MOVE_ANN,
            entries={
                ln: (
                    '<body id="sublime-diff-editor-move" style="margin:0;padding:0;">'
                    + " ".join(parts)
                    + "</body>"
                )
                for ln, parts in left_move_anns.items()
            },
            color=l_scopes["moved_fg"],
            flags=ann_flags,
            on_navigate=self.on_move_navigate,
        )
        self._write_line_annotations(
            view=self._right,
            key=KEY_MOVE_ANN,
            entries={
                ln: (
                    '<body id="sublime-diff-editor-move" style="margin:0;padding:0;">'
                    + " ".join(parts)
                    + "</body>"
                )
                for ln, parts in right_move_anns.items()
            },
            color=r_scopes["moved_fg"],
            flags=ann_flags,
            on_navigate=self.on_move_navigate,
        )
        self._write_line_annotations(
            view=self._left,
            key=KEY_ACTION_ANN,
            entries=left_action_anns,
            color=l_scopes["active_fg"],
            flags=ann_flags,
            on_navigate=self.on_action_navigate,
        )
        self._write_line_annotations(
            view=self._right,
            key=KEY_ACTION_ANN,
            entries=right_action_anns,
            color=r_scopes["active_fg"],
            flags=ann_flags,
            on_navigate=self.on_action_navigate,
        )

    def _write_line_annotations(
        self,
        view: sublime.View,
        key: str,
        entries: Dict[int, str],
        color: str,
        flags: int,
        on_navigate: Optional[Callable[[str], None]],
    ) -> None:
        if not entries:
            view.erase_regions(key)
            return
        max_line = _line_count(view) - 1
        regions: List[sublime.Region] = []
        annotations: List[str] = []
        for ln in sorted(entries.keys()):
            clamped = max(0, min(ln, max_line))
            pt = view.text_point(clamped, 0)
            regions.append(sublime.Region(pt, pt))
            annotations.append(entries[ln])
        view.add_regions(
            key,
            regions,
            "",
            "",
            flags,
            annotations=annotations,
            annotation_color=color,
            on_navigate=on_navigate,
        )

    def _current_folded_ranges(self, view: sublime.View) -> List[FoldRange]:
        ranges: List[FoldRange] = []
        for reg in view.folded_regions():
            s = int(view.rowcol(reg.a)[0])
            e = int(view.rowcol(reg.b)[0])
            ranges.append((s, e))
        return ranges

    def reconcile_folds(self, plan: CommitPlan) -> None:
        """Reconcile symmetric Unchanged Folds while preserving user code folds."""
        if not (self._left.is_valid() and self._right.is_valid()):
            return

        folds = plan_unchanged_folds(
            diff=plan.diff,
            context_lines=self._settings.unchanged_context_lines,
            min_hidden_lines=self._settings.unchanged_min_hidden_lines,
            collapse_enabled=plan.collapse_unchanged,
            sticky_unfolded_keys=self._sticky_unfolded_keys,
            reveal_overrides=self._reveal_overrides,
        )
        self._active_folds = folds

        desired_left: List[FoldRange] = [(f.left_start, f.left_end) for f in folds]
        desired_right: List[FoldRange] = [(f.right_start, f.right_end) for f in folds]

        l_unfold, l_fold = reconcile_user_and_plugin_folds(
            current_folded=self._current_folded_ranges(self._left),
            prev_plugin_folds=list(self._plugin_folds_left.values()),
            desired_plugin_folds=desired_left,
        )
        r_unfold, r_fold = reconcile_user_and_plugin_folds(
            current_folded=self._current_folded_ranges(self._right),
            prev_plugin_folds=list(self._plugin_folds_right.values()),
            desired_plugin_folds=desired_right,
        )

        if l_unfold:
            self._left.unfold([line_region(self._left, s, e) for s, e in l_unfold])
        if l_fold:
            self._left.fold([line_region(self._left, s, e) for s, e in l_fold])
        if r_unfold:
            self._right.unfold([line_region(self._right, s, e) for s, e in r_unfold])
        if r_fold:
            self._right.fold([line_region(self._right, s, e) for s, e in r_fold])

        self._plugin_folds_left = {f.key: (f.left_start, f.left_end) for f in folds}
        self._plugin_folds_right = {f.key: (f.right_start, f.right_end) for f in folds}

        # Render right-edge fold annotations.
        ann_flags = FLAG_HIDDEN | FLAG_HIDE_ON_MINIMAP | FLAG_NO_UNDO
        step = self._settings.unchanged_expand_step
        left_entries: Dict[int, str] = {}
        right_entries: Dict[int, str] = {}
        for fold in folds:
            left_entries[fold.left_start] = _format_fold_annotation_html(fold, "left", step)
            right_entries[fold.right_start] = _format_fold_annotation_html(fold, "right", step)

        self._write_line_annotations(
            view=self._left,
            key=KEY_FOLD_ANN,
            entries=left_entries,
            color="",
            flags=ann_flags,
            on_navigate=self.on_fold_navigate,
        )
        self._write_line_annotations(
            view=self._right,
            key=KEY_FOLD_ANN,
            entries=right_entries,
            color="",
            flags=ann_flags,
            on_navigate=self.on_fold_navigate,
        )

    def check_symmetric_unfold(self) -> Tuple[FoldKey, ...]:
        """Detect plugin-owned folds manually unfolded by the user on either Pane."""
        if not (self._left.is_valid() and self._right.is_valid()):
            return ()
        unfolded: List[FoldKey] = []
        for key, (ls, le) in list(self._plugin_folds_left.items()):
            rl = line_region(self._left, ls, le)
            if not self._left.is_folded(rl):
                unfolded.append(key)
                continue
            r_rng = self._plugin_folds_right.get(key)
            if r_rng is not None:
                rr = line_region(self._right, r_rng[0], r_rng[1])
                if not self._right.is_folded(rr):
                    unfolded.append(key)
        return tuple(unfolded)

    def _visual_height_dip(
        self, view: sublime.View, start_line: int, count: int, line_height: float
    ) -> float:
        if count <= 0:
            return 0.0
        max_line = _line_count(view) - 1
        s = max(0, min(start_line, max_line))
        e = max(s, min(start_line + count - 1, max_line))
        y0 = float(view.text_to_layout(view.text_point(s, 0))[1])
        if e + 1 <= max_line:
            y1 = float(view.text_to_layout(view.text_point(e + 1, 0))[1])
            return max(count * line_height, y1 - y0)
        return max(count * line_height, float(view.layout_extent()[1]) - y0)

    def update_alignment_gaps(self, plan: CommitPlan) -> None:
        """Reconcile calibrated padding-based LAYOUT_BLOCK Alignment Gaps."""
        if not (self._left.is_valid() and self._right.is_valid()):
            return

        if plan.gaps_paused or self._settings.max_alignment_gaps <= 0:
            self._ps_left_gaps.update([])
            self._ps_right_gaps.update([])
            return

        self.calibrate_if_needed()
        lh_l = float(self._left.line_height())
        lh_r = float(self._right.line_height())
        base_lh = max(lh_l, lh_r, 1.0)

        left_heights: Optional[Dict[int, float]] = None
        right_heights: Optional[Dict[int, float]] = None
        if self._left.settings().get("word_wrap") or self._right.settings().get("word_wrap"):
            left_heights = {
                h.hunk_id: self._visual_height_dip(self._left, h.left.start, h.left.count, lh_l)
                for h in plan.diff.hunks
            }
            right_heights = {
                h.hunk_id: self._visual_height_dip(self._right, h.right.start, h.right.count, lh_r)
                for h in plan.diff.hunks
            }

        gaps, gaps_paused = compute_alignment_gaps(
            diff=plan.diff,
            line_height=base_lh,
            max_alignment_gaps=self._settings.max_alignment_gaps,
            left_hunk_heights_dip=left_heights,
            right_hunk_heights_dip=right_heights,
        )
        if gaps_paused:
            self._ps_left_gaps.update([])
            self._ps_right_gaps.update([])
            return

        l_phantoms: List[sublime.Phantom] = []
        r_phantoms: List[sublime.Phantom] = []
        for gap in gaps:
            # Spec §7.1: never attach a LAYOUT_BLOCK phantom to line 0.
            if gap.anchor_line <= 0:
                continue
            if gap.side == "left":
                max_l = _line_count(self._left) - 1
                anchor = max(1, min(gap.anchor_line, max_l))
                pt = self._left.text_point(anchor, 0)
                l_phantoms.append(
                    sublime.Phantom(
                        sublime.Region(pt, pt),
                        build_gap_html(self._left, gap.height_dip, self._overhead_left),
                        sublime.LAYOUT_BLOCK,
                    )
                )
            else:
                max_r = _line_count(self._right) - 1
                anchor = max(1, min(gap.anchor_line, max_r))
                pt = self._right.text_point(anchor, 0)
                r_phantoms.append(
                    sublime.Phantom(
                        sublime.Region(pt, pt),
                        build_gap_html(self._right, gap.height_dip, self._overhead_right),
                        sublime.LAYOUT_BLOCK,
                    )
                )

        self._ps_left_gaps.update(l_phantoms)
        self._ps_right_gaps.update(r_phantoms)

    def rebuild_anchor_map(self, plan: CommitPlan) -> None:
        """Rebuild monotonic piecewise-linear AnchorMap from live text_to_layout() coords."""
        if not (self._left.is_valid() and self._right.is_valid()):
            return
        max_l = _line_count(self._left) - 1
        max_r = _line_count(self._right) - 1
        pairs: List[Tuple[float, float]] = [(0.0, 0.0)]

        for hunk in plan.diff.hunks:
            ls = max(0, min(hunk.left.start, max_l))
            rs = max(0, min(hunk.right.start, max_r))
            ly_s = float(self._left.text_to_layout(self._left.text_point(ls, 0))[1])
            ry_s = float(self._right.text_to_layout(self._right.text_point(rs, 0))[1])
            pairs.append((ly_s, ry_s))

            le = max(0, min(hunk.left.end, max_l))
            re = max(0, min(hunk.right.end, max_r))
            ly_e = float(self._left.text_to_layout(self._left.text_point(le, 0))[1])
            ry_e = float(self._right.text_to_layout(self._right.text_point(re, 0))[1])
            pairs.append((ly_e, ry_e))

        pairs.append((float(self._left.layout_extent()[1]), float(self._right.layout_extent()[1])))
        self._anchor_map = build_anchor_map(pairs)

    def sync_viewport_and_peer(
        self,
        focused_side: Optional[str],
        anchor_line: Optional[int],
        old_anchor_y: Optional[float],
    ) -> None:
        """Pin focused Pane viewport after upstream Alignment Gap updates and sync peer."""
        if (
            focused_side in ("left", "right")
            and anchor_line is not None
            and old_anchor_y is not None
        ):
            view = self._left if focused_side == "left" else self._right
            if view.is_valid():
                max_line = _line_count(view) - 1
                clamped = max(0, min(anchor_line, max_line))
                new_anchor_y = float(view.text_to_layout(view.text_point(clamped, 0))[1])
                cur_x, cur_y = view.viewport_position()
                target_y = compute_viewport_pin(
                    old_anchor_y=old_anchor_y,
                    new_anchor_y=new_anchor_y,
                    current_viewport_y=float(cur_y),
                    layout_height=float(view.layout_extent()[1]),
                    viewport_height=float(view.viewport_extent()[1]),
                )
                if abs(target_y - float(cur_y)) > 0.5:
                    view.set_viewport_position((float(cur_x), target_y), animate=False)

        if self.on_peer_sync is not None:
            self.on_peer_sync(focused_side)

    def update_status_bar(self, left_status: str, right_status: str) -> None:
        """Write Pane status-bar strings only when changed from cached values."""
        changed_l = self._status_cache_left.update(left_status)
        if changed_l is not None and self._left.is_valid():
            self._left.set_status(STATUS_KEY, changed_l)
        changed_r = self._status_cache_right.update(right_status)
        if changed_r is not None and self._right.is_valid():
            self._right.set_status(STATUS_KEY, changed_r)

    def show_moved_block_popup(
        self,
        view: sublime.View,
        move_id: int,
        from_side: str,
    ) -> bool:
        """Display the on-demand Moved Block inner-diff popup (never called on hover)."""
        if self._last_diff is None or not view.is_valid():
            return False
        moved: Optional[MovedBlock] = None
        for mb in self._last_diff.moved_blocks:
            if mb.move_id == move_id:
                moved = mb
                break
        if moved is None:
            return False
        preview = build_moved_diff_preview(self._last_left_text, self._last_right_text, moved)
        scopes = self._get_scopes(view, from_side)
        popup_html = build_moved_popup_html(preview, moved, scopes, from_side)
        view.show_popup(
            popup_html,
            max_width=640,
            on_navigate=self.on_move_navigate,
        )
        return True

    def clear(self) -> None:
        """Remove all regions, phantoms, status keys, and plugin-owned folds."""
        if self._left.is_valid():
            try:
                self._ps_left_gaps.update([])
            except Exception:
                pass
            for key in ALL_REGION_KEYS:
                self._left.erase_regions(key)
            self._left.erase_status(STATUS_KEY)
            for s, e in self._plugin_folds_left.values():
                reg = line_region(self._left, s, e)
                if self._left.is_folded(reg):
                    self._left.unfold(reg)

        if self._right.is_valid():
            try:
                self._ps_right_gaps.update([])
            except Exception:
                pass
            for key in ALL_REGION_KEYS:
                self._right.erase_regions(key)
            self._right.erase_status(STATUS_KEY)
            for s, e in self._plugin_folds_right.values():
                reg = line_region(self._right, s, e)
                if self._right.is_folded(reg):
                    self._right.unfold(reg)

        self._plugin_folds_left.clear()
        self._plugin_folds_right.clear()
        self._active_folds = ()
        self._status_cache_left.reset()
        self._status_cache_right.reset()
        self._anchor_map = build_anchor_map([])


__all__ = [
    "ALL_REGION_KEYS",
    "GAP_PHANTOM_KEY",
    "ICON_ANCHOR",
    "ICON_BAR",
    "ICON_MINUS",
    "ICON_MOVE",
    "ICON_PLUS",
    "KEY_ACTION_ANN",
    "KEY_ACTIVE",
    "KEY_ANCHOR_ZERO",
    "KEY_DEL_INTRALINE",
    "KEY_DEL_LINES",
    "KEY_FOLD_ANN",
    "KEY_INS_INTRALINE",
    "KEY_INS_LINES",
    "KEY_MOVED",
    "KEY_MOVE_ANN",
    "ST4Renderer",
    "STATUS_KEY",
    "build_gap_html",
    "build_moved_popup_html",
    "calibrate_gap_overhead",
    "full_line_region",
    "line_region",
    "resolve_scopes",
    "theme_bg_fg",
]
