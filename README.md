# Sublime Diff Editor

Side-by-side interactive, live-editable file and buffer diff editor plugin for Sublime Text 4 (Python 3.8+, zero external runtime dependencies).

## Key Features

- **Dedicated 2-column diff window**: Every Diff Session opens in a focused dedicated window with zero disruption to existing layouts and zero `PhantomSet` leakage.
- **Bridge Proxy write-back on save**: Dirty views, untitled buffers, and Saved-on-Disk comparisons edit locally in the diff window and write back atomically to the origin buffer on `Ctrl+S` / `Cmd+S`, with divergence conflict detection and save-hook formatter pull-back.
- **VS Code-grade pure-Python diff engine**: Histogram line alignment with Myers/Hirschberg fallback, Git indent-heuristic shifting, short-match bridging, monotonic token-Dice line pairing, subword Myers intraline changes, and Moved Block detection.
- **Calibrated alignment & locked scroll sync**: `padding`-based `LAYOUT_BLOCK` Alignment Gaps with per-view overhead calibration, piecewise-linear anchor sync, and clamped horizontal scroll synchronization.
- **Theme-native rendering**: Runtime color-scheme probing without mutating `Packages/User`, minimap Overview Markers, configurable gutter icons (`bars`, `symbols`, `none`), and right-edge inline annotations.
- **Symmetric Unchanged Folds**: Sticky manual unfolds, explicit `Lstart–Lend` range labels, incremental `±20` reveal controls, and preservation of user code folds.

## Installation

### Package Control (GUI — Recommended)

1. Open the Command Palette (`Ctrl+Shift+P` on Windows/Linux, `Cmd+Shift+P` on macOS).
2. Run **`Package Control: Add Repository`**.
3. Paste:
   `https://raw.githubusercontent.com/MaxHasBeenUsed/sublime-diff-editor/main/repository.json`
4. Open the Command Palette, run **`Package Control: Install Package`**, and select **`SublimeDiffEditor`**.

*Note: For offline or local installs, you can also pass a `file:///.../repository.json` path to `Add Repository`, or copy `SublimeDiffEditor.sublime-package` directly into Sublime Text's `Installed Packages/` folder (`Preferences -> Browse Packages...`, then go up one directory).*

### CLI

```bash
python3 scripts/build_package.py --verify
python3 scripts/dev_install.py install-pkg
```

## Default Key Bindings

All bindings are scoped to `diff_session_active` or `diff_proxy_view` (zero global keys):

| Action | Windows / Linux | macOS |
|---|---|---|
| Next Hunk | `ctrl+.` | `ctrl+.` |
| Previous Hunk | `ctrl+,` | `ctrl+,` |
| First Hunk | `ctrl+shift+,` | `ctrl+shift+,` |
| Last Hunk | `ctrl+shift+.` | `ctrl+shift+.` |
| Jump to Hunk... | `ctrl+k, ctrl+h` | `super+k, super+h` |
| Jump to Moved Block Counterpart | `ctrl+k, ctrl+m` | `super+k, super+m` |
| Copy Hunk to Right | `ctrl+k, ctrl+shift+right` | `super+k, super+shift+right` |
| Copy Hunk to Left | `ctrl+k, ctrl+shift+left` | `super+k, super+shift+left` |
| Revert Hunk from Other Pane | `ctrl+k, ctrl+z` | `super+k, super+z` |
| Bridge Proxy Save | `ctrl+s` | `super+s` |

## Development

```bash
python3 scripts/dev_install.py link
# Include the automated ST4 self-test harness:
python3 scripts/dev_install.py link --with-harness
```

### Testing & Verification

```bash
pytest
HYPOTHESIS_PROFILE=ci pytest tests/property
ruff check plugin tests scripts
ruff format --check plugin tests scripts
mypy plugin/core plugin/st4 plugin/sublime_diff_editor.py
python3 scripts/build_package.py --verify
```

## License

MIT — see [LICENSE](LICENSE).
