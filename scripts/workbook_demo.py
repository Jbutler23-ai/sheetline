"""Show references following workshop rows through structural edits."""

import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sheetline import load_workbook, save_workbook


def main():
    workbook = load_workbook(Path(__file__).resolve().parents[1] / "examples" / "workbook.json")
    original = workbook.inspect("Plan", "B2")
    assert original["value"]["value"] == "12"
    workbook.set_cells("Stock", {"B3": 90})
    assert workbook.values("Plan")["B2"]["value"] == "15"
    workbook.move_rows("Stock", 2, 1, 5)
    workbook.move_columns("Stock", 1, 1, 3)
    moved = workbook.inspect("Plan", "B2")
    assert moved["references"][0]["cell_id"] == original["references"][0]["cell_id"]
    assert moved["references"][0]["address"] == "Stock!D6"
    assert moved["value"]["value"] == "15"
    workbook.insert_rows("Stock", 1)
    workbook.set_cells("Stock", {"D2": 1000})
    assert workbook.values("Plan")["B3"]["value"] == "270"
    workbook.delete_rows("Stock", 6)
    assert workbook.values("Plan")["B2"]["value"] == "#REF!"
    revision = workbook.revision
    assert workbook.undo()
    assert workbook.revision > revision
    assert workbook.values("Plan")["B2"]["value"] == "15"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "workbook.json"
        save_workbook(workbook, path)
        restored = load_workbook(path)
        assert restored.to_dict() == workbook.to_dict()
        assert restored.values("Plan") == workbook.values("Plan")
    print(json.dumps({"checks": 10, "revision": workbook.revision,
                      "binding": workbook.inspect("Plan", "B2"), "save_reload": "matched"}, sort_keys=True))


if __name__ == "__main__":
    main()
