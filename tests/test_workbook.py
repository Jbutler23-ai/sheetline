import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sheetline import Workbook, SheetError, load_workbook, save_workbook
from sheetline.workbook import MAX_HISTORY


def example():
    workbook = Workbook()
    workbook.add_sheet("Parts", 6, 4)
    workbook.add_sheet("Plan", 4, 3)
    workbook.set_cells("Parts", {"A1": 10, "A2": 20, "A3": 30, "B1": 2, "B2": 3, "B3": 4})
    workbook.set_cells("Plan", {"A1": "=Parts!A2*2", "A2": "=SUM(Parts!A1:A3)",
                                "A3": "=Parts!A2+Parts!B2"})
    return workbook


class WorkbookTests(unittest.TestCase):
    def test_named_references_and_aggregates(self):
        workbook = example()
        self.assertEqual([value["value"] for value in workbook.values("Plan").values()], ["40", "60", "23"])
        workbook.set_cells("Plan", {"B1": "=average(parts!A1:A3)", "B2": "=MAX(Parts!A1:Parts!B3)"})
        self.assertEqual(workbook.values("plan")["B1"]["value"], "20")
        self.assertEqual(workbook.values("Plan")["B2"]["value"], "30")

    def test_move_rows_preserves_references(self):
        workbook = example()
        target = workbook.inspect("Plan", "A1")["references"][0]["cell_id"]
        workbook.move_rows("Parts", 1, 1, 4)
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "40")
        reference = workbook.inspect("Plan", "A1")["references"][0]
        self.assertEqual(reference["cell_id"], target)
        self.assertEqual(reference["address"], "Parts!A5")
        self.assertIn("Parts!A5", workbook.inspect("Plan", "A1")["input"])
        workbook.set_cells("Parts", {"A5": 23})
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "46")

    def test_move_columns_preserves_references(self):
        workbook = example()
        workbook.move_columns("Parts", 0, 1, 3)
        self.assertEqual(workbook.values("Plan")["A3"]["value"], "23")
        self.assertEqual(workbook.inspect("Plan", "A1")["references"][0]["address"], "Parts!D2")

    def test_formula_owner_moves_with_binding(self):
        workbook = example()
        before = workbook.inspect("Plan", "A1")
        workbook.move_rows("Plan", 0, 1, 3)
        workbook.move_columns("Plan", 0, 1, 2)
        after = workbook.inspect("Plan", "C4")
        self.assertEqual(after["cell_id"], before["cell_id"])
        self.assertEqual(after["references"], before["references"])
        self.assertEqual(after["value"], before["value"])

    def test_inserted_rows_are_excluded_from_existing_ranges(self):
        workbook = example()
        refs = workbook.inspect("Plan", "A2")["references"]
        workbook.insert_rows("Parts", 1, 2)
        workbook.set_cells("Parts", {"A2": 500, "A3": 600})
        self.assertEqual(workbook.values("Plan")["A2"]["value"], "60")
        self.assertEqual([r["cell_id"] for r in workbook.inspect("Plan", "A2")["references"]],
                         [r["cell_id"] for r in refs])
        workbook.set_cells("Plan", {"B1": "=SUM(Parts!A1:A5)"})
        self.assertEqual(workbook.values("Plan")["B1"]["value"], "1160")

    def test_inserted_columns_have_new_ids(self):
        workbook = example()
        old = workbook.inspect("Parts", "A1")["cell_id"]
        workbook.insert_columns("Parts", 0)
        self.assertEqual(workbook.inspect("Parts", "B1")["cell_id"], old)
        self.assertNotEqual(workbook.inspect("Parts", "A1")["cell_id"], old)
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "40")

    def test_delete_row_reports_ref_and_undo_restores_id(self):
        workbook = example()
        before = workbook.inspect("Plan", "A1")
        revision = workbook.revision
        workbook.delete_rows("Parts", 1)
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "#REF!")
        self.assertEqual(workbook.values("Plan")["A2"]["value"], "#REF!")
        self.assertTrue(workbook.inspect("Plan", "A1")["references"][0]["deleted"])
        self.assertTrue(workbook.undo())
        self.assertEqual(workbook.revision, revision + 2)
        self.assertEqual(workbook.inspect("Plan", "A1")["references"], before["references"])
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "40")
        self.assertTrue(workbook.redo())
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "#REF!")

    def test_delete_column_marks_ref(self):
        workbook = example()
        workbook.delete_columns("Parts", 1)
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "40")
        self.assertEqual(workbook.values("Plan")["A3"]["value"], "#REF!")

    def test_delete_cell_keeps_identity_and_becomes_blank(self):
        workbook = example()
        target = workbook.inspect("Parts", "A2")["cell_id"]
        workbook.set_cells("Parts", {"A2": None})
        self.assertEqual(workbook.inspect("Parts", "A2")["cell_id"], target)
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "0")
        workbook.set_cells("Parts", {"A2": 9})
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "18")

    def test_rename_preserves_targets_and_updates_display(self):
        workbook = example()
        refs = workbook.inspect("Plan", "A1")["references"][0]["cell_id"]
        workbook.rename_sheet("Parts", "Stock")
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "40")
        ref = workbook.inspect("Plan", "A1")["references"][0]
        self.assertEqual(ref["cell_id"], refs)
        self.assertEqual(ref["address"], "Stock!A2")

    def test_cross_sheet_cycle_and_repair(self):
        workbook = example()
        workbook.set_cells("Parts", {"A2": "=Plan!A1"})
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "#CYCLE!")
        workbook.set_cells("Parts", {"A2": 7})
        self.assertEqual(workbook.values("Plan")["A1"]["value"], "14")

    def test_new_branch_does_not_reuse_ids_or_redo(self):
        workbook = example()
        workbook.insert_rows("Parts", 1)
        abandoned = workbook.inspect("Parts", "A2")["cell_id"]
        workbook.undo()
        high_water = workbook.to_dict()["next_id"]
        workbook.insert_rows("Parts", 1)
        self.assertNotEqual(workbook.inspect("Parts", "A2")["cell_id"], abandoned)
        self.assertGreater(workbook.to_dict()["next_id"], high_water)
        self.assertFalse(workbook.redo())

    def test_history_is_bounded(self):
        workbook = example()
        for n in range(25):
            workbook.set_cells("Parts", {"A1": n + 100})
        count = 0
        while workbook.undo():
            count += 1
        self.assertEqual(count, MAX_HISTORY)

    def test_noops_do_not_create_revisions(self):
        workbook = example()
        revision = workbook.revision
        workbook.set_cells("Parts", {"A1": 10})
        workbook.rename_sheet("Parts", "Parts")
        workbook.move_rows("Parts", 1, 1, 1)
        self.assertEqual(workbook.revision, revision)

    def test_invalid_edits_preserve_all_state(self):
        workbook = example()
        before = workbook.to_dict()
        operations = [lambda: workbook.set_cells("Parts", {"A1": 100, "A2": "=NoSheet!A1"}),
                      lambda: workbook.set_cells("Plan", {"A1": "=SUM(Parts!A1:Plan!A2)"}),
                      lambda: workbook.set_cells("Parts", {"A1": True}),
                      lambda: workbook.set_cells("Parts", {"A1": "=A100"}),
                      lambda: workbook.move_rows("Parts", 4, 3, 0),
                      lambda: workbook.move_columns("Parts", 0, 1, 5),
                      lambda: workbook.delete_rows("Parts", 0, 6),
                      lambda: workbook.insert_rows("Parts", 0, 512),
                      lambda: workbook.rename_sheet("Parts", "Plan"),
                      lambda: workbook.add_sheet("parts", 1, 1)]
        for operation in operations:
            with self.assertRaises(SheetError):
                operation()
            self.assertEqual(workbook.to_dict(), before)

    def test_formula_reference_and_step_limits(self):
        workbook = example()
        before = workbook.to_dict()
        with patch("sheetline.workbook.MAX_WORKBOOK_REFS", 20):
            with self.assertRaises(SheetError):
                workbook.set_cells("Plan", {"B1": "=SUM(Parts!A1:D6)"})
        with patch("sheetline.workbook.MAX_WORKBOOK_STEPS", 4):
            with self.assertRaises(SheetError):
                workbook.set_cells("Plan", {"B1": "=1+2+3"})
        self.assertEqual(workbook.to_dict(), before)

    def test_public_data_does_not_mutate_workbook(self):
        workbook = example()
        before = workbook.to_dict()
        workbook.to_dict()["sheets"][0]["rows"].clear()
        workbook.inspect("Plan", "A1")["references"][0]["cell_id"].clear()
        workbook.values("Parts")["A1"]["value"] = "999"
        self.assertEqual(workbook.to_dict(), before)


class WorkbookStorageTests(unittest.TestCase):
    def test_roundtrip_after_moves_preserves_ids_and_bindings(self):
        workbook = example()
        workbook.move_rows("Parts", 1, 1, 5)
        workbook.insert_columns("Plan", 0)
        document = workbook.to_dict()
        restored = Workbook.from_dict(document)
        self.assertEqual(restored.to_dict(), document)
        self.assertEqual(restored.values("Plan"), workbook.values("Plan"))
        self.assertEqual(restored.inspect("Plan", "B1"), workbook.inspect("Plan", "B1"))
        self.assertFalse(restored.undo())
        self.assertFalse(restored.redo())

    def test_deleted_reference_survives_reload(self):
        workbook = example()
        workbook.set_cells("Parts", {"A6": 7})
        workbook.set_cells("Plan", {"A1": "=Parts!A6"})
        workbook.delete_rows("Parts", 5)
        restored = Workbook.from_dict(workbook.to_dict())
        self.assertEqual(restored.values("Plan")["A1"]["value"], "#REF!")
        self.assertTrue(restored.inspect("Plan", "A1")["references"][0]["deleted"])

    def test_range_evaluation_order_stays_fixed_after_move_and_reload(self):
        workbook = Workbook()
        workbook.add_sheet("Data", 4, 2)
        workbook.set_cells("Data", {"A1": "=1e28", "A2": 1, "A3": "=-1e28", "B1": "=SUM(A1:A3)"})
        before = workbook.values("Data")["B1"]
        workbook.move_rows("Data", 2, 1, 1)
        self.assertEqual(workbook.values("Data")["B1"], before)
        restored = Workbook.from_dict(workbook.to_dict())
        self.assertEqual(restored.values("Data")["B1"], before)

    def test_storage_file_roundtrip_and_failed_replace(self):
        workbook = example()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "workbook.json"
            save_workbook(workbook, path)
            original = path.read_bytes()
            self.assertEqual(load_workbook(path).to_dict(), workbook.to_dict())
            workbook.move_rows("Parts", 1, 1, 5)
            with patch("sheetline.workbook.os.replace", side_effect=OSError("failed")):
                with self.assertRaises(OSError):
                    save_workbook(workbook, path)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_bad_bound_programs_are_rejected(self):
        document = example().to_dict()
        index = next(n for n, cell in enumerate(document["cells"]) if "formula" in cell)
        programs = [[], [["unknown", None]], [["+", None]], [["number", "NaN"]],
                    [["ref", ["s999", "r999", "c999"]]], [["function", [[], 0]]],
                    [["function", ["SUM", True]]], [["function", ["SUM", 2]]],
                    [["number", "1"], ["number", "2"]], [["range", []]],
                    [["number", "1"], ["unary", "**"]]]
        for code in programs:
            bad = copy.deepcopy(document)
            bad["cells"][index]["formula"] = code
            with self.subTest(code=code), self.assertRaises(SheetError):
                Workbook.from_dict(bad)


class WorkbookCliTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "book.json"
        save_workbook(example(), self.source)

    def run_cli(self, *arguments):
        return subprocess.run([sys.executable, "-B", "-m", "sheetline", *map(str, arguments)],
                              cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})

    def test_show_and_inspect_preserve_file(self):
        before = self.source.read_bytes()
        shown = self.run_cli("workbook-show", self.source)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(json.loads(shown.stdout)["sheets"]["Plan"]["A1"]["value"], "40")
        inspected = self.run_cli("workbook-inspect", self.source, "Plan", "A1")
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        self.assertEqual(json.loads(inspected.stdout)["references"][0]["address"], "Parts!A2")
        self.assertEqual(self.source.read_bytes(), before)

    def test_apply_moves_binding_and_saves_selected_output(self):
        before = self.source.read_bytes()
        operations = self.root / "operations.json"
        operations.write_text(json.dumps([
            {"op": "set", "sheet": "Parts", "cells": {"A2": 25}},
            {"op": "move_rows", "sheet": "Parts", "start": 1, "count": 1, "destination": 4},
        ]), encoding="utf-8")
        destination = self.root / "edited.json"
        applied = self.run_cli("workbook-apply", self.source, operations, "--output", destination)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        loaded = load_workbook(destination)
        self.assertEqual(loaded.values("Plan")["A1"]["value"], "50")
        self.assertEqual(loaded.inspect("Plan", "A1")["references"][0]["address"], "Parts!A5")
        self.assertEqual(self.source.read_bytes(), before)

    def test_late_invalid_operation_preserves_destination(self):
        before = self.source.read_bytes()
        operations = self.root / "operations.json"
        operations.write_text(json.dumps([
            {"op": "set", "sheet": "Parts", "cells": {"A2": 99}},
            {"op": "move_rows", "sheet": "Parts", "start": 100, "count": 1, "destination": 0},
        ]), encoding="utf-8")
        failed = self.run_cli("workbook-apply", self.source, operations, "--output", self.source)
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(self.source.read_bytes(), before)

    def test_operation_fields_are_strict(self):
        operations = self.root / "operations.json"
        for value in ([{"op": "__dict__"}], [{"op": "undo", "extra": True}], [{"op": []}], {}):
            operations.write_text(json.dumps(value), encoding="utf-8")
            failed = self.run_cli("workbook-apply", self.source, operations, "--output", self.source)
            self.assertEqual(failed.returncode, 2)

    def test_malformed_state_is_rejected(self):
        document = example().to_dict()
        cases = []
        bad = copy.deepcopy(document)
        bad["sheets"][0]["known_rows"].append(bad["sheets"][0]["known_rows"][0])
        cases.append(bad)
        bad = copy.deepcopy(document)
        bad["sheets"][0]["rows"][0] = "r99999"
        cases.append(bad)
        bad = copy.deepcopy(document)
        bad["cells"].append(copy.deepcopy(bad["cells"][0]))
        cases.append(bad)
        bad = copy.deepcopy(document)
        bad["next_id"] = 1
        cases.append(bad)
        bad = copy.deepcopy(document)
        bad["revision"] = True
        cases.append(bad)
        bad = copy.deepcopy(document)
        bad["sheets"][1]["name"] = "parts"
        cases.append(bad)
        for bad in cases:
            with self.assertRaises(SheetError):
                Workbook.from_dict(bad)


if __name__ == "__main__":
    unittest.main()
