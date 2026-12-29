# Sublime Diff Editor v1 Technical Specification

- **Status:** Ready for Implementation
- **Ticket Set:** [TIX-0001 Map](../tix/TIX-0001-sublime-diff-editor/map.md)
- **Target Runtime:** Sublime Text 4 (embedded Python 3.8+ plugin host; zero external runtime dependencies)
- **Primary Target OS:** Windows (x64/ARM64), with cross-platform Linux and macOS CI, packaging, and support
- **License:** MIT
- **Single Version Source of Truth:** `plugin/core/version.py` (`__version__ = "X.Y.Z"`), kept synchronized with `pyproject.toml`
- **Package Name:** `SublimeDiffEditor` (`SublimeDiffEditor.sublime-package`)

## Related Artifacts

- Domain glossary: [GLOSSARY.md](../../GLOSSARY.md)
- Active architecture decision record: [ADR-0002-dedicated-window-diff-hosting.md](../adr/ADR-0002-dedicated-window-diff-hosting.md) (supersedes [ADR-0001-hybrid-diff-session-hosting.md](../adr/ADR-0001-hybrid-diff-session-hosting.md))
- Prototype probe report (ST4 Build 4215, Windows): [PROTOTYPE_PROBE_REPORT.md](../../temp/PROTOTYPE_PROBE_REPORT.md)
- Reference plugin scout (`kaste/Compare-Side-By-Side`): [04-compare-side-by-side-scout.md](../tix/TIX-0001-sublime-diff-editor/research/04-compare-side-by-side-scout.md)
- API & algorithm research:
  - [01-st4-visual-rendering-and-minimap-api.md](../tix/TIX-0001-sublime-diff-editor/research/01-st4-visual-rendering-and-minimap-api.md)
  - [02-st4-scroll-sync-and-view-lifecycle-api.md](../tix/TIX-0001-sublime-diff-editor/research/02-st4-scroll-sync-and-view-lifecycle-api.md)
  - [03-pure-python-smart-diff-algorithms.md](../tix/TIX-0001-sublime-diff-editor/research/03-pure-python-smart-diff-algorithms.md)

---

## 1. Product Scope, Goals, and Out-of-Scope Boundaries

### 1.1 Vision and Design Principles

Sublime Diff Editor is a greenfield Sublime Text 4 plugin that delivers a VS Code-grade, interactive side-by-side file and buffer diff editor directly on real Sublime Text views.

Core v1 principles:

1. **Real live-editable views:** Both **Panes** host editable Sublime Text views (preserving native syntax highlighting, LSP diagnostics/completions, undo stacks, and save semantics) with debounced live re-diff while typing, rather than read-only scratch copies with literal blank-line padding.
2. **Pure Python 3.8 runtime:** Ship zero external runtime dependencies inside Sublime Text 4's embedded Python 3.8+ plugin host. Revisit native/CLI helpers only if pure-Python performance proves insufficient in real-world usage.
3. **Dedicated-window-only hosting:** Every **Diff Session** opens in a focused dedicated 2-column window so working window layouts are never disrupted and `Buffer`-bound `PhantomSet` objects never leak into non-diff tabs.
4. **VS Code-grade diff intelligence:** Histogram line alignment with Myers/Hirschberg fallback, Git indent-heuristic boundary shifting, short-match bridging, monotonic token-Dice line pairing, subword Myers **Intraline Changes**, **Moved Block** detection, and symmetric **Unchanged Folds**.
5. **Theme-native rendering with zero scheme mutation:** Probe active color-scheme scopes at runtime via `view.style_for_scope()` and never write derived `.sublime-color-scheme` files into `Packages/User`.
6. **Hexagonal testability:** Keep all diff algorithms, alignment math, folding rules, edit planning, state machines, and settings validation in a pure-Python `plugin/core/` package testable headlessly outside Sublime Text 4.

### 1.2 In-Scope v1 Capabilities

- Comparing on-disk files, already-open clean or dirty views, untitled/unsaved buffers, saved-on-disk snapshots of dirty files, and active text selections (sequential marked selection or multi-cursor two-selection compare).
- Command Palette, Sidebar context menu, Tab context menu, Editor right-click context menu, and CLI (`subl --command`) entry points; single-step quick pickers and two-step staging (`Select for Compare` / `Compare with Selected`).
- Live `Swap Panes`, debounced live re-diff, session-scoped toggles (`ignore_whitespace`, `ignore_blank_lines`, `ignore_line_endings`, `show_moves`, `collapse_unchanged`), and `Sync Horizontal Scroll`.
- Calibrated `LAYOUT_BLOCK` **Alignment Gaps** paired with piecewise-linear `text_to_layout()` anchor scroll synchronization (vertical and horizontal, always locked).
- Theme-derived **Hunk**, **Intraline Change**, **Moved Block**, active-**Hunk** outline, minimap **Overview Marker**, and configurable gutter icon rendering.
- Symmetric **Unchanged Folds** with sticky manual unfolds and incremental reveal controls.
- **Moved Block** annotations, simultaneous active-pair outlines, on-demand `minihtml` inner-diff popup, and counterpart bounce jumping.
- Wrap-around **Hunk** navigation, spatial and focus-relative copy/revert actions, line-granular partial copy, multi-**Hunk** copy, split **Moved Block** actions (in-place inner-change sync vs atomic 2-site relocation), and single-undo atomic edit transactions.
- **Bridge Proxy** write-back on `Ctrl+S`/`Cmd+S` with origin divergence detection, conflict **Diff Session**, save-hook pull-back, orphaned-proxy recovery, and dual undo-past-init guard.
- External disk reload/revert handling, Saved-on-Disk auto-refresh, EOL/encoding mismatch badges, `Copy Line Endings`, binary/non-text rejection, and dynamic read-only guards.
- Cross-platform Windows/Linux/macOS CI, byte-reproducible `.sublime-package` build, SLSA build provenance Draft GitHub Releases, automated ST4 self-test harness, and manual ST4 QA checklist.

### 1.3 Out of Scope (v1)

- **Git integration:** Comparing working tree vs HEAD, index, branches, or commits.
- **Sublime Text 3 / Python 3.3 compatibility:** ST4 (Python 3.8+) only.
- **Package Control channel submission:** Public GitHub repository and GitHub Actions releases are in scope; Package Control registry submission is deferred beyond v1.
- **Single-pane inline/unified diff toggle:** Side-by-side comparison only.
- **Clipboard comparison and blank two-pane scratch diff:** Deferred beyond v1.
- **Main application menu entries (`File` / `Tools`):** Deferred beyond v1 (covered by Command Palette, Sidebar, Tab, Editor context menus, and CLI). `Main.sublime-menu` adds only `Preferences -> Package Settings -> Sublime Diff Editor`.
- **Forking `kaste/Compare-Side-By-Side`:** Rejected because its scratch-copy and literal blank-line padding model conflicts with live editing, LSP, undo, and save. Verified UX patterns are reused cleanly in a greenfield design.
- **Manual scroll-sync pause/unlock toggle:** Scroll sync stays locked for the lifetime of a **Diff Session**.
- **Sub-line (single Intraline Change) partial copy:** v1 supports whole-**Hunk**, multi-**Hunk**, and line-granular partial copy.
- **Same-window 2-column split hosting:** Rejected after interactive ST4 testing showed layout disruption; superseded by dedicated-window-only hosting ([ADR-0002](../adr/ADR-0002-dedicated-window-diff-hosting.md)).
- **`Copy Encoding` command:** Encoding conversion stays native to Sublime Text 4 (`File -> Save with Encoding`).

---

## 2. Domain Language

Normative prose, identifiers, docs, and tests use the canonical terminology from [GLOSSARY.md](../../GLOSSARY.md).

| Term | Definition | Avoid |
|---|---|---|
| **Diff Session** | An isolated side-by-side comparison of two **Comparison Sources** hosted in a two-pane editor layout. | diff tab, comparison view, diff mode |
| **Comparison Source** | A file on disk, an open editor buffer, an unsaved buffer, a saved-on-disk snapshot of a dirty file, or an extracted text selection loaded into one **Pane** of a **Diff Session**. | target, input, document |
| **Staged Comparison Source** | A **Comparison Source** marked via "Select for Compare" and held until paired with a second **Comparison Source** to open a **Diff Session**. | pending file, marked target, left slot |
| **Ephemeral Source** | A scratch **Comparison Source** not backed by a live file buffer, such as a saved-on-disk snapshot or an extracted text selection. | temp view, copy buffer, virtual file |
| **Bridge Proxy** | A temporary editable **Comparison Source** hosted in a dedicated **Diff Session** window that represents an already-open dirty or unsaved buffer from another window and writes edits back to its origin buffer only on explicit save (distinct from an **Ephemeral Source**, which never writes back). | scratch bridge, proxy copy, mirror buffer |
| **Pane** | Either the left or right side within a **Diff Session**, hosting a **Comparison Source** for live editing (or read-only inspection for a saved-on-disk **Ephemeral Source**). | panel, column, side, original/modified |
| **Hunk** | A contiguous group of changed lines pairing corresponding ranges across both **Panes** of a **Diff Session**. | chunk, diff block, delta |
| **Intraline Change** | A word-level or character-level difference highlighted inside a modified line within a **Hunk**. | inline diff, sub-diff, word diff |
| **Moved Block** | A contiguous sequence of lines relocated from one position in one **Pane** to a different position in the other **Pane** (optionally containing minor inner edits), distinguished from an unrelated deletion and addition. | relocated chunk, copy-paste block |
| **Unchanged Fold** | A collapsed stretch of matched unchanged lines around or between **Hunks** and **Moved Blocks** hidden to keep focus on changes. | collapsed section, hidden lines |
| **Alignment Gap** | Visual vertical spacing inserted opposite an unequal-height **Hunk** so matching lines stay horizontally aligned across both **Panes**. | spacer, padding line, virtual line |
| **Overview Marker** | A theme-colored change indicator shown on the minimap or gutter to locate **Hunks** within a **Pane**. | scrollbar tick, diff badge |

---

## 3. Repository Layout, Hexagonal Architecture, and Module Contracts

### 3.1 Repository Layout

All shipped Sublime Text 4 runtime files live inside `plugin/` to keep tooling, tests, docs, and temporary files invisible to ST4 during live development linking and to provide a clean 1:1 packaging root.

```text
sublime-diff-editor/
├── LICENSE                                  # MIT license (bundled into .sublime-package)
├── CHANGELOG.md                             # Keep a Changelog history
├── README.md
├── pyproject.toml                           # pytest, hypothesis, ruff, mypy (pythonpath=["plugin"])
├── .gitattributes                           # eol=lf for code/resources; tests/fixtures/** -text
├── .github/
│   └── workflows/
│       ├── ci.yml                           # Win/Linux/macOS Python 3.8 matrix + static + repro build
│       ├── benchmarks.yml                   # manual workflow_dispatch p50/p95 benchmarks
│       └── release.yml                      # SemVer tag -> attest -> Draft GitHub Release
├── docs/
│   ├── adr/
│   │   ├── ADR-0001-hybrid-diff-session-hosting.md
│   │   └── ADR-0002-dedicated-window-diff-hosting.md
│   ├── specs/
│   │   └── 0001-sublime-diff-editor.md
│   └── tix/
│       └── TIX-0001-sublime-diff-editor/
├── plugin/                                  # ST4 runtime root (packaged to archive root)
│   ├── .python-version                      # exact bytes: b"3.8\n"
│   ├── sublime_diff_editor.py               # single top-level ST4 entrypoint + topological reloader
│   ├── SublimeDiffEditor.sublime-settings
│   ├── Default (Windows).sublime-keymap
│   ├── Default (Linux).sublime-keymap
│   ├── Default (OSX).sublime-keymap
│   ├── Default.sublime-commands
│   ├── Main.sublime-menu
│   ├── Side Bar.sublime-menu
│   ├── Tab Context.sublime-menu
│   ├── Context.sublime-menu
│   ├── icons/
│   │   ├── bar.png
│   │   ├── plus.png
│   │   ├── minus.png
│   │   ├── move.png
│   │   └── anchor.png
│   ├── core/                                # pure Python 3.8 stdlib only (zero sublime imports)
│   │   ├── __init__.py
│   │   ├── version.py                       # __version__ = "X.Y.Z"
│   │   ├── diff_engine/
│   │   │   ├── __init__.py
│   │   │   ├── normalize.py                 # WS/blank/EOL normalization + norm_to_raw maps
│   │   │   ├── line_diff.py                 # prefix/suffix strip, interning, Histogram, Myers/Hirschberg
│   │   │   ├── heuristics.py                # xdl_change_compact, indent shift, <=4-char bridge merge
│   │   │   ├── intraline.py                 # token-Dice pairing, subword tokenizer, token Myers, cleanup
│   │   │   ├── moves.py                     # hash-indexed Moved Block detection + collinear merge
│   │   │   ├── cancel.py                    # CancelToken (generation, threading.Event, deadline)
│   │   │   └── pipeline.py                  # orchestrates budget split, viewport-first, degradation
│   │   ├── alignment.py                     # Alignment Gap DIP heights, anchor map, viewport pin math
│   │   ├── folding.py                       # Unchanged Fold planning, sticky unfolds, ±step reveal
│   │   ├── hunk_actions.py                  # whole/partial/multi-Hunk & Move edit planning, active Hunk
│   │   ├── session_state.py                 # lifecycle/pipeline FSMs, toggles, settings clamp, status bar
│   │   └── ports.py                         # ViewPort, WindowPort, TimerPort, WorkerPort, RendererPort
│   └── st4/                                 # thin ST4 adapter layer
│       ├── __init__.py
│       ├── registry.py                      # O(1) SessionRegistry + Staged Comparison Source
│       ├── host.py                          # dedicated 2-col window, FORCE_GROUP, chrome, close guard
│       ├── bridge.py                        # Bridge Proxy lifecycle, sentinel init, Ctrl+S write-back
│       ├── renderer.py                      # scope probe, add_regions, calibrated PhantomSet, folds, status
│       ├── scroll_sync.py                   # adaptive 4/16/150ms poll, >0.25 DIP leader, post-clamp guard
│       ├── worker.py                        # ThreadPoolExecutor(max_workers=2) + latest-wins slot
│       ├── listeners.py                     # single global EventListener + on_query_context
│       └── commands.py                      # Window/Text/ApplicationCommand classes
├── scripts/
│   ├── build_package.py                     # stdlib-only deterministic .sublime-package builder
│   └── dev_install.py                       # stdlib-only link / install-pkg / uninstall helper
└── tests/
    ├── fixtures/                            # curated synthetic goldens (protected by -text)
    │   ├── alignment_indent/
    │   ├── intraline/
    │   ├── whitespace_eol/
    │   ├── moved_blocks/
    │   ├── folding/
    │   ├── hunk_actions/
    │   └── edge_cases/
    ├── unit/                                # Layer 1: direct core/ + AST/import guardrails
    ├── property/                            # Layer 1: Hypothesis invariant suites
    ├── integration/                         # Layer 2: ports.py fakes + manual-pump scheduler
    ├── concurrency/                         # Layer 3: real ThreadPoolExecutor stress test
    ├── resources/                           # Layer 4: static ST4 JSON/command/keymap validation
    ├── benchmarks/                          # opt-in @pytest.mark.benchmark (1k, 10k, 50k lines)
    └── st4_harness/                         # dev-only ST4 self-test plugin (excluded from release)
```

`pyproject.toml` sets `pythonpath = ["plugin"]` (pytest) and `mypy_path = "plugin"` (mypy) so headless tooling imports `core` and `st4` directly without ST4.

### 3.2 Module Boundaries and Import Rules

- **`plugin/core/`:** Pure Python 3.8 stdlib only. Must never import `sublime`, `sublime_plugin`, `st4`, or any third-party package. Enforced by automated AST/import-boundary tests.
- **`plugin/st4/`:** May import only Python 3.8 stdlib, `core`, `sublime`, and `sublime_plugin`.
- **Resource loading rule:** All runtime asset lookups in `plugin/st4/` (icons, settings, resources) MUST use ST4 resource APIs (`Packages/SublimeDiffEditor/...`, `sublime.load_resource`) rather than filesystem reads relative to `__file__`, so behavior is identical when unpacked in `Packages/` and zipped in `Installed Packages/`.
- **`plugin/sublime_diff_editor.py`:** Single top-level ST4 entrypoint.
  - Re-exports all ST4 command classes, the single global `EventListener`, `plugin_loaded()`, and `plugin_unloaded()`.
  - Includes a lightweight (~25-line) topological `importlib.reload` block executed whenever `core.*` or `st4.*` submodules already exist in `sys.modules`, reloading `core` submodules in dependency order before `st4` submodules to prevent stale class or singleton references during in-place upgrades and local dev reloads.

### 3.3 `core/ports.py` Hexagonal Seam

`core/ports.py` defines thin `typing.Protocol` / dataclass contracts decoupling orchestration from ST4:

- `ViewPort`: buffer identity (`view_id`, `buffer_id`), text snapshot & `change_count()`, `line_endings()`, `encoding()`, `is_read_only()`, `is_loading()`, `is_valid()`, `file_name()`, `settings` metadata get/set, viewport/layout geometry queries (`viewport_position`, `set_viewport_position`, `text_to_layout`, `layout_extent`, `viewport_extent`, `line_height`), selection/command hooks.
- `WindowPort`: `window_id`, active view per group, group count/layout, `folders()`, `open_file`, `set_view_index`, `close`.
- `TimerPort`: `schedule(delay_ms, callback)` returning a cancellable handle (mapped to `sublime.set_timeout` in ST4; deterministic manual-pump queue in integration tests).
- `WorkerPort`: `submit(session_id, generation, cancel_token, job, on_complete)` with latest-wins slot semantics (mapped to `ThreadPoolExecutor(max_workers=2)` in ST4; controllable out-of-order queue in integration tests).
- `RendererPort`: apply regions/annotations, reconcile symmetric **Unchanged Folds**, update calibrated **Alignment Gap** phantoms, rebuild anchor map, write cached status-bar segments.

### 3.4 `SessionRegistry` and Single Global `EventListener`

- `st4/registry.py` holds one centralized `SessionRegistry` providing O(1) dictionary lookups by:
  - `view_id -> DiffSession`
  - `window_id -> DiffSession`
  - `session_id -> DiffSession`
  - `origin_view_id -> List[DiffSession]` (supports watching origin views for **Bridge Proxy** divergence and `Compare with Saved` auto-refresh)
- Tracks the single global **Staged Comparison Source** (file path, `view_id`, or selection snapshot metadata) with status-bar feedback on the origin view/window and a clear command.
- `st4/listeners.py` registers **one** global `sublime_plugin.EventListener` that checks `view.id() in registry.by_view` / `window.id() in registry.by_window` / `view.id() in registry.by_origin_view` in O(1), bypassing non-diff views with zero extra ST4 API overhead. It unifies:
  - View lifecycle: `on_load`, `on_modified`, `on_selection_modified`, `on_pre_close`, `on_close`, `on_post_save_async`, `on_reload`, `on_revert`, `on_hover` (never opens move popup).
  - Command interception: `on_text_command`, `on_window_command`.
  - Window lifecycle: `on_pre_close_window`.
  - Context queries: `on_query_context` returning values for `diff_session_active`, `diff_proxy_view`, and `diff_pane_writable`.

### 3.5 Hot-Reload Persistence, Teardown, and Rehydration

Persist minimal namespaced session metadata in each diff **Pane**'s `view.settings()` under key `sublime_diff_editor.session`:

```json
{
  "session_id": "uuid-or-monotonic-id",
  "role": "left | right",
  "source_kind": "file | bridge_proxy | saved_snapshot | selection",
  "origin_view_id": 42,
  "origin_file_name": "/path/to/file.py",
  "toggles": {
    "ignore_whitespace": "off",
    "ignore_blank_lines": false,
    "ignore_line_endings": true,
    "show_moves": true,
    "collapse_unchanged": false,
    "sync_horizontal_scroll": true
  }
}
```

- **`plugin_unloaded()` (leak-free teardown without destroying user data):**
  1. Increment global `_unload_epoch` integer (immediately invalidating every queued `set_timeout` scroll poller, debounce timer, and pending UI-thread commit callback).
  2. Call `settings.clear_on_change("sublime_diff_editor")`.
  3. Cancel every active `CancelToken`.
  4. Call `ThreadPoolExecutor.shutdown(wait=False)`.
  5. For every registered **Diff Session**, clear `PhantomSet`s, `add_regions` keys, status-bar keys, and plugin-owned **Unchanged Folds**.
  6. Clear `SessionRegistry`. Never close views or discard user edits.
- **`plugin_loaded()` (deterministic rehydration):**
  1. Register `settings.add_on_change("sublime_diff_editor", ...)`.
  2. Scan all open windows/views for paired `sublime_diff_editor.session` metadata sharing a `session_id` (one `left`, one `right`).
  3. Re-register valid pairs in `SessionRegistry`. For any **Bridge Proxy** whose `origin_view_id` no longer resolves to a valid open view, transition it to orphaned mode (Section 10.2).
  4. Restart adaptive scroll sync and trigger an immediate `0 ms` re-diff for each rehydrated session.

---

## 4. Diff Session Hosting, Entry Points, and Lifecycle State Machines

### 4.1 Dedicated-Window-Only Hosting (`ADR-0002`)

All **Diff Sessions** open in a focused dedicated 2-column window. Same-window 2-column split hosting is removed.

Window provisioning sequence (`st4/host.py`):

1. Invoke `sublime.run_command("new_window")`; Probe 9 confirmed `sublime.active_window()` updates synchronously on ST4 4215.
2. Apply chrome settings from `SublimeDiffEditor.sublime-settings`:
   - `window.set_sidebar_visible(show_sidebar)` (default `false`)
   - `window.set_minimap_visible(show_minimap)` (default `true`)
   - `window.set_status_bar_visible(show_status_bar)` (default `true`)
   - `window.set_tabs_visible(show_tabs)` (default `true`)
   - `window.set_menu_visible(show_menu)` (default `true`; Windows/Linux)
3. When `inherit_project_folders` is `true`, copy the origin window's `folders()` into the dedicated window via `window.set_project_data({"folders": [{"path": p} for p in folders]})` so LSP servers and workspace settings attach cleanly.
4. Set 2-column layout:
   ```python
   {"cols": [0.0, 0.5, 1.0], "rows": [0.0, 1.0], "cells": [[0, 0, 1, 1], [1, 0, 2, 1]]}
   ```
5. Open/create the Left **Pane** in group `0` and the Right **Pane** in group `1`.
   - For on-disk files, use `window.open_file(path, flags=sublime.NewFileFlags.FORCE_GROUP, group=group_idx)` **followed by explicit** `window.set_view_index(view, group_idx, 0)` to guarantee placement under `sublimehq/sublime_text#4417` (Probe 9 observed `get_view_index` returning `(0, 0)` before `set_view_index(1, 0)` and `(1, 0)` after).
   - Apply `word_wrap` override only if setting is explicitly `true` or `false`; `"inherit"` preserves each view's existing setting.
6. Unlimited concurrent dedicated diff windows are allowed.

### 4.2 Comparison Source Hosting Matrix

| Comparison Source | Hosting Mechanism | Editability & Save Behavior |
|---|---|---|
| Clean on-disk file (including already-open clean view) | Direct `window.open_file(path, flags=FORCE_GROUP, group=...)` + `set_view_index` | Live real file view; native ST4 save, LSP, syntax, undo, external reload |
| Already-open dirty view | **Bridge Proxy** (scratch view initialized via sentinel command) | Editable; edits stay local until `Ctrl+S`/`Cmd+S` writes back atomically to origin view and saves to disk |
| Untitled / unsaved buffer | **Bridge Proxy** (scratch view initialized via sentinel command) | Editable; `Ctrl+S`/`Cmd+S` writes back atomically to origin untitled view (never Save As on proxy) |
| Saved-on-Disk comparison of dirty file | Left = read-only **Ephemeral Source** (disk bytes); Right = **Bridge Proxy** (origin dirty buffer) | Left read-only (`[RO]`); copying Left to Right reverts unsaved edits safely; `Ctrl+S` on Right saves origin and refreshes Left |
| Active text selection (marked or multi-cursor) | Editable scratch **Ephemeral Source** inheriting origin syntax | Editable; no write-back; `set_scratch(True)` (close never prompts); `Ctrl+S` falls through to native Save As |

### 4.3 Entry Points and Input Selection Workflows

#### Entry-Point Surfaces

1. **Command Palette** (`Default.sublime-commands`): All commands prefixed `"Diff Editor: ..."`.
2. **Sidebar Context Menu** (`Side Bar.sublime-menu`): Compare 2 selected files directly; or select 1 file to stage (`Select for Compare`) or compare against the active/staged source.
3. **Tab Context Menu** (`Tab Context.sublime-menu`): Compare clicked tab with active view, another tab, saved-on-disk version, or stage.
4. **Editor Right-Click Context Menu** (`Context.sublime-menu`): Compare active view with another view/file/staged source/saved version, mark/compare text selections, plus in-session actions (copy/revert, moves, folds).
5. **CLI / Window Command** (`subl --command`): `sublime_diff_editor_compare_files` accepting `{"left": "<pathA>", "right": "<pathB>"}`.

#### Selection Patterns

- **Single-step quick pickers:** Open-view picker with same-basename tab disambiguation (show relative folder/parent path suffix) and single-other-tab fast path (skip picker or preselect when only one other tab exists).
- **Two-step staging:** `Select for Compare` stores one global **Staged Comparison Source** with concise status-bar feedback; `Compare with Selected` pairs it with the chosen second source and clears staging; `Clear Staged Comparison Source` cancels it.

#### Deterministic Pane Ordering

| Workflow | Left Pane (Group 0) | Right Pane (Group 1) |
|---|---|---|
| Two-step staging | **Staged Comparison Source** | Second source |
| Saved-on-Disk comparison | Saved-on-Disk **Ephemeral Source** | Dirty **Bridge Proxy** |
| Single-step `Compare Active With...` | Active view | Picked source |
| Sidebar 2-file selection | First file (display order) | Second file (display order) |
| Multi-cursor 2-selection compare | First selection (document order) | Second selection (document order) |
| CLI `compare_files(A, B)` | `A` | `B` |

- **Live `Swap Panes`:** Exchanges Left and Right views between groups `0` and `1` under `is_swapping = True`, swaps `role` metadata in `view.settings()`, preserves live buffers and edits intact, and triggers an immediate `0 ms` re-diff.
- **Identical inputs:** Still open the **Diff Session** (enabling live side-by-side editing) with an unobtrusive `"No differences"` status-bar notice. No blocking dialog.

### 4.4 Orthogonal State Machines

Two independent state machines govern each **Diff Session** inside `core/session_state.py`, avoiding state explosion.

```mermaid
stateDiagram-v2
    [*] --> LOADING
    LOADING --> ACTIVE: Both views loaded & overhead calibrated
    LOADING --> CLOSING: Pane/window closed early
    ACTIVE --> CLOSING: Close command or diff Pane closed
    CLOSING --> CLOSED: Teardown complete
    CLOSED --> [*]
```

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> DEBOUNCING: Typing edit (150-400ms)
    IDLE --> COMPUTING: Immediate trigger (0ms)
    DEBOUNCING --> COMPUTING: Debounce timer fired
    DEBOUNCING --> DEBOUNCING: New edit (reset timer)
    COMPUTING --> COMMITTING: Worker result ready & generation matches
    COMPUTING --> DEBOUNCING: Superseded by typing edit (cancel token)
    COMPUTING --> COMPUTING: Superseded by 0ms trigger (cancel token)
    COMMITTING --> IDLE: Atomic UI commit complete
```

**Orthogonal re-entrancy guards (boolean flags on session state):**

- `is_swapping`: suppresses spurious teardown or scroll events while exchanging views between groups.
- `is_committing`: suppresses spurious `on_selection_modified` / unfold hooks during atomic UI-thread commits.
- `is_undo_guarding`: prevents re-entrant recursion when the `on_modified` undo-past-init safety net invokes `redo`.
- `is_writing_back`: guards **Bridge Proxy** write-back + `origin_view.run_command("save")` so save-hook formatters pull back cleanly without firing a false `[Origin Modified]` badge.

### 4.5 Closure, Unrelated Tabs, and Last-Workspace-Window Guard

- **Smart single-Pane closure:** When either diff **Pane** closes (`on_pre_close` / `on_close`) or moves to another window, transition the **Diff Session** to `CLOSING -> CLOSED` (cancel workers/timers, stop scroll sync, clear regions/phantoms/status keys/`sublime_diff_editor.session` metadata, unfold plugin-owned **Unchanged Folds**).
  - If the remaining **Pane** is a **real file view**, collapse the dedicated window layout to 1 column (`cols: [0.0, 1.0]`) and leave it open as a normal view (preserving user code folds).
  - If the remaining **Pane** is a **Bridge Proxy** or **Ephemeral Source**, prompt **Write Back / Discard / Cancel** (when it is a dirty **Bridge Proxy**) and close the dedicated window so no orphaned proxy stays open.
- **Unrelated tabs inside a dedicated diff window:** Non-diff tabs (e.g., opened via LSP `Goto Definition` or `Ctrl+P`) are ignored for teardown. Scroll polling automatically pauses while either diff **Pane** is not the active view in its group and resumes as soon as both diff **Panes** are visible again.
- **Explicit `Close Diff Session`:** Prompts Write Back/Discard for any dirty **Bridge Proxy** and uses native ST4 save prompts for modified real files before closing the dedicated window.
- **Last non-diff workspace window close guard:** In `on_pre_close_window`, when `confirm_close_last_workspace_window` is `true` and closing the target window would leave only dedicated **Diff Session** windows open (protecting ST4's saved workspace session from being overwritten by ephemeral diff windows), show one `sublime.ok_cancel_dialog` offering to close open **Diff Sessions** first or continue without auto-spawning replacement windows.

---

## 5. Diff Engine Pipeline and Performance Budgets

The diff engine (`plugin/core/diff_engine/`) is pure Python 3.8. It intentionally avoids `difflib.SequenceMatcher` (its `autojunk` heuristic corrupts source files of 200+ lines) and quadratic DP matrices.

### 5.1 Fixed v1 Pipeline Stages

1. **O(N) Identical-Content Fast Path:** Compare raw line lists (and EOL labels when `ignore_line_endings` is `false`); return zero **Hunks** immediately if identical.
2. **Offset-Preserving Normalization (`normalize.py`):**
   - `ignore_whitespace`: `"off"` (exact), `"trim"` (strip leading/trailing horizontal whitespace), or `"all"` (collapse/strip all horizontal whitespace).
   - `ignore_blank_lines`: `bool`. When `true`, standalone blank-line additions/deletions are excluded from comparison and absorbed into unchanged stretches (no **Hunk** or **Alignment Gap** emitted; the anchor scroll map absorbs the vertical offset).
   - `ignore_line_endings`: `bool` (default `true`). When `false`, append each **Pane**'s effective EOL token (`\r\n`, `\n`, `\r`, preserving literal in-buffer `\r`) to line strings before comparison so EOL-only differences produce explicit **Hunks**.
   - Emit `norm_to_raw_left` and `norm_to_raw_right` index maps so every output **Hunk**, **Intraline Change**, **Moved Block**, **Alignment Gap**, and **Overview Marker** uses exact 0-based coordinates in each raw **Comparison Source**.
   - Trailing EOF newline presence/absence is preserved distinctly so `"foo\n"` vs `"foo"` produces a real final **Hunk**.
3. **Common Prefix/Suffix Strip & Line Interning (`line_diff.py`):** Strip identical leading and trailing lines in O(min(N, M)) and intern remaining lines into dense integer IDs (`perfectHashes`).
4. **Coarse Line Alignment (`line_diff.py`):** Run Histogram diff (`max_chain_length = 64`) recursively to pick low-frequency unique anchors. For anchor-less sub-ranges (or chains exceeding 64), fall back to bounded-diagonal Myers / linear-space Hirschberg.
5. **Boundary & Short-Match Heuristics (`heuristics.py`):**
   - Run Git `xdl_change_compact` + indent-heuristic boundary shifting (`score_split`) to align **Hunk** boundaries cleanly with blank lines and indentation changes.
   - Run short-match bridging: merge adjacent **Hunks** separated by a single unchanged line containing `<= 4` non-whitespace characters.
6. **Modified-Hunk Line Pairing & Intraline Changes (`intraline.py`):**
   - Within each modified **Hunk** (both left and right spans non-empty), pair deleted and inserted lines monotonically using token-multiset Sørensen–Dice similarity (`threshold >= 0.40`):
     - Exact order-preserving DP when `m * n <= 400`.
     - Windowed linear scan (`W = 3`) when `m * n > 400`.
     - Leave dissimilar lines unpaired to avoid noisy full-line intraline highlights.
   - Tokenize paired lines into subword-aware tokens: `camelCase` and `snake_case` subwords, horizontal whitespace runs, and punctuation/symbol tokens.
   - Run Myers diff on token IDs followed by short-match cleanup (bridge 1–2 character unchanged punctuation/whitespace runs sandwiched between adjacent edits).
   - When `ignore_whitespace` is `"trim"` or `"all"`, suppress ignored whitespace differences inside **Intraline Changes** for consistency.
   - Skip **Intraline Changes** on any line exceeding `max_intraline_line_length` (`4,000` chars) or `max_intraline_tokens` (`512` tokens).
7. **Moved Block Detection (`moves.py`, enabled by default via `show_moves: true`):**
   - Match unmatched deleted and inserted line ranges using whitespace-trimmed normalization (surviving re-indentation).
   - Build an inverted line-hash index, ignoring ultra-common hashes whose frequency exceeds `32`.
   - Candidate thresholds: minimum `3` contiguous lines, minimum `2` non-trivial lines, and minimum `20` non-whitespace characters.
   - Support edited moves by merging collinear move runs across small edit gaps (`<= 2` lines or `<= 25%` of combined span) when the overall matched-line ratio is `>= 0.65`.
   - Run local inner line-pairing and **Intraline Change** refinement inside each confirmed **Moved Block**.
   - Ambiguous/duplicate resolution: greedy 1:1 non-overlapping pairing ordered by descending matched weight, breaking ties by nearest line distance; suppress matches when more than `2` identical candidates tie at the top score.

### 5.2 Per-Session Toggles and Badges

Session toggles mutate only the active **Diff Session** (never global settings or other open sessions) and trigger an immediate `0 ms` re-diff:

- `ignore_whitespace`: `"off"` (default) | `"trim"` (`[WS:Trim]`) | `"all"` (`[WS:All]`)
- `ignore_blank_lines`: `false` (default) | `true` (`[NoBlank]`)
- `ignore_line_endings`: `true` (default) | `false` (`[EOL:CRLF!=LF]` shown whenever effective EOLs differ)
- `show_moves`: `true` (default) | `false` (`[Moves:Off]`)
- `collapse_unchanged`: `false` (default) | `true` (`[Folded]`)
- `sync_horizontal_scroll`: `true` (default) | `false`

### 5.3 Live Re-Diff Debounce, Worker Pool, and Cancellation

- **Immediate (`0 ms`) triggers:** Initial **Diff Session** open, any toggle change, `Swap Panes`, any **Hunk** / **Moved Block** copy/revert, `on_reload`, `on_revert`, `Reload Proxy from Origin`, `Refresh Saved-on-Disk Snapshot`, and `Copy Line Endings`.
- **Typing debounce:** Adaptive delay starting at `live_diff_debounce_ms` (default `150 ms`) and scaling up to `~400 ms` when the previous diff took longer than `100 ms`. Existing highlights and **Alignment Gaps** remain visible during debounce/re-diff (no keystroke flicker).
- **Worker concurrency (`st4/worker.py`):** Run CPU-bound diffs on a shared daemon `ThreadPoolExecutor(max_workers=2)` with a per-session latest-wins pending slot. Never run diffs on `sublime.set_timeout_async` (which shares ST4's single async thread with LSP and other plugins).
- **`CancelToken` (`diff_engine/cancel.py`):** Combines a monotonic session generation counter, a `threading.Event`, and a `time.monotonic()` deadline checked periodically (approximately every `1,024` Myers steps or `64` Histogram recursions). Stale worker results are discarded immediately if cancelled or if `(left.change_count(), right.change_count())` no longer matches the snapshot taken on the UI thread.

### 5.4 Computation Budget and Graceful Degradation

- **Default budget:** `max_computation_time_ms = 5000` (configurable; `0` disables timeout). Split approximately:
  - `60%` coarse line alignment
  - `25%` **Intraline Change** refinement
  - `15%` **Moved Block** detection
- **Timeout partial fallback:** On timeout (`hit_timeout = True`), return best-effort partial alignment retaining Histogram anchors already found and emitting coarse delete+insert **Hunks** for timed-out sub-ranges, skipping remaining intraline/move work, and showing an unobtrusive status-bar timeout notice.
- **Viewport-first intraline prioritization:** Within the `25%` intraline budget, refine **Hunks** nearest the active visible viewport first so visible edits retain **Intraline Changes** even on massive diffs.
- **Moved Block skip guard:** Skip **Moved Block** detection when total unmatched lines exceed `5,000` or when `< 25%` of the total budget remains.
- **Large-file guard:** When either **Comparison Source** exceeds `large_file_line_threshold` (`50,000` lines) or `large_file_size_mb` (`10 MB`), show a warning and offer an opt-in coarse diff mode (coarse line alignment only, skipping intraline/moves).

---

## 6. Visual Rendering, Color Scheme Mapping, Minimap, and Gutter

### 6.1 Runtime Color Scheme Probing (Zero Scheme Mutation)

`st4/renderer.py` probes the active color scheme per view via `view.style_for_scope()` on initial load and whenever `color_scheme` changes.

> **Critical ST4 4215 finding (Probe 3):** ST4 auto-synthesizes `diff.deleted`, `diff.inserted`, `diff.deleted.char`, and `diff.inserted.char` with distinct `background` colors and **empty `source_file == ""`** across built-in (`Mariana`, `Monokai`, `Breakers`, `Celeste`, `Sixteen`) and third-party (`Dark+`) schemes. Probing MUST accept `bool(style.get("background"))` and MUST NOT gate on `source_file != ""`.

Priority fallback chains (each role overridable in `scope_overrides`):

| Role | `scope_overrides` Key | Fallback Chain |
|---|---|---|
| Deletion line | `deleted` | `diff.deleted.sublime-diff-editor` -> `diff.deleted` -> `markup.deleted` -> `region.redish` |
| Insertion line | `inserted` | `diff.inserted.sublime-diff-editor` -> `diff.inserted` -> `markup.inserted` -> `region.greenish` |
| Deletion intraline | `deleted_char` | `diff.deleted.char.sublime-diff-editor` -> `diff.deleted.char` -> underline fallback |
| Insertion intraline | `inserted_char` | `diff.inserted.char.sublime-diff-editor` -> `diff.inserted.char` -> underline fallback |
| **Moved Block** | `moved` | `diff.moved.sublime-diff-editor` -> `region.purplish` |
| Active **Hunk** outline | `active_hunk` | `diff.active.sublime-diff-editor` -> matching **Hunk** scope -> `region.bluish` |

Note: If a color scheme lacks distinct `diff.*.char` background contrast relative to its line scope, `intraline_style: "auto"` automatically degrades **Intraline Changes** to solid underline rendering.

### 6.2 Hunk, Intraline, Moved Block, and Active Outline Rendering

- **2-color Hunk semantics:** Pure deletions and the Left **Pane** of modified **Hunks** use the deletion hue (reddish). Pure additions and the Right **Pane** of modified **Hunks** use the insertion hue (greenish).
- **Line-level Hunks:** Use `view.full_line(r)` with `RegionFlags.DRAW_NO_OUTLINE | RegionFlags.NO_UNDO`. (Probe 7 verified `RegionFlags.NO_UNDO = 8192` keeps `change_count()` delta at `0`.)
- **Intraline Changes:** Controlled by `intraline_style` (`"auto" | "fill" | "underline" | "outline" | "off"`). Always include `RegionFlags.HIDE_ON_MINIMAP | RegionFlags.NO_UNDO`.
  - `"fill"`: layered stronger char-scope fill.
  - `"underline"`: `DRAW_SOLID_UNDERLINE | DRAW_NO_FILL | DRAW_NO_OUTLINE`.
  - `"outline"`: `DRAW_NO_FILL` outline.
  - `"auto"`: `"fill"` when probed char scope provides distinct contrast, else `"underline"`.
  - `"off"`: skip intraline regions.
  - Skip 0-width opposite intraline points by default (`highlight_empty_intraline: false`) to avoid visual noise and ST4 HiDPI `DRAW_EMPTY` double-rendering (`sublimehq/sublime_text#6968`).
  - When `ignore_whitespace == "off"`, changed whitespace spans receive normal **Intraline Change** highlighting.
- **Active Hunk / active Moved Block outline:** Draw `DRAW_NO_FILL | HIDE_ON_MINIMAP | NO_UNDO` around the active **Hunk** across both **Panes** (and around **both** source and destination ranges simultaneously for an active **Moved Block**).
- **Moved Blocks:** Base `region.purplish` (or override) light tint + outline + move gutter glyph. Unchanged/re-indented lines inside a **Moved Block** keep clean purple styling; content-edited lines inside a **Moved Block** layer red/green line and **Intraline Change** highlights.
- **Alignment Gap `minihtml` styling:** Render each `LAYOUT_BLOCK` phantom as a subtle theme-tinted band with low-contrast top/bottom hairline borders derived from the active scheme's background/foreground. Reset `margin: 0; padding: 0` inside a scoped body so theme `phantom_css` cannot inject unexpected vertical height.

### 6.3 Overview Markers (Minimap and Gutter) and Fallbacks

- **Minimap:** ST4 mirrors `view.add_regions()` onto the built-in minimap automatically (no `SHOW_ON_MINIMAP` flag exists). Line-level **Hunks** and **Moved Blocks** omit `HIDE_ON_MINIMAP`; **Intraline Changes** and active outlines set `HIDE_ON_MINIMAP`. For pure additions/deletions (0 lines on the opposite **Pane**), never tint an unchanged neighbor line on the 0-line **Pane**; render minimap bands only on the changed **Pane**.
- **Gutter icons (`gutter_icons`):** Monochrome icon assets loaded via `Packages/SublimeDiffEditor/icons/`:
  - `"bars"` (default): thin tinted vertical edge bar (`bar.png`) for added/deleted/modified lines, move glyph (`move.png`) for **Moved Blocks**, and boundary anchor (`anchor.png`) on the 0-line opposite **Pane**.
  - `"symbols"`: explicit symbols (`plus.png`, `minus.png`, `move.png`, `anchor.png`).
  - `"none"`: disable plugin gutter icons to keep the gutter clear for LSP/git/bookmarks.
- **Fallback policies:**
  - *Contrast fallback:* Zero scheme mutation. If fills hurt readability on a custom scheme lacking `diff.*` rules, degrade draw flags (underline intraline and/or `DRAW_NO_FILL` outline-only line **Hunks**) and document `scope_overrides`.
  - *Minimap visibility fallback:* Never inflate or tint adjacent unchanged lines to thicken 1-line minimap bands. Rely on gutter icons, status-bar `Hunk X/N` progress, and `Jump to Hunk...` (also serves users with the minimap hidden).

### 6.4 Right-Edge Inline Annotations

ST4 `view.add_regions(..., annotations=[minihtml], on_navigate=...)` is the canonical v1 mechanism for **Unchanged Folds**, **Moved Blocks**, and active-**Hunk** action controls. It adds zero vertical layout height and avoids `PhantomSet` `Buffer`-binding leaks (`sublimehq/sublime_text#6188`). Where a **Moved Block**'s first line also carries active-**Hunk** controls, merge them into one annotation so annotations never collide on the same line.

### 6.5 Cached Status-Bar Format

Cache the last rendered status string per **Pane** and call `view.set_status(...)` only when the string changes (avoiding redundant IPC during `4 ms` scroll polling).

Primary segments (omitting empty segments):

- Progress: `Hunk X/N` (caret inside active **Hunk**), `–/N Hunks` (outside any **Hunk**), or `No differences` (0 **Hunks**)
- Move summary: `· M moves` (when `M > 0`), plus `⇄ Move #1 -> R:L142` (omit `#1` when only 1 move) when caret is inside a **Moved Block**
- Non-default filter & state badges: `[WS:Trim]`, `[WS:All]`, `[NoBlank]`, `[Moves:Off]`, `[Folded]`, `[EOL:CRLF!=LF]`, `[Enc:A!=B]`, `[RO]`, `[OS:RO]`, `[Same Buffer]`, `[Origin Modified]`, `[Missing on Disk]`
- Transient notices: `"Wrapped to first hunk"`, `"Wrapped to last hunk"`, `"Alignment gaps paused (large diff)"`, timeout notice, `"Moved block is identical"`, `"Files are identical"`.

---

## 7. Alignment, Synchronized Scrolling, and Atomic UI Commit

### 7.1 Hybrid Alignment and Top-of-File Rule

- **Equalization strategy:** Combine calibrated `LAYOUT_BLOCK` **Alignment Gaps** for horizontal row parity across unequal-height **Hunks** with a piecewise-linear anchor scroll map computed from `view.text_to_layout()` at matched **Hunk** boundaries.
- **Line-0 leading unequal Hunks:** ST4 lacks `LAYOUT_ABOVE` (`LAYOUT_BLOCK` always renders below its anchor line), so never attach a `LAYOUT_BLOCK` phantom to line 0 (which would split lines 0 and 1). Use anchor-only scroll mapping for leading line-0 unequal **Hunks**. (`LAYOUT_INLINE` is not adopted.)
- **Alignment Gap phantom overhead calibration:** Probe 4 on ST4 4215/Windows proved `padding`-based `LAYOUT_BLOCK` phantoms scale with exact `0.000 DIP` linearity plus a constant per-view phantom container overhead (`+4.00 DIP` on ST4 4215/Windows). Measure that overhead once per view during `LOADING -> ACTIVE` (and recalibrate whenever `view.line_height()` changes on zoom/font change) via a temporary 1-line probe phantom; subtract the measured overhead from each gap's top/bottom `padding` (`+160.00 DIP` cumulative drift across 40 gaps reduced to `+0.00 DIP`). Reject `nbsp`/`line-height` sizing (`-260.00 DIP` error at 25 lines).
- **Large-diff cap:** Enforce `max_alignment_gaps` (default `500`; `0` disables gaps). Probe 6 measured cold `PhantomSet.update()` at `0.910 ms` (100 gaps), `2.883 ms` (500 gaps), and `4.745 ms` (1,000 gaps). Above the cap, omit **Alignment Gap** phantoms, display `"Alignment gaps paused (large diff)"`, and continue seamlessly with anchor-based scroll sync and full **Hunk** highlighting.

### 7.2 Word Wrap and Horizontal Scroll Synchronization

- **Word wrap:** Preserve each view's existing `word_wrap` by default (`word_wrap: "inherit" | true | false`). When soft wrap is active, compute **Hunk** visual heights in DIPs via `text_to_layout()`, equalize unequal heights at **Hunk** boundaries only (one **Alignment Gap** per unequal-height **Hunk**), and re-align on debounced viewport-width changes. Unchanged-line wrap drift from asymmetric split widths is absorbed by the anchor scroll map without inserting phantoms between unchanged lines.
- **Horizontal scroll sync:** Enabled by default (`sync_horizontal_scroll: true`, toggleable per **Diff Session**). Clamp target `x` independently to each **Pane**'s `[0, max(0, layout_width - viewport_width)]` and store the follower's post-clamp `viewport_position()` so a narrow-line follower never echoes `x` back to a wide-line leader.

### 7.3 Adaptive Polling, Leader Arbitration, and Echo Guards

Scroll sync stays always locked for the lifetime of a **Diff Session**. Probe 6 confirmed `viewport_position()` IPC averages `0.001 ms` per call.

- **Polling loop (`st4/scroll_sync.py`):** Main-thread `sublime.set_timeout` adaptive cadence:
  - Active scrolling: `scroll_poll_active_ms` (default `4 ms`, clamped `4..32`; recommended `4`, `8`, or `16`).
  - Idle focused (after `~300 ms` of stillness): `16 ms`.
  - Unfocused window: `150 ms`.
  - Paused while either diff **Pane** is hidden behind an unrelated tab in its group; stopped immediately when the session leaves `ACTIVE`, `_unload_epoch` changes, or either view fails `is_valid()`.
- **Leader arbitration:** Whichever **Pane** moved by more than `0.25 DIP` from its last-observed `viewport_position()` becomes the leader (simultaneous ties go to the active/focused view).
- **Anti-echo apply:** Compute mapped `(x, y)` through the piecewise-linear anchor table, call `follower.set_viewport_position((x, y), animate=False)`, and immediately record the follower's **post-clamp** `viewport_position()` as the new baseline.
- **Immediate `0 ms` sync triggers:** `scroll_lines`, `move`, `drag_select`, `move_to`, `on_selection_modified`, Find, Goto Line, Go to Definition, minimap click, and **Hunk** navigation jumps.

### 7.4 Atomic 8-Step UI-Thread Commit Pipeline

When a background diff worker finishes and dispatches to the UI thread via `sublime.set_timeout(..., 0)`, execute one atomic commit sequence (Probe 4 confirmed `text_to_layout()` and `layout_extent()` update **synchronously** immediately after `PhantomSet.update()` and `view.fold()`):

1. **Staleness & validity guard:** Verify `_unload_epoch` matches, session is `ACTIVE`, both views satisfy `is_valid()`, and `(left.change_count(), right.change_count())` still matches the dispatched snapshot. Silently discard otherwise.
2. **Capture viewport pin reference:** On the focused **Pane**, record the visible anchor line and its pre-commit `text_to_layout()` y-offset.
3. **Reconcile regions & annotations:** Update `add_regions` for **Hunks**, **Intraline Changes**, **Moved Blocks**, gutter icons, active-**Hunk** / active-pair outlines, and right-edge annotations (`change_count()` delta = `0`).
4. **Reconcile symmetric Unchanged Folds:** Under `is_committing = True`, apply plugin-owned **Unchanged Folds** honoring sticky manual unfolds and preserving pre-existing user code folds.
5. **Reconcile Alignment Gaps:** Update calibrated `padding`-based `LAYOUT_BLOCK` `PhantomSet`s (skipping above `max_alignment_gaps`; recalibrating overhead if `line_height()` changed).
6. **Rebuild anchor map:** Construct the piecewise-linear anchor table synchronously from `text_to_layout()` / `layout_extent()`.
7. **Apply live-edit viewport pin & peer sync:** Compensate the focused **Pane**'s `viewport_position().y` for any upstream **Alignment Gap** delta so the user's edited line stays pinned, then sync the peer **Pane** via `set_viewport_position(..., animate=False)` and update post-clamp baselines.
8. **Update cached status bar:** Write status-bar strings only for segments whose text changed.

---

## 8. Unchanged Region Folding UX

- **Default & toggle:** Disabled by default (`collapse_unchanged: false`). Toggleable per **Diff Session** via Command Palette without mutating global defaults or other open sessions; displays `[Folded]` when active.
- **Thresholds (all configurable):**
  - `unchanged_context_lines = 3`
  - `unchanged_min_hidden_lines = 3`
  - `unchanged_expand_step = 20`
  - An interior unchanged stretch folds when it has `>= 2 * context_lines + min_hidden_lines` (default `>= 9`) lines.
  - A leading (top-of-file) or trailing (bottom-of-file) stretch folds when it has `>= context_lines + min_hidden_lines` (default `>= 6`) lines.
- **Dedicated-line symmetric anchoring:** Fold paired stretches identically across both **Panes** using `view.fold(Region(line(start).a, line(end).b))` (verified synchronously at line 0, interior, and EOF in Probe 5). This keeps surrounding context lines uncluttered and avoids putting fold boundaries directly at the end of visible context lines.
- **Right-edge annotation & explicit line ranges:** Because ST4 exposes no API to customize native left-gutter line-number counting on folded lines, each folded line renders a per-View `add_regions` right-edge `minihtml` annotation displaying explicit 1-based line ranges:
  - Normal: `Lstart–Lend (N unchanged lines) [Expand] [↑ +20] [↓ +20]` (directional arrows omitted where inapplicable, e.g., top/bottom folds).
  - Asymmetric raw counts under `ignore_blank_lines`: `Lstart–Lend (N/M unchanged lines) ...`.
  - When an incremental reveal leaves fewer than `unchanged_min_hidden_lines` lines hidden, automatically expand the entire remaining fold.
- **Sticky manual unfolds:** Any fold expanded by clicking a control, incremental reveal, command, clicking `…`, or Find/Goto auto-unfold remains expanded across debounced live re-diffs until the user invokes `Refold Unchanged Regions` or toggles `collapse_unchanged` off and back on.
- **Boundary editing & navigation protection:**
  - Intercept destructive edits (`left_delete`, `right_delete`, or direct typing at a plugin-owned fold boundary) via `on_text_command` to unfold the adjacent **Unchanged Fold** symmetrically on both **Panes** instead of deleting hidden lines atomically.
  - Plain arrow navigation skips over folded lines without auto-expanding.
  - Clicking `…`, Find (`Ctrl+F`), Goto Line, Go to Definition, or caret/selection placement inside a collapsed **Unchanged Fold** symmetrically unfolds the entire matched fold on both **Panes**, marks it sticky, and rebuilds the anchor table before syncing.
- **Coexistence with user code folds:** Track plugin-owned **Unchanged Folds** separately from pre-existing user-created code folds. Toggling `collapse_unchanged` off or closing the **Diff Session** unfolds only plugin-owned **Unchanged Folds**, preserving user code folds.
- **Boundary states:**
  - *Identical files (0 **Hunks**):* Remain unfolded and show `"Files are identical"`.
  - ***Moved Blocks*:** Treated like **Hunks** for context preservation so moved code is never collapsed.
  - *Asymmetric raw spans under `ignore_blank_lines`:* Fold paired spans symmetrically into one visual fold line on each **Pane** whenever matched unchanged lines `>= min_hidden_lines` and both raw spans have `>= 1` line.

---

## 9. Moved Block UX, Hunk Navigation, and Copy/Revert Editing Actions

### 9.1 Moved Block Representation and Inner-Diff Popup

- **First-line right-edge annotations:** Attached per-View on the first line of both the source (Left **Pane**) and destination (Right **Pane**) of every **Moved Block**:
  - Single move: `⇄ Moved to L142 (+2/-1) [Jump] [Changes]` (Left) / `⇄ Moved from L38 (+2/-1) [Jump] [Changes]` (Right).
  - Multiple moves (`>= 2`): prefix with sequential pair index `#1`, `#2`, ... (e.g., `#1 ⇄ Moved to L142 ...`).
  - Omit `[Changes]` on exact unedited, un-reindented **Moved Blocks**.
  - When a **Moved Block** is the active **Hunk**, merge active-**Hunk** copy/revert links into this single annotation.
- **Active-pair emphasis:** Entering or navigating to either end of a **Moved Block** draws the active outline (`diff.active.sublime-diff-editor`) around **both** source and destination ranges simultaneously.
- **Alignment Gaps:** Emit normal `LAYOUT_BLOCK` **Alignment Gaps** opposite both ends of each **Moved Block** (honoring the line-0 rule and `max_alignment_gaps`).
- **Re-indented-only vs edited Moved Blocks:**
  - *Re-indented only (zero non-whitespace content edits):* Keep clean purple styling on all lines even when `ignore_whitespace == "off"`, label `(re-indented)`, and show indentation differences on demand inside `[Changes]`.
  - *Edited:* Keep purple styling on unchanged/re-indented lines and layer red/green line and **Intraline Change** highlights on content-edited lines, showing edit counts like `(+2/-1)`.
- **On-demand `minihtml` inner-diff popup:** Triggered only by clicking `[Changes]` or invoking `Show Moved Block Changes` (never on hover, avoiding LSP hover collisions). On exact moves, show `"Moved block is identical"` in the status bar. Renders a compact read-only `view.show_popup()` unified diff with `±2` context lines (capped at `~40` rendered lines with an overflow notice), highlighting intraline or indentation diffs, with a clickable `[Jump to Counterpart]` link. Dismisses cleanly on `Esc` or cursor movement.
- **Per-session `show_moves` toggle:** Toggling off triggers a `0 ms` re-diff converting all **Moved Blocks** back to regular delete/add **Hunks** (clearing purple regions, move annotations, and active-pair outlines while pinning the viewport) and displays `[Moves:Off]`.

### 9.2 Hunk Navigation and Active-Hunk Tracking

- **Navigation commands:** `Next Hunk`, `Previous Hunk`, `First Hunk`, `Last Hunk`, `Jump to Hunk...` (quick panel listing both **Hunks** and both ends of **Moved Blocks** with `⇄ Move` / `#N`, direction/target line, and edit/re-indent summary), and `Jump to Moved Block Counterpart`.
- **Order & wrap:** Both source and destination ends of every **Moved Block** are navigable stops in document order. `Next/Previous Hunk` wrap around when `wrap_hunk_navigation` is `true` with `"Wrapped to first hunk"` / `"Wrapped to last hunk"` notice.
- **Focus & centering:** Navigation keeps keyboard focus in the currently focused **Pane**, places the caret on the first line of the target **Hunk** (or the clamped 0-line anchor line when the focused **Pane** has 0 lines in that **Hunk**), calls `show_at_center`, and triggers immediate anchor-map peer sync. Opening a **Diff Session** stays at the initial position (no auto-jump to Hunk 1).
- **Counterpart jump bounce:** Keyboard `Jump to Moved Block Counterpart` focuses the counterpart **Pane** on the **corresponding relative line** (using the inner line map / clamped offset), centers it, and pressing the command again bounces back to the original **Pane** and relative line. Clicking a first-line annotation `[Jump]` jumps to the counterpart's first line.
- **Dynamic active-Hunk tracking & 0-line anchor memory:** `on_selection_modified` updates the active cross-**Pane** outline dynamically and clears it in unchanged stretches. When navigation lands on a 0-line **Hunk**'s anchor line in the unchanged **Pane**, remember that **Hunk** ID as active until the caret moves off that anchor line.

### 9.3 Copy/Revert Editing Actions

- **Command model:**
  - Primary spatial commands: `Copy Hunk to Right`, `Copy Hunk to Left`, `Copy All Hunks to Right`, `Copy All Hunks to Left`.
  - Focus-relative convenience alias: `Revert Hunk from Other Pane` (copies peer **Pane**'s version into focused **Pane**).
  - Whenever a target **Pane** is read-only (`view.is_read_only()`), disable write commands via `is_enabled()` in menus/Command Palette, omit write buttons targeting it from inline annotations, and display a concise status-bar notice if invoked via shortcut.
- **Inline action controls (`inline_hunk_actions: "active" | "all" | "off"`, default `"active"`):**
  - Modified **Hunks**: `[→]` on Left's first line, `[←]` on Right's first line.
  - Pure additions/deletions (0 lines on opposite **Pane**): applicable directional button on the first line of the non-empty **Pane**.
  - **Moved Blocks**: merged into the single first-line move annotation.
- **Copy granularity & raw fidelity:**
  - Empty selection: copy/revert entire active **Hunk**.
  - Multi-**Hunk** / multi-cursor selection: copy/revert every intersecting **Hunk** in one atomic transaction.
  - Strict line subset inside a single **Hunk**: line-granular partial copy using the monotonic line-pairing map (paired lines replace counterparts; unpaired lines insert/delete at their monotonic position).
  - Always copy exact raw source text (never whitespace-normalized text).
- **Split Moved Block actions (no accidental teleporting):**
  - In-place inner-change sync (`Copy Inner Changes to Right` / `Copy Inner Changes to Left`): keeps the **Moved Block** at its relocated position and copies only inner content edits (or leading indentation on re-indented-only blocks).
  - Atomic 2-site relocation (`Apply Move to Left` / `Revert Move on Right`): relocates the block on the target **Pane** via a 2-site edit (insert at peer position + remove at moved position) in one ST4 undo transaction (verified `PASS` in Probe 8).
  - Plain `Copy Hunk` / `Revert Hunk from Other Pane` on an edited/re-indented **Moved Block** syncs inner edits/indentation in place. On an exact unedited **Moved Block**, it does not relocate; it displays a hint pointing to `Apply/Revert Move`.
- **Execution, undo, caret, and confirmation:**
  - Every copy/revert action (single, partial, multi-**Hunk**, 2-site move relocation, and `Copy All Hunks`) runs through the single internal `TextCommand` `sublime_diff_editor_apply_edits` so **one** `Ctrl+Z` cleanly undoes the whole operation.
  - Trigger an immediate `0 ms` re-diff and pin the active **Pane**'s viewport.
  - Keep caret at the copied **Hunk**'s start line by default (`advance_after_copy: false`).
  - Guard `Copy All Hunks` with `sublime.ok_cancel_dialog` showing **Hunk** count and target **Pane** when `confirm_copy_all` is `true`.

---

## 10. Editing Edge Cases, Bridge Proxy Sync, and Binary/Read-Only Guards

### 10.1 Undo/Redo, Edit Bursts, and Same-Buffer Deduplication

- Each **Pane** maintains its own independent native ST4 undo stack (`Ctrl+Z`/`Ctrl+Y` acts strictly on the focused **Pane**).
- Rapid undo/redo chains, multi-cursor edits, Find & Replace All, and formatter bursts coalesce through adaptive `150–400 ms` debounce and latest-wins `CancelToken`.
- When both **Panes** share a buffer (`left.buffer_id() == right.buffer_id()`), deduplicate `on_modified` notifications per `session_id` and show `[Same Buffer]`.

### 10.2 Bridge Proxy Protocol

1. **Sentinel initialization & dual undo-past-init guard:** Populate every **Bridge Proxy** and **Ephemeral Source** through internal sentinel `TextCommand` `sublime_diff_editor_init_buffer`. Guard against undoing past initial text via **both**:
   - `on_text_command` intercepting `undo`/`soft_undo` when `view.command_history(0, True)[0]` matches `sublime_diff_editor_init_buffer`, returning `("sublime_diff_editor_text_noop", {})`.
   - `on_modified` safety net checking `view.command_history(1, True)[0]` for `sublime_diff_editor_init_buffer` (catching programmatic `run_command("undo")`) and immediately invoking `redo` under `is_undo_guarding = True` (verified `PASS` in Probe 8).
2. **`Ctrl+S` / `Cmd+S` interception:** Intercept save via context-gated keymap (`diff_proxy_view` -> `sublime_diff_editor_bridge_save`) plus type-matched `on_window_command` (`sublime_diff_editor_window_noop`) and `on_text_command` (`sublime_diff_editor_text_noop`) fallbacks for `save` / `save_all` so ST4 never opens a Save As dialog on a scratch proxy.
3. **Origin baseline & proactive divergence:** Snapshot `origin_view.change_count()` and content hash when initializing a **Bridge Proxy** (and refresh after every successful write-back). Via `SessionRegistry.by_origin_view`, any edit to Window A's origin view immediately surfaces `[Origin Modified]` in the diff window without silently mutating the **Bridge Proxy**.
4. **`Reload Proxy from Origin`:** Prompts if the **Bridge Proxy** has unsaved local edits, then replaces proxy text in one undoable edit above the init sentinel, resets baseline `change_count`/hash, clears `[Origin Modified]`, and runs a `0 ms` re-diff.
5. **Write-back & divergence conflict handling:** On `Ctrl+S` (or dirty-close **Write Back**), compare origin `change_count()` and content hash against baseline:
   - *Not diverged:* Copy proxy text, `line_endings()`, and `encoding()` into origin view as one atomic edit (preserving origin selection and viewport), then invoke `origin_view.run_command("save")` if file-backed.
   - *Diverged:* Prompt **Overwrite Origin** / **Diff Proxy vs Origin** / **Cancel**.
   - **Diff Proxy vs Origin** opens a new dedicated conflict **Diff Session** with Left = fresh **Bridge Proxy** of Window A's current origin view and Right = read-only **Ephemeral Source** of the diverged proxy text, leaving the original **Diff Session** intact. Copying resolved **Hunks** Right to Left and pressing `Ctrl+S` writes the merge cleanly back to Window A.
6. **Save-hook formatter pull-back:** Wrap write-back plus `origin_view.run_command("save")` under `is_writing_back = True`. If Window A save hooks (`trim_trailing_white_space_on_save`, `ensure_newline_at_eof_on_save`, or LSP format-on-save) mutate origin text during save, pull the post-save origin text back into the **Bridge Proxy** as one atomic edit, refresh baseline `change_count`/hash, and run a `0 ms` re-diff with no false `[Origin Modified]` badge.
7. **Dirty close prompt:** Closing a **Bridge Proxy** with unsaved edits prompts **Write Back** / **Discard** / **Cancel**.
8. **Orphaned Bridge Proxy mode:** When the origin view in Window A closes (or is absent after ST4 restart + rehydration), show `"Origin view closed — Save As to keep changes"`.
   - File-backed origin: `Ctrl+S` / close offers **Write to `<path>`** / **Save As...** / **Discard**.
   - Untitled origin: unlock native Save As (`set_scratch(False)`) so edits are never trapped or lost.

### 10.3 External Disk Modifications and Saved-on-Disk Freshness

- Real file **Panes** rely on native ST4 external-file handling (no background `mtime` polling on focus). `on_reload` and `on_revert` trigger an immediate `0 ms` re-diff. Show `[Missing on Disk]` when a backing file disappears.
- In `Compare with Saved` **Diff Sessions**, automatically refresh the read-only Left Saved-on-Disk **Ephemeral Source** from disk whenever `Ctrl+S` saves the Right **Bridge Proxy** (resolving the diff to 0 **Hunks**) or when the origin view fires `on_reload`, plus expose a manual `Refresh Saved-on-Disk Snapshot` command.

### 10.4 Line Endings, Trailing EOF Newline, and Encoding

- ST4 stores `\n` internally and applies `view.line_endings()` / `view.encoding()` on save, so copy/revert preserves the target **Pane**'s line endings and encoding automatically without mixed-EOL corruption.
- Surface `[EOL:CRLF!=LF]` (or matching labels) when `left.line_endings() != right.line_endings()`, and `[Enc:A!=B]` when `left.encoding() != right.encoding()`.
- Copy `line_endings()` and `encoding()` from origin to **Bridge Proxy** on init and propagate them back on `Ctrl+S` write-back.
- When `ignore_line_endings` is `false`, synthesize each **Pane**'s effective EOL (plus literal in-buffer `\r`) in the diff snapshot so EOL-only differences appear as explicit **Hunks**. Provide `Copy Line Endings to Right` / `Copy Line Endings to Left` (read-only guarded, `0 ms` re-diff).
- Trailing EOF newline differences (`"foo\n"` vs `"foo"`) are real **Hunks**; copying/reverting the final **Hunk** copies trailing EOF newline presence/absence (interior **Hunk** copies never touch EOF newline state).

### 10.5 Binary and Non-Text Input Guards

- Pre-sniff on-disk files for NUL (`\x00`) bytes in the first `8 KB` before opening a text **Diff Session**.
- Post-open guard rejects `sheet.view() is None` (e.g., `ImageSheet`) and `view.encoding() == "Hexadecimal"`.
- Non-blocking notices:
  - Binary-vs-text mismatch or differing byte sizes: report immediately in O(1).
  - Two equal-size on-disk binaries `<= 50 MB`: stream-compare in `64 KB` chunks on a background worker thread (short-circuiting on first differing byte) and report byte-identical vs different.
  - Equal-size binaries `> 50 MB`: report identical size with byte comparison skipped.

### 10.6 Read-Only Files, Read-Only Buffers, and Selection Ephemeral Sources

- `view.is_read_only()` is the canonical dynamic write guard (`diff_pane_writable`, inline button omission, command `is_enabled()`). Mirror origin read-only state onto **Bridge Proxies** and display `[RO]`.
- OS-level read-only files (`not os.access(path, os.W_OK)`) remain editable in-buffer per native ST4 behavior with a passive `[OS:RO]` hint (do not forcibly call `set_read_only(True)`).
- Editable active-selection **Ephemeral Sources** keep `set_scratch(True)` (close never prompts) while allowing `Ctrl+S`/`Cmd+S` to fall through to native ST4 Save As.

---

## 11. Configuration Schema, Default Keymaps, Commands, and Menus

### 11.1 `SublimeDiffEditor.sublime-settings` (33 Keys)

Flat top-level `snake_case` keys matching ST4's shallow-merge `sublime.load_settings()` behavior, plus one empty-by-default `scope_overrides` object.

| Key | Type | Default | Constraints / Values | Reload Scope |
|---|---|---|---|---|
| `show_sidebar` | `bool` | `false` | `true \| false` | new-session |
| `show_minimap` | `bool` | `true` | `true \| false` | new-session |
| `show_status_bar` | `bool` | `true` | `true \| false` | new-session |
| `show_tabs` | `bool` | `true` | `true \| false` | new-session |
| `show_menu` | `bool` | `true` | `true \| false` (Windows/Linux) | new-session |
| `inherit_project_folders` | `bool` | `true` | `true \| false` | new-session |
| `word_wrap` | `str \| bool` | `"inherit"` | `"inherit" \| true \| false` | new-session |
| `confirm_close_last_workspace_window` | `bool` | `true` | `true \| false` | live |
| `sync_horizontal_scroll` | `bool` | `true` | `true \| false` | live |
| `max_alignment_gaps` | `int` | `500` | `>= 0` (`0` disables gaps) | live |
| `scroll_poll_active_ms` | `int` | `4` | clamped `4..32` (rec. `4`, `8`, `16`) | live |
| `gutter_icons` | `str` | `"bars"` | `"bars" \| "symbols" \| "none"` | live |
| `intraline_style` | `str` | `"auto"` | `"auto" \| "fill" \| "underline" \| "outline" \| "off"` | live |
| `highlight_empty_intraline` | `bool` | `false` | `true \| false` | live |
| `scope_overrides` | `object` | `{}` | keys: `deleted`, `inserted`, `deleted_char`, `inserted_char`, `moved`, `active_hunk` | live |
| `ignore_whitespace` | `str` | `"off"` | `"off" \| "trim" \| "all"` | new-session |
| `ignore_blank_lines` | `bool` | `false` | `true \| false` | new-session |
| `ignore_line_endings` | `bool` | `true` | `true \| false` | new-session |
| `show_moves` | `bool` | `true` | `true \| false` | new-session |
| `live_diff_debounce_ms` | `int` | `150` | clamped `50..1000` (scales up to `~400 ms`) | live |
| `max_computation_time_ms` | `int` | `5000` | `>= 0` (`0` disables timeout) | live |
| `max_intraline_line_length` | `int` | `4000` | `>= 0` (`0` disables intraline) | live |
| `max_intraline_tokens` | `int` | `512` | `>= 0` (`0` disables intraline) | live |
| `large_file_line_threshold` | `int` | `50000` | `>= 1000` | live |
| `large_file_size_mb` | `int` | `10` | `>= 1` | live |
| `collapse_unchanged` | `bool` | `false` | `true \| false` | new-session |
| `unchanged_context_lines` | `int` | `3` | `>= 0` | live |
| `unchanged_min_hidden_lines` | `int` | `3` | `>= 1` | live |
| `unchanged_expand_step` | `int` | `20` | `>= 1` | live |
| `inline_hunk_actions` | `str` | `"active"` | `"active" \| "all" \| "off"` | live |
| `advance_after_copy` | `bool` | `false` | `true \| false` | live |
| `confirm_copy_all` | `bool` | `true` | `true \| false` | live |
| `wrap_hunk_navigation` | `bool` | `true` | `true \| false` | live |

**Non-configurable internal constants (kept out of user settings):** `8 KB` binary NUL sniff, `50 MB` / `64 KB` chunked binary comparison limits, `5,000`-line **Moved Block** skip threshold, **Moved Block** criteria (min `3` lines, `2` non-trivial, `20` non-whitespace chars, `>= 0.65` match ratio, hash frequency cap `32`, gap `<= 2` lines / `<= 25%`), `0.40` Dice pairing threshold, `<= 4`-char bridge merge, `max_chain_length = 64` Histogram cap, and `16 ms` idle / `150 ms` unfocused scroll polling intervals.

**Reload & validation policy:** Register one `settings.add_on_change("sublime_diff_editor", ...)` listener and clear it in `plugin_unloaded()`. Live-applied settings immediately re-render, re-diff, or update active sessions; new-session settings affect only newly opened **Diff Sessions** (preserving per-session toggle isolation). Clamp or fall back invalid types, unknown enum strings, or out-of-range numbers to safe defaults and log one concise console warning (`[SublimeDiffEditor] Invalid setting ...`), never raising.

### 11.2 Default Keymaps (10 Bindings, Zero Global Keys)

Ship `Default (Windows).sublime-keymap`, `Default (Linux).sublime-keymap`, and `Default (OSX).sublime-keymap`. Zero global keybindings outside `diff_session_active` / `diff_proxy_view` (keeping `ctrl+k, ctrl+left/right` free for native **Pane** focus switching and ST4's built-in git diff shortcuts untouched outside **Diff Sessions**).

| # | Action | Command ID | Windows / Linux | macOS | Context Key |
|---|---|---|---|---|---|
| 1 | Next Hunk | `sublime_diff_editor_next_hunk` | `ctrl+.` | `ctrl+.` | `diff_session_active` |
| 2 | Previous Hunk | `sublime_diff_editor_prev_hunk` | `ctrl+,` | `ctrl+,` | `diff_session_active` |
| 3 | First Hunk | `sublime_diff_editor_first_hunk` | `ctrl+shift+,` | `ctrl+shift+,` | `diff_session_active` |
| 4 | Last Hunk | `sublime_diff_editor_last_hunk` | `ctrl+shift+.` | `ctrl+shift+.` | `diff_session_active` |
| 5 | Jump to Hunk... | `sublime_diff_editor_jump_to_hunk` | `ctrl+k, ctrl+h` | `super+k, super+h` | `diff_session_active` |
| 6 | Jump to Moved Block Counterpart | `sublime_diff_editor_jump_moved_counterpart` | `ctrl+k, ctrl+m` | `super+k, super+m` | `diff_session_active` |
| 7 | Copy Hunk to Right | `sublime_diff_editor_copy_hunk_right` | `ctrl+k, ctrl+shift+right` | `super+k, super+shift+right` | `diff_session_active` |
| 8 | Copy Hunk to Left | `sublime_diff_editor_copy_hunk_left` | `ctrl+k, ctrl+shift+left` | `super+k, super+shift+left` | `diff_session_active` |
| 9 | Revert Hunk from Other Pane | `sublime_diff_editor_revert_hunk` | `ctrl+k, ctrl+z` | `super+k, super+z` | `diff_session_active` |
| 10 | Bridge Proxy Save | `sublime_diff_editor_bridge_save` | `ctrl+s` | `super+s` | `diff_proxy_view` |

**Notice-preserving read-only gating:** Copy/Revert keybindings gate on `diff_session_active` only (not `diff_pane_writable`) so invoking a shortcut toward a read-only target **Pane** shows the status-bar notice instead of falling through to ST4. Command Palette and context menus disable write items via `is_enabled()`. `diff_pane_writable` remains exposed in `on_query_context` for custom user keymaps.

**Unbound secondary commands (accessible via Command Palette, menus, and annotations):** `Swap Panes`, `Close Diff Session`, `Copy All Hunks`, `Apply/Revert Move`, `Copy Inner Changes`, `Copy Line Endings`, `Show Moved Block Changes`, **Unchanged Fold** toggle/expand/refold commands, diff filter toggles, `Reload Proxy from Origin`, `Refresh Saved-on-Disk Snapshot`, and staging commands.

### 11.3 Command Catalog (`sublime_diff_editor_*`)

All user-facing Command Palette captions use the `"Diff Editor: ..."` prefix (plus `Preferences: Sublime Diff Editor Settings` and `Preferences: Sublime Diff Editor Key Bindings`).

| Command ID | Base Class | Palette Caption / Role |
|---|---|---|
| `sublime_diff_editor_compare_files` | `ApplicationCommand` / `WindowCommand` | CLI entry point (`left`, `right` paths) |
| `sublime_diff_editor_compare_active_with` | `WindowCommand` | `Diff Editor: Compare Active With...` |
| `sublime_diff_editor_compare_with_saved` | `WindowCommand` | `Diff Editor: Compare Active with Saved on Disk` |
| `sublime_diff_editor_select_for_compare` | `WindowCommand` | `Diff Editor: Select for Compare` |
| `sublime_diff_editor_compare_with_selected` | `WindowCommand` | `Diff Editor: Compare with Selected` |
| `sublime_diff_editor_clear_staged` | `WindowCommand` | `Diff Editor: Clear Staged Comparison Source` |
| `sublime_diff_editor_compare_selections` | `TextCommand` | `Diff Editor: Compare Selections` |
| `sublime_diff_editor_mark_selection` | `TextCommand` | `Diff Editor: Select Text for Compare` |
| `sublime_diff_editor_swap_panes` | `WindowCommand` | `Diff Editor: Swap Panes` |
| `sublime_diff_editor_close_session` | `WindowCommand` | `Diff Editor: Close Diff Session` |
| `sublime_diff_editor_next_hunk` | `WindowCommand` | `Diff Editor: Next Hunk` |
| `sublime_diff_editor_prev_hunk` | `WindowCommand` | `Diff Editor: Previous Hunk` |
| `sublime_diff_editor_first_hunk` | `WindowCommand` | `Diff Editor: First Hunk` |
| `sublime_diff_editor_last_hunk` | `WindowCommand` | `Diff Editor: Last Hunk` |
| `sublime_diff_editor_jump_to_hunk` | `WindowCommand` | `Diff Editor: Jump to Hunk...` |
| `sublime_diff_editor_jump_moved_counterpart` | `WindowCommand` | `Diff Editor: Jump to Moved Block Counterpart` |
| `sublime_diff_editor_show_moved_changes` | `TextCommand` | `Diff Editor: Show Moved Block Changes` |
| `sublime_diff_editor_copy_hunk_right` | `WindowCommand` | `Diff Editor: Copy Hunk to Right` |
| `sublime_diff_editor_copy_hunk_left` | `WindowCommand` | `Diff Editor: Copy Hunk to Left` |
| `sublime_diff_editor_revert_hunk` | `WindowCommand` | `Diff Editor: Revert Hunk from Other Pane` |
| `sublime_diff_editor_copy_all_right` | `WindowCommand` | `Diff Editor: Copy All Hunks to Right` |
| `sublime_diff_editor_copy_all_left` | `WindowCommand` | `Diff Editor: Copy All Hunks to Left` |
| `sublime_diff_editor_copy_inner_changes_right` | `WindowCommand` | `Diff Editor: Copy Inner Changes to Right` |
| `sublime_diff_editor_copy_inner_changes_left` | `WindowCommand` | `Diff Editor: Copy Inner Changes to Left` |
| `sublime_diff_editor_apply_move_left` | `WindowCommand` | `Diff Editor: Apply Move to Left` |
| `sublime_diff_editor_revert_move_right` | `WindowCommand` | `Diff Editor: Revert Move on Right` |
| `sublime_diff_editor_copy_line_endings_right` | `WindowCommand` | `Diff Editor: Copy Line Endings to Right` |
| `sublime_diff_editor_copy_line_endings_left` | `WindowCommand` | `Diff Editor: Copy Line Endings to Left` |
| `sublime_diff_editor_toggle_ignore_whitespace` | `WindowCommand` | `Diff Editor: Toggle Ignore Whitespace` |
| `sublime_diff_editor_toggle_ignore_blank_lines` | `WindowCommand` | `Diff Editor: Toggle Ignore Blank Lines` |
| `sublime_diff_editor_toggle_ignore_line_endings` | `WindowCommand` | `Diff Editor: Toggle Ignore Line Endings` |
| `sublime_diff_editor_toggle_show_moves` | `WindowCommand` | `Diff Editor: Toggle Moved Block Detection` |
| `sublime_diff_editor_toggle_horizontal_sync` | `WindowCommand` | `Diff Editor: Toggle Horizontal Scroll Sync` |
| `sublime_diff_editor_toggle_collapse_unchanged` | `WindowCommand` | `Diff Editor: Toggle Collapse Unchanged Regions` |
| `sublime_diff_editor_expand_fold_at_cursor` | `TextCommand` | `Diff Editor: Expand Unchanged Fold at Cursor` |
| `sublime_diff_editor_expand_fold_above` | `TextCommand` | `Diff Editor: Expand Above by Step` |
| `sublime_diff_editor_expand_fold_below` | `TextCommand` | `Diff Editor: Expand Below by Step` |
| `sublime_diff_editor_expand_all_folds` | `WindowCommand` | `Diff Editor: Expand All Unchanged Folds` |
| `sublime_diff_editor_refold_unchanged` | `WindowCommand` | `Diff Editor: Refold Unchanged Regions` |
| `sublime_diff_editor_bridge_save` | `TextCommand` | Internal / keymap `Ctrl+S` **Bridge Proxy** write-back |
| `sublime_diff_editor_reload_proxy_from_origin` | `WindowCommand` | `Diff Editor: Reload Proxy from Origin` |
| `sublime_diff_editor_refresh_saved_snapshot` | `WindowCommand` | `Diff Editor: Refresh Saved-on-Disk Snapshot` |
| `sublime_diff_editor_init_buffer` | `TextCommand` | Internal sentinel init command (undo-past-init anchor) |
| `sublime_diff_editor_apply_edits` | `TextCommand` | Internal single-undo atomic multi-site edit command |
| `sublime_diff_editor_text_noop` | `TextCommand` | Internal type-matched `on_text_command` no-op fallback |
| `sublime_diff_editor_window_noop` | `WindowCommand` | Internal type-matched `on_window_command` no-op fallback |

### 11.4 ST4 Menu Resources

- `Main.sublime-menu`: Adds **only** `Preferences -> Package Settings -> Sublime Diff Editor` (`Settings` and `Key Bindings` via `edit_settings` pointing at `${packages}/SublimeDiffEditor/...`). Leaves `File` and `Tools` untouched.
- `Side Bar.sublime-menu`: 2-file direct compare, 1-file `Select for Compare`, `Compare with Selected`.
- `Tab Context.sublime-menu`: Compare clicked tab with active view, another tab, saved version, or stage.
- `Context.sublime-menu`: Entry points (compare active, saved, selections) plus in-session copy/revert, move, and fold actions.
- `Default.sublime-commands`: Command Palette entries for all user-facing commands plus settings/keybindings shortcuts.

---

## 12. Test Strategy, Fixture Corpus, and ST4 Verification

### 12.1 Tooling, Markers, and Runtime Guardrails

- Dev-only test dependencies: `pytest` + `hypothesis` (shipped `plugin/` stays zero-dependency Python 3.8).
- Markers: `unit`, `integration`, `property`, `benchmark`.
- Hypothesis profiles:
  - Local default: `max_examples=50`, `deadline=None`.
  - CI (`HYPOTHESIS_PROFILE=ci`): `max_examples=200`, `derandomize=True`.
  - Promote discovered failing seeds to explicit unit regression tests.
- Default `pytest` runs `unit + integration + fast property` targeting `< 10 s` locally, with no arbitrary numeric line-coverage gate.
- **Static Python 3.8 compatibility & import-boundary guardrails:**
  - `ast.parse(..., feature_version=(3, 8))` across `plugin/sublime_diff_editor.py`, `plugin/core/`, and `plugin/st4/`.
  - `plugin/core/` imports only Python 3.8 stdlib (zero `sublime`, `sublime_plugin`, `st4`, or third-party imports).
  - `plugin/st4/` imports only stdlib, `core`, `sublime`, and `sublime_plugin`.

### 12.2 Four Headless Test Layers

- **Layer 1 — Direct `core/` unit & Hypothesis property tests:** Zero mocks. Property invariants verify:
  - Exact-mode round-trip reconstruction (`apply_hunks(left, hunks) == right`).
  - Non-overlapping strictly ordered **Hunk**, **Intraline Change**, **Moved Block**, and **Unchanged Fold** ranges.
  - In-bounds offset-preserving `norm_to_raw` maps across all whitespace/blank-line modes.
  - Symmetric **Unchanged Fold** parity and preservation of pre-existing user code folds.
  - Whole, partial-line, multi-**Hunk**, and **Moved Block** copy/revert idempotence and trailing-EOF-newline rules.
  - Monotonic piecewise-linear anchor tables.
  - Structurally valid output under early `CancelToken` abort.
  - Settings clamping and fallback behavior.
- **Layer 2 — Stateful `ports.py` fake integration tests:** Faithful in-memory fakes of `ViewPort`, `WindowPort`, `TimerPort`, `WorkerPort`, and `RendererPort` driven by a deterministic manual-pump scheduler (virtual timers + controllable out-of-order worker completions). Covers `LOADING -> ACTIVE -> CLOSING -> CLOSED`, `IDLE -> DEBOUNCING -> COMPUTING -> COMMITTING`, stale `change_count()` drops, mid-flight `CancelToken` preemption, 8-step atomic commit ordering, smart single-**Pane** teardown, **Bridge Proxy** init/divergence/conflict diff/save-hook pull-back/orphaning, Saved-on-Disk auto-refresh, hot-reload rehydration, and live vs new-session settings reload.
- **Layer 3 — Real-thread concurrency stress test:** Exercises real `ThreadPoolExecutor(max_workers=2)` with rapid edit bursts, `CancelToken` cancellations, latest-wins superseding, and `shutdown(wait=False)` to catch real `threading.Event` races or reference leaks.
- **Layer 4 — Static ST4 resource validation:** Parses all shipped `plugin/*.sublime-*` JSON/commented-JSON files and verifies every command ID uses `sublime_diff_editor_*` and maps to a registered command class, zero global keybindings exist outside `diff_session_active` / `diff_proxy_view`, and all settings keys match the schema validator.
- **Explicit non-goal:** Do **not** build a fake `sublime` / `sublime_plugin` stub module to unit-test `st4/` internals. Verify thin ST4 adapter glue against real Sublime Text 4.

### 12.3 Fixture Corpus & Degradation Benchmarks

- Curated synthetic fixtures under `tests/fixtures/` (`alignment_indent/`, `intraline/`, `whitespace_eol/`, `moved_blocks/`, `folding/`, `hunk_actions/`, `edge_cases/`) using paired `left.*` / `right.*` files and lightweight `expected.json`. Reserve golden outputs for heuristic quality cases (Git indent shift, `<= 4`-char bridge merge, subword Myers intraline, exact/re-indented/edited/ambiguous **Moved Blocks**, sticky manual unfolds, partial/multi-**Hunk** and **Moved Block** edits); use invariants elsewhere.
- Protected by `.gitattributes` (`tests/fixtures/** -text`) **and** programmatic byte-exact Python builders for CRLF/LF/CR mismatches, literal in-buffer `\r`, trailing EOF newline presence/absence, UTF-8 BOM/encoding labels, `8 KB` NUL binary sniffing, and `64 KB` chunked binary comparison (`<= 50 MB` vs `> 50 MB`).
- Deterministic seeded in-memory generators for `1k`, `10k`, `50k` lines / `10 MB`, and `> 4,000`-char / `> 512`-token minified lines (never commit giant blobs to Git).
- **Deterministic degradation tests (always on):** Injected monotonic clock + forced-low budgets test `hit_timeout = True` partial fallback, `CancelToken` abort, viewport-first intraline priority, `4,000`-char / `512`-token intraline skip, `5,000`-unmatched-line move skip, and `50,000`-line / `10 MB` large-file guard.
- **Opt-in benchmarks (`@pytest.mark.benchmark`):** Excluded from default `pytest`; reports p50/p95 wall-clock timings for `1k`, `10k`, and `50k`-line workloads.

### 12.4 Dual Real Sublime Text 4 Verification

1. **Automated in-ST4 self-test harness (`tests/st4_harness/`):** Separate dev-only ST4 plugin excluded from `.sublime-package`, with zero test-only seams inside `core/` or `st4/`. Exposes `sublime_diff_editor_run_selftest` reporting PASS/FAIL on:
   - Calibrated `padding`-based `LAYOUT_BLOCK` **Alignment Gap** drift (`<= 0.5 DIP`).
   - Runtime `style_for_scope` `bool(style.get("background"))` probing.
   - `change_count()` stability across highlight/fold/phantom commits.
   - **Bridge Proxy** sentinel undo-past-init + `Ctrl+S` write-back + save-hook pull-back.
   - `on_query_context` gates (`diff_session_active`, `diff_proxy_view`, `diff_pane_writable`).
   - `plugin_unloaded()` / `plugin_loaded()` hot-reload rehydration.
2. **Release-gated manual ST4 QA checklist (run against the built `.sublime-package` before publishing a Draft Release):**
   - Mouse wheel, trackpad, and scrollbar sync smoothness (including Windows DPI scaling and `word_wrap: true`).
   - Theme legibility across built-in (`Mariana`, `Monokai`, `Breakers`, `Celeste`, `Sixteen`) and custom color schemes (e.g., `Dark+`).
   - Minimap **Overview Markers** and gutter icons (`bars`, `symbols`, `none`) alongside ST4 git/LSP markers.
   - **Unchanged Fold** range labels, `[Expand]` / `[↑ +20]` / `[↓ +20]` clicks, `…` symmetric unfold, and delete-at-fold-boundary guard.
   - **Moved Block** annotations (`#1`/`#2`), `[Changes]` popup, and `[Jump]` bounce toggle.
   - Last-non-diff-window close confirmation feel.
   - External disk edit/reload and `[Missing on Disk]` badge.
   - Windows, Linux, and macOS keymap and context-menu smoke checks.

---

## 13. Cross-Platform CI, Packaging, Release Pipeline, and Dev Workflow

### 13.1 Line-Ending Hygiene (`.gitattributes`)

- Enforce `eol=lf` for Python source, config files, `.python-version`, and ST4 JSON/menu/keymap/settings resources.
- Enforce `tests/fixtures/** -text` so Windows Git `core.autocrlf` never corrupts EOL or binary fixtures.

### 13.2 GitHub Actions CI (`.github/workflows/ci.yml` and `benchmarks.yml`)

- **`.github/workflows/ci.yml`** (triggers on `push` to `main` and all `pull_request` events):
  - Test matrix: `windows-latest`, `ubuntu-latest`, `macos-latest` on CPython `3.8` provisioned via `astral-sh/setup-uv` (`uv python install 3.8`, avoiding EOL `actions/setup-python` breakage).
  - Runs `pytest` with `HYPOTHESIS_PROFILE=ci` covering Layers 1–4, OS path handling, and byte-exact CRLF/LF/CR checks.
  - Non-blocking (`continue-on-error: true`) forward-compatibility job on `ubuntu-latest` with latest stable Python (e.g., `3.13`).
  - Static quality gates: `ruff check`, `ruff format --check` across `plugin/`, `tests/`, and `scripts/`; `mypy --python-version 3.8` (`strict` on `plugin/core/`; pragmatic config on `plugin/st4/` and `plugin/sublime_diff_editor.py`).
  - Package build-and-verify matrix across Windows, Linux, and macOS asserting **byte-for-byte SHA-256 equality** of `dist/SublimeDiffEditor.sublime-package`.
- **`.github/workflows/benchmarks.yml`:** Manual `workflow_dispatch`, runs `pytest -m benchmark` on Python 3.8, prints p50/p95 summary to the GitHub Actions job summary, and uploads raw JSON timings as an artifact.

### 13.3 Deterministic `.sublime-package` Builder (`scripts/build_package.py`)

Pure Python 3.8+ stdlib (`zipfile`), producing a single universal `dist/SublimeDiffEditor.sublime-package` (never renamed per OS or versioned, because ST4 derives the package name and `Packages/SublimeDiffEditor/...` resource paths from the archive filename).

- **Strict allowlist:**
  - From `plugin/`: `.python-version`, `sublime_diff_editor.py`, `core/**/*.py`, `st4/**/*.py`, `*.sublime-settings`, `*.sublime-keymap`, `*.sublime-commands`, `*.sublime-menu`, `icons/**` (excluding `__pycache__/`, `*.pyc`, `*.pyo`, `.DS_Store`, `Thumbs.db`).
  - From repo root: `LICENSE` (MIT).
- **Strictly excluded:** `tests/`, `tests/st4_harness/`, `docs/`, `scripts/`, `.github/`, `pyproject.toml`, `uv.lock`, `CHANGELOG.md`, `README.md`, `prototype_st4_spike/`, `temp/`, and all dev tooling.
- **Reproducibility guarantees:** Lexicographically sorted entries, POSIX `/` member paths, fixed timestamp (`1980-01-01 00:00:00`), normalized permissions (`0o644`), and LF (`\n`) normalization on `.python-version` and text resources.
- **CI archive verification:** Exact allowlisted member set, `.python-version` equals `b"3.8\n"`, all packaged `*.sublime-*` files parse cleanly, `core` imports via `zipimport`, and identical SHA-256 across Windows, Linux, and macOS builds.

### 13.4 Versioning, Tagging, and Draft GitHub Release (`.github/workflows/release.yml`)

- Trigger on SemVer tag push: `vX.Y.Z` (stable) or `vX.Y.Z-*` (auto-marked prerelease).
- Verify git tag matches `plugin/core/version.py` and `pyproject.toml`.
- Extract matching Keep a Changelog section from `CHANGELOG.md` (fail on stable `vX.Y.Z` if missing) and append auto-generated PR/commit links.
- Gate on full Windows/Linux/macOS test matrix, static checks, and cross-OS SHA-256 equality check.
- Run zero-secret `actions/attest-build-provenance` on `dist/SublimeDiffEditor.sublime-package`.
- Create a **Draft** GitHub Release attaching **only** `SublimeDiffEditor.sublime-package` (no `SHA256SUMS.txt`; GitHub Releases natively expose asset digests alongside SLSA provenance). Maintainer completes the manual ST4 QA checklist against the built package before publishing.

### 13.5 Local ST4 Dev & QA Install Helper (`scripts/dev_install.py`)

Pure Python 3.8+ stdlib helper (excluded from `.sublime-package`). Auto-detects ST4 Data directories (`%APPDATA%\Sublime Text` on Windows, `~/.config/sublime-text` on Linux, `~/Library/Application Support/Sublime Text` on macOS) with `--st-data-dir <path>` override for portable installs.

- `link [--with-harness] [--st-data-dir ...]`: Links `plugin/` to `<ST Data>/Packages/SublimeDiffEditor` (Windows `mklink /J` junction requiring no Admin/Developer Mode; POSIX `os.symlink`), optionally links `tests/st4_harness/` to `<ST Data>/Packages/SublimeDiffEditorHarness`, and warns/removes any conflicting `Installed Packages/SublimeDiffEditor.sublime-package`.
- `install-pkg [--st-data-dir ...]`: Runs `scripts/build_package.py`, removes any live `Packages/SublimeDiffEditor` dev link first, and copies `dist/SublimeDiffEditor.sublime-package` to `<ST Data>/Installed Packages/`.
- `uninstall [--st-data-dir ...]`: Removes `Packages/SublimeDiffEditor` link/junction (refusing to delete an unrelated non-link directory without `--force`), `Packages/SublimeDiffEditorHarness`, and `Installed Packages/SublimeDiffEditor.sublime-package`.

---

## 14. Cross-Ticket Reconciliation & Traceability Matrix

### 14.1 Reconciled Supersessions and Refinements

All 16 resolved decision/research/prototype tickets have been verified with zero remaining contradictions under the precedence rule **`ADR-0002` > `ADR-0001`**, **Prototype 11 empirical ST4 4215 findings > pre-prototype assumptions**, and **later ticket refinements > earlier sketches**:

1. **Dedicated-window-only hosting (`ADR-0002`, Tickets 11 & 12 supersede Ticket 04 / `ADR-0001`):** Same-window 2-column split hosting and layout snapshot/restore are removed. Clean files open directly via `open_file(FORCE_GROUP)` + `set_view_index`; dirty/untitled/Saved-on-Disk comparisons use **Bridge Proxies** (write-back on `Ctrl+S`/`Cmd+S` only); active selections open as scratch **Ephemeral Sources** with native Save As fallthrough.
2. **ST4 Build 4215 empirical calibrations (Ticket 11 / `PROTOTYPE_PROBE_REPORT.md` refine Tickets 05, 06, 08, 09, 10):** Line-0 leading unequal **Hunks** stay anchor-only (`LAYOUT_INLINE` rejected); `padding`-based `LAYOUT_BLOCK` gaps calibrate per-view constant overhead (`+4.00 DIP` -> `+0.00 DIP` drift over 40 gaps); `text_to_layout()` and `layout_extent()` update synchronously; scroll polling raised to `4 ms` active / `16 ms` idle / `150 ms` unfocused with `> 0.25 DIP` threshold and cached status-bar writes; runtime scope probing checks `bool(style.get("background"))` (never `source_file != ""`); fold annotations show explicit `Lstart–Lend (N unchanged lines)`.
3. **Repository layout vs ST4 runtime root (Ticket 16 refines Ticket 12):** Shipped runtime files live under `plugin/` in Git (`pythonpath = ["plugin"]`, `mypy_path = "plugin"`), packaged to archive root by `scripts/build_package.py` alongside repo-root `LICENSE`.
4. **Intraline style enum (Ticket 14 refines Ticket 06):** `intraline_style` supports 5 values: `"auto" | "fill" | "underline" | "outline" | "off"` (default `"auto"`).
5. **Dual no-op command targets (`ADR-0002`, Tickets 11 & 14):** Internal `sublime_diff_editor_text_noop` (`TextCommand`) and `sublime_diff_editor_window_noop` (`WindowCommand`) provide type-matched `on_text_command` / `on_window_command` interception fallbacks.

### 14.2 Source-to-Spec Traceability

| Source Artifact | Primary Spec Section(s) |
|---|---|
| [GLOSSARY.md](../../GLOSSARY.md) | §2 |
| [ADR-0002-dedicated-window-diff-hosting.md](../adr/ADR-0002-dedicated-window-diff-hosting.md) | §1, §4.1–4.2, §10.2 |
| [PROTOTYPE_PROBE_REPORT.md](../../temp/PROTOTYPE_PROBE_REPORT.md) | §6.1, §7.1, §7.3–7.4, §8, §10.2, §14.1 |
| [TIX-0001-01](../tix/TIX-0001-sublime-diff-editor/issues/01-st4-visual-rendering-and-minimap-api.md) | §6, §7.1, §8 |
| [TIX-0001-02](../tix/TIX-0001-sublime-diff-editor/issues/02-st4-scroll-sync-and-view-lifecycle-api.md) | §4.1, §7.3, §10.2 |
| [TIX-0001-03](../tix/TIX-0001-sublime-diff-editor/issues/03-pure-python-smart-diff-algorithms.md) | §5 |
| [TIX-0001-04](../tix/TIX-0001-sublime-diff-editor/issues/04-entry-points-and-diff-session-workflows.md) | §1.3, §4.1–4.3, §4.5 |
| [TIX-0001-05](../tix/TIX-0001-sublime-diff-editor/issues/05-alignment-and-scroll-sync-design.md) | §7 |
| [TIX-0001-06](../tix/TIX-0001-sublime-diff-editor/issues/06-visual-highlighting-minimap-and-theme-mapping.md) | §6 |
| [TIX-0001-07](../tix/TIX-0001-sublime-diff-editor/issues/07-diff-engine-algorithms-and-performance-budget.md) | §5 |
| [TIX-0001-08](../tix/TIX-0001-sublime-diff-editor/issues/08-unchanged-region-folding-ux.md) | §8 |
| [TIX-0001-09](../tix/TIX-0001-sublime-diff-editor/issues/09-moved-block-detection-ux.md) | §9.1–9.2 |
| [TIX-0001-10](../tix/TIX-0001-sublime-diff-editor/issues/10-hunk-actions-and-navigation-ux.md) | §9.2–9.3 |
| [TIX-0001-11](../tix/TIX-0001-sublime-diff-editor/issues/11-prototype-st4-phantom-alignment-and-scroll-sync.md) | §4.1, §6.1, §7.1, §7.3–7.4, §8, §10.2, §14.1 |
| [TIX-0001-12](../tix/TIX-0001-sublime-diff-editor/issues/12-plugin-architecture-state-and-threading.md) | §3, §4.4–4.5, §5.3, §7.4 |
| [TIX-0001-13](../tix/TIX-0001-sublime-diff-editor/issues/13-editing-edge-cases-and-external-sync.md) | §10 |
| [TIX-0001-14](../tix/TIX-0001-sublime-diff-editor/issues/14-configuration-schema-and-default-keymap.md) | §11 |
| [TIX-0001-15](../tix/TIX-0001-sublime-diff-editor/issues/15-test-strategy-and-fixture-corpus.md) | §12 |
| [TIX-0001-16](../tix/TIX-0001-sublime-diff-editor/issues/16-ci-packaging-and-release-pipeline.md) | §3.1–3.2, §13 |
