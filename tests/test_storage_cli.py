import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sheetline import Sheet, SheetError, load, save
from sheetline.storage import MAX_FILE_BYTES, read_json


REPOSITORY = Path(__file__).resolve().parents[1]


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.addCleanup(self.directory.cleanup)

    def write(self, data):
        path = self.root / "sheet.json"
        path.write_text(data, encoding="utf-8")
        return path

    def test_roundtrip_preserves_inputs_and_calculated_values(self):
        sheet = Sheet.from_dict({"format": 1, "cells": {
            "A1": 0.1, "B1": "=A1+0.2", "A2": "=A2", "B2": "\u03bb label", "C2": "=1/3"}})
        path = self.root / "sheet.json"
        save(sheet, path)
        loaded = load(path)
        self.assertEqual(loaded.to_dict(), sheet.to_dict())
        self.assertEqual(loaded.values(), sheet.values())
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_duplicate_keys_are_rejected_at_every_level(self):
        documents = [
            '{"format":1,"format":1,"cells":{}}',
            '{"format":1,"cells":{"A1":1,"A1":2}}',
            '{"format":1,"cells":{"A1":1,"a1":2}}',
        ]
        for data in documents:
            with self.subTest(data=data), self.assertRaises(SheetError):
                load(self.write(data))

    def test_invalid_json_and_constants(self):
        for data in ('', '{', '{"format":1,"cells":{"A1":NaN}}',
                     '{"format":1,"cells":{"A1":Infinity}}',
                     '{"format":1,"cells":{"A1":1e999}}',
                     '{"format":1,"cells":{}} trailing'):
            with self.subTest(data=data), self.assertRaises(SheetError):
                load(self.write(data))

    def test_float_tokens_do_not_silently_underflow_or_lose_digits(self):
        invalid_numbers = ('1e-400', '-1e-400', '0.1234567890123456789012345678',
                           '1.0000000000000001', '1e-101')
        for token in invalid_numbers:
            with self.subTest(token=token), self.assertRaises(SheetError):
                load(self.write('{"format":1,"cells":{"A1":' + token + '}}'))
        sheet = load(self.write('{"format":1,"cells":{"A1":0.1,"A2":1.2300,"A3":1e-100}}'))
        self.assertEqual(sheet.values()["A1"]["value"], "0.1")
        self.assertEqual(sheet.values()["A2"]["value"], "1.23")
        self.assertEqual(sheet.values()["A3"]["value"], "0." + "0" * 99 + "1")

    def test_exact_fraction_is_available_as_formula(self):
        sheet = load(self.write('{"format":1,"cells":{"A1":"=0.1234567890123456789012345678"}}'))
        self.assertEqual(sheet.values()["A1"]["value"], "0.1234567890123456789012345678")

    def test_integer_tokens_preserve_28_digits(self):
        token = '1234567890123456789012345678'
        sheet = load(self.write('{"format":1,"cells":{"A1":' + token + '}}'))
        self.assertEqual(sheet.values()["A1"]["value"], token)

    def test_invalid_utf8_and_nested_input_fail_cleanly(self):
        path = self.root / "invalid.json"
        path.write_bytes(b'\xff\xfe')
        with self.assertRaises(SheetError):
            load(path)
        path.write_text('[' * 1200 + '0' + ']' * 1200, encoding="utf-8")
        with self.assertRaises(SheetError):
            load(path)

    def test_file_limit_is_enforced(self):
        path = self.root / "large.json"
        with path.open("wb") as stream:
            stream.seek(MAX_FILE_BYTES)
            stream.write(b' ')
        with self.assertRaises(SheetError):
            read_json(path)

    def test_failed_replace_keeps_existing_file_and_cleans_temporary(self):
        path = self.write('{"format":1,"cells":{"A1":9}}')
        old_bytes = path.read_bytes()
        sheet = Sheet.from_dict({"format": 1, "cells": {"A1": 12}})
        with patch("sheetline.storage.os.replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                save(sheet, path)
        self.assertEqual(path.read_bytes(), old_bytes)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_failed_flush_keeps_existing_file_and_cleans_temporary(self):
        path = self.write('{"format":1,"cells":{"A1":9}}')
        old_bytes = path.read_bytes()
        sheet = Sheet.from_dict({"format": 1, "cells": {"A1": 12}})
        with patch("sheetline.storage.os.fsync", side_effect=OSError("flush failed")):
            with self.assertRaises(OSError):
                save(sheet, path)
        self.assertEqual(path.read_bytes(), old_bytes)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_failed_write_keeps_existing_file_and_cleans_temporary(self):
        path = self.write('{"format":1,"cells":{"A1":9}}')
        old_bytes = path.read_bytes()
        sheet = Sheet.from_dict({"format": 1, "cells": {"A1": 12}})
        original = tempfile.NamedTemporaryFile

        def failing_file(*args, **kwargs):
            stream = original(*args, **kwargs)
            stream.write = lambda payload: (_ for _ in ()).throw(OSError("write failed"))
            return stream

        with patch("sheetline.storage.tempfile.NamedTemporaryFile", side_effect=failing_file):
            with self.assertRaises(OSError):
                save(sheet, path)
        self.assertEqual(path.read_bytes(), old_bytes)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_save_limit_checked_before_replacing_file(self):
        path = self.write('{"format":1,"cells":{"A1":9}}')
        original = path.read_bytes()
        sheet = Sheet.from_dict({"format": 1, "cells": {"A1": "long label"}})
        with patch("sheetline.storage.MAX_FILE_BYTES", 8), self.assertRaises(SheetError):
            save(sheet, path)
        self.assertEqual(path.read_bytes(), original)

    def test_missing_directory_does_not_create_it(self):
        destination = self.root / "absent" / "sheet.json"
        with self.assertRaises(OSError):
            save(Sheet(), destination)
        self.assertFalse(destination.parent.exists())


class CliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.addCleanup(self.directory.cleanup)
        self.source = self.root / "source.json"
        save(Sheet.from_dict({"format": 1, "cells": {"A1": 2, "B1": "=A1+1"}}), self.source)

    def run_cli(self, *arguments):
        return subprocess.run([sys.executable, "-B", "-m", "sheetline", *map(str, arguments)],
                              cwd=REPOSITORY, capture_output=True, text=True,
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})

    def test_show_prints_json_without_modifying_source(self):
        original = self.source.read_bytes()
        result = self.run_cli("show", self.source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["values"]["B1"]["value"], "3")
        self.assertEqual(self.source.read_bytes(), original)

    def test_apply_writes_selected_output(self):
        original = self.source.read_bytes()
        edits = self.root / "edits.json"
        edits.write_text('{"A1":8}', encoding="utf-8")
        destination = self.root / "changed.json"
        result = self.run_cli("apply", self.source, edits, "--output", destination)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["recalculated"], ["B1"])
        self.assertEqual(output["values"]["B1"]["value"], "9")
        self.assertEqual(load(destination).values(), output["values"])
        self.assertEqual(self.source.read_bytes(), original)

    def test_apply_can_explicitly_replace_source(self):
        edits = self.root / "edits.json"
        edits.write_text('{"A1":8}', encoding="utf-8")
        result = self.run_cli("apply", self.source, edits, "--output", self.source)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(load(self.source).values()["B1"]["value"], "9")

    def test_apply_requires_output_and_rejects_invalid_edits(self):
        original = self.source.read_bytes()
        edits = self.root / "edits.json"
        edits.write_text('{"A1":8,"B1":"=1+"}', encoding="utf-8")
        missing = self.run_cli("apply", self.source, edits)
        self.assertNotEqual(missing.returncode, 0)
        invalid = self.run_cli("apply", self.source, edits, "--output", self.source)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("error", json.loads(invalid.stderr))
        self.assertEqual(self.source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
