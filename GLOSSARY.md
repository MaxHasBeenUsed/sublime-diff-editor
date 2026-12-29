# Sublime Diff Editor

Side-by-side interactive diff editor plugin for Sublime Text 4 comparing arbitrary files and open buffers.

## Language

**Diff Session**:
An isolated side-by-side comparison of two **Comparison Sources** hosted in a two-pane editor layout.
_Avoid_: diff tab, comparison view, diff mode

**Comparison Source**:
A file on disk, an open editor buffer, an unsaved buffer, a saved-on-disk snapshot of a dirty file, or an extracted text selection loaded into one **Pane** of a **Diff Session**.
_Avoid_: target, input, document

**Staged Comparison Source**:
A **Comparison Source** marked via "Select for Compare" and held until paired with a second **Comparison Source** to open a **Diff Session**.
_Avoid_: pending file, marked target, left slot

**Ephemeral Source**:
A scratch **Comparison Source** not backed by a live file buffer, such as a saved-on-disk snapshot or an extracted text selection.
_Avoid_: temp view, copy buffer, virtual file

**Bridge Proxy**:
A temporary editable **Comparison Source** hosted in a dedicated **Diff Session** window that represents an already-open dirty or unsaved buffer from another window and writes edits back to its origin buffer only on explicit save (distinct from an **Ephemeral Source**, which never writes back).
_Avoid_: scratch bridge, proxy copy, mirror buffer

**Pane**:
Either the left or right side within a **Diff Session**, hosting a **Comparison Source** for live editing (or read-only inspection for a saved-on-disk **Ephemeral Source**).
_Avoid_: panel, column, side, original/modified

**Hunk**:
A contiguous group of changed lines pairing corresponding ranges across both **Panes** of a **Diff Session**.
_Avoid_: chunk, diff block, delta

**Intraline Change**:
A word-level or character-level difference highlighted inside a modified line within a **Hunk**.
_Avoid_: inline diff, sub-diff, word diff

**Moved Block**:
A contiguous sequence of lines relocated from one position in one **Pane** to a different position in the other **Pane** (optionally containing minor inner edits), distinguished from an unrelated deletion and addition.
_Avoid_: relocated chunk, copy-paste block

**Unchanged Fold**:
A collapsed stretch of matched unchanged lines around or between **Hunks** and **Moved Blocks** hidden to keep focus on changes.
_Avoid_: collapsed section, hidden lines

**Alignment Gap**:
Visual vertical spacing inserted opposite an unequal-height **Hunk** so matching lines stay horizontally aligned across both **Panes**.
_Avoid_: spacer, padding line, virtual line

**Overview Marker**:
A theme-colored change indicator shown on the minimap or gutter to locate **Hunks** within a **Pane**.
_Avoid_: scrollbar tick, diff badge
