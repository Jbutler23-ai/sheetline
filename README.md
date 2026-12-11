# Sheetline

A workbook engine for trying different versions of a plan while keeping formulas attached to the same data.

The identity workbook gives sheets, rows and columns stable IDs. Formulas bind to those IDs when entered, including references to other sheets. Moves change addresses without changing the referenced data. Deleting a referenced row or column shows `#REF!`; undo restores the original identities. Save/load retains the bindings.

This is a bounded working prototype. It recalculates the workbook, copies changed maps and retains up to 16 prior states for undo. Compact range indexing, cancellable workers, shared scenario copies, journal recovery and the browser editor are still planned. The goal is one million occupied cells and 100,000 formulas within 2 GiB, including worker processes. That target has not been measured.

The [roadmap](docs/roadmap.md) describes how those parts fit together. The [system contract](docs/system-design.md) defines reference, revision and scenario behavior and the checks they must pass.

## Try it

Run these commands from the repository with Python 3.11 or newer. No package installation is needed.

```sh
python -m sheetline show examples/workshop.json
python scripts/demo.py
python scripts/workbook_demo.py
python -m unittest discover -s tests -v
python scripts/check_reference.py
python scripts/check_workbook.py
```

`workbook_demo.py` exercises named sheets, moves, deletion, undo and save/load. `check_workbook.py` compares generated structural edits against a separate model. The original single-sheet example and arithmetic reference checker remain available as a smaller baseline.

The workbook CLI can show values, inspect a formula's targets, or apply the supplied edit example to a new file.

```sh
python -m sheetline workbook-show examples/workbook.json
python -m sheetline workbook-inspect examples/workbook.json Plan B2
python -m sheetline workbook-apply examples/workbook.json examples/workbook-edits.json --output changed-workbook.json
```

## References that survive moves

```python
from sheetline import Workbook

book = Workbook()
book.add_sheet("Parts", 4, 3)
book.add_sheet("Plan", 2, 2)
book.set_cells("Parts", {"A1": 12, "A2": 25})
book.set_cells("Plan", {"A1": "=Parts!A1*2"})

book.move_rows("Parts", 0, 1, 3)
assert book.values("Plan")["A1"]["value"] == "24"

book.delete_rows("Parts", 3, 1)
assert book.values("Plan")["A1"]["value"] == "#REF!"
book.undo()
assert book.values("Plan")["A1"]["value"] == "24"
```

Structural operation positions are zero-based. A move destination is the final index after removing the moved block. Range membership is fixed when the formula is entered: inserted rows are excluded, moved members remain included, and a deleted member produces a reference error. See [the workbook API and format](docs/workbook.md) for limits and save behavior.

## Original single-sheet CLI

To apply edits, create an `edits.json` file keyed by cell address. Numbers and labels replace inputs. A string starting with `=` is a formula. `null` deletes a cell.

```json
{"C3": 60, "D3": 18, "E3": "=B3+C3-D3"}
```

```sh
python -m sheetline apply examples/workshop.json edits.json --output edited.json
python -m sheetline show edited.json
```

The source file stays unchanged unless it is explicitly selected as the output. Commands print JSON. Invalid input or a file error produces a nonzero exit code.

## Original single-sheet API

```python
from sheetline import Sheet, load, save

sheet = Sheet.from_dict({
    "format": 1,
    "cells": {"A1": 6, "B1": 4, "C1": "=A1*B1", "D1": "=C1+2"},
})
changes = sheet.apply_edits({"A1": 8})
assert changes["recalculated"] == ["C1", "D1"]
assert sheet.values()["D1"] == {"kind": "number", "value": "34"}
save(sheet, "example.json")
assert load("example.json").values() == sheet.values()
```

`to_dict()` returns inputs and formulas. `values()` returns calculated values as tagged strings. `apply_edits()` reports changed inputs and recalculated formulas. Removing a cell also updates formulas that refer to it.

## Arithmetic and current limits

Arithmetic supports `+`, `-`, `*`, `/`, parentheses and unary signs. Functions are `SUM`, `COUNT`, `MIN`, `MAX` and `AVERAGE`. A range such as `A1:C8` is allowed as a function argument. Blank references act as zero in arithmetic. Aggregates ignore labels and blanks; arithmetic on a label produces an error.

Calculations use Decimal arithmetic with 28 significant digits and half-even rounding. Fractional Python inputs retain the precision of the supplied float. JSON fractional inputs are rejected if conversion to a float would change their decimal value. A formula literal such as `=0.1234567890123456789012345678` preserves its decimal digits. This is a defined subset, not Excel compatibility.

Cycles and formulas that depend on them report `#CYCLE!`. Other calculation errors are `#DIV/0!`, `#VALUE!` and `#NUM!`. Invalid syntax is rejected before any edits take effect. Fixing a cycle or an input error recalculates its dependents.

In the original `Sheet` API, only affected formula values are recalculated. An edit still copies the input and cache maps and rebuilds the reverse dependency map, so edit overhead is not limited to the affected cells. The identity `Workbook` prototype currently performs a full calculation. Both versions expand ranges into individual references. Replacing that work is a core part of the roadmap.

Saving writes and flushes a temporary file before replacing the selected file. A failure before replacement preserves the old file. There is no concurrent-writer coordination, autosave history or power-loss recovery guarantee.

See [the format and limits](docs/format.md) and [planned work](docs/roadmap.md). The example contains generated workshop quantities. No accounts or network services are needed.

The reference checker builds expressions separately from the parser, computes expected results with its own evaluator and compares them through generated edit histories. It also checks cycles, repair, long dependency chains and untouched branches. It does not establish the large-workbook targets in the roadmap.
