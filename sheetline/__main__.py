"""Inspect and edit a saved sheet without changing its source by default."""

import argparse
import json
import sys

from . import SheetError, load, save
from .storage import read_json


def main(argv=None):
    parser = argparse.ArgumentParser(prog="sheetline")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show", help="Calculate and print a saved sheet")
    show.add_argument("file")
    apply = commands.add_parser("apply", help="Apply edits and write a selected output file")
    apply.add_argument("file")
    apply.add_argument("edits")
    apply.add_argument("--output", required=True)
    options = parser.parse_args(argv)
    try:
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
