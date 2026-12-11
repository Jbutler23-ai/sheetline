"""A sparse sheet with cached values and transactional input edits."""

from collections import deque
from dataclasses import dataclass
from decimal import Context, Decimal, DecimalException, ROUND_HALF_EVEN, localcontext
import math

from .formula import (
    MAX_FORMULA_REFS, MAX_NUMBER_EXPONENT, MAX_TEXT_CHARS, SheetError, address_parts,
    checked_number, compile_formula, ordered,
)


MAX_CELLS = 10_000
MAX_DEPENDENCIES = 100_000
NUMBER_CONTEXT = Context(prec=28, rounding=ROUND_HALF_EVEN, Emin=-999, Emax=999)


@dataclass(frozen=True)
class Value:
    kind: str
    value: object


BLANK = Value("blank", None)
ZERO = Value("number", Decimal(0))
DIV_ZERO = Value("error", "#DIV/0!")
TYPE_ERROR = Value("error", "#VALUE!")
NUMBER_ERROR = Value("error", "#NUM!")
CYCLE_ERROR = Value("error", "#CYCLE!")


def numeric(value):
    if value.kind == "blank":
        return ZERO
    if value.kind == "number" or value.kind == "error":
        return value
    return TYPE_ERROR


def result_number(value):
    if not value.is_finite() or (value and abs(value.adjusted()) > MAX_NUMBER_EXPONENT):
        return NUMBER_ERROR
    return Value("number", value)


def binary(operator, left, right):
    left, right = numeric(left), numeric(right)
    if left.kind == "error":
        return left
    if right.kind == "error":
        return right
    if operator == "/" and not right.value:
        return DIV_ZERO
    try:
        if operator == "+":
            result = left.value + right.value
        elif operator == "-":
            result = left.value - right.value
        elif operator == "*":
            result = left.value * right.value
        else:
            result = left.value / right.value
        return result_number(result)
    except DecimalException:
        return NUMBER_ERROR


def aggregate(name, arguments):
    numbers = []
    for argument in arguments:
        values = argument if isinstance(argument, list) else [argument]
        for value in values:
            if value.kind == "error":
                return value
            if value.kind == "number":
                numbers.append(value.value)
    # Aggregate functions ignore labels and genuinely blank references.
    # Empty strings stored in cells are labels, not numeric zero.
    if name == "COUNT":
        return Value("number", Decimal(len(numbers)))
    if not numbers:
        return DIV_ZERO if name == "AVERAGE" else ZERO
    try:
        if name == "MIN":
            result = min(numbers)
        elif name == "MAX":
            result = max(numbers)
        else:
            result = sum(numbers, Decimal(0))
            if name == "AVERAGE":
                result /= len(numbers)
        return result_number(result)
    except DecimalException:
        return NUMBER_ERROR


def evaluate(program, cache):
    stack = []
    with localcontext(NUMBER_CONTEXT):
        for operation, argument in program.instructions:
            if operation == "number":
                stack.append(Value("number", argument))
            elif operation == "ref":
                stack.append(cache.get(argument, BLANK))
            elif operation == "range":
                stack.append([cache.get(address, BLANK) for address in argument])
            elif operation == "unary":
                value = numeric(stack.pop())
                if value.kind != "error" and argument == "-":
                    value = Value("number", -value.value)
                stack.append(value)
            elif operation == "function":
                name, count = argument
                arguments = stack[-count:] if count else []
                if count:
                    del stack[-count:]
                stack.append(aggregate(name, arguments))
            else:
                right = stack.pop()
                left = stack.pop()
                stack.append(binary(operation, left, right))
    value = stack[0]
    return ZERO if value.kind == "blank" else value


def validate_input(value, reference_budget=MAX_FORMULA_REFS):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise SheetError("Inputs must be numbers or strings; None is only an edit deletion.")
    if isinstance(value, str):
        if value.startswith("="):
            return compile_formula(value, reference_budget), None
        if len(value) > MAX_TEXT_CHARS:
            raise SheetError(f"Labels may contain at most {MAX_TEXT_CHARS} characters.")
        return None, Value("text", value)
    if isinstance(value, float) and not math.isfinite(value):
        raise SheetError("Numbers must be finite.")
    if isinstance(value, int) and value.bit_length() > 96:
        raise SheetError("Numbers may have at most 28 digits.")
    return None, Value("number", checked_number(str(value)))


def reverse_graph(programs):
    reverse = {}
    edge_count = 0
    for address, program in programs.items():
        edge_count += len(program.dependencies)
        if edge_count > MAX_DEPENDENCIES:
            raise SheetError(f"A sheet may contain at most {MAX_DEPENDENCIES} dependencies.")
        for dependency in program.dependencies:
            reverse.setdefault(dependency, set()).add(address)
    return reverse


def affected_formulas(changed, reverse, programs):
    affected = {address for address in changed if address in programs}
    queue = deque(changed)
    visited = set(changed)
    while queue:
        address = queue.popleft()
        for dependent in reverse.get(address, ()):
            affected.add(dependent)
            if dependent not in visited:
                queue.append(dependent)
                visited.add(dependent)
    return affected


def recalculate(affected, programs, reverse, cache):
    pending = {address: sum(dependency in affected for dependency in programs[address].dependencies)
               for address in affected}
    queue = deque(ordered(address for address, count in pending.items() if not count))
    completed = set()
    while queue:
        address = queue.popleft()
        cache[address] = evaluate(programs[address], cache)
        completed.add(address)
        for dependent in sorted(reverse.get(address, ())):
            if dependent in pending:
                pending[dependent] -= 1
                if pending[dependent] == 0:
                    queue.append(dependent)
    # Remaining formulas are in a cycle or depend on a cycle. Both are errors.
    for address in affected - completed:
        cache[address] = CYCLE_ERROR


class Sheet:
    def __init__(self):
        self._inputs = {}
        self._programs = {}
        self._reverse = {}
        self._cache = {}

    @classmethod
    def from_dict(cls, document):
        if not isinstance(document, dict) or set(document) != {"format", "cells"}:
            raise SheetError("A sheet must contain exactly 'format' and 'cells'.")
        if type(document["format"]) is not int or document["format"] != 1:
            raise SheetError("Unsupported sheet format; expected format 1.")
        if not isinstance(document["cells"], dict):
            raise SheetError("'cells' must be an object keyed by cell address.")
        if any(value is None for value in document["cells"].values()):
            raise SheetError("A stored cell cannot be null; omit it instead.")
        sheet = cls()
        sheet.apply_edits(document["cells"])
        return sheet

    def apply_edits(self, edits):
        """Validate the whole batch, calculate a candidate state, then swap it in."""
        if not isinstance(edits, dict):
            raise SheetError("Edits must be an object keyed by cell address.")
        if len(edits) > MAX_CELLS:
            raise SheetError(f"An edit batch may contain at most {MAX_CELLS} cells.")
        candidate_count = len(self._inputs)
        for address, value in edits.items():
            address_parts(address)
            candidate_count += int(value is not None and address not in self._inputs)
            candidate_count -= int(value is None and address in self._inputs)
        if candidate_count > MAX_CELLS:
            raise SheetError(f"A sheet may store at most {MAX_CELLS} cells.")
        reference_reads = sum(program.reference_reads for address, program in self._programs.items()
                              if address not in edits)
        prepared = {}
        for address, value in edits.items():
            prepared[address] = ((None, None) if value is None else
                                 validate_input(value, MAX_DEPENDENCIES - reference_reads))
            program, _ = prepared[address]
            if program is not None:
                reference_reads += program.reference_reads
        inputs = self._inputs.copy()
        programs = self._programs.copy()
        cache = self._cache.copy()
        changed = set()
        for address, value in edits.items():
            if value is None:
                if address not in inputs:
                    continue
                del inputs[address]
                programs.pop(address, None)
                cache.pop(address, None)
            else:
                if address in inputs and type(value) is type(inputs[address]) and value == inputs[address]:
                    continue
                inputs[address] = value
                program, literal = prepared[address]
                if program is None:
                    programs.pop(address, None)
                    cache[address] = literal
                else:
                    programs[address] = program
            changed.add(address)
        if len(inputs) > MAX_CELLS:
            raise SheetError(f"A sheet may store at most {MAX_CELLS} cells.")
        if not changed:
            return {"changed": [], "recalculated": []}
        reverse = reverse_graph(programs)
        affected = affected_formulas(changed, reverse, programs)
        recalculate(affected, programs, reverse, cache)
        self._inputs, self._programs = inputs, programs
        self._reverse, self._cache = reverse, cache
        return {"changed": ordered(changed), "recalculated": ordered(affected)}

    def to_dict(self):
        return {"format": 1, "cells": {address: self._inputs[address]
                                      for address in ordered(self._inputs)}}

    def values(self):
        values = {}
        for address in ordered(self._inputs):
            value = self._cache[address]
            if value.kind == "number":
                text = format(value.value, "f")
                if "." in text:
                    text = text.rstrip("0").rstrip(".")
                if not value.value:
                    text = "0"
            else:
                text = value.value
            values[address] = {"kind": value.kind, "value": text}
        return values
