"""Compare structural edits with a separate model of logical cell identities."""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import random
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def address(row: int, column: int) -> str:
    letters = ""
    column += 1
    while column:
        column, digit = divmod(column - 1, 26)
        letters = chr(65 + digit) + letters
    return f"{letters}{row + 1}"


@dataclass(frozen=True)
class Reference:
    sheet: str
    row: int
    column: int


@dataclass(frozen=True)
class Formula:
    operation: str
    references: tuple[Reference, ...]
    constant: int = 0


class Model:
    """Intentionally small: plain lists, whole snapshots and recursive evaluation."""

    def __init__(self):
        self.sheets = {}
        self.next_id = 0
        self.past = []
        self.future = []
        self.identities = {}
        self.identity_owners = {}
        self.sheet_ids = {}

    def fresh(self, count):
        result = list(range(self.next_id, self.next_id + count))
        self.next_id += count
        return result

    def add_sheet(self, name, rows, columns):
        self.sheets[name] = {"rows": self.fresh(rows), "columns": self.fresh(columns), "cells": {}}

    def ref(self, name, row, column):
        sheet = self.sheets[name]
        return Reference(name, sheet["rows"][row], sheet["columns"][column])

    def set(self, name, row, column, value):
        ref = self.ref(name, row, column)
        if value is None:
            self.sheets[name]["cells"].pop((ref.row, ref.column), None)
        else:
            self.sheets[name]["cells"][(ref.row, ref.column)] = value

    def before(self):
        self.past.append(deepcopy(self.sheets))
        self.past = self.past[-16:]
        self.future.clear()

    def undo(self):
        self.future.append(deepcopy(self.sheets))
        self.sheets = self.past.pop()

    def redo(self):
        self.past.append(deepcopy(self.sheets))
        self.sheets = self.future.pop()

    def evaluate(self, ref, visiting=()):
        sheet = self.sheets.get(ref.sheet)
        if sheet is None or ref.row not in sheet["rows"] or ref.column not in sheet["columns"]:
            return "#REF!"
        value = sheet["cells"].get((ref.row, ref.column), 0)
        if not isinstance(value, Formula):
            return Decimal(value)
        if ref in visiting:
            return "#CYCLE!"
        arguments = [self.evaluate(target, (*visiting, ref)) for target in value.references]
        error = next((item for item in arguments if isinstance(item, str)), None)
        if error is not None:
            return error
        if value.operation == "sum":
            return sum(arguments, Decimal(0))
        if value.operation == "add":
            return arguments[0] + value.constant
        if value.operation == "multiply":
            return arguments[0] * value.constant
        raise AssertionError(value.operation)

    def expected(self, name):
        sheet = self.sheets[name]
        result = {}
        for row, row_id in enumerate(sheet["rows"]):
            for column, column_id in enumerate(sheet["columns"]):
                if (row_id, column_id) not in sheet["cells"]:
                    continue
                value = self.evaluate(Reference(name, row_id, column_id))
                result[address(row, column)] = value
        return result


def compare(book, model, label):
    count = 0
    document = book.to_dict()
    actual_grids = {sheet["name"]: sheet for sheet in document["sheets"]}
    assert set(actual_grids) == set(model.sheets), (label, "sheet names changed")
    for name, sheet in model.sheets.items():
        actual_grid = actual_grids[name]
        if name in model.sheet_ids:
            assert model.sheet_ids[name] == actual_grid["id"], (label, name, "sheet identity changed")
        else:
            model.sheet_ids[name] = actual_grid["id"]
        for axis in ("rows", "columns"):
            assert len(actual_grid[axis]) == len(sheet[axis]), (label, name, axis, "axis length mismatch")
            for own, actual in zip(sheet[axis], actual_grid[axis]):
                if own in model.identities:
                    assert model.identities[own] == actual, (label, name, axis, "identity changed", own, actual)
                else:
                    owner = (name, axis, actual)
                    assert owner not in model.identity_owners, (label, "identity reused", owner)
                    model.identities[own] = actual
                    model.identity_owners[owner] = own
    saved_cells = {tuple(cell["cell_id"]): cell for cell in document["cells"]}
    for name in model.sheets:
        expected = model.expected(name)
        actual = book.values(name)
        assert set(actual) == set(expected), (label, name, "address mismatch", actual, expected)
        for cell, value in expected.items():
            observed = actual[cell]
            if isinstance(value, str):
                assert observed == {"kind": "error", "value": value}, (label, name, cell, observed, value)
            else:
                assert observed["kind"] == "number" and Decimal(observed["value"]) == value, (label, name, cell, observed, value)
            count += 1
        sheet = model.sheets[name]
        for row, row_id in enumerate(sheet["rows"]):
            for column, column_id in enumerate(sheet["columns"]):
                own_key = (row_id, column_id)
                if own_key not in sheet["cells"]:
                    continue
                cell = address(row, column)
                identity = (model.sheet_ids[name], model.identities[row_id], model.identities[column_id])
                inspected = book.inspect(name, cell)
                assert tuple(inspected["cell_id"]) == identity, (label, name, cell, "cell identity changed")
                assert inspected["revision"] == book.revision, (label, "inspection has old revision")
                assert identity in saved_cells, (label, "active cell missing from saved identities")
                item = sheet["cells"][own_key]
                if isinstance(item, Formula):
                    targets = [(model.sheet_ids[ref.sheet], model.identities[ref.row], model.identities[ref.column])
                               for ref in item.references]
                    exposed = {tuple(ref["cell_id"]): ref for ref in inspected["references"]}
                    assert set(exposed) == set(targets), (label, name, cell, "formula target changed", exposed, targets)
                    for ref, target in zip(item.references, targets):
                        target_sheet = model.sheets[ref.sheet]
                        deleted = ref.row not in target_sheet["rows"] or ref.column not in target_sheet["columns"]
                        display = None if deleted else ref.sheet + "!" + address(target_sheet["rows"].index(ref.row), target_sheet["columns"].index(ref.column))
                        assert exposed[target]["deleted"] == deleted and exposed[target]["address"] == display, (label, "reference display mismatch", exposed[target], display)
                    serialized_targets = []
                    for operation, argument in saved_cells[identity]["formula"]:
                        if operation == "ref":
                            serialized_targets.append(tuple(argument))
                        elif operation == "range":
                            serialized_targets.extend(tuple(target) for target in argument)
                    assert serialized_targets == targets, (label, name, cell, "reference order or membership changed", serialized_targets, targets)
                else:
                    assert not inspected["references"], (label, name, cell, "literal has formula bindings")
    return count


def initial(Workbook):
    book, model = Workbook(), Model()
    for name in ("Parts", "Plan"):
        book.add_sheet(name, 6, 4)
        model.add_sheet(name, 6, 4)
        inputs = {}
        for row in range(6):
            for column in range(2):
                value = (row + 1) * (column + 2)
                inputs[address(row, column)] = value
                model.set(name, row, column, value)
        book.set_cells(name, inputs)
    book.set_cells("Parts", {"C1": "=A1*2", "D1": "=SUM(A1:B3)", "C2": "=B2+3"})
    model.set("Parts", 0, 2, Formula("multiply", (model.ref("Parts", 0, 0),), 2))
    model.set("Parts", 0, 3, Formula("sum", tuple(model.ref("Parts", r, c) for r in range(3) for c in range(2))))
    model.set("Parts", 1, 2, Formula("add", (model.ref("Parts", 1, 1),), 3))
    book.set_cells("Plan", {"C1": "=Parts!A1+7", "C2": "=Parts!C1*3", "D1": "=SUM(Parts!A1:B3)"})
    model.set("Plan", 0, 2, Formula("add", (model.ref("Parts", 0, 0),), 7))
    model.set("Plan", 1, 2, Formula("multiply", (model.ref("Parts", 0, 2),), 3))
    model.set("Plan", 0, 3, Formula("sum", tuple(model.ref("Parts", r, c) for r in range(3) for c in range(2))))
    return book, model


def generated(Workbook, seeds, steps):
    snapshots, values, roundtrips = 0, 0, 0
    for seed in range(seeds):
        rng = random.Random(73000 + seed)
        book, model = initial(Workbook)
        values += compare(book, model, f"seed {seed} initial")
        snapshots += 1
        for step in range(steps):
            name = rng.choice(list(model.sheets))
            sheet = model.sheets[name]
            axis = rng.choice(["rows", "columns"])
            choices = ["set", "delete_input", "insert", "move", "new_formula"]
            if len(sheet[axis]) > 2:
                choices.append("delete")
            if model.past:
                choices.append("undo")
            if model.future:
                choices.append("redo")
            if len(sheet[axis]) >= 12:
                choices.remove("insert")
            operation = rng.choice(choices)
            before_revision = book.revision
            if operation == "undo":
                book.undo()
                model.undo()
            elif operation == "redo":
                book.redo()
                model.redo()
            elif operation in ("set", "delete_input", "new_formula"):
                row = rng.randrange(len(sheet["rows"]))
                column = rng.randrange(len(sheet["columns"]))
                target = model.ref(name, row, column)
                if operation == "delete_input" and (target.row, target.column) not in sheet["cells"]:
                    operation = "set"
                model.before()
                if operation == "new_formula":
                    candidates = [(other_name, r, c) for other_name, other in model.sheets.items()
                                  for r, rid in enumerate(other["rows"]) for c, cid in enumerate(other["columns"])
                                  if isinstance(other["cells"].get((rid, cid)), int)
                                  and Reference(other_name, rid, cid) != target]
                    if candidates:
                        other_name, r, c = rng.choice(candidates)
                        constant = 100 + step
                        book.set_cells(name, {address(row, column): f"={other_name}!{address(r, c)}+{constant}"})
                        model.set(name, row, column, Formula("add", (model.ref(other_name, r, c),), constant))
                    else:
                        book.set_cells(name, {address(row, column): 1000 + step})
                        model.set(name, row, column, 1000 + step)
                else:
                    value = None if operation == "delete_input" else 1000 + step
                    book.set_cells(name, {address(row, column): value})
                    model.set(name, row, column, value)
            else:
                model.before()
                entries = sheet[axis]
                if operation == "insert":
                    index = rng.randrange(len(entries) + 1)
                    count = rng.randrange(1, min(2, 12 - len(entries)) + 1)
                    getattr(book, "insert_" + axis)(name, index, count)
                    entries[index:index] = model.fresh(count)
                elif operation == "delete":
                    count = rng.randrange(1, min(3, len(entries) - 2) + 1)
                    index = rng.randrange(len(entries) - count + 1)
                    getattr(book, "delete_" + axis)(name, index, count)
                    del entries[index:index + count]
                else:
                    count = rng.randrange(1, min(3, len(entries) - 1) + 1)
                    start = rng.randrange(len(entries) - count + 1)
                    destination = rng.choice([n for n in range(len(entries) - count + 1) if n != start])
                    getattr(book, "move_" + axis)(name, start, count, destination)
                    block = entries[start:start + count]
                    del entries[start:start + count]
                    entries[destination:destination] = block
            label = f"seed {seed} step {step} {operation} {name} {axis}"
            assert book.revision > before_revision, (label, "revision did not increase", book.revision, before_revision)
            values += compare(book, model, label)
            snapshots += 1
            if step % 11 == 0:
                restored = Workbook.from_dict(book.to_dict())
                values += compare(restored, model, label + " reload")
                assert restored.to_dict() == book.to_dict(), (label, "serialized identities changed")
                roundtrips += 1
    return {"seeds": seeds, "edits_per_seed": steps, "snapshots_checked": snapshots,
            "values_compared": values, "serialized_roundtrips": roundtrips}


def edge_checks(Workbook, SheetError, load_workbook, save_workbook):
    passed = []
    book = Workbook()
    book.add_sheet("Numbers", 4, 2)
    book.set_cells("Numbers", {"A1": 1e28, "A2": 1, "A3": -1e28, "B4": "=SUM(A1:A3)"})
    original_targets = book.inspect("Numbers", "B4")["references"]
    original_ids = {tuple(item["cell_id"]) for item in original_targets}
    assert book.values("Numbers")["B4"]["value"] == "0"
    book.move_rows("Numbers", 0, 1, 2)
    assert book.values("Numbers")["B4"]["value"] == "0", "range evaluation order changed"
    book.insert_rows("Numbers", 1)
    book.set_cells("Numbers", {"A2": 999})
    assert book.values("Numbers")["B5"]["value"] == "0", "insert joined an existing range"
    assert {tuple(item["cell_id"]) for item in book.inspect("Numbers", "B5")["references"]} == original_ids
    book.delete_rows("Numbers", 0)
    assert book.values("Numbers")["B4"] == {"kind": "error", "value": "#REF!"}
    restored = Workbook.from_dict(book.to_dict())
    assert restored.values("Numbers") == book.values("Numbers")
    assert restored.inspect("Numbers", "B4")["references"] == book.inspect("Numbers", "B4")["references"]
    assert book.undo()
    assert book.values("Numbers")["B5"]["value"] == "0"
    passed.append("range membership, decimal evaluation order and deleted bindings survive moves, insertions, undo and reload")

    blank = Workbook()
    blank.add_sheet("Data", 4, 3)
    blank.set_cells("Data", {"C4": "=A2+5"})
    identity = blank.inspect("Data", "C4")["references"][0]["cell_id"]
    blank.insert_rows("Data", 0)
    blank.set_cells("Data", {"A2": 10})
    assert blank.values("Data")["C5"]["value"] == "5"
    blank.set_cells("Data", {"A3": 8})
    assert blank.values("Data")["C5"]["value"] == "13"
    assert blank.inspect("Data", "C5")["references"][0]["cell_id"] == identity
    passed.append("a reference to a blank cell follows its identity when another row occupies its old address")

    cyclic = Workbook()
    cyclic.add_sheet("Left", 2, 2)
    cyclic.add_sheet("Right", 2, 2)
    cyclic.set_cells("Left", {"A1": "=Right!A1", "B2": "=A1+2"})
    cyclic.set_cells("Right", {"A1": "=Left!A1"})
    assert cyclic.values("Left")["B2"]["value"] == "#CYCLE!"
    cyclic.delete_rows("Right", 0)
    assert cyclic.values("Left")["B2"]["value"] == "#REF!"
    cyclic.undo()
    assert cyclic.values("Left")["B2"]["value"] == "#CYCLE!"
    cyclic.set_cells("Right", {"A1": 4})
    assert cyclic.values("Left")["B2"]["value"] == "6"
    target = cyclic.inspect("Left", "A1")["references"][0]["cell_id"]
    cyclic.rename_sheet("Right", "Renamed")
    exposed = cyclic.inspect("Left", "A1")["references"][0]
    assert exposed["cell_id"] == target and exposed["address"] == "Renamed!A1"
    passed.append("cross-sheet cycles, deletion, repair and sheet rename preserve the target identity")

    invalid = [
        lambda: blank.set_cells("Data", {"A1": 99, "B1": "=SUM("}),
        lambda: blank.set_cells("Data", {"ZZ999": 2}),
        lambda: blank.set_cells("Data", None),
        lambda: blank.move_rows("Data", -1, 1, 0),
        lambda: blank.move_columns("Data", 0, 2, 2),
        lambda: blank.insert_columns("Data", 0, True),
        lambda: blank.delete_rows("Data", 0, 5),
        lambda: blank.add_sheet("data", 2, 2),
        lambda: blank.add_sheet("Bad Name", 2, 2),
        lambda: blank.add_sheet("Zero", 0, 2),
    ]
    before = blank.to_dict()
    before_values = blank.values("Data")
    for number, action in enumerate(invalid):
        try:
            action()
        except SheetError:
            pass
        else:
            raise AssertionError(("invalid operation accepted", number))
        assert blank.to_dict() == before and blank.values("Data") == before_values, ("invalid operation changed state", number)
    passed.append("ten invalid edit and structural operations preserve the full prior state and revision")

    blank.insert_rows("Data", 0)
    first_id = blank.to_dict()["sheets"][0]["rows"][0]
    first_revision = blank.revision
    assert blank.undo()
    undone_revision = blank.revision
    blank.insert_rows("Data", 0)
    second_id = blank.to_dict()["sheets"][0]["rows"][0]
    assert first_id != second_id and first_revision < undone_revision < blank.revision
    assert not blank.redo(), "a new edit left redo available"
    blank.undo()
    same = blank.revision
    blank.set_cells("Data", {})
    blank.move_rows("Data", 0, 1, 0)
    assert blank.revision == same
    assert blank.redo(), "a no-op discarded redo history"
    passed.append("new edits after undo do not reuse identities or revisions; no-ops retain redo")

    with tempfile.TemporaryDirectory(prefix="sheetline-workbook-check-") as directory:
        path = Path(directory) / "workbook.json"
        save_workbook(book, path)
        assert load_workbook(path).to_dict() == book.to_dict()
        assert load_workbook(path).values("Numbers") == book.values("Numbers")
        previous = path.read_bytes()
        for operation in ("fsync", "replace"):
            with patch("sheetline.workbook.os." + operation, side_effect=OSError("injected failure")):
                try:
                    save_workbook(blank, path)
                except OSError:
                    pass
                else:
                    raise AssertionError("save accepted an injected failure")
            assert path.read_bytes() == previous and list(Path(directory).iterdir()) == [path]
    passed.append("saved identities roundtrip and failed saves preserve the prior file without temporary leftovers")
    return passed


def malformed_checks(Workbook, SheetError):
    book = Workbook()
    book.add_sheet("Data", 2, 2)
    book.set_cells("Data", {"A1": 3, "B1": "=A1+2"})
    original = book.to_dict()
    target = book.inspect("Data", "A1")["cell_id"]
    cases = []

    def program(code):
        document = deepcopy(original)
        document["cells"][-1] = {"cell_id": document["cells"][-1]["cell_id"], "formula": code}
        cases.append(document)

    for name in ([], {}, None, True, 2, "UNKNOWN"):
        program([["function", [name, 0]]])
    for count in (True, -1, 2049, 1.5, "1"):
        program([["number", "1"], ["function", ["SUM", count]]])
    program([["function", ["SUM", 1]]])
    program([["range", [target]]])
    program([["range", [target]], ["number", "2"], ["+", None]])
    program([["ref", ["s999", "r999", "c999"]]])
    program([["number", "NaN"]])
    program([["number", True]])
    program([["number", "1"], ["number", "2"]])
    program([["number", "1"], ["unary", []]])
    program([["unknown", None]])
    program([["ref", target], ["+", None]])

    document = deepcopy(original)
    document["cells"].append(deepcopy(document["cells"][0]))
    cases.append(document)
    document = deepcopy(original)
    document["sheets"][0]["rows"][1] = document["sheets"][0]["rows"][0]
    cases.append(document)
    document = deepcopy(original)
    document["next_id"] = 1
    cases.append(document)
    document = deepcopy(original)
    document["revision"] = True
    cases.append(document)
    document = deepcopy(original)
    document["sheets"][0]["known_rows"].append(document["sheets"][0]["known_rows"][0])
    cases.append(document)
    document = deepcopy(original)
    document["cells"][0]["literal"] = "=A1"
    cases.append(document)
    for number, document in enumerate(cases):
        try:
            Workbook.from_dict(document)
        except SheetError:
            pass
        else:
            raise AssertionError(("malformed workbook accepted", number, document))
    return len(cases)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, default=30)
    parser.add_argument("--steps", type=int, default=60)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    from sheetline import Workbook, SheetError, load_workbook, save_workbook
    start = time.perf_counter()
    result = {"generated": generated(Workbook, args.seeds, args.steps),
              "edge_checks": edge_checks(Workbook, SheetError, load_workbook, save_workbook),
              "malformed_workbooks_rejected": malformed_checks(Workbook, SheetError),
              "seconds": round(time.perf_counter() - start, 3), "python": sys.version, "status": "passed"}
    if args.output:
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
