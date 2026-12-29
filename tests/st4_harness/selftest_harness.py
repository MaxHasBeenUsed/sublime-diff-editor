"""Dev-only Sublime Text 4 automated self-test harness (excluded from .sublime-package).

Exercises the six Spec §12.4 checks using only public ST4 APIs and shipped
SublimeDiffEditor commands with zero test-only seams inside plugin/.
"""

import os
import tempfile
from typing import Any, Callable, Dict, List, Optional, Tuple

import sublime
import sublime_plugin

SESSION_METADATA_KEY = "sublime_diff_editor.session"
PROBE_SCOPES: Tuple[str, ...] = (
    "diff.deleted",
    "diff.inserted",
    "diff.deleted.char",
    "diff.inserted.char",
    "region.purplish",
    "region.bluish",
    "markup.deleted",
    "markup.inserted",
)


def _region_flags_no_undo() -> int:
    region_flags = getattr(sublime, "RegionFlags", None)
    if region_flags is not None:
        return int(region_flags.NO_UNDO)
    return int(getattr(sublime, "NO_UNDO", 8192))


def _layout_block() -> int:
    return int(sublime.LAYOUT_BLOCK)


def _query_context_value(view: sublime.View, key: str) -> Optional[bool]:
    listeners = sublime_plugin.all_callbacks.get("on_query_context", [])
    op = getattr(sublime, "OP_EQUAL", 0)
    for listener in listeners:
        try:
            result = listener.on_query_context(view, key, op, True, False)
        except Exception:
            continue
        if result is not None:
            return bool(result)
    return None


def _close_window_cleanly(window: Optional[sublime.Window]) -> None:
    if window is None:
        return
    for view in list(window.views()):
        view.set_scratch(True)
    window.run_command("close_window")


def _new_scratch_window() -> Tuple[sublime.Window, sublime.View]:
    sublime.run_command("new_window")
    window = sublime.active_window()
    view = window.new_file()
    view.set_scratch(True)
    return window, view


def _write_report(results: List[Tuple[str, bool, str]]) -> None:
    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    lines: List[str] = [
        "Sublime Diff Editor — ST4 Self-Test Report",
        f"ST4 Build: {sublime.version()} ({sublime.platform()}/{sublime.arch()})",
        f"Summary: {passed}/{total} PASSED",
        "",
    ]
    for name, ok, detail in results:
        status = "PASS" if ok else "FAIL"
        lines.append(f"[{status}] {name}: {detail}")

    report_text = "\n".join(lines) + "\n"
    print(report_text)

    window = sublime.active_window()
    report_view = window.new_file()
    report_view.set_name("SublimeDiffEditor Self-Test Report")
    report_view.set_scratch(True)
    report_view.run_command("append", {"characters": report_text})
    report_view.set_read_only(True)


def _check_calibrated_gap_drift() -> Tuple[bool, str]:
    """Check 1: Calibrated padding-based LAYOUT_BLOCK Alignment Gap drift <= 0.5 DIP."""
    window, view = _new_scratch_window()
    try:
        text = "".join(f"line {i}\n" for i in range(60))
        view.run_command("append", {"characters": text})
        line_h = float(view.line_height())
        if line_h <= 0.0:
            return False, f"invalid line_height={line_h}"

        probe_pt = view.text_point(50, 0)
        before_y = float(view.text_to_layout(probe_pt)[1])

        pset = sublime.PhantomSet(view, "selftest_gap_probe")
        cal_html = f'<div style="padding-top: {line_h:.4f}px; font-size: 0px;"></div>'
        cal_pt = view.text_point(5, 0)
        pset.update([sublime.Phantom(sublime.Region(cal_pt, cal_pt), cal_html, _layout_block())])
        after_cal_y = float(view.text_to_layout(probe_pt)[1])
        overhead = (after_cal_y - before_y) - line_h

        gap_lines = 3
        gap_count = 20
        target_pad = max(0.0, (gap_lines * line_h) - overhead)
        html = f'<div style="padding-top: {target_pad:.4f}px; font-size: 0px;"></div>'
        phantoms: List[sublime.Phantom] = []
        for idx in range(gap_count):
            pt = view.text_point(1 + idx * 2, 0)
            phantoms.append(sublime.Phantom(sublime.Region(pt, pt), html, _layout_block()))
        pset.update(phantoms)

        final_y = float(view.text_to_layout(probe_pt)[1])
        expected_delta = gap_count * gap_lines * line_h
        actual_delta = final_y - before_y
        drift = abs(actual_delta - expected_delta)
        pset.update([])
        ok = drift <= 0.5
        detail = (
            f"overhead={overhead:.2f} DIP, expected={expected_delta:.2f}, "
            f"actual={actual_delta:.2f}, drift={drift:.3f} DIP (limit 0.500)"
        )
        return ok, detail
    finally:
        _close_window_cleanly(window)


def _check_style_for_scope_probe() -> Tuple[bool, str]:
    """Check 2: Runtime style_for_scope probing checks bool(style.get('background'))."""
    window, view = _new_scratch_window()
    try:
        hits: List[str] = []
        for scope in PROBE_SCOPES:
            style = view.style_for_scope(scope)
            if not isinstance(style, dict):
                return False, f"style_for_scope({scope!r}) returned {type(style).__name__}"
            has_bg = bool(style.get("background"))
            if has_bg:
                hits.append(scope)
        if not hits:
            return False, "no probed scopes returned a non-empty background"
        return True, f"probed {len(PROBE_SCOPES)} scopes; with background: {', '.join(hits)}"
    finally:
        _close_window_cleanly(window)


def _check_change_count_stability() -> Tuple[bool, str]:
    """Check 3: change_count() stays stable across NO_UNDO regions, phantoms, and folds."""
    window, view = _new_scratch_window()
    try:
        text = "".join(f"row {i}\n" for i in range(40))
        view.run_command("append", {"characters": text})
        base = view.change_count()

        r = sublime.Region(view.text_point(2, 0), view.text_point(4, 0))
        view.add_regions("selftest_region", [r], "diff.inserted", "", _region_flags_no_undo())
        after_regions = view.change_count()

        pset = sublime.PhantomSet(view, "selftest_cc_phantom")
        pt = view.text_point(6, 0)
        pset.update(
            [
                sublime.Phantom(
                    sublime.Region(pt, pt),
                    '<div style="padding-top: 22px; font-size: 0px;"></div>',
                    _layout_block(),
                )
            ]
        )
        after_phantoms = view.change_count()

        fold_region = sublime.Region(view.text_point(10, 0), view.text_point(20, 0))
        view.fold(fold_region)
        after_fold = view.change_count()

        pset.update([])
        view.erase_regions("selftest_region")
        view.unfold(fold_region)

        ok = base == after_regions == after_phantoms == after_fold
        return ok, (
            f"base={base}, after_regions={after_regions}, "
            f"after_phantoms={after_phantoms}, after_fold={after_fold}"
        )
    finally:
        _close_window_cleanly(window)


def _find_diff_window_for_origin(
    existing_ids: List[int],
) -> Optional[sublime.Window]:
    for win in sublime.windows():
        if win.id() not in existing_ids:
            return win
    return None


def _check_bridge_proxy_and_context(
    done_cb: Callable[[List[Tuple[str, bool, str]]], None],
    results: List[Tuple[str, bool, str]],
) -> None:
    """Checks 4, 5, and 6: Bridge Proxy protocol, context gates, and hot-reload rehydration."""
    existing_ids = [w.id() for w in sublime.windows()]
    origin_text = "alpha\nbeta\ngamma\n"
    fd, temp_path = tempfile.mkstemp(prefix="sde_selftest_", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(origin_text)
    except Exception as exc:
        results.append(("bridge_proxy_protocol", False, f"temp file setup failed: {exc}"))
        results.append(("on_query_context_gates", False, "skipped: temp file setup failed"))
        results.append(("hot_reload_rehydration", False, "skipped: temp file setup failed"))
        done_cb(results)
        return

    sublime.run_command("new_window")
    origin_win = sublime.active_window()
    origin_view = origin_win.open_file(temp_path)

    def _cleanup_all(diff_win: Optional[sublime.Window] = None) -> None:
        _close_window_cleanly(diff_win)
        _close_window_cleanly(origin_win)
        try:
            os.unlink(temp_path)
        except OSError:
            pass

    def _after_origin_loaded(attempts_left: int = 20) -> None:
        if origin_view.is_loading() and attempts_left > 0:
            sublime.set_timeout(lambda: _after_origin_loaded(attempts_left - 1), 50)
            return
        if origin_view.is_loading():
            results.append(("bridge_proxy_protocol", False, "origin temp file timed out loading"))
            results.append(("on_query_context_gates", False, "skipped: origin load timeout"))
            results.append(("hot_reload_rehydration", False, "skipped: origin load timeout"))
            _cleanup_all()
            done_cb(results)
            return

        # Enable native save hook so bridge write-back triggers a real save-hook mutation.
        origin_view.settings().set("trim_trailing_white_space_on_save", "all")
        # Dirty the origin view so Compare with Saved opens a Bridge Proxy on the right.
        origin_view.run_command("append", {"characters": "dirty-line\n"})

        # Check normal view context gates before launching diff session.
        normal_active = _query_context_value(origin_view, "diff_session_active")
        normal_proxy = _query_context_value(origin_view, "diff_proxy_view")

        origin_win.run_command("sublime_diff_editor_compare_with_saved")

        def _inspect_session() -> None:
            diff_win = _find_diff_window_for_origin(existing_ids + [origin_win.id()])
            if diff_win is None or len(diff_win.views()) < 2:
                results.append(
                    (
                        "bridge_proxy_protocol",
                        False,
                        "Diff session window did not open (is SublimeDiffEditor loaded?)",
                    )
                )
                results.append(("on_query_context_gates", False, "skipped: no active diff session"))
                results.append(("hot_reload_rehydration", False, "skipped: no active diff session"))
                _cleanup_all()
                done_cb(results)
                return

            left_view, right_view = diff_win.views()[0], diff_win.views()[1]

            # Check 5: on_query_context gates.
            left_active = _query_context_value(left_view, "diff_session_active")
            right_active = _query_context_value(right_view, "diff_session_active")
            right_proxy = _query_context_value(right_view, "diff_proxy_view")
            right_writable = _query_context_value(right_view, "diff_pane_writable")
            left_writable = _query_context_value(left_view, "diff_pane_writable")

            ctx_ok = (
                normal_active is not True
                and normal_proxy is not True
                and left_active is True
                and right_active is True
                and right_proxy is True
                and right_writable is True
                and left_writable is False
            )
            results.append(
                (
                    "on_query_context_gates",
                    ctx_ok,
                    (
                        f"normal=(active={normal_active}, proxy={normal_proxy}), "
                        f"left=(active={left_active}, writable={left_writable}), "
                        f"right=(active={right_active}, proxy={right_proxy}, "
                        f"writable={right_writable})"
                    ),
                )
            )

            # Check 4: Bridge Proxy undo-past-init + Ctrl+S write-back + save-hook pull-back.
            init_text = right_view.substr(sublime.Region(0, right_view.size()))
            right_view.run_command("undo")
            after_undo_text = right_view.substr(sublime.Region(0, right_view.size()))
            undo_guarded = after_undo_text == init_text

            # Trailing spaces should be trimmed by origin save hook and pulled back to proxy.
            submitted_text = "alpha\nbeta edited   \ngamma\n"
            expected_post_hook = "alpha\nbeta edited\ngamma\n"
            right_view.run_command("select_all")
            right_view.run_command("insert", {"characters": submitted_text})
            right_view.run_command("sublime_diff_editor_bridge_save")

            origin_after = origin_view.substr(sublime.Region(0, origin_view.size()))
            proxy_after = right_view.substr(sublime.Region(0, right_view.size()))
            written_back = origin_after == expected_post_hook
            pull_ok = proxy_after == expected_post_hook

            bp_ok = undo_guarded and written_back and pull_ok
            results.append(
                (
                    "bridge_proxy_protocol",
                    bp_ok,
                    (
                        f"undo_guarded={undo_guarded}, write_back={written_back}, "
                        f"save_hook_pull_back={pull_ok}"
                    ),
                )
            )

            # Check 6: Hot-reload rehydration.
            meta_before: Dict[str, Any] = dict(
                right_view.settings().get(SESSION_METADATA_KEY) or {}
            )
            session_id_before = meta_before.get("session_id")
            try:
                sublime_plugin.reload_plugin("SublimeDiffEditor.sublime_diff_editor")
            except Exception as exc:
                results.append(("hot_reload_rehydration", False, f"reload_plugin failed: {exc}"))
                _cleanup_all(diff_win)
                done_cb(results)
                return

            def _after_reload() -> None:
                meta_after: Dict[str, Any] = dict(
                    right_view.settings().get(SESSION_METADATA_KEY) or {}
                )
                rehydrated_active = _query_context_value(right_view, "diff_session_active")
                ok = (
                    bool(session_id_before)
                    and meta_after.get("session_id") == session_id_before
                    and rehydrated_active is True
                )
                results.append(
                    (
                        "hot_reload_rehydration",
                        ok,
                        (
                            f"session_id_before={session_id_before!r}, "
                            f"session_id_after={meta_after.get('session_id')!r}, "
                            f"diff_session_active={rehydrated_active}"
                        ),
                    )
                )
                _cleanup_all(diff_win)
                done_cb(results)

            sublime.set_timeout(_after_reload, 250)

        sublime.set_timeout(_inspect_session, 250)

    sublime.set_timeout(_after_origin_loaded, 50)


class SublimeDiffEditorRunSelftestCommand(sublime_plugin.ApplicationCommand):
    """Run all Spec §12.4 automated ST4 verification checks."""

    def run(self) -> None:
        results: List[Tuple[str, bool, str]] = [
            ("calibrated_gap_drift", *_check_calibrated_gap_drift()),
            ("style_for_scope_probe", *_check_style_for_scope_probe()),
            ("change_count_stability", *_check_change_count_stability()),
        ]
        _check_bridge_proxy_and_context(_write_report, results)
