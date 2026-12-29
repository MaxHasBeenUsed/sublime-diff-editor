"""Behavioral unit tests for ST4 command visibility in Context.sublime-menu."""

import importlib
import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

import pytest

from plugin.core.diff_engine.types import DiffResult, Hunk, LineSpan, MovedBlock
from plugin.core.folding import UnchangedFold

ROOT = Path(__file__).resolve().parents[2]
CONTEXT_MENU_PATH = ROOT / "plugin" / "Context.sublime-menu"


def _class_name_to_command_id(class_name: str) -> str:
    base = class_name[:-7] if class_name.endswith("Command") else class_name
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", base)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _context_menu_command_ids() -> List[str]:
    data = json.loads(CONTEXT_MENU_PATH.read_text(encoding="utf-8"))
    submenu = next(item for item in data if item.get("id") == "sublime-diff-editor-context")
    return [
        child["command"]
        for child in submenu["children"]
        if isinstance(child, dict) and isinstance(child.get("command"), str)
    ]


class _FakeRegion:
    def __init__(self, a: int, b: int) -> None:
        self.a = a
        self.b = b

    def empty(self) -> bool:
        return self.a == self.b


class _FakeView:
    def __init__(
        self,
        view_id: int,
        file_name: Optional[str] = None,
        selections: Optional[List[_FakeRegion]] = None,
        read_only: bool = False,
    ) -> None:
        self._id = view_id
        self._file_name = file_name
        self._selections = selections if selections is not None else [_FakeRegion(0, 0)]
        self._read_only = read_only

    def id(self) -> int:
        return self._id

    def file_name(self) -> Optional[str]:
        return self._file_name

    def sel(self) -> List[_FakeRegion]:
        return self._selections

    def is_read_only(self) -> bool:
        return self._read_only

    def is_valid(self) -> bool:
        return True


class _FakeWindow:
    def __init__(self, window_id: int, active: Optional[_FakeView]) -> None:
        self._id = window_id
        self._active = active

    def id(self) -> int:
        return self._id

    def active_view(self) -> Optional[_FakeView]:
        return self._active

    def views_in_group(self, group: int) -> List[_FakeView]:
        return [self._active] if self._active is not None else []

    def is_valid(self) -> bool:
        return True


def _build_session_handle(
    window: _FakeWindow,
    left_view: _FakeView,
    right_view: _FakeView,
    moved_blocks: Tuple[MovedBlock, ...] = (),
    active_folds: Tuple[UnchangedFold, ...] = (),
) -> Any:
    diff = DiffResult(
        hunks=(
            Hunk(
                hunk_id=1,
                left=LineSpan(0, 1),
                right=LineSpan(0, 1),
                kind="modify",
            ),
        ),
        moved_blocks=moved_blocks,
        left_line_count=5,
        right_line_count=5,
        left_trailing_newline=True,
        right_trailing_newline=True,
    )
    controller = SimpleNamespace(last_diff_result=diff, focused_side="left")
    renderer = SimpleNamespace(active_folds=active_folds)

    class _FakeHandle:
        def __init__(self) -> None:
            self.session_id = "sess-vis"
            self.window = window
            self.left_view = left_view
            self.right_view = right_view
            self.controller = controller
            self.renderer = renderer
            self.is_closing = False

        def is_valid(self) -> bool:
            return True

        def view_for_side(self, side: str) -> _FakeView:
            return self.left_view if side == "left" else self.right_view

        def side_for_view(self, view_id: int) -> Optional[str]:
            if view_id == self.left_view.id():
                return "left"
            if view_id == self.right_view.id():
                return "right"
            return None

        def origin_view_ids(self) -> List[int]:
            return []

    return _FakeHandle()


def _register_handle(registry: Any, handle: Any) -> None:
    registry.register(handle)


@pytest.fixture
def st4_commands(monkeypatch: pytest.MonkeyPatch) -> Iterator[Tuple[Any, Any, Dict[str, Any]]]:
    preexisting_st4 = {name for name in sys.modules if name.startswith("plugin.st4")}

    sublime = types.ModuleType("sublime")
    for cls_name in (
        "View",
        "Window",
        "Edit",
        "Region",
        "Phantom",
        "PhantomSet",
        "Settings",
        "Sheet",
    ):
        setattr(sublime, cls_name, type(cls_name, (), {}))
    sublime.OP_EQUAL = 0  # type: ignore[attr-defined]
    sublime.OP_NOT_EQUAL = 1  # type: ignore[attr-defined]
    sublime.LAYOUT_BLOCK = 2  # type: ignore[attr-defined]
    sublime.RegionFlags = type("RegionFlags", (), {})  # type: ignore[attr-defined]
    sublime.NewFileFlags = type("NewFileFlags", (), {})  # type: ignore[attr-defined]

    class _ApplicationCommand:
        pass

    class _WindowCommand:
        def __init__(self, window: Any) -> None:
            self.window = window

    class _TextCommand:
        def __init__(self, view: Any) -> None:
            self.view = view

    class _EventListener:
        pass

    sublime_plugin = types.ModuleType("sublime_plugin")
    sublime_plugin.ApplicationCommand = _ApplicationCommand  # type: ignore[attr-defined]
    sublime_plugin.WindowCommand = _WindowCommand  # type: ignore[attr-defined]
    sublime_plugin.TextCommand = _TextCommand  # type: ignore[attr-defined]
    sublime_plugin.EventListener = _EventListener  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "sublime", sublime)
    monkeypatch.setitem(sys.modules, "sublime_plugin", sublime_plugin)

    try:
        commands_mod = importlib.import_module("plugin.st4.commands")
        registry_mod = importlib.import_module("plugin.st4.registry")
        registry_mod.get_registry().clear()

        cmd_map: Dict[str, Any] = {}
        for name in commands_mod.__all__:
            obj = getattr(commands_mod, name)
            if isinstance(obj, type) and name.endswith("Command"):
                cmd_map[_class_name_to_command_id(name)] = obj

        yield commands_mod, registry_mod, cmd_map
    finally:
        if "plugin.st4.registry" in sys.modules:
            sys.modules["plugin.st4.registry"].get_registry().clear()
        for name in list(sys.modules):
            if (
                name.startswith("plugin.st4")
                and name not in preexisting_st4
                and name != "plugin.st4.worker"
            ):
                sys.modules.pop(name, None)


def _instantiate_command(cmd_cls: Any, window: _FakeWindow, view: _FakeView, base_mod: Any) -> Any:
    if issubclass(cmd_cls, base_mod.WindowCommand):
        return cmd_cls(window)
    if issubclass(cmd_cls, base_mod.TextCommand):
        return cmd_cls(view)
    return cmd_cls()


def _visible_in_context_menu(
    cmd_map: Dict[str, Any], window: _FakeWindow, view: _FakeView
) -> Set[str]:
    sublime_plugin = sys.modules["sublime_plugin"]
    visible: Set[str] = set()
    for cmd_id in _context_menu_command_ids():
        inst = _instantiate_command(cmd_map[cmd_id], window, view, sublime_plugin)
        is_vis = getattr(inst, "is_visible", lambda: True)
        if is_vis():
            visible.add(cmd_id)
    return visible


@pytest.mark.unit
def test_normal_saved_file_shows_only_compare_entry_points(
    st4_commands: Tuple[Any, Any, Dict[str, Any]], tmp_path: Path
) -> None:
    _commands_mod, _registry_mod, cmd_map = st4_commands
    f = tmp_path / "sample.py"
    f.write_text("print('hi')\n", encoding="utf-8")
    view = _FakeView(1, file_name=str(f), selections=[_FakeRegion(0, 0)])
    window = _FakeWindow(10, view)

    assert _visible_in_context_menu(cmd_map, window, view) == {
        "sublime_diff_editor_compare_active_with",
        "sublime_diff_editor_compare_with_saved",
    }


@pytest.mark.unit
def test_normal_untitled_buffer_hides_compare_with_saved(
    st4_commands: Tuple[Any, Any, Dict[str, Any]],
) -> None:
    _commands_mod, _registry_mod, cmd_map = st4_commands
    view = _FakeView(2, file_name=None, selections=[_FakeRegion(0, 0)])
    window = _FakeWindow(11, view)

    assert _visible_in_context_menu(cmd_map, window, view) == {
        "sublime_diff_editor_compare_active_with",
    }


@pytest.mark.unit
def test_single_selection_adds_mark_selection_only(
    st4_commands: Tuple[Any, Any, Dict[str, Any]], tmp_path: Path
) -> None:
    _commands_mod, _registry_mod, cmd_map = st4_commands
    f = tmp_path / "single.py"
    f.write_text("alpha\nbeta\n", encoding="utf-8")
    view = _FakeView(3, file_name=str(f), selections=[_FakeRegion(0, 5)])
    window = _FakeWindow(12, view)

    assert _visible_in_context_menu(cmd_map, window, view) == {
        "sublime_diff_editor_compare_active_with",
        "sublime_diff_editor_compare_with_saved",
        "sublime_diff_editor_mark_selection",
    }


@pytest.mark.unit
def test_two_selections_add_mark_and_compare_selections(
    st4_commands: Tuple[Any, Any, Dict[str, Any]], tmp_path: Path
) -> None:
    _commands_mod, _registry_mod, cmd_map = st4_commands
    f = tmp_path / "double.py"
    f.write_text("alpha\nbeta\n", encoding="utf-8")
    view = _FakeView(4, file_name=str(f), selections=[_FakeRegion(0, 5), _FakeRegion(6, 10)])
    window = _FakeWindow(13, view)

    assert _visible_in_context_menu(cmd_map, window, view) == {
        "sublime_diff_editor_compare_active_with",
        "sublime_diff_editor_compare_with_saved",
        "sublime_diff_editor_mark_selection",
        "sublime_diff_editor_compare_selections",
    }


@pytest.mark.unit
def test_staged_source_adds_compare_with_selected(
    st4_commands: Tuple[Any, Any, Dict[str, Any]], tmp_path: Path
) -> None:
    _commands_mod, registry_mod, cmd_map = st4_commands
    f = tmp_path / "staged.py"
    f.write_text("x = 1\n", encoding="utf-8")
    registry_mod.get_registry().set_staged(
        registry_mod.StagedComparisonSource(source_kind="file", file_name=str(f), label="staged.py")
    )
    view = _FakeView(5, file_name=str(f), selections=[_FakeRegion(0, 0)])
    window = _FakeWindow(14, view)

    assert _visible_in_context_menu(cmd_map, window, view) == {
        "sublime_diff_editor_compare_active_with",
        "sublime_diff_editor_compare_with_saved",
        "sublime_diff_editor_compare_with_selected",
    }


@pytest.mark.unit
def test_active_diff_session_without_moves_or_folds_hides_move_and_expand_fold_items(
    st4_commands: Tuple[Any, Any, Dict[str, Any]], tmp_path: Path
) -> None:
    _commands_mod, registry_mod, cmd_map = st4_commands
    left_file = tmp_path / "left.py"
    right_file = tmp_path / "right.py"
    left_file.write_text("a\n", encoding="utf-8")
    right_file.write_text("b\n", encoding="utf-8")
    left_view = _FakeView(20, file_name=str(left_file))
    right_view = _FakeView(21, file_name=str(right_file))
    window = _FakeWindow(200, left_view)
    _register_handle(
        registry_mod.get_registry(), _build_session_handle(window, left_view, right_view)
    )

    assert _visible_in_context_menu(cmd_map, window, left_view) == {
        "sublime_diff_editor_compare_active_with",
        "sublime_diff_editor_compare_with_saved",
        "sublime_diff_editor_copy_hunk_right",
        "sublime_diff_editor_copy_hunk_left",
        "sublime_diff_editor_revert_hunk",
        "sublime_diff_editor_copy_all_right",
        "sublime_diff_editor_copy_all_left",
        "sublime_diff_editor_refold_unchanged",
    }


@pytest.mark.unit
def test_active_diff_session_with_moves_folds_and_readonly_left(
    st4_commands: Tuple[Any, Any, Dict[str, Any]], tmp_path: Path
) -> None:
    _commands_mod, registry_mod, cmd_map = st4_commands
    left_file = tmp_path / "left_ro.py"
    right_file = tmp_path / "right_rw.py"
    left_file.write_text("a\n", encoding="utf-8")
    right_file.write_text("b\n", encoding="utf-8")
    left_view = _FakeView(30, file_name=str(left_file), read_only=True)
    right_view = _FakeView(31, file_name=str(right_file), read_only=False)
    window = _FakeWindow(300, left_view)
    move = MovedBlock(
        move_id=1,
        left=LineSpan(0, 2),
        right=LineSpan(2, 4),
        is_exact=True,
        is_reindented_only=False,
        src_hunk_id=1,
        dst_hunk_id=1,
    )
    fold = UnchangedFold(
        fold_id="f1",
        left_start=0,
        left_end=4,
        right_start=0,
        right_end=4,
        kind="interior",
    )
    _register_handle(
        registry_mod.get_registry(),
        _build_session_handle(
            window, left_view, right_view, moved_blocks=(move,), active_folds=(fold,)
        ),
    )

    visible = _visible_in_context_menu(cmd_map, window, left_view)
    assert visible == {
        "sublime_diff_editor_compare_active_with",
        "sublime_diff_editor_compare_with_saved",
        "sublime_diff_editor_copy_hunk_right",
        "sublime_diff_editor_copy_hunk_left",
        "sublime_diff_editor_revert_hunk",
        "sublime_diff_editor_copy_all_right",
        "sublime_diff_editor_copy_all_left",
        "sublime_diff_editor_jump_moved_counterpart",
        "sublime_diff_editor_show_moved_changes",
        "sublime_diff_editor_copy_inner_changes_right",
        "sublime_diff_editor_copy_inner_changes_left",
        "sublime_diff_editor_apply_move_left",
        "sublime_diff_editor_revert_move_right",
        "sublime_diff_editor_expand_fold_at_cursor",
        "sublime_diff_editor_expand_fold_above",
        "sublime_diff_editor_expand_fold_below",
        "sublime_diff_editor_expand_all_folds",
        "sublime_diff_editor_refold_unchanged",
    }

    copy_left = cmd_map["sublime_diff_editor_copy_hunk_left"](window)
    assert copy_left.is_visible() is True
    assert copy_left.is_enabled() is False
