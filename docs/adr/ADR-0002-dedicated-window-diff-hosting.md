Status: accepted
Supersedes: [ADR-0001-hybrid-diff-session-hosting.md](ADR-0001-hybrid-diff-session-hosting.md)

# Dedicated-Window-Only Diff Hosting with Write-Back-on-Save Bridge

Related artifacts:
- Ticket set: [TIX-0001 map](../tix/TIX-0001-sublime-diff-editor/map.md)
- Research: [Sublime Text 4 scroll synchronization and multi-window view lifecycle APIs](../tix/TIX-0001-sublime-diff-editor/issues/02-st4-scroll-sync-and-view-lifecycle-api.md)
- Entry points ticket: [Entry points and input selection workflows for opening a diff session](../tix/TIX-0001-sublime-diff-editor/issues/04-entry-points-and-diff-session-workflows.md)
- Prototype validation: [Prototype ST4 phantom alignment, minimap markers, and scroll sync](../tix/TIX-0001-sublime-diff-editor/issues/11-prototype-st4-phantom-alignment-and-scroll-sync.md) ([PROTOTYPE_PROBE_REPORT.md](../../temp/PROTOTYPE_PROBE_REPORT.md))
- Target specification: [0001-sublime-diff-editor.md](../specs/0001-sublime-diff-editor.md)

All **Diff Sessions** open in a **focused dedicated 2-column window** (sidebar hidden by default; minimap, status bar, and tabs visible; chrome configurable; inheriting origin window project folders for LSP and workspace settings). Same-window 2-column split hosting from [ADR-0001](ADR-0001-hybrid-diff-session-hosting.md) was rejected after interactive Sublime Text 4 Windows testing showed it disrupted working window layouts.

- **Clean on-disk files**: Open directly in groups 0 and 1 via `window.open_file(path, flags=FORCE_GROUP, group=...)` followed by explicit `set_view_index` (Probe 9 verified synchronous `new_window`, zero focus jump back to Window A, clean `sublimehq/sublime_text#4417` ordering, and folder inheritance).
- **Already-open dirty views, untitled/unsaved buffers, and Saved-on-Disk comparisons**: Because ST4 creates independent buffers across windows (`buffer_id 140 != 172`), open a scratch bridge proxy in the dedicated diff window using **write-back on `Ctrl+S` only**. Edits remain local in the diff window until `Ctrl+S` / `Cmd+S` (intercepted via a context-gated keymap plus type-matched `on_window_command` / `on_text_command` no-op fallbacks) commits the text back to the origin view in Window A as a single atomic edit (preserving origin selection and viewport) and saves to disk if file-backed. Closing a proxy with unsaved edits prompts **Write Back** vs **Discard**.
- **Active text selections**: Open as editable scratch **Ephemeral Sources** inheriting origin syntax, with no write-back in v1.
- **Undo-past-init guard**: All populated scratch proxies and **Ephemeral Sources** load initial text through a sentinel `TextCommand` guarded by both `on_text_command` (`command_history(0, True)`) and an `on_modified` `redo` safety net (`command_history(1, True)`) so repeated `Ctrl+Z` never empties an initialized diff pane.

## Considered Options

- **Hybrid hosting (dedicated window + same-window layout, [ADR-0001](ADR-0001-hybrid-diff-session-hosting.md))**: Superseded because moving views into a same-window 2-column split disrupted the user's working layout in real Sublime Text 4 testing.
- **Continuous live two-way keystroke sync bridge**: Rejected because silently mutating the origin view in Window A on every keystroke before explicit save felt unexpected and intrusive.
- **Save-first / detached copies**: Rejected because forcing users to save dirty files before diffing or disconnecting untitled buffers breaks iterative comparison workflows.

## Consequences

- Unlimited concurrent **Diff Sessions** with zero disruption to existing multi-column working window layouts.
- Zero Buffer-bound `PhantomSet` leakage (`sublimehq/sublime_text#6188`) into non-diff tabs.
- Explicit `Ctrl+S` commit boundary with single-step undo in the origin view and zero accidental Save As dialogs on scratch proxies.
- Requires guarding ST4 session-persistence loss on dedicated diff windows (the `SbsLayoutPreserver` concern from [04-compare-side-by-side-scout.md](../tix/TIX-0001-sublime-diff-editor/research/04-compare-side-by-side-scout.md)) and specifying conflict handling when the origin buffer changes externally before write-back (to be resolved in [Editing edge cases and external synchronization](../tix/TIX-0001-sublime-diff-editor/issues/13-editing-edge-cases-and-external-sync.md)).
