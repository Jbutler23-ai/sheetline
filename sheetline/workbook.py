"""Bounded workbook prototype with stable row and column identities."""

from collections import deque
from dataclasses import dataclass, replace
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import tempfile

from .engine import BLANK, CYCLE_ERROR, Value, evaluate, validate_input
from .formula import (FUNCTIONS, MAX_FORMULA_CHARS, MAX_FORMULA_REFS,
                      MAX_PROGRAM_STEPS, MAX_RANGE_CELLS, Parser, Program,
                      SheetError, address_parts, cell_name, checked_number)
from .storage import MAX_FILE_BYTES, read_json


MAX_SHEETS = 8
MAX_AXIS = 512
MAX_KNOWN_IDS = 8192
MAX_WORKBOOK_CELLS = 2000
MAX_WORKBOOK_REFS = 50_000
MAX_WORKBOOK_STEPS = 100_000
MAX_HISTORY = 16
MAX_COUNTER = 1_000_000_000
REF_ERROR = Value("error", "#REF!")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}\Z")
_ID = re.compile(r"([src])([1-9][0-9]{0,8})\Z")
_TOKEN = re.compile(
    r"(?P<number>(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_]*)|(?P<symbol>[+*/(),:!\-])")


@dataclass(frozen=True)
class Grid:
    identity: str
    name: str
    rows: tuple
    columns: tuple
    known_rows: frozenset
    known_columns: frozenset


@dataclass(frozen=True)
class State:
    grids: dict
    cells: dict


def _integer(value, minimum=0, maximum=MAX_COUNTER):
    if type(value) is not int or not minimum <= value <= maximum:
        raise SheetError(f"Expected an integer from {minimum} to {maximum}.")
    return value


def _name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise SheetError("Sheet names use 1 to 32 ASCII letters, digits or underscores and cannot start with a digit.")
    return value


def _grid(state, name):
    if not isinstance(name, str):
        raise SheetError("A sheet name must be a string.")
    for grid in state.grids.values():
        if grid.name.casefold() == name.casefold():
            return grid
    raise SheetError(f"Unknown sheet {name!r}.")


def _key(grid, address):
    row, column = address_parts(address)
    if row >= len(grid.rows) or column >= len(grid.columns):
        raise SheetError(f"Address {address!r} is outside sheet {grid.name!r}.")
    return grid.identity, grid.rows[row], grid.columns[column]


def _active(state, key):
    grid = state.grids[key[0]]
    return key[1] in grid.rows and key[2] in grid.columns


def _display_ref(state, key):
    grid = state.grids[key[0]]
    if not _active(state, key):
        return None
    return grid.name + "!" + cell_name(grid.rows.index(key[1]), grid.columns.index(key[2]))


class BoundParser(Parser):
    def __init__(self, formula, state, grid, reference_budget):
        if len(formula) > MAX_FORMULA_CHARS:
            raise SheetError("Formula is too long.")
        self.state, self.grid = state, grid
        self.tokens = []
        position = 1
        while position < len(formula):
            if formula[position].isspace():
                position += 1
                continue
            token = _TOKEN.match(formula, position)
            if token is None:
                raise SheetError(f"Unexpected formula character at position {position + 1}.")
            self.tokens.append((token.lastgroup, token.group()))
            position = token.end()
        self.tokens.append(("end", ""))
        self.index = 0
        self.instructions = []
        self.dependencies = set()
        self.reference_reads = 0
        self.reference_budget = min(reference_budget, MAX_FORMULA_REFS)

    def reference(self, default=None):
        if self.token[0] != "word":
            raise SheetError("Expected a cell reference.")
        word = self.token[1]
        self.index += 1
        grid = default or self.grid
        if self.accept("!"):
            grid = _grid(self.state, word)
            if self.token[0] != "word":
                raise SheetError("Expected a cell address after '!'.")
            word = self.token[1]
            self.index += 1
        return grid, word.upper()

    def primary(self, depth):
        kind, value = self.token
        if kind == "word":
            if self.tokens[self.index + 1][1] == "(":
                self.index += 2
                self.function(value.upper(), depth + 1)
            else:
                grid, address = self.reference()
                key = _key(grid, address)
                self.add_references((key,))
                self.emit("ref", key)
        else:
            super().primary(depth)

    def _is_range(self):
        index = self.index
        if self.tokens[index][0] != "word":
            return False
        index += 1
        if self.tokens[index][1] == "!":
            index += 1
            if self.tokens[index][0] != "word":
                return False
            index += 1
        return self.tokens[index][1] == ":"

    def function(self, name, depth):
        from .formula import MAX_NESTING
        if depth > MAX_NESTING or name not in FUNCTIONS:
            raise SheetError("Unknown function or excessive nesting.")
        count = 0
        if not self.accept(")"):
            while True:
                if self._is_range():
                    self.range_argument()
                else:
                    self.expression(depth)
                count += 1
                if self.accept(")"):
                    break
                self.require(",")
        self.emit("function", (name, count))

    def range_argument(self):
        grid, start = self.reference()
        self.require(":")
        end_grid, end = self.reference(grid)
        if grid.identity != end_grid.identity:
            raise SheetError("A range must be on one sheet.")
        _key(grid, start)
        _key(grid, end)
        top, left = address_parts(start)
        bottom, right = address_parts(end)
        if top > bottom or left > right:
            raise SheetError("Range corners must run from top left to bottom right.")
        size = (bottom - top + 1) * (right - left + 1)
        if size > MAX_RANGE_CELLS:
            raise SheetError("Range is too large.")
        self.check_references(size)
        keys = tuple((grid.identity, grid.rows[row], grid.columns[column])
                     for row in range(top, bottom + 1) for column in range(left, right + 1))
        self.add_references(keys)
        self.emit("range", keys)


def _calculate(state):
    programs = {key: value for key, value in state.cells.items() if isinstance(value, Program)}
    cache = {key: validate_input(value)[1] for key, value in state.cells.items() if key not in programs}
    reverse = {}
    pending = {}
    for key, program in programs.items():
        pending[key] = sum(ref in programs for ref in program.dependencies)
        for ref in program.dependencies:
            reverse.setdefault(ref, set()).add(key)
            if not _active(state, ref):
                cache[ref] = REF_ERROR
    queue = deque(sorted(key for key, count in pending.items() if not count))
    completed = set()
    while queue:
        key = queue.popleft()
        cache[key] = evaluate(programs[key], cache)
        completed.add(key)
        for dependent in sorted(reverse.get(key, ())):
            pending[dependent] -= 1
            if pending[dependent] == 0:
                queue.append(dependent)
    for key in programs.keys() - completed:
        cache[key] = CYCLE_ERROR
    return cache


def _value(value):
    if value.kind == "blank":
        return {"kind": "number", "value": "0"}
    if value.kind == "number":
        text = format(value.value, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        if not value.value:
            text = "0"
        return {"kind": "number", "value": text}
    return {"kind": value.kind, "value": value.value}


def _render(state, program):
    stack = []
    for operation, argument in program.instructions:
        if operation == "number":
            stack.append(str(argument))
        elif operation == "ref":
            stack.append(_display_ref(state, argument) or "#REF!")
        elif operation == "range":
            stack.append([_display_ref(state, key) or "#REF!" for key in argument])
        elif operation == "unary":
            stack.append(f"({argument}{stack.pop()})")
        elif operation == "function":
            name, count = argument
            args = stack[-count:] if count else []
            if count:
                del stack[-count:]
            members = []
            for arg in args:
                members.extend(arg if isinstance(arg, list) else [arg])
            stack.append(name + "(" + ",".join(members) + ")")
        else:
            right, left = stack.pop(), stack.pop()
            stack.append(f"({left}{operation}{right})")
    return "=" + stack[0]


def _check_limits(state):
    if len(state.grids) > MAX_SHEETS or len(state.cells) > MAX_WORKBOOK_CELLS:
        raise SheetError("Workbook exceeds its sheet or stored-cell limit.")
    ids = sum(1 + len(grid.known_rows) + len(grid.known_columns) for grid in state.grids.values())
    if ids > MAX_KNOWN_IDS:
        raise SheetError("Workbook has too many allocated axis identities.")
    programs = [value for value in state.cells.values() if isinstance(value, Program)]
    if sum(p.reference_reads for p in programs) > MAX_WORKBOOK_REFS:
        raise SheetError("Workbook reads too many cell references.")
    if sum(len(p.instructions) for p in programs) > MAX_WORKBOOK_STEPS:
        raise SheetError("Workbook contains too many formula operations.")


class Workbook:
    """Stable references with full recalculation and bounded in-memory history."""

    def __init__(self):
        self._state = State({}, {})
        self._cache = {}
        self._next_id = 1
        self._revision = 0
        self._undo = []
        self._redo = []

    @property
    def revision(self):
        return self._revision

    def _commit(self, state, next_id=None):
        _check_limits(state)
        _integer(self.revision + 1)
        if next_id is not None:
            _integer(next_id, 1)
        cache = _calculate(state)
        self._undo.append(self._state)
        self._undo = self._undo[-MAX_HISTORY:]
        self._redo.clear()
        self._state, self._cache = state, cache
        if next_id is not None:
            self._next_id = next_id
        self._revision += 1
        return self.revision

    def add_sheet(self, name, rows=16, columns=8):
        _name(name)
        _integer(rows, 1, MAX_AXIS)
        _integer(columns, 1, MAX_AXIS)
        if any(grid.name.casefold() == name.casefold() for grid in self._state.grids.values()):
            raise SheetError("Sheet names must be unique.")
        next_id = self._next_id
        identity = "s" + str(next_id)
        row_ids = tuple("r" + str(next_id + 1 + n) for n in range(rows))
        column_ids = tuple("c" + str(next_id + 1 + rows + n) for n in range(columns))
        grid = Grid(identity, name, row_ids, column_ids, frozenset(row_ids), frozenset(column_ids))
        state = State({**self._state.grids, identity: grid}, self._state.cells)
        self._commit(state, next_id + 1 + rows + columns)
        return identity

    def sheets(self):
        return [{"id": grid.identity, "name": grid.name, "rows": len(grid.rows),
                 "columns": len(grid.columns)} for grid in self._state.grids.values()]

    def set_cells(self, sheet, edits):
        grid = _grid(self._state, sheet)
        if not isinstance(edits, dict) or len(edits) > MAX_WORKBOOK_CELLS:
            raise SheetError("Edits must be a bounded cell-address object.")
        keyed = {_key(grid, address): value for address, value in edits.items()}
        cells = {key: value for key, value in self._state.cells.items() if key not in keyed}
        if len(cells) + sum(value is not None for value in keyed.values()) > MAX_WORKBOOK_CELLS:
            raise SheetError("Workbook has too many stored cells.")
        reads = sum(value.reference_reads for value in cells.values() if isinstance(value, Program))
        steps = sum(len(value.instructions) for value in cells.values() if isinstance(value, Program))
        for key, value in keyed.items():
            if value is None:
                continue
            if isinstance(value, str) and value.startswith("="):
                program = BoundParser(value, self._state, grid, MAX_WORKBOOK_REFS - reads).parse()
                reads += program.reference_reads
                steps += len(program.instructions)
                if steps > MAX_WORKBOOK_STEPS:
                    raise SheetError("Workbook contains too many formula operations.")
                cells[key] = program
            else:
                validate_input(value)
                cells[key] = value
        candidate = State(self._state.grids, cells)
        if candidate == self._state:
            return self.revision
        return self._commit(candidate)

    def _axis_edit(self, sheet, axis, operation, start, count, destination=None):
        grid = _grid(self._state, sheet)
        order = getattr(grid, axis)
        _integer(count, 1, MAX_AXIS)
        _integer(start, 0, len(order) if operation == "insert" else len(order) - 1)
        next_id = self._next_id
        known = getattr(grid, "known_" + axis)
        cells = self._state.cells
        if operation == "insert":
            if len(order) + count > MAX_AXIS:
                raise SheetError("Axis is too large.")
            created = tuple(("r" if axis == "rows" else "c") + str(next_id + n) for n in range(count))
            order = order[:start] + created + order[start:]
            known = known.union(created)
            next_id += count
        else:
            if start + count > len(order):
                raise SheetError("Axis block extends past its end.")
            block = order[start:start + count]
            remaining = order[:start] + order[start + count:]
            if operation == "move":
                _integer(destination, 0, len(remaining))
                order = remaining[:destination] + block + remaining[destination:]
                if order == getattr(grid, axis):
                    return self.revision
            else:
                if not remaining:
                    raise SheetError("A sheet must retain at least one row and column.")
                order = remaining
                component = 1 if axis == "rows" else 2
                removed = set(block)
                cells = {key: value for key, value in cells.items()
                         if key[0] != grid.identity or key[component] not in removed}
        updated = replace(grid, **{axis: order, "known_" + axis: known})
        return self._commit(State({**self._state.grids, grid.identity: updated}, cells), next_id)

    def insert_rows(self, sheet, index, count=1):
        return self._axis_edit(sheet, "rows", "insert", index, count)

    def delete_rows(self, sheet, index, count=1):
        return self._axis_edit(sheet, "rows", "delete", index, count)

    def move_rows(self, sheet, start, count, destination):
        return self._axis_edit(sheet, "rows", "move", start, count, destination)

    def insert_columns(self, sheet, index, count=1):
        return self._axis_edit(sheet, "columns", "insert", index, count)

    def delete_columns(self, sheet, index, count=1):
        return self._axis_edit(sheet, "columns", "delete", index, count)

    def move_columns(self, sheet, start, count, destination):
        return self._axis_edit(sheet, "columns", "move", start, count, destination)

    def rename_sheet(self, sheet, name):
        grid = _grid(self._state, sheet)
        _name(name)
        if any(other.identity != grid.identity and other.name.casefold() == name.casefold()
               for other in self._state.grids.values()):
            raise SheetError("Sheet names must be unique.")
        if grid.name == name:
            return self.revision
        return self._commit(State({**self._state.grids, grid.identity: replace(grid, name=name)}, self._state.cells))

    def _history(self, source, destination):
        if not source:
            return False
        _integer(self.revision + 1)
        state = source[-1]
        cache = _calculate(state)
        source.pop()
        destination.append(self._state)
        del destination[:-MAX_HISTORY]
        self._state, self._cache = state, cache
        self._revision += 1
        return True

    def undo(self):
        return self._history(self._undo, self._redo)

    def redo(self):
        return self._history(self._redo, self._undo)

    def values(self, sheet):
        grid = _grid(self._state, sheet)
        result = {}
        keys = sorted((key for key in self._state.cells if key[0] == grid.identity),
                      key=lambda key: (grid.rows.index(key[1]), grid.columns.index(key[2])))
        for key in keys:
            address = cell_name(grid.rows.index(key[1]), grid.columns.index(key[2]))
            result[address] = _value(self._cache[key])
        return result

    def inspect(self, sheet, address):
        grid = _grid(self._state, sheet)
        key = _key(grid, address)
        value = self._state.cells.get(key)
        references = []
        if isinstance(value, Program):
            references = [{"cell_id": list(ref), "address": _display_ref(self._state, ref),
                           "deleted": not _active(self._state, ref)} for ref in sorted(value.dependencies)]
            value = _render(self._state, value)
        return {"revision": self.revision, "cell_id": list(key), "input": value,
                "value": _value(self._cache.get(key, BLANK)), "references": references}

    def to_dict(self):
        sheets = []
        for grid in self._state.grids.values():
            sheets.append({"id": grid.identity, "name": grid.name, "rows": list(grid.rows),
                           "columns": list(grid.columns), "known_rows": sorted(grid.known_rows),
                           "known_columns": sorted(grid.known_columns)})
        cells = []
        for key, value in sorted(self._state.cells.items()):
            if isinstance(value, Program):
                code = []
                for operation, argument in value.instructions:
                    if operation == "number":
                        argument = str(argument)
                    elif operation in {"ref", "function"}:
                        argument = list(argument)
                    elif operation == "range":
                        argument = [list(ref) for ref in argument]
                    code.append([operation, argument])
                payload = {"formula": code}
            else:
                payload = {"literal": value}
            cells.append({"cell_id": list(key), **payload})
        return {"format": 2, "revision": self.revision, "next_id": self._next_id,
                "sheets": sheets, "cells": cells}

    @classmethod
    def from_dict(cls, document):
        state, revision, next_id = _decode(document)
        workbook = cls()
        workbook._state, workbook._cache = state, _calculate(state)
        workbook._revision, workbook._next_id = revision, next_id
        return workbook


def _exact_keys(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise SheetError("Invalid workbook object fields.")


def _identity(value, prefix, seen):
    if not isinstance(value, str) or not _ID.fullmatch(value) or value[0] != prefix or value in seen:
        raise SheetError("Invalid or duplicate identity.")
    seen.add(value)
    return value


def _reference(value, grids):
    if not isinstance(value, list) or len(value) != 3 or not all(isinstance(item, str) for item in value):
        raise SheetError("Invalid bound cell reference.")
    sheet, row, column = value
    grid = grids.get(sheet)
    if grid is None or row not in grid.known_rows or column not in grid.known_columns:
        raise SheetError("Reference uses an identity that does not exist.")
    return tuple(value)


def _decode_program(code, grids, reference_budget, step_budget):
    if not isinstance(code, list) or not 1 <= len(code) <= min(MAX_PROGRAM_STEPS, step_budget):
        raise SheetError("Invalid bound formula size.")
    instructions, stack, dependencies = [], [], set()
    reads = 0
    for instruction in code:
        if not isinstance(instruction, list) or len(instruction) != 2 or not isinstance(instruction[0], str):
            raise SheetError("Invalid bound instruction.")
        operation, argument = instruction
        if operation == "number":
            if not isinstance(argument, str):
                raise SheetError("Bound numbers must be decimal strings.")
            argument = checked_number(argument)
            stack.append("scalar")
        elif operation in {"ref", "range"}:
            raw = [argument] if operation == "ref" else argument
            if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_RANGE_CELLS:
                raise SheetError("Invalid bound range size.")
            reads += len(raw)
            if reads > min(reference_budget, MAX_FORMULA_REFS):
                raise SheetError("Bound formula reads too many references.")
            refs = tuple(_reference(item, grids) for item in raw)
            dependencies.update(refs)
            argument = refs[0] if operation == "ref" else refs
            stack.append("scalar" if operation == "ref" else "range")
        elif operation == "unary":
            if argument not in ("+", "-") or not stack or stack[-1] != "scalar":
                raise SheetError("Invalid bound unary operation.")
        elif operation == "function":
            if (not isinstance(argument, list) or len(argument) != 2
                    or not isinstance(argument[0], str) or argument[0] not in FUNCTIONS):
                raise SheetError("Invalid bound function.")
            name, count = argument
            _integer(count, 0, MAX_PROGRAM_STEPS)
            if len(stack) < count:
                raise SheetError("Bound function has too few arguments.")
            if count:
                del stack[-count:]
            stack.append("scalar")
            argument = (name, count)
        elif operation in {"+", "-", "*", "/"}:
            if argument is not None or len(stack) < 2 or stack[-2:] != ["scalar", "scalar"]:
                raise SheetError("Invalid bound arithmetic operation.")
            stack.pop()
        else:
            raise SheetError("Unknown bound instruction.")
        instructions.append((operation, argument))
    if stack != ["scalar"]:
        raise SheetError("Bound formula must produce one scalar value.")
    return Program(tuple(instructions), frozenset(dependencies), reads)


def _decode(document):
    _exact_keys(document, {"format", "revision", "next_id", "sheets", "cells"})
    if type(document["format"]) is not int or document["format"] != 2:
        raise SheetError("Unsupported workbook format; expected 2.")
    revision, next_id = _integer(document["revision"]), _integer(document["next_id"], 1)
    if not isinstance(document["sheets"], list) or len(document["sheets"]) > MAX_SHEETS:
        raise SheetError("Invalid sheet list.")
    if not isinstance(document["cells"], list) or len(document["cells"]) > MAX_WORKBOOK_CELLS:
        raise SheetError("Invalid cell list.")
    grids, seen, names = {}, set(), set()
    for item in document["sheets"]:
        _exact_keys(item, {"id", "name", "rows", "columns", "known_rows", "known_columns"})
        identity = _identity(item["id"], "s", seen)
        name = _name(item["name"])
        if name.casefold() in names:
            raise SheetError("Duplicate sheet name.")
        names.add(name.casefold())
        axes = {}
        for axis, prefix in (("rows", "r"), ("columns", "c")):
            known = item["known_" + axis]
            order = item[axis]
            if not isinstance(known, list) or len(seen) + len(known) > MAX_KNOWN_IDS:
                raise SheetError("Invalid allocated-axis list.")
            known = frozenset(_identity(value, prefix, seen) for value in known)
            if (not isinstance(order, list) or not 1 <= len(order) <= MAX_AXIS
                    or not all(isinstance(value, str) for value in order)
                    or len(set(order)) != len(order) or not set(order).issubset(known)):
                raise SheetError("Invalid live-axis order.")
            axes[axis], axes["known_" + axis] = tuple(order), known
        grids[identity] = Grid(identity, name, **axes)
    if any(int(identity[1:]) >= next_id for identity in seen):
        raise SheetError("The next identity must exceed every saved identity.")
    cells, reads, steps = {}, 0, 0
    state = State(grids, cells)
    for item in document["cells"]:
        if not isinstance(item, dict) or set(item) not in ({"cell_id", "literal"}, {"cell_id", "formula"}):
            raise SheetError("Invalid stored cell.")
        key = _reference(item["cell_id"], grids)
        if key in cells or not _active(state, key):
            raise SheetError("Duplicate cell or cell on a deleted axis.")
        if "formula" in item:
            value = _decode_program(item["formula"], grids, MAX_WORKBOOK_REFS - reads, MAX_WORKBOOK_STEPS - steps)
            reads += value.reference_reads
            steps += len(value.instructions)
        else:
            value = item["literal"]
            if isinstance(value, str) and value.startswith("="):
                raise SheetError("Formula text cannot be stored as a literal.")
            validate_input(value)
        cells[key] = value
    _check_limits(state)
    return state, revision, next_id


def load_workbook(path):
    return Workbook.from_dict(read_json(path))


def save_workbook(workbook, path):
    """Save current IDs and bindings. Undo history is not serialized."""
    if not isinstance(workbook, Workbook):
        raise SheetError("save_workbook expects a Workbook.")
    payload = (json.dumps(workbook.to_dict(), indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
    if len(payload) > MAX_FILE_BYTES:
        raise SheetError("Serialized workbook is too large.")
    path, temporary = Path(path), None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
