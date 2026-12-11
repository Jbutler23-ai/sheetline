import math
import unittest
from unittest.mock import patch

from sheetline import Sheet, SheetError
from sheetline.engine import MAX_CELLS, MAX_DEPENDENCIES, evaluate
from sheetline.formula import MAX_NESTING


def make(cells):
    return Sheet.from_dict({"format": 1, "cells": cells})


class ArithmeticTests(unittest.TestCase):
    def test_literals_precedence_and_unary(self):
        sheet = make({"A1": 12, "A2": 0.1, "A3": "label", "A4": "",
                      "B1": "=A1+2*3", "B2": "=-(A1+2)/7", "B3": "=--A1",
                      "B4": "=A2+0.2", "B5": "=1/3", "B6": "=1e2+.5"})
        values = sheet.values()
        self.assertEqual(values["A3"], {"kind": "text", "value": "label"})
        self.assertEqual(values["A4"], {"kind": "text", "value": ""})
        self.assertEqual([values[f"B{row}"]["value"] for row in range(1, 7)],
                         ["18", "-2", "12", "0.3", "0.3333333333333333333333333333", "100.5"])

    def test_left_associative_arithmetic(self):
        sheet = make({"A1": "=12/3/2", "A2": "=10-3-2", "A3": "=2*-3+4"})
        self.assertEqual([item["value"] for item in sheet.values().values()], ["2", "5", "-2"])

    def test_aggregates_ranges_and_labels(self):
        sheet = make({"A1": 2, "A2": 4, "A3": "label", "B1": "=sum(A1:A4, 6, 2*4)",
                      "B2": "=COUNT(A1:A4)", "B3": "=MIN(A1:A4,9)",
                      "B4": "=MAX(A1:A4,9)", "B5": "=AVERAGE(A1:A4)",
                      "B6": "=SUM(1, MAX(A1:A4), 3)", "B7": "=A3"})
        self.assertEqual([sheet.values()[f"B{row}"]["value"] for row in range(1, 8)],
                         ["20", "2", "2", "9", "3", "8", "label"])

    def test_empty_aggregate_and_blank_semantics(self):
        sheet = make({"A1": "=Z99", "A2": "=COUNT(Z98:Z99)", "A3": "=AVERAGE()",
                      "A4": "=SUM()", "A5": "=MIN()", "A6": "=MAX()",
                      "A7": "=COUNT(Z99+0)", "A8": "=SUM(Z99,2)"})
        self.assertEqual([item["value"] for item in sheet.values().values()],
                         ["0", "0", "#DIV/0!", "0", "0", "0", "1", "2"])

    def test_errors_propagate(self):
        sheet = make({"A1": "label", "B1": "=A1+1", "B2": "=1/0",
                      "B3": "=SUM(B1:B2)", "B4": "=B2*0", "B5": "=-A1",
                      "B6": "=COUNT(B2)", "B7": "=1e100*10", "B8": "=1e-100/10"})
        self.assertEqual([sheet.values()[f"B{row}"]["value"] for row in range(1, 9)],
                         ["#VALUE!", "#DIV/0!", "#VALUE!", "#DIV/0!", "#VALUE!", "#DIV/0!", "#NUM!", "#NUM!"])

    def test_aggregates_use_fixed_precision(self):
        sheet = make({"A1": "=AVERAGE(1,2,2)", "A2": "=SUM(1e100,1e100)", "A3": "=SUM(1e100,1e100, -1e100)"})
        self.assertEqual(sheet.values()["A1"]["value"], "1.666666666666666666666666667")
        self.assertEqual(sheet.values()["A2"]["kind"], "number")
        self.assertEqual(sheet.values()["A3"]["value"], "1" + "0" * 100)

    def test_decimal_context_is_independent(self):
        from decimal import localcontext
        with localcontext() as context:
            context.prec = 3
            sheet = make({"A1": "=1/7"})
        self.assertEqual(sheet.values()["A1"]["value"], "0.1428571428571428571428571429")


class EditTests(unittest.TestCase):
    def test_recalculates_only_affected_formulas(self):
        sheet = make({"A1": 2, "A2": "=A1*2", "A3": "=A2+3", "B1": 9, "B2": "=B1+1"})
        with patch("sheetline.engine.evaluate", wraps=evaluate) as calculate:
            result = sheet.apply_edits({"A1": 5})
        self.assertEqual(result, {"changed": ["A1"], "recalculated": ["A2", "A3"]})
        self.assertEqual(calculate.call_count, 2)
        self.assertEqual(sheet.values()["A3"]["value"], "13")
        self.assertEqual(sheet.values()["B2"]["value"], "10")

    def test_previously_blank_cell_invalidates_formula(self):
        sheet = make({"A1": "=B1+2", "A2": "=SUM(B1:B2)"})
        result = sheet.apply_edits({"B1": 8})
        self.assertEqual(result["recalculated"], ["A1", "A2"])
        self.assertEqual(sheet.values()["A1"]["value"], "10")
        self.assertEqual(sheet.values()["A2"]["value"], "8")

    def test_deletion_invalidates_chain(self):
        sheet = make({"A1": 5, "A2": "=A1*2", "A3": "=A2+1"})
        result = sheet.apply_edits({"A1": None})
        self.assertEqual(result["recalculated"], ["A2", "A3"])
        self.assertNotIn("A1", sheet.values())
        self.assertEqual(sheet.values()["A3"]["value"], "1")

    def test_formula_replacement_changes_dependencies(self):
        sheet = make({"A1": 3, "B1": 5, "C1": "=A1", "D1": "=C1*2"})
        sheet.apply_edits({"C1": "=B1"})
        self.assertEqual(sheet.values()["D1"]["value"], "10")
        self.assertEqual(sheet.apply_edits({"A1": 99})["recalculated"], [])
        self.assertEqual(sheet.apply_edits({"B1": 8})["recalculated"], ["C1", "D1"])
        sheet.apply_edits({"C1": 7})
        self.assertEqual(sheet.apply_edits({"B1": 9})["recalculated"], [])
        self.assertEqual(sheet.values()["D1"]["value"], "14")

    def test_batch_uses_all_new_values(self):
        sheet = make({"A1": 1, "A2": "=A1+1"})
        sheet.apply_edits({"A3": "=A2*2", "A2": "=B1+1", "B1": 7})
        self.assertEqual(sheet.values()["A3"]["value"], "16")

    def test_noop_does_no_evaluation(self):
        sheet = make({"A1": 5, "A2": "=A1+2"})
        with patch("sheetline.engine.evaluate", wraps=evaluate) as calculate:
            result = sheet.apply_edits({"A1": 5, "A2": "=A1+2", "C3": None})
        self.assertEqual(result, {"changed": [], "recalculated": []})
        calculate.assert_not_called()

    def test_cycle_and_downstream_repair(self):
        sheet = make({"A1": "=B1", "B1": "=A1", "C1": "=B1+1", "D1": 8, "E1": "=D1+1"})
        self.assertEqual([sheet.values()[cell]["value"] for cell in ("A1", "B1", "C1")], ["#CYCLE!"] * 3)
        self.assertEqual(sheet.values()["E1"]["value"], "9")
        result = sheet.apply_edits({"A1": 7})
        self.assertEqual(result["recalculated"], ["B1", "C1"])
        self.assertEqual(sheet.values()["C1"]["value"], "8")

    def test_cycle_through_range_and_deletion(self):
        sheet = make({"A1": "=SUM(A1:A2)", "A2": 2, "B1": "=A1+1"})
        self.assertEqual(sheet.values()["B1"]["value"], "#CYCLE!")
        sheet.apply_edits({"A1": None})
        self.assertEqual(sheet.values()["B1"]["value"], "1")

    def test_new_dependent_of_existing_cycle_is_error(self):
        sheet = make({"A1": "=A1"})
        sheet.apply_edits({"A2": "=A1+1"})
        self.assertEqual(sheet.values()["A2"]["value"], "#CYCLE!")

    def test_long_chain_avoids_recursion(self):
        cells = {"A1": 1}
        cells.update({f"A{row}": f"=A{row - 1}+1" for row in range(2, 2501)})
        sheet = make(cells)
        self.assertEqual(sheet.values()["A2500"]["value"], "2500")
        changes = sheet.apply_edits({"A1": 2})
        self.assertEqual(len(changes["recalculated"]), 2499)
        self.assertEqual(sheet.values()["A2500"]["value"], "2501")

    def test_public_dicts_cannot_mutate_sheet(self):
        sheet = make({"A1": 7})
        sheet.to_dict()["cells"]["A1"] = 42
        sheet.values()["A1"]["value"] = "99"
        self.assertEqual(sheet.values()["A1"]["value"], "7")


class ValidationTests(unittest.TestCase):
    def assert_rejected(self, sheet, edits):
        before_inputs, before_values = sheet.to_dict(), sheet.values()
        with self.assertRaises(SheetError):
            sheet.apply_edits(edits)
        self.assertEqual(sheet.to_dict(), before_inputs)
        self.assertEqual(sheet.values(), before_values)

    def test_invalid_batch_preserves_inputs_and_dependencies(self):
        sheet = make({"A1": 2, "A2": "=A1+1"})
        self.assert_rejected(sheet, {"A1": 8, "A2": "=B1", "B1": "=1+"})
        self.assertEqual(sheet.apply_edits({"A1": 3})["recalculated"], ["A2"])
        self.assertEqual(sheet.values()["A2"]["value"], "4")

    def test_malformed_formulas(self):
        invalid = ["=", "=1+", "=1 2", "=(1+2", "=A1:B2", "=SUM(A2:A1)",
                   "=SUM(A1:B2+1)", "=SUM(A1:)", "=SUM(1,)", "=OTHER(1)",
                   "=A0", "=A01", "=XFE1", "=A1048577", "=__import__('os')", "=2**3"]
        sheet = make({"A1": 3})
        for formula in invalid:
            with self.subTest(formula=formula):
                self.assert_rejected(sheet, {"B1": formula})

    def test_invalid_addresses_and_value_types(self):
        sheet = make({"A1": 3})
        for address in ("a1", "A0", "A01", "A 1", "XFE1", "A1048577", 4):
            with self.subTest(address=address):
                self.assert_rejected(sheet, {address: 2})
        for value in (True, [], {}, math.nan, math.inf, -math.inf, 10 ** 29, 1e-101):
            with self.subTest(value=value):
                self.assert_rejected(sheet, {"B1": value})

    def test_address_boundaries(self):
        sheet = make({"XFD1048576": 3, "A1": "=xfd1048576+1"})
        self.assertEqual(sheet.values()["A1"]["value"], "4")

    def test_formula_resources_reject_before_mutation(self):
        sheet = make({"A1": 3})
        invalid = ["=" + "(" * (MAX_NESTING + 1) + "1" + ")" * (MAX_NESTING + 1),
                   "=" + "-" * (MAX_NESTING + 1) + "1", "=SUM(A1:A4097)",
                   "=SUM(A1:A3000,A1:A3000)", "=" + "1+" * 1025 + "1",
                   "=" + " " * 4096 + "1", "=1e999999999999999999999999", "=1e101",
                   "=12345678901234567890123456789", "x" * 4097]
        for value in invalid:
            with self.subTest(value=value[:80]):
                self.assert_rejected(sheet, {"B1": value})

    def test_stored_cell_limit_preserves_sheet(self):
        sheet = make({f"A{row}": row for row in range(1, MAX_CELLS + 1)})
        self.assert_rejected(sheet, {"B1": 1})
        sheet.apply_edits({"A1": None, "B1": 1})
        self.assertEqual(len(sheet.values()), MAX_CELLS)

    def test_dependency_limit_preserves_sheet(self):
        sheet = make({"A1": 1})
        with patch("sheetline.engine.MAX_DEPENDENCIES", 4):
            self.assert_rejected(sheet, {"B1": "=SUM(A1:A5)"})
        self.assertEqual(MAX_DEPENDENCIES, 100_000)

    def test_batch_reference_budget_is_checked_before_expansion(self):
        sheet = make({"A1": 1, "B1": "=SUM(A1:A3)"})
        from sheetline.formula import cell_name
        with patch("sheetline.engine.MAX_DEPENDENCIES", 10), \
                patch("sheetline.formula.cell_name", wraps=cell_name) as expand:
            self.assert_rejected(sheet, {"C1": "=SUM(A1:A5)", "D1": "=SUM(A1:A5)"})
        self.assertEqual(expand.call_count, 5)

    def test_repeated_range_budget_precedes_second_expansion(self):
        from sheetline.formula import cell_name
        sheet = make({"A1": 1})
        with patch("sheetline.formula.cell_name", wraps=cell_name) as expand:
            self.assert_rejected(sheet, {"B1": "=SUM(A1:A3000,A1:A3000)"})
        self.assertEqual(expand.call_count, 3000)

    def test_replaced_formulas_release_reference_budget(self):
        sheet = make({"A1": "=SUM(B1:B5)", "A2": "=SUM(C1:C5)"})
        with patch("sheetline.engine.MAX_DEPENDENCIES", 10):
            sheet.apply_edits({"A1": None, "A3": "=SUM(D1:D5)"})
        self.assertEqual(sheet.values()["A3"]["value"], "0")

    def test_document_shape_and_version(self):
        invalid = [{}, [], {"format": True, "cells": {}}, {"format": 2, "cells": {}},
                   {"format": 1, "cells": []}, {"format": 1, "cells": {"A1": None}},
                   {"format": 1, "cells": {}, "extra": 1}]
        for document in invalid:
            with self.subTest(document=document), self.assertRaises(SheetError):
                Sheet.from_dict(document)


if __name__ == "__main__":
    unittest.main()
