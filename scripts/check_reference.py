"""Independent generated-expression checks for the Sheetline baseline.

Expected results come from expression trees created before formula text. This
script never imports the product parser, graph code or evaluator.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal, localcontext
import json
from pathlib import Path
import random
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@dataclass(frozen=True)
class Expr:
    op: str
    args: tuple

    def render(self) -> str:
        if self.op == "const":
            return str(self.args[0])
        if self.op == "ref":
            return self.args[0]
        if self.op == "range":
            return f"SUM(A{self.args[0]}:A{self.args[1]})"
        if self.op == "neg":
            return f"(-{self.args[0].render()})"
        if self.op == "sum":
            return "SUM(" + ",".join(arg.render() for arg in self.args) + ")"
        return f"({self.args[0].render()}{self.op}{self.args[1].render()})"

    def refs(self) -> set[str]:
        if self.op == "ref":
            return {self.args[0]}
        if self.op == "range":
            return {f"A{n}" for n in range(self.args[0], self.args[1] + 1)}
        return set().union(*(arg.refs() for arg in self.args if isinstance(arg, Expr)))

    def calculate(self, values: dict[str, Decimal]) -> Decimal:
        if self.op == "const":
            return Decimal(str(self.args[0]))
        if self.op == "ref":
            return values.get(self.args[0], Decimal(0))
        if self.op == "range":
            return sum((values.get(f"A{n}", Decimal(0)) for n in range(self.args[0], self.args[1] + 1)), Decimal(0))
        if self.op == "neg":
            return -self.args[0].calculate(values)
        if self.op == "sum":
            return sum((arg.calculate(values) for arg in self.args), Decimal(0))
        a, b = (arg.calculate(values) for arg in self.args)
        if self.op == "+":
            return a + b
        if self.op == "-":
            return a - b
        if self.op == "*":
            return a * b
        if self.op == "/":
            return a / b
        raise AssertionError(self.op)


def expression(rng: random.Random, before: int, depth: int = 0) -> Expr:
    if depth >= 3 or rng.random() < 0.28:
        if before > 1 and rng.random() < 0.65:
            return Expr("ref", (f"A{rng.randrange(1, before)}",))
        return Expr("const", (rng.choice([-5, -1, 0, 1, 2, 4, 7, 0.1, 1.25]),))
    kind = rng.choice(["+", "-", "*", "/", "sum", "range", "neg"])
    if kind == "range" and before > 2:
        first = rng.randrange(1, before)
        last = min(before - 1, first + rng.randrange(1, 5))
        return Expr("range", (first, last))
    if kind == "range":
        kind = "+"
    if kind == "neg":
        return Expr("neg", (expression(rng, before, depth + 1),))
    if kind == "sum":
        return Expr("sum", tuple(expression(rng, before, depth + 1) for _ in range(rng.randrange(1, 4))))
    right = Expr("const", (rng.randrange(1, 10),)) if kind == "/" else expression(rng, before, depth + 1)
    return Expr(kind, (expression(rng, before, depth + 1), right))


def as_inputs(model: dict[str, int | float | Expr]) -> dict:
    return {address: "=" + value.render() if isinstance(value, Expr) else value for address, value in model.items()}


def expected_values(model: dict[str, int | float | Expr]) -> dict[str, Decimal]:
    values = {}
    with localcontext() as ctx:
        ctx.prec = 28
        for address in sorted(model, key=lambda a: int(a[1:])):
            value = model[address]
            values[address] = value.calculate(values) if isinstance(value, Expr) else Decimal(str(value))
    return values


def expected_recalculation(old: dict, new: dict, changed: set[str]) -> set[str]:
    reverse: dict[str, set[str]] = {}
    for model in (old, new):
        for address, value in model.items():
            if isinstance(value, Expr):
                for ref in value.refs():
                    reverse.setdefault(ref, set()).add(address)
    affected = set(changed)
    pending = list(changed)
    while pending:
        for dependent in reverse.get(pending.pop(), ()):
            if dependent not in affected:
                affected.add(dependent)
                pending.append(dependent)
    return {address for address in affected if isinstance(new.get(address), Expr)}


def compare_values(sheet, model: dict, label: str) -> int:
    actual = sheet.values()
    expected = expected_values(model)
    assert set(actual) == set(expected), (label, "address mismatch", actual.keys(), expected.keys())
    for address, number in expected.items():
        result = actual[address]
        assert result["kind"] == "number", (label, address, result, str(number))
        assert Decimal(result["value"]) == number, (label, address, result["value"], str(number))
    return len(expected)


def generated_checks(Sheet, seeds: int, edits: int) -> dict:
    compared = 0
    snapshots = 0
    for seed in range(seeds):
        rng = random.Random(94000 + seed)
        model = {f"A{row}": (rng.randrange(-12, 20) if row < 5 or rng.random() < 0.25 else expression(rng, row)) for row in range(1, 81)}
        sheet = Sheet.from_dict({"format": 1, "cells": as_inputs(model)})
        compared += compare_values(sheet, model, f"seed {seed} initial")
        snapshots += 1
        for edit in range(edits):
            old = dict(model)
            for row in rng.sample(range(1, 81), rng.randrange(1, 5)):
                address = f"A{row}"
                choice = rng.random()
                if choice < 0.18:
                    model.pop(address, None)
                elif choice < 0.55:
                    model[address] = rng.randrange(-20, 30)
                else:
                    model[address] = expression(rng, row)
            old_inputs, new_inputs = as_inputs(old), as_inputs(model)
            changed = {address for address in old_inputs.keys() | new_inputs.keys() if old_inputs.get(address) != new_inputs.get(address)}
            changes = {address: new_inputs.get(address) for address in changed}
            reported = sheet.apply_edits(changes)
            label = f"seed {seed} edit {edit}"
            assert set(reported["changed"]) == changed, (label, "changed", reported, changed)
            assert set(reported["recalculated"]) == expected_recalculation(old, model, changed), (label, "recalculated", reported, expected_recalculation(old, model, changed))
            compared += compare_values(sheet, model, label)
            fresh = Sheet.from_dict({"format": 1, "cells": new_inputs})
            assert fresh.values() == sheet.values(), (label, "fresh mismatch")
            assert sheet.to_dict() == {"format": 1, "cells": new_inputs}, (label, "input mismatch")
            snapshots += 1
    return {"seeds": seeds, "edits_per_seed": edits, "snapshots_checked": snapshots, "numeric_values_compared": compared}


def edge_checks(Sheet, SheetError) -> list[str]:
    passed = []
    sheet = Sheet.from_dict({"format": 1, "cells": {"A1": 3, "A2": "=A1+1", "A3": "=A2*2", "B1": 8, "B2": "=B1+4", "C1": "=Z10+1"}})
    result = sheet.apply_edits({"A1": 9})
    assert set(result["recalculated"]) == {"A2", "A3"}, result
    assert sheet.values()["B2"]["value"] == "12"
    result = sheet.apply_edits({"Z10": 7})
    assert set(result["recalculated"]) == {"C1"}, result
    assert Decimal(sheet.values()["C1"]["value"]) == 8
    sheet.apply_edits({"Z10": None})
    assert Decimal(sheet.values()["C1"]["value"]) == 1
    passed.append("independent branch stays cached and blank references invalidate after create/delete")

    before = sheet.to_dict()
    values = sheet.values()
    try:
        sheet.apply_edits({"A1": 99, "A2": "=SUM("})
    except SheetError:
        pass
    else:
        raise AssertionError("invalid edit batch accepted")
    assert sheet.to_dict() == before and sheet.values() == values
    result = sheet.apply_edits({"A1": 9})
    assert not result["changed"] and not result["recalculated"], result
    passed.append("invalid edit batch preserves inputs and cached values; no-op does no recalculation")

    for seed in range(30):
        rng = random.Random(seed + 31000)
        length = rng.randrange(2, 30)
        cells = {f"A{n}": f"=A{n + 1}+1" for n in range(1, length)}
        cells[f"A{length}"] = "=A1+1"
        cells["B1"] = "=A1*2"
        cells["C1"] = 5
        cyc = Sheet.from_dict({"format": 1, "cells": cells})
        values = cyc.values()
        assert all(values[f"A{n}"]["kind"] == "error" for n in range(1, length + 1)), values
        assert values["B1"]["kind"] == "error", values
        assert values["C1"]["kind"] == "number", values
        cyc.apply_edits({f"A{length}": 2})
        values = cyc.values()
        assert all(values[f"A{n}"]["kind"] == "number" for n in range(1, length + 1)), values
        assert Decimal(values["A1"]["value"]) == length + 1
        assert Decimal(values["B1"]["value"]) == 2 * (length + 1)
    passed.append("30 generated cycles mark their dependent branch and repair to independently calculated values")

    length = 3000
    cells = {"A1": 1} | {f"A{n}": f"=A{n-1}+1" for n in range(2, length + 1)}
    chain = Sheet.from_dict({"format": 1, "cells": cells})
    assert Decimal(chain.values()[f"A{length}"]["value"]) == length
    result = chain.apply_edits({"A1": 10})
    assert len(result["recalculated"]) == length - 1
    assert Decimal(chain.values()[f"A{length}"]["value"]) == length + 9
    passed.append("3,000-cell dependency chain calculates and edits without recursion failure")

    numbers = Sheet.from_dict({"format": 1, "cells": {"A1": "=1/7", "A2": "=A1*3", "A3": "=(1+2)*3", "A4": "=1+2*3"}})
    with localcontext() as ctx:
        ctx.prec = 28
        expected = Decimal(1) / Decimal(7) * Decimal(3)
    assert Decimal(numbers.values()["A2"]["value"]) == expected
    assert Decimal(numbers.values()["A3"]["value"]) == 9
    assert Decimal(numbers.values()["A4"]["value"]) == 7
    passed.append("decimal precision and operator precedence agree with separate arithmetic")

    with localcontext() as outside:
        outside.prec = 4
        independent_context = Sheet.from_dict({"format": 1, "cells": {"A1": "=1/7", "A2": "=A1*3"}})
        assert Decimal(independent_context.values()["A2"]["value"]) == expected
    passed.append("formula precision does not inherit a caller's lower Decimal precision")

    mixed = Sheet.from_dict({"format": 1, "cells": {
        "A1": 1.25, "B1": "label", "A2": 2, "B2": 6,
        "C1": "=SUM(A1:B2)", "C2": "=COUNT(A1:B2)", "C3": "=MIN(A1:B2)",
        "C4": "=MAX(A1:B2)", "C5": "=AVERAGE(A1:B2)", "D1": "=B1+1", "D2": "=1/0",
        "E1": "=F1+1", "F1": "=G1+1", "G1": 10,
    }})
    values = mixed.values()
    for address, wanted in {"C1": "9.25", "C2": "3", "C3": "1.25", "C4": "6", "E1": "12", "F1": "11"}.items():
        assert values[address] == {"kind": "number", "value": wanted}, (address, values[address])
    with localcontext() as ctx:
        ctx.prec = 28
        assert Decimal(values["C5"]["value"]) == Decimal("9.25") / 3
    assert values["D1"] == {"kind": "error", "value": "#VALUE!"}
    assert values["D2"] == {"kind": "error", "value": "#DIV/0!"}
    mixed.apply_edits({"B1": 3.5, "G1": 20})
    values = mixed.values()
    assert Decimal(values["C1"]["value"]) == Decimal("12.75")
    assert Decimal(values["C2"]["value"]) == 4
    assert Decimal(values["D1"]["value"]) == Decimal("4.5")
    assert Decimal(values["E1"]["value"]) == 22
    passed.append("rectangular aggregates ignore labels, propagate formula errors, and forward references update")
    return passed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, default=40)
    parser.add_argument("--edits", type=int, default=80)
    parser.add_argument("--output", type=Path, help="Optionally save the result as JSON")
    args = parser.parse_args()
    from sheetline import Sheet, SheetError
    start = time.perf_counter()
    report = {"generated": generated_checks(Sheet, args.seeds, args.edits), "edge_checks": edge_checks(Sheet, SheetError), "seconds": round(time.perf_counter() - start, 3), "python": sys.version, "status": "passed"}
    if args.output is not None:
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
