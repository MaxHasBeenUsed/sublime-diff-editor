"""Behavioral unit tests for safe Diff Session window and single-Pane closure."""

import importlib
import sys
import types
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import pytest

from plugin.core.session_state import (
    SOURCE_KIND_BRIDGE_PROXY,
    SOURCE_KIND_FILE,
    SOURCE_KIND_SAVED_SNAPSHOT,
    BridgeProxyState,
    SessionLifecycleState,
)


class _FakeSettings:
    def __init__(self) -> None:
        self._data: Dict[str, Any] = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value

    def erase(self, key: str) -> None:
        self._data.pop(key, None)


class _FakeRegion:
    def __init__(self, a: int, b: int) -> None:
        self.a = a
        self.b = b


class _FakeView:
    def __init__(self, view_id: int, name: str = "", valid: bool = True) -> None:
        self._id = view_id
        self._name = name
        self._valid = valid
        self._settings = _FakeSettings()
        self.erased_regions: List[str] = []
        self.erased_statuses: List[str] = []
        self.unfolded: List[Any] = []

    def id(self) -> int:
        return self._id

    def name(self) -> str:
        return self._name

    def file_name(self) -> Optional[str]:
        return None

    def is_valid(self) -> bool:
        return self._valid

    def settings(self) -> _FakeSettings:
        return self._settings

    def size(self) -> int:
        return 10

    def rowcol(self, pt: int) -> Tuple[int, int]:
        return (0, pt)

    def text_point(self, row: int, col: int) -> int:
        return 0

    def line(self, pt: int) -> _FakeRegion:
        return _FakeRegion(0, 5)

    def erase_regions(self, key: str) -> None:
        self.erased_regions.append(key)

    def erase_status(self, key: str) -> None:
        self.erased_statuses.append(key)

    def is_folded(self, reg: Any) -> bool:
        return False

    def unfold(self, reg: Any) -> None:
        self.unfolded.append(reg)


class _FakeWindow:
    def __init__(self, window_id: int, valid: bool = True) -> None:
        self._id = window_id
        self._valid = valid
        self.commands: List[Tuple[str, Any]] = []
        self.layouts: List[Dict[str, Any]] = []

    def id(self) -> int:
        return self._id

    def is_valid(self) -> bool:
        return self._valid

    def active_view(self) -> Optional[_FakeView]:
        return None

    def run_command(self, cmd: str, args: Any = None) -> None:
        self.commands.append((cmd, args))

    def set_layout(self, layout: Dict[str, Any]) -> None:
        self.layouts.append(layout)


class _FakeScrollSync:
    def __init__(self) -> None:
        self.stop_calls = 0

    def stop(self) -> None:
        self.stop_calls += 1


class _FakeController:
    def __init__(self) -> None:
        self.is_swapping = False
        self.lifecycle_state = SessionLifecycleState.ACTIVE
        self.begin_closing_calls = 0
        self.close_calls: List[str] = []

    def begin_closing(self) -> None:
        if self.lifecycle_state in (SessionLifecycleState.CLOSING, SessionLifecycleState.CLOSED):
            return
        self.begin_closing_calls += 1
        self.lifecycle_state = SessionLifecycleState.CLOSING

    def close(self, reason: str = "") -> None:
        if self.lifecycle_state == SessionLifecycleState.CLOSED:
            return
        self.begin_closing()
        self.close_calls.append(reason)
        self.lifecycle_state = SessionLifecycleState.CLOSED


class _CloseEnv:
    def __init__(self) -> None:
        self.windows: List[_FakeWindow] = []
        self.timeouts: List[Tuple[Callable[[], None], int]] = []
        self.yes_no_cancel_result: int = 0
        self.yes_no_cancel_calls: List[str] = []
        self.ok_cancel_result: bool = False
        self.ok_cancel_calls: List[str] = []
        self.status_messages: List[str] = []
        self.phantom_updates: List[Tuple[int, List[Any]]] = []

    def drain_timeouts(self) -> None:
        while self.timeouts:
            cb, _delay = self.timeouts.pop(0)
            cb()


@pytest.fixture()
def st4_close_env() -> Iterator[Tuple[_CloseEnv, Any, Any, Any, Any]]:
    env = _CloseEnv()

    class _FakePhantomSet:
        def __init__(self, view: _FakeView, key: str) -> None:
            self._view = view
            self._key = key

        def update(self, phantoms: List[Any]) -> None:
            env.phantom_updates.append((self._view.id(), list(phantoms)))

    fake_sublime = types.ModuleType("sublime")
    fake_sublime.View = object  # type: ignore[attr-defined]
    fake_sublime.Window = object  # type: ignore[attr-defined]
    fake_sublime.DIALOG_CANCEL = 0  # type: ignore[attr-defined]
    fake_sublime.DIALOG_YES = 1  # type: ignore[attr-defined]
    fake_sublime.DIALOG_NO = 2  # type: ignore[attr-defined]
    fake_sublime.OP_EQUAL = 0  # type: ignore[attr-defined]
    fake_sublime.OP_NOT_EQUAL = 1  # type: ignore[attr-defined]
    fake_sublime.Region = _FakeRegion  # type: ignore[attr-defined]
    fake_sublime.PhantomSet = _FakePhantomSet  # type: ignore[attr-defined]
    fake_sublime.RegionFlags = SimpleNamespace(  # type: ignore[attr-defined]
        HIDE_ON_MINIMAP=2,
        DRAW_NO_FILL=32,
        DRAW_NO_OUTLINE=256,
        DRAW_SOLID_UNDERLINE=512,
        HIDDEN=128,
        NO_UNDO=8192,
    )
    fake_sublime.NewFileFlags = SimpleNamespace(FORCE_GROUP=8)  # type: ignore[attr-defined]
    fake_sublime.windows = lambda: list(env.windows)  # type: ignore[attr-defined]
    fake_sublime.set_timeout = lambda cb, delay=0: env.timeouts.append((cb, delay))  # type: ignore[attr-defined]
    fake_sublime.status_message = lambda msg: env.status_messages.append(msg)  # type: ignore[attr-defined]

    def _yes_no_cancel(msg: str, yes_title: str = "", no_title: str = "") -> int:
        env.yes_no_cancel_calls.append(msg)
        return env.yes_no_cancel_result

    def _ok_cancel(msg: str, ok_title: str = "") -> bool:
        env.ok_cancel_calls.append(msg)
        return env.ok_cancel_result

    fake_sublime.yes_no_cancel_dialog = _yes_no_cancel  # type: ignore[attr-defined]
    fake_sublime.ok_cancel_dialog = _ok_cancel  # type: ignore[attr-defined]

    fake_plugin = types.ModuleType("sublime_plugin")

    class _Base:
        pass

    fake_plugin.EventListener = _Base  # type: ignore[attr-defined]
    fake_plugin.TextCommand = _Base  # type: ignore[attr-defined]
    fake_plugin.WindowCommand = _Base  # type: ignore[attr-defined]

    st4_names = [
        "plugin.st4.worker",
        "plugin.st4.registry",
        "plugin.st4.renderer",
        "plugin.st4.scroll_sync",
        "plugin.st4.bridge",
        "plugin.st4.host",
        "plugin.st4.listeners",
        "plugin.st4.commands",
    ]
    saved_modules: Dict[str, Optional[types.ModuleType]] = {
        name: sys.modules.get(name) for name in ["sublime", "sublime_plugin"] + st4_names
    }

    sys.modules["sublime"] = fake_sublime
    sys.modules["sublime_plugin"] = fake_plugin
    for name in st4_names:
        sys.modules.pop(name, None)

    registry_mod = importlib.import_module("plugin.st4.registry")
    renderer_mod = importlib.import_module("plugin.st4.renderer")
    host_mod = importlib.import_module("plugin.st4.host")
    listeners_mod = importlib.import_module("plugin.st4.listeners")

    registry_mod.get_registry().clear()
    try:
        yield env, registry_mod, renderer_mod, host_mod, listeners_mod
    finally:
        registry_mod.get_registry().clear()
        for name, mod in saved_modules.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod


def _register_session(
    env: _CloseEnv,
    registry_mod: Any,
    session_id: str = "sess-1",
    left_source_kind: str = SOURCE_KIND_FILE,
    right_source_kind: str = SOURCE_KIND_FILE,
    left_proxy: Optional[BridgeProxyState] = None,
    right_proxy: Optional[BridgeProxyState] = None,
) -> Tuple[Any, _FakeWindow, _FakeWindow, _FakeView, _FakeView, _FakeController, _FakeScrollSync]:
    main_win = _FakeWindow(1)
    diff_win = _FakeWindow(2)
    env.windows.extend([main_win, diff_win])

    left_view = _FakeView(10, name="left.txt")
    right_view = _FakeView(20, name="right.txt")
    controller = _FakeController()
    scroll_sync = _FakeScrollSync()

    handle = registry_mod.DiffSessionHandle(
        session_id=session_id,
        window=diff_win,
        left_view=left_view,
        right_view=right_view,
        left_adapter=registry_mod.ST4ViewAdapter(left_view),
        right_adapter=registry_mod.ST4ViewAdapter(right_view),
        window_adapter=registry_mod.ST4WindowAdapter(diff_win),
        controller=controller,
        renderer=SimpleNamespace(clear=lambda: None),
        scroll_sync=scroll_sync,
        left_source_kind=left_source_kind,
        right_source_kind=right_source_kind,
        left_proxy=left_proxy,
        right_proxy=right_proxy,
    )
    registry_mod.get_registry().register(handle)
    return handle, main_win, diff_win, left_view, right_view, controller, scroll_sync


@pytest.mark.parametrize(
    ("left_kind", "right_kind"),
    [
        (SOURCE_KIND_FILE, SOURCE_KIND_FILE),
        (SOURCE_KIND_SAVED_SNAPSHOT, SOURCE_KIND_BRIDGE_PROXY),
    ],
)
def test_on_pre_close_window_on_diff_window_never_calls_close_window_or_set_layout(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
    left_kind: str,
    right_kind: str,
) -> None:
    env, registry_mod, _renderer_mod, _host_mod, listeners_mod = st4_close_env
    right_proxy = (
        BridgeProxyState(
            origin_view_id=99,
            origin_file_name="/tmp/a.py",
            baseline_change_count=1,
            baseline_hash="abc",
            local_dirty=False,
        )
        if right_kind == SOURCE_KIND_BRIDGE_PROXY
        else None
    )
    handle, main_win, diff_win, left_view, right_view, controller, scroll_sync = _register_session(
        env,
        registry_mod,
        left_source_kind=left_kind,
        right_source_kind=right_kind,
        right_proxy=right_proxy,
    )
    listener = listeners_mod.SublimeDiffEditorEventListener()

    listener.on_pre_close_window(diff_win)
    assert handle.is_closing is True
    assert scroll_sync.stop_calls == 1
    assert controller.begin_closing_calls == 1
    assert controller.lifecycle_state == SessionLifecycleState.CLOSING
    assert registry_mod.get_registry().get_by_session(handle.session_id) is None

    # ST4 subsequently fires on_pre_close / on_close for both panes in the closing window.
    listener.on_pre_close(left_view)
    listener.on_pre_close(right_view)
    listener.on_close(left_view)
    listener.on_close(right_view)

    assert diff_win.commands == []
    assert diff_win.layouts == []
    assert main_win.commands == []
    assert main_win.layouts == []

    # Simulate ST4 having closed the diff window before deferred cleanup runs.
    diff_win._valid = False
    left_view._valid = False
    right_view._valid = False
    env.windows.remove(diff_win)
    env.drain_timeouts()

    assert controller.lifecycle_state == SessionLifecycleState.CLOSED
    assert diff_win.commands == []
    assert diff_win.layouts == []
    assert main_win.commands == []
    assert main_win.layouts == []


def test_single_pane_close_without_pre_close_window_defers_and_skips_closed_window(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
) -> None:
    env, registry_mod, _renderer_mod, _host_mod, listeners_mod = st4_close_env
    handle, main_win, diff_win, left_view, right_view, controller, scroll_sync = _register_session(
        env,
        registry_mod,
        left_source_kind=SOURCE_KIND_FILE,
        right_source_kind=SOURCE_KIND_SAVED_SNAPSHOT,
    )
    listener = listeners_mod.SublimeDiffEditorEventListener()

    listener.on_pre_close(left_view)
    # Zero synchronous window mutations inside on_pre_close.
    assert handle.is_closing is True
    assert scroll_sync.stop_calls == 1
    assert controller.begin_closing_calls == 1
    assert diff_win.commands == []
    assert diff_win.layouts == []
    assert main_win.commands == []

    # Simulate window teardown completing before set_timeout(0) runs.
    diff_win._valid = False
    left_view._valid = False
    right_view._valid = False
    env.windows.remove(diff_win)
    env.drain_timeouts()

    assert controller.lifecycle_state == SessionLifecycleState.CLOSED
    assert diff_win.commands == []
    assert diff_win.layouts == []
    assert main_win.commands == []


def test_single_pane_close_file_remaining_collapses_after_timeout(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
) -> None:
    env, registry_mod, _renderer_mod, host_mod, listeners_mod = st4_close_env
    _handle, main_win, diff_win, left_view, _right_view, controller, _ss = _register_session(
        env,
        registry_mod,
        left_source_kind=SOURCE_KIND_FILE,
        right_source_kind=SOURCE_KIND_FILE,
    )
    listener = listeners_mod.SublimeDiffEditorEventListener()

    listener.on_pre_close(left_view)
    assert diff_win.layouts == []
    assert diff_win.commands == []

    left_view._valid = False
    env.drain_timeouts()

    assert controller.lifecycle_state == SessionLifecycleState.CLOSED
    assert diff_win.layouts == [host_mod.SINGLE_COLUMN_LAYOUT]
    assert diff_win.commands == []
    assert main_win.commands == []


@pytest.mark.parametrize("remaining_kind", [SOURCE_KIND_BRIDGE_PROXY, SOURCE_KIND_SAVED_SNAPSHOT])
def test_single_pane_close_clean_proxy_or_snapshot_closes_diff_window_after_timeout(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
    remaining_kind: str,
) -> None:
    env, registry_mod, _renderer_mod, _host_mod, listeners_mod = st4_close_env
    right_proxy = (
        BridgeProxyState(
            origin_view_id=99,
            origin_file_name="/tmp/a.py",
            baseline_change_count=1,
            baseline_hash="abc",
            local_dirty=False,
        )
        if remaining_kind == SOURCE_KIND_BRIDGE_PROXY
        else None
    )
    _handle, main_win, diff_win, left_view, _right_view, controller, _ss = _register_session(
        env,
        registry_mod,
        left_source_kind=SOURCE_KIND_FILE,
        right_source_kind=remaining_kind,
        right_proxy=right_proxy,
    )
    listener = listeners_mod.SublimeDiffEditorEventListener()

    listener.on_pre_close(left_view)
    assert diff_win.commands == []
    assert diff_win.layouts == []

    left_view._valid = False
    env.drain_timeouts()

    assert controller.lifecycle_state == SessionLifecycleState.CLOSED
    assert diff_win.commands == [("close_window", None)]
    assert diff_win.layouts == []
    assert main_win.commands == []


def test_single_pane_close_dirty_proxy_cancel_collapses_to_single_column(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
) -> None:
    env, registry_mod, _renderer_mod, host_mod, listeners_mod = st4_close_env
    env.yes_no_cancel_result = 0  # DIALOG_CANCEL
    right_proxy = BridgeProxyState(
        origin_view_id=99,
        origin_file_name="/tmp/a.py",
        baseline_change_count=1,
        baseline_hash="abc",
        local_dirty=True,
    )
    _handle, main_win, diff_win, left_view, _right_view, controller, _ss = _register_session(
        env,
        registry_mod,
        left_source_kind=SOURCE_KIND_FILE,
        right_source_kind=SOURCE_KIND_BRIDGE_PROXY,
        right_proxy=right_proxy,
    )
    listener = listeners_mod.SublimeDiffEditorEventListener()

    listener.on_pre_close(left_view)
    assert env.yes_no_cancel_calls == []
    assert diff_win.commands == []
    assert diff_win.layouts == []

    left_view._valid = False
    env.drain_timeouts()

    assert len(env.yes_no_cancel_calls) == 1
    assert controller.lifecycle_state == SessionLifecycleState.CLOSED
    assert diff_win.layouts == [host_mod.SINGLE_COLUMN_LAYOUT]
    assert diff_win.commands == []
    assert main_win.commands == []


def test_on_window_command_close_window_routes_only_dirty_proxy(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
) -> None:
    env, registry_mod, _renderer_mod, _host_mod, listeners_mod = st4_close_env
    right_proxy = BridgeProxyState(
        origin_view_id=99,
        origin_file_name="/tmp/a.py",
        baseline_change_count=1,
        baseline_hash="abc",
        local_dirty=False,
    )
    _handle, main_win, diff_win, _l, _r, _c, _ss = _register_session(
        env,
        registry_mod,
        right_source_kind=SOURCE_KIND_BRIDGE_PROXY,
        right_proxy=right_proxy,
    )
    listener = listeners_mod.SublimeDiffEditorEventListener()

    assert listener.on_window_command(main_win, "close_window", None) is None
    assert listener.on_window_command(diff_win, "close_window", None) is None

    right_proxy.local_dirty = True
    assert listener.on_window_command(diff_win, "close_window", None) == (
        "sublime_diff_editor_close_session",
        {},
    )


def test_close_diff_session_defers_close_window_and_skips_removed_window(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
) -> None:
    env, registry_mod, _renderer_mod, host_mod, _listeners_mod = st4_close_env
    handle, main_win, diff_win, _l, _r, controller, _ss = _register_session(env, registry_mod)

    assert host_mod.close_diff_session(handle, prompt_dirty=False) is True
    assert controller.lifecycle_state == SessionLifecycleState.CLOSED
    assert diff_win.commands == []

    # Removing window before timeout fires prevents calling close_window on wrong/dead window.
    env.windows.remove(diff_win)
    env.drain_timeouts()
    assert diff_win.commands == []
    assert main_win.commands == []


def test_renderer_clear_skips_phantom_update_on_invalid_view(
    st4_close_env: Tuple[_CloseEnv, Any, Any, Any, Any],
) -> None:
    env, _registry_mod, renderer_mod, _host_mod, _listeners_mod = st4_close_env
    from plugin.core.session_state import Settings

    left_view = _FakeView(10, valid=False)
    right_view = _FakeView(20, valid=True)
    renderer = renderer_mod.ST4Renderer(
        left_view=left_view,
        right_view=right_view,
        settings=Settings(),
    )

    renderer.clear()
    assert env.phantom_updates == [(20, [])]
    assert left_view.erased_regions == []
    assert right_view.erased_regions != []
