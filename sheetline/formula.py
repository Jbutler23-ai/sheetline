"""Bounded formula parsing. Formulas compile to a small stack program."""

from dataclasses import dataclass
from decimal import Decimal
import re


class SheetError(ValueError):
    """The input cannot be accepted without changing the sheet contract."""


MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384
MAX_FORMULA_CHARS = 4096
MAX_TEXT_CHARS = 4096
MAX_RANGE_CELLS = 4096
MAX_FORMULA_REFS = 4096
MAX_PROGRAM_STEPS = 2048
MAX_NESTING = 48
MAX_NUMBER_DIGITS = 28
MAX_NUMBER_EXPONENT = 100
FUNCTIONS = frozenset({"SUM", "COUNT", "MIN", "MAX", "AVERAGE"})

_ADDRESS = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6})\Z")
_TOKEN = re.compile(
    r"(?P<number>(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"|(?P<word>[A-Za-z][A-Za-z0-9]*)|(?P<symbol>[+*/(),:\-])"
)


def address_parts(address):
    """Validate canonical addresses and return a zero-based (row, column)."""
    if not isinstance(address, str):
        raise SheetError("Cell addresses must be strings.")
    match = _ADDRESS.fullmatch(address)
    if not match:
        raise SheetError(f"Invalid cell address {address!r}; use uppercase A1 notation.")
    column = 0
    for char in match[1]:
        column = column * 26 + ord(char) - ord("A") + 1
    row = int(match[2])
    if row > MAX_ROWS or column > MAX_COLUMNS:
        raise SheetError(f"Cell address {address!r} is outside the sheet.")
    return row - 1, column - 1


def cell_name(row, column):
    letters = []
    column += 1
    while column:
        column, remainder = divmod(column - 1, 26)
        letters.append(chr(ord("A") + remainder))
    return "".join(reversed(letters)) + str(row + 1)


def ordered(addresses):
    return sorted(addresses, key=address_parts)


def checked_number(text):
    # Bound both coefficient and exponent text before constructing Decimal.
    if len(text) > 160:
        raise SheetError("A number is too long.")
    try:
        number = Decimal(text)
    except (ValueError, ArithmeticError) as exc:
        raise SheetError(f"Invalid number {text!r}.") from exc
    if not number.is_finite():
        raise SheetError("Numbers must be finite.")
    sign, digits, exponent = number.as_tuple()
    if len(digits) > MAX_NUMBER_DIGITS or abs(exponent) > 200:
        raise SheetError("Numbers may have at most 28 digits and a bounded exponent.")
    if number and abs(number.adjusted()) > MAX_NUMBER_EXPONENT:
        raise SheetError("Nonzero numbers must have magnitude at least 1e-100 and below 1e101.")
    return number


@dataclass(frozen=True)
class Program:
    instructions: tuple
    dependencies: frozenset
    reference_reads: int


class Parser:
    def __init__(self, formula, reference_budget=MAX_FORMULA_REFS):
        if len(formula) > MAX_FORMULA_CHARS:
            raise SheetError(f"Formulas may contain at most {MAX_FORMULA_CHARS} characters.")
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

    @property
    def token(self):
        return self.tokens[self.index]

    def accept(self, symbol):
        if self.token[1] == symbol:
            self.index += 1
            return True
        return False

    def require(self, symbol):
        if not self.accept(symbol):
            raise SheetError(f"Expected {symbol!r} in formula.")

    def emit(self, operation, argument=None):
        self.instructions.append((operation, argument))
        if len(self.instructions) > MAX_PROGRAM_STEPS:
            raise SheetError("Formula has too many operations.")

    def add_references(self, addresses):
        self.check_references(len(addresses))
        self.reference_reads += len(addresses)
        self.dependencies.update(addresses)

    def check_references(self, count):
        if self.reference_reads + count > self.reference_budget:
            raise SheetError("Formula references too many cells.")

    def parse(self):
        self.expression(0)
        if self.token[0] != "end":
            raise SheetError(f"Unexpected formula token {self.token[1]!r}.")
        return Program(tuple(self.instructions), frozenset(self.dependencies), self.reference_reads)

    def expression(self, depth):
        self.term(depth)
        while self.token[1] in ("+", "-"):
            operator = self.token[1]
            self.index += 1
            self.term(depth)
            self.emit(operator)

    def term(self, depth):
        self.unary(depth)
        while self.token[1] in ("*", "/"):
            operator = self.token[1]
            self.index += 1
            self.unary(depth)
            self.emit(operator)

    def unary(self, depth):
        if depth > MAX_NESTING:
            raise SheetError(f"Formula nesting exceeds {MAX_NESTING} levels.")
        if self.token[1] in ("+", "-"):
            operator = self.token[1]
            self.index += 1
            self.unary(depth + 1)
            self.emit("unary", operator)
            return
        self.primary(depth)

    def primary(self, depth):
        kind, value = self.token
        if kind == "number":
            self.index += 1
            self.emit("number", checked_number(value))
        elif self.accept("("):
            self.expression(depth + 1)
            self.require(")")
        elif kind == "word":
            self.index += 1
            value = value.upper()
            if self.accept("("):
                self.function(value, depth + 1)
            else:
                address_parts(value)
                self.add_references((value,))
                self.emit("ref", value)
        else:
            raise SheetError("Expected a number, cell reference or expression.")

    def function(self, name, depth):
        if depth > MAX_NESTING:
            raise SheetError(f"Formula nesting exceeds {MAX_NESTING} levels.")
        if name not in FUNCTIONS:
            raise SheetError(f"Unknown function {name!r}.")
        count = 0
        if not self.accept(")"):
            while True:
                if self.token[0] == "word" and self.tokens[self.index + 1][1] == ":":
                    self.range_argument()
                else:
                    self.expression(depth)
                count += 1
                if self.accept(")"):
                    break
                self.require(",")
        self.emit("function", (name, count))

    def range_argument(self):
        start = self.token[1].upper()
        self.index += 2
        if self.token[0] != "word":
            raise SheetError("A range must end with a cell address.")
        end = self.token[1].upper()
        self.index += 1
        top, left = address_parts(start)
        bottom, right = address_parts(end)
        if top > bottom or left > right:
            raise SheetError("Range corners must run from top left to bottom right.")
        size = (bottom - top + 1) * (right - left + 1)
        if size > MAX_RANGE_CELLS:
            raise SheetError(f"A range may contain at most {MAX_RANGE_CELLS} cells.")
        self.check_references(size)
        addresses = tuple(cell_name(row, column)
                          for row in range(top, bottom + 1)
                          for column in range(left, right + 1))
        self.add_references(addresses)
        self.emit("range", addresses)


def compile_formula(formula, reference_budget=MAX_FORMULA_REFS):
    if not isinstance(formula, str) or not formula.startswith("="):
        raise SheetError("A formula must start with '='.")
    return Parser(formula, reference_budget).parse()
