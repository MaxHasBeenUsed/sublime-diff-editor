# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-30

### Fixed

- Prevent Sublime Text 4 crashes when closing a dedicated Diff Session window or single diff pane by tearing down closing diff windows in `on_pre_close_window`, deferring single-pane layout collapse and `close_window` commands via `sublime.set_timeout(..., 0)`, and guarding `PhantomSet.update([])` on view validity.
- Intercept `close_window` commands on Diff Sessions with unsaved Bridge Proxy edits so users can cancel closing, and prompt with a non-cancellable Write Back dialog when closing via the OS window button.

## [0.2.0] - 2026-12-29

### Fixed

- Convert all internal imports across `plugin/` to explicit relative imports and prefix `_RELOAD_ORDER` lookups with `__package__` so Sublime Text 4 loads and registers all commands, menus, tab context items, and Command Palette entries cleanly.
- Add `is_visible()` gating across plugin commands so normal files only show applicable comparison entry points and diff-session, moved-block, and fold-expand actions appear only when relevant.
- Accept `left` and `right` arguments in `SublimeDiffEditorCompareFilesCommand.is_visible`.

## [0.1.0] - 2026-12-29

### Added

- Greenfield Sublime Text 4 (Python 3.8+) pure-Python side-by-side live-editable diff editor.
- Dedicated-window-only diff hosting with write-back-on-save Bridge Proxy support for dirty and untitled buffers and Saved-on-Disk snapshots.
- Pure-Python diff engine featuring Histogram diff, Myers/Hirschberg fallback, Git indent-heuristic boundary shifting, short-match bridging, monotonic token-Dice line pairing, subword Myers intraline diffs, and hash-indexed Moved Block detection.
- Calibrated `LAYOUT_BLOCK` Alignment Gaps with piecewise-linear `text_to_layout()` anchor scroll synchronization (vertical and horizontal).
- Runtime color-scheme scope probing with zero scheme mutation, minimap Overview Markers, configurable gutter icons, and right-edge inline annotations.
- Symmetric Unchanged Folds with sticky manual unfolds, incremental reveal controls, and delete-at-fold-boundary protection.
- Wrap-around Hunk navigation, spatial and focus-relative copy/revert, line-granular partial copy, multi-Hunk copy, and split Moved Block inner-sync vs atomic two-site relocation.
- Binary/non-text guards, EOL/encoding mismatch badges, external disk reload handling, and hot-reload rehydration.
- Deterministic `.sublime-package` builder, local dev install helper, automated ST4 self-test harness, and cross-platform CI/release workflows.
