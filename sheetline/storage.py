"""Strict JSON loading and single-file replacement on save."""

import json
import os
from decimal import Decimal
from pathlib import Path
import tempfile

from .engine import Sheet
from .formula import SheetError, checked_number


MAX_FILE_BYTES = 8 * 1024 * 1024


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SheetError(f"Duplicate JSON key {key!r}.")
        result[key] = value
    return result


def _reject_constant(value):
    raise SheetError(f"Invalid JSON number {value!r}.")


def _json_integer(token):
    checked_number(token)
    return int(token)


def _json_float(token):
    original = checked_number(token)
    number = float(token)
    if Decimal(str(number)) != original:
        raise SheetError("JSON decimal would lose digits; use a formula literal for exact decimals.")
    return number


def read_json(path):
    path = Path(path)
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise SheetError(f"JSON input exceeds {MAX_FILE_BYTES} bytes.")
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant, parse_int=_json_integer,
                          parse_float=_json_float)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        if isinstance(exc, SheetError):
            raise
        raise SheetError(f"Invalid JSON input: {exc}") from exc


def load(path):
    return Sheet.from_dict(read_json(path))


def save(sheet, path):
    """Replace a file after a successful temporary-file write and fsync.

    This is an atomic file replacement, not a promise of survival after power loss.
    The parent directory must already exist. Failed writes leave no temp file.
    """
    if not isinstance(sheet, Sheet):
        raise SheetError("save expects a Sheet.")
    path = Path(path)
    payload = (json.dumps(sheet.to_dict(), ensure_ascii=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(payload) > MAX_FILE_BYTES:
        raise SheetError(f"Serialized sheet exceeds {MAX_FILE_BYTES} bytes.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
