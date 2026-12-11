# Sheet format

```json
{
  "format": 1,
  "cells": {
    "A1": "Panels",
    "A2": 12,
    "B2": 3,
    "C2": "=A2*B2",
    "C3": "=SUM(C2:C2)"
  }
}
```

The top-level object contains exactly `format` and `cells`. Version 1 accepts integer and finite float inputs, labels, and formula strings. Booleans, nested values and stored nulls are rejected. Omit a cell to leave it blank. Null is permitted only in edit objects, where it means delete.

Stored addresses use uppercase A1 notation, from `A1` through `XFD1048576`. The address space does not allocate empty cells. Formula references and function names accept either case. Absolute references, sheet names, named ranges and string literals inside formulas are not supported.

Ranges run from the top-left corner to the bottom-right corner, inclusive, and visit cells in row order. They are allowed as direct aggregate arguments, such as `SUM(A1:B4, C8*2)`. Reversed corners and range arithmetic are rejected. Repeated arguments count repeatedly in an aggregate.

`SUM()`, `COUNT()`, `MIN()` and `MAX()` return zero when there are no numeric inputs. `AVERAGE()` returns `#DIV/0!` in that case. Aggregate functions propagate referenced errors, including in `COUNT`. A direct blank reference returns zero, while a direct label reference returns the label. Labels used in arithmetic produce `#VALUE!`.

## Limits

The baseline stores up to 10,000 cells. A formula can read at most 4,096 cell references, counting repetitions and every cell inside a range. All formulas together can read at most 100,000 references; the dependency graph also has a 100,000-edge limit. Reference budgets are checked before expanding ranges. Formula and label strings are limited to 4,096 characters. A formula has at most 2,048 compiled operations and 48 levels of nesting. File input and serialized output are limited to 8 MiB.

Numeric inputs and formula literals have at most 28 coefficient digits. Nonzero values must have an adjusted decimal exponent between -100 and 100. Arithmetic outside that range returns `#NUM!`; out-of-range input is rejected. This also bounds printed numeric results.

JSON objects cannot repeat a key. Unsupported versions, extra fields, invalid UTF-8 and nonfinite JSON numbers are rejected. Numeric tokens are validated before conversion, including values small enough to underflow a float. Fractional JSON numbers must retain their decimal value when converted to a Python float and back to its decimal string. Otherwise they are rejected. Use a formula literal when exact decimal digits beyond float precision matter.

## Edit and save boundaries

`apply_edits` validates the entire batch before replacing the sheet state. Formula evaluation errors are values, so a valid batch that creates a cycle is accepted and displays errors. Bad syntax or exceeded limits reject the batch and preserve its previous inputs and values.

Load recalculates from saved inputs rather than trusting cached values. Save serializes those inputs, writes a temporary file in the destination directory, flushes it and calls `fsync` before `os.replace`. The destination directory must exist. The directory itself is not flushed, so this is not a power-loss durability contract. Multiple writers and changes made outside the process are not coordinated.
