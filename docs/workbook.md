# Identity workbook prototype

`Workbook` adds named sheets and stable reference bindings. It is separate from the original address-based `Sheet` API. The old API and its format 1 files still work.

## Operations

```python
from sheetline import Workbook, load_workbook, save_workbook

book = Workbook()
book.add_sheet("Parts", rows=6, columns=4)
book.add_sheet("Plan", rows=3, columns=2)
book.set_cells("Parts", {"A1": 12, "A2": 8})
book.set_cells("Plan", {"A1": "=SUM(Parts!A1:A2)"})
book.move_rows("Parts", start=0, count=1, destination=4)
assert book.values("Plan")["A1"]["value"] == "20"
details = book.inspect("Plan", "A1")
save_workbook(book, "plan.json")
restored = load_workbook("plan.json")
assert restored.to_dict() == book.to_dict()
```

Available methods include `add_sheet`, `rename_sheet`, `set_cells`, `insert_rows`, `delete_rows`, `move_rows` and the corresponding column operations. Structural positions are zero-based. A move destination is measured in the axis after removing the block. `set_cells` uses uppercase A1 addresses on the selected sheet; null/None deletes an input. At least one row and one column must remain.

Sheet names contain up to 32 ASCII letters, digits or underscores and cannot start with a digit. Lookup is case-insensitive, and names are unique ignoring case. References can use `Parts!A1`. A range can use `SUM(Parts!A1:B3)`; both ends must belong to the same sheet. References must be within the sheet's existing axes, even when the target cell is blank.

`undo()` and `redo()` return whether they restored a state. Successful mutations advance `revision`. No-op commands do not. Undo and redo also advance the revision; they do not rewind the ID counter. A new mutation clears redo history. Invalid commands leave the workbook and revision unchanged.

## What formulas point to

Each reference captures a sheet, row and column ID when entered. Moving a row or column moves its cell contents and formula bindings together. Renaming a sheet changes the displayed name while preserving those bindings.

Ranges capture their original members in row order. Inserting between those members does not expand the range. Moves do not remove members. If any member's row or column is deleted, the range produces `#REF!`. Undo restores the original member IDs. This deliberately differs from address-based range rewriting.

`inspect(sheet, address)` exposes the cell ID, revision, value and bound references. Each reference includes its current address, or a deleted flag when it no longer has one. The `input` field renders formulas from the current bindings. It expands range members and can contain `#REF!`; it is a reference display, not a guarantee that the rendered text can be re-entered under formula-length and syntax limits.

## Persistence

`to_dict()` produces format 2 with `revision`, `next_id`, `sheets` and `cells`. Sheet records contain live axis order and known axis IDs. Cell records contain either a literal or a bounded sequence of calculation instructions with stable reference tuples. Formula instructions are validated against a fixed set of operations and stack shapes. They are not Python code.

Import rejects duplicate IDs or names, invalid axis order, unknown referenced IDs, invalid instructions, exceeded budgets and an ID counter below the saved identities. Known deleted row or column IDs are retained so reference errors survive a save and reload. Calculated values are rebuilt from the saved bindings.

Saving preserves the current state, bindings, revision and ID counter. It does not preserve undo or redo history. `save_workbook` writes and flushes a temporary file before replacing the destination. An ordinary failure before replacement preserves the existing file. Concurrent writers and power-loss recovery are not implemented.

The CLI accepts an operation list through `workbook-apply`. It runs the operations on the loaded workbook and saves only when the whole list succeeds. A later invalid operation therefore leaves the destination file unchanged. Undo in that list applies only to operations since the file was loaded, because previous undo history was not saved.

## Bounds and unfinished work

The prototype allows eight sheets, 512 live positions per row or column axis, 8,192 known sheet/axis IDs and 2,000 stored cells. It allows 50,000 reference reads and 100,000 calculation instructions across the workbook. Formula-level bounds from [format 1](format.md) still apply. Undo and redo each retain at most 16 prior states. Saved JSON is limited to 8 MiB.

Every mutation performs a full calculation and reconstructs dependency information. Changed maps are copied; unchanged objects can remain shared with prior undo states. Ranges still expand into reference tuples. There are no background workers, scenario forks, compact range index or browser editor yet. Those are described in [the roadmap](roadmap.md).
