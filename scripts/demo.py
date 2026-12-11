"""Run the generated workshop example and check several editing paths."""

import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sheetline import load, save  # noqa: E402


def main():
    source = Path(__file__).resolve().parents[1] / "examples" / "workshop.json"
    sheet = load(source)
    assert sheet.values()["E3"]["value"] == "126"
    assert sheet.values()["G8"]["value"] == "21"
    assert sheet.values()["E7"]["value"] == "734"

    packing_before = {cell: sheet.values()[cell] for cell in ("J5", "J6")}
    edit = sheet.apply_edits({"C3": 60})
    assert sheet.values()["E3"]["value"] == "162"
    assert sheet.values()["G8"]["value"] == "27"
    assert not {"J5", "J6"}.intersection(edit["recalculated"])
    assert packing_before == {cell: sheet.values()[cell] for cell in packing_before}

    sheet.apply_edits({"J3": "=J6"})
    assert all(sheet.values()[cell]["value"] == "#CYCLE!" for cell in ("J3", "J5", "J6"))
    sheet.apply_edits({"J3": 8})
    assert sheet.values()["J6"]["value"] == "60"

    with tempfile.TemporaryDirectory() as directory:
        destination = Path(directory) / "workshop.json"
        save(sheet, destination)
        reloaded = load(destination)
        assert reloaded.to_dict() == sheet.to_dict()
        assert reloaded.values() == sheet.values()

    print(json.dumps({"example": "generated workshop", "checks": 7,
                      "edit": edit, "kits_after_receipt": sheet.values()["G8"]["value"],
                      "save_reload": "matched"}, sort_keys=True))


if __name__ == "__main__":
    main()
