Status: superseded by [ADR-0002-dedicated-window-diff-hosting.md](ADR-0002-dedicated-window-diff-hosting.md)

# Hybrid Diff Session Hosting (Dedicated Window + Same-Window Layout)

> **Superseded:** Interactive Sublime Text 4 Windows testing in [Prototype ST4 phantom alignment, minimap markers, and scroll sync](../tix/TIX-0001-sublime-diff-editor/issues/11-prototype-st4-phantom-alignment-and-scroll-sync.md) rejected same-window 2-column layout disruption. See [ADR-0002-dedicated-window-diff-hosting.md](ADR-0002-dedicated-window-diff-hosting.md) for the accepted dedicated-window-only hosting decision.

Related artifacts:
- Ticket set: [TIX-0001 map](../tix/TIX-0001-sublime-diff-editor/map.md)
- Research: [Sublime Text 4 scroll synchronization and multi-window view lifecycle APIs](../tix/TIX-0001-sublime-diff-editor/issues/02-st4-scroll-sync-and-view-lifecycle-api.md)
- Decision ticket: [Entry points and input selection workflows for opening a diff session](../tix/TIX-0001-sublime-diff-editor/issues/04-entry-points-and-diff-session-workflows.md)
- Reference plugin scout: [04-compare-side-by-side-scout.md](../tix/TIX-0001-sublime-diff-editor/research/04-compare-side-by-side-scout.md) (local checkout: [temp/Compare-Side-By-Side/](../../temp/Compare-Side-By-Side/))
- Target specification (not yet created): `docs/specs/0001-sublime-diff-editor.md`

We are building a greenfield Sublime Text 4 (Python 3.8+) live-editable diff editor using **Hybrid hosting** because ST4 provides no public API to move, attach, detach, or clone a `View`, `Sheet`, or `Buffer` across windows. Comparisons between clean on-disk files or active text selections open in a **focused dedicated 2-column window** (sidebar hidden by default, minimap, status bar, and tabs visible, chrome configurable, inheriting origin window project folders for LSP and workspace settings). Whenever either **Comparison Source** is an already-open dirty view, an unsaved/untitled buffer, or a saved-on-disk snapshot of a dirty file, the **Diff Session** uses a **same-window 2-column layout** that moves existing views directly into groups 0 and 1 without cloning, snapshots the prior layout and group assignments, and restores them when the session ends.

## Considered Options

- **Always dedicated 2-column window + live two-way text sync**: Rejected because ST4 cannot share a `Buffer` across windows; mirroring text splits undo stacks, requires save-command interception, and risks sync races under rapid edits or formatters.
- **Always same-window 2-column layout**: Rejected because it unnecessarily disrupts existing multi-column layouts for clean disk-file comparisons and still risks Buffer-bound `PhantomSet` leakage if clones remain open.
- **Always dedicated 2-column window + independent snapshots**: Rejected because edits to dirty or untitled copies would not live-update the origin buffer.
- **Fork `kaste/Compare-Side-By-Side` as a read-only viewer**: Rejected because its core mechanism (`set_scratch(True)`, `read_only: true`, literal blank padding lines in [temp/Compare-Side-By-Side/sbs_compare.py](../../temp/Compare-Side-By-Side/sbs_compare.py); see [04-compare-side-by-side-scout.md](../tix/TIX-0001-sublime-diff-editor/research/04-compare-side-by-side-scout.md)) fundamentally conflicts with live editing, LSP, undo, save, and live re-diff.

## Consequences

- Moving views directly (rather than calling `clone_file`) prevents ST4's Buffer-bound `PhantomSet` (`sublimehq/sublime_text#6188`) from leaking alignment phantoms into non-diff tabs.
- Dedicated windows support unlimited concurrent **Diff Sessions**; same-window mode allows at most 1 active **Diff Session** per window.
- Already-open clean files default to a dedicated window, with automatic fallback to same-window mode if local ST4 verification (`Prototype ST4 phantom alignment, minimap markers, and scroll sync`) reveals cross-window `open_file` focus or buffer conflicts.
- Dedicated window initialization must respect ST4's `set_layout` and `set_view_index` ordering constraint (`sublimehq/sublime_text#4417`).
- Guard against ST4 session-persistence loss on dedicated diff windows, as seen in `SbsLayoutPreserver` ([temp/Compare-Side-By-Side/sbs_compare.py](../../temp/Compare-Side-By-Side/sbs_compare.py)): closing all non-diff windows while a dedicated diff window remains open can leave ST4 persisting only the diff window unless guarded.
