# Sheetline

A spreadsheet calculation engine for an offline workbook editor.

The current version works with one sparse sheet. It parses formulas, tracks cell references and updates affected formulas after an edit. A malformed edit rejects the whole batch. Sheets can be saved as JSON and reopened with their formulas intact.

The next work is cross-sheet formulas, row and column changes, undo, larger workbooks and a local browser editor. Those parts are not built yet.

## Try it

Run these commands from the repository with Python 3.11 or newer. No package installation is needed.

```sh
python -m sheetline show examples/workshop.json
python scripts/demo.py
python -m unittest discover -s tests -v
python scripts/check_reference.py
```

To apply edits, create an `edits.json` file keyed by cell address. Numbers and labels replace inputs. A string starting with `=` is a formula. `null` deletes a cell.

```json
{"C3": 60, "D3": 18, "E3": "=B3+C3-D3"}
```

```sh
python -m sheetline apply examples/workshop.json edits.json --output edited.json
python -m sheetline show edited.json
```

The source file stays unchanged unless it is explicitly selected as the output. Commands print JSON. Invalid input or a file error produces a nonzero exit code.

## Python API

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

## Current behavior

Arithmetic supports `+`, `-`, `*`, `/`, parentheses and unary signs. Functions are `SUM`, `COUNT`, `MIN`, `MAX` and `AVERAGE`. A range such as `A1:C8` is allowed as a function argument. Blank references act as zero in arithmetic. Aggregates ignore labels and blanks; arithmetic on a label produces an error.

Calculations use Decimal arithmetic with 28 significant digits and half-even rounding. Fractional Python inputs retain the precision of the supplied float. JSON fractional inputs are rejected if conversion to a float would change their decimal value. A formula literal such as `=0.1234567890123456789012345678` preserves its decimal digits. This is a defined subset, not Excel compatibility.

Cycles and formulas that depend on them report `#CYCLE!`. Other calculation errors are `#DIV/0!`, `#VALUE!` and `#NUM!`. Invalid syntax is rejected before any edits take effect. Fixing a cycle or an input error recalculates its dependents.

Only affected formula values are recalculated. An edit still copies the input and cache maps and rebuilds the reverse dependency map, so edit overhead is not limited to the affected cells. Ranges currently expand into individual references. These are explicit limits of the baseline.

Saving writes and flushes a temporary file before replacing the selected file. A failure before replacement preserves the old file. There is no concurrent-writer coordination, autosave history or power-loss recovery guarantee.

See [the format and limits](docs/format.md) and [planned work](docs/roadmap.md). The example contains generated workshop quantities. No accounts or network services are needed.

The reference checker builds expressions separately from the parser, computes expected results with its own evaluator and compares them through generated edit histories. It also checks cycles, repair, long dependency chains and untouched branches. It does not establish the large-workbook targets in the roadmap.
