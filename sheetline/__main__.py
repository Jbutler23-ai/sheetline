"""Inspect and edit a saved sheet without changing its source by default."""

import argparse
import json
import sys

from . import SheetError, load, save, load_workbook, save_workbook
from .storage import read_json


def apply_workbook_operations(workbook, operations):
    if not isinstance(operations, list) or len(operations) > 128:
        raise SheetError("Workbook operations must be a list of at most 128 items.")
    fields = {
        "set": {"sheet", "cells"}, "rename_sheet": {"sheet", "name"},
        "insert_rows": {"sheet", "index", "count"}, "insert_columns": {"sheet", "index", "count"},
        "delete_rows": {"sheet", "index", "count"}, "delete_columns": {"sheet", "index", "count"},
        "move_rows": {"sheet", "start", "count", "destination"},
        "move_columns": {"sheet", "start", "count", "destination"},
        "undo": set(), "redo": set(),
    }
    for item in operations:
        if not isinstance(item, dict) or not isinstance(item.get("op"), str):
            raise SheetError("Each workbook operation needs an op name.")
        op = item["op"]
        if op not in fields or set(item) != fields[op] | {"op"}:
            raise SheetError("Invalid workbook operation fields.")
        arguments = {key: value for key, value in item.items() if key != "op"}
        if op == "set":
            workbook.set_cells(arguments["sheet"], arguments["cells"])
        else:
            getattr(workbook, op)(**arguments)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sheetline")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show", help="Calculate and print a saved sheet")
    show.add_argument("file")
    apply = commands.add_parser("apply", help="Apply edits and write a selected output file")
    apply.add_argument("file")
    apply.add_argument("edits")
    apply.add_argument("--output", required=True)
    workbook_show = commands.add_parser("workbook-show", help="Show the sheets in a saved identity workbook")
    workbook_show.add_argument("file")
    workbook_inspect = commands.add_parser("workbook-inspect", help="Show a cell's stable reference bindings")
    workbook_inspect.add_argument("file")
    workbook_inspect.add_argument("sheet")
    workbook_inspect.add_argument("address")
    workbook_apply = commands.add_parser("workbook-apply", help="Apply an operation list and save a workbook")
    workbook_apply.add_argument("file")
    workbook_apply.add_argument("operations")
    workbook_apply.add_argument("--output", required=True)
    options = parser.parse_args(argv)
    try:
        if options.command.startswith("workbook-"):
            workbook = load_workbook(options.file)
            if options.command == "workbook-inspect":
                result = workbook.inspect(options.sheet, options.address)
            else:
                if options.command == "workbook-apply":
                    apply_workbook_operations(workbook, read_json(options.operations))
                    save_workbook(workbook, options.output)
                result = {"revision": workbook.revision,
                          "sheets": {sheet["name"]: workbook.values(sheet["name"]) for sheet in workbook.sheets()}}
            print(json.dumps(result, sort_keys=True))
            return 0
        sheet = load(options.file)
        if options.command == "apply":
            changes = sheet.apply_edits(read_json(options.edits))
            save(sheet, options.output)
            result = {**changes, "values": sheet.values()}
        else:
            result = {"values": sheet.values()}
        print(json.dumps(result, sort_keys=True))
        return 0
    except (SheetError, OSError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
