"""A small Excel formula evaluator for the SCCA workbook template.

It supports what the SCCA Tools workbook uses: cell and range references (also across
sheets), + - * / & and comparisons, unary minus, percent, and the functions AND, CONCATENATE,
IF, LEFT, ROUND, SUM and VLOOKUP. Results follow Excel's rules closely enough to write the
cached values Excel shows before it recalculates (for example in Protected View).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from openpyxl.formula.tokenizer import Token, Tokenizer
from openpyxl.utils.cell import column_index_from_string, get_column_letter


@dataclass(frozen=True)
class ExcelError:
    code: str

    def __str__(self) -> str:
        return self.code


VALUE_ERROR = ExcelError("#VALUE!")
NA_ERROR = ExcelError("#N/A")
DIV0_ERROR = ExcelError("#DIV/0!")
REF_ERROR = ExcelError("#REF!")
NAME_ERROR = ExcelError("#NAME?")

CellKey = tuple[str, str]
_CELL = re.compile(r"^\$?([A-Z]{1,3})\$?(\d+)$")


class FormulaError(ValueError):
    """The formula uses syntax or a function this evaluator does not support."""


@dataclass(frozen=True)
class Range:
    sheet: str
    first: str
    last: str

    def cells(self) -> list[list[CellKey]]:
        c1, r1 = _split(self.first)
        c2, r2 = _split(self.last)
        return [
            [(self.sheet, f"{get_column_letter(c)}{r}") for c in range(c1, c2 + 1)]
            for r in range(r1, r2 + 1)
        ]


def _split(ref: str) -> tuple[int, int]:
    match = _CELL.match(ref.upper())
    if not match:
        raise FormulaError(f"Unsupported reference: {ref}")
    return column_index_from_string(match.group(1)), int(match.group(2))


def normalise_ref(ref: str) -> str:
    column, row = _split(ref)
    return f"{get_column_letter(column)}{row}"


class Workbook:
    """Evaluates formulas over constant cell values.

    `values` holds every non-formula cell; `formulas` holds formula text (without "=").
    Both are keyed by (sheet name, "A1" reference).
    """

    def __init__(self, values: Mapping[CellKey, object], formulas: Mapping[CellKey, str]):
        self.values = dict(values)
        self.formulas = dict(formulas)
        self._cache: dict[CellKey, object] = {}
        self._parsed: dict[CellKey, Callable[[], object]] = {}
        self._active: set[CellKey] = set()

    def value(self, sheet: str, ref: str) -> object:
        key = (sheet, normalise_ref(ref))
        if key in self._cache:
            return self._cache[key]
        if key not in self.formulas:
            return self.values.get(key)
        if key in self._active:
            raise FormulaError(f"Circular reference at {sheet}!{ref}")
        self._active.add(key)
        try:
            node = self._parsed.get(key)
            if node is None:
                node = _Parser(self, key[0], self.formulas[key]).parse()
                self._parsed[key] = node
            result = node()
        finally:
            self._active.discard(key)
        if isinstance(result, Range):
            result = _single(self, result)
        self._cache[key] = result
        return result

    def evaluate_all(self) -> dict[CellKey, object]:
        return {key: self.value(*key) for key in self.formulas}


def _single(book: Workbook, rng: Range) -> object:
    cells = rng.cells()
    if len(cells) == 1 and len(cells[0]) == 1:
        return book.value(*cells[0][0])
    return VALUE_ERROR


class _Parser:
    """Recursive-descent parser over openpyxl's formula tokens."""

    PRECEDENCE = {
        "=": 1,
        "<>": 1,
        "<": 1,
        ">": 1,
        "<=": 1,
        ">=": 1,
        "&": 2,
        "+": 3,
        "-": 3,
        "*": 4,
        "/": 4,
        "^": 5,
    }

    def __init__(self, book: Workbook, sheet: str, formula: str):
        self.book = book
        self.sheet = sheet
        tokens = Tokenizer("=" + formula).items
        self.tokens = [t for t in tokens if t.type != Token.WSPACE]
        self.pos = 0

    def parse(self) -> Callable[[], object]:
        node = self._expression(0)
        if self.pos != len(self.tokens):
            raise FormulaError(f"Unexpected token {self.tokens[self.pos].value!r}")
        return node

    def _peek(self) -> Token | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self) -> Token:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def _expression(self, min_precedence: int) -> Callable[[], object]:
        left = self._unary()
        while True:
            token = self._peek()
            if token is None or token.type != Token.OP_IN:
                return left
            precedence = self.PRECEDENCE.get(token.value)
            if precedence is None:
                raise FormulaError(f"Unsupported operator {token.value}")
            if precedence < min_precedence:
                return left
            self._next()
            right = self._expression(precedence + 1)
            left = _binary(self.book, token.value, left, right)

    def _unary(self) -> Callable[[], object]:
        token = self._peek()
        if token is not None and token.type == Token.OP_PRE:
            self._next()
            operand = self._unary()
            if token.value == "-":
                return lambda: _negate(self.book, operand())
            return operand
        node = self._primary()
        token = self._peek()
        if token is not None and token.type == Token.OP_POST and token.value == "%":
            self._next()
            inner = node
            return lambda: _arith(self.book, "/", inner(), 100)
        return node

    def _primary(self) -> Callable[[], object]:
        token = self._next()
        if token.type == Token.OPERAND:
            return self._operand(token)
        if token.type == Token.FUNC and token.subtype == Token.OPEN:
            return self._function(token.value[:-1].upper())
        if token.type == Token.PAREN and token.subtype == Token.OPEN:
            node = self._expression(0)
            closing = self._next()
            if closing.type != Token.PAREN:
                raise FormulaError("Missing closing parenthesis")
            return node
        raise FormulaError(f"Unexpected token {token.value!r}")

    def _operand(self, token: Token) -> Callable[[], object]:
        value = token.value
        if token.subtype == Token.NUMBER:
            number = float(value)
            return lambda: number
        if token.subtype == Token.TEXT:
            text = value[1:-1].replace('""', '"')
            return lambda: text
        if token.subtype == Token.LOGICAL:
            flag = value.upper() == "TRUE"
            return lambda: flag
        if token.subtype == Token.ERROR:
            error = ExcelError(value)
            return lambda: error
        if token.subtype == Token.RANGE:
            return self._reference(value)
        raise FormulaError(f"Unsupported operand {value!r}")

    def _reference(self, text: str) -> Callable[[], object]:
        sheet = self.sheet
        if "!" in text:
            sheet, text = text.rsplit("!", 1)
            if sheet.startswith("'") and sheet.endswith("'"):
                sheet = sheet[1:-1].replace("''", "'")
        if text.upper() in {"#REF!", "REF!"}:
            return lambda: REF_ERROR
        if ":" in text:
            first, last = text.split(":", 1)
            rng = Range(sheet, normalise_ref(first), normalise_ref(last))
            return lambda: rng
        ref = normalise_ref(text)
        book = self.book
        return lambda: book.value(sheet, ref)

    def _function(self, name: str) -> Callable[[], object]:
        args: list[Callable[[], object]] = []
        token = self._peek()
        if token is not None and token.type == Token.FUNC and token.subtype == Token.CLOSE:
            self._next()
        else:
            while True:
                args.append(self._expression(0))
                token = self._next()
                if token.type == Token.SEP and token.subtype == Token.ARG:
                    continue
                if token.type == Token.FUNC and token.subtype == Token.CLOSE:
                    break
                raise FormulaError(f"Unexpected token {token.value!r} in {name}")
        function = FUNCTIONS.get(name)
        if function is None:
            raise FormulaError(f"Unsupported function {name}")
        book = self.book
        return lambda: function(book, args)


# --- value helpers ------------------------------------------------------------------------


def _scalar(book: Workbook, value: object) -> object:
    return _single(book, value) if isinstance(value, Range) else value


def to_number(value: object) -> float | ExcelError:
    if isinstance(value, ExcelError):
        return value
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", ""))
        except ValueError:
            return VALUE_ERROR
    return VALUE_ERROR


def to_text(value: object) -> str | ExcelError:
    if isinstance(value, ExcelError):
        return value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return format_number(value)
    return str(value)


def format_number(value: float) -> str:
    """Excel's General format for text conversion: up to 15 significant digits."""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return format(value, ".15g")


def to_bool(value: object) -> bool | ExcelError:
    if isinstance(value, ExcelError):
        return value
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value != 0
    if isinstance(value, str):
        upper = value.upper()
        if upper in {"TRUE", "FALSE"}:
            return upper == "TRUE"
    return VALUE_ERROR


def excel_round(value: float, digits: int) -> float:
    """ROUND: half away from zero, on the value Excel shows at 15 significant digits."""
    try:
        exact = Decimal(format(value, ".15g"))
    except InvalidOperation:
        return value
    quantum = Decimal(1).scaleb(-digits)
    return float(exact.quantize(quantum, rounding=ROUND_HALF_UP))


def _negate(book: Workbook, value: object) -> object:
    number = to_number(_scalar(book, value))
    return number if isinstance(number, ExcelError) else -number


def _arith(book: Workbook, op: str, left: object, right: object) -> object:
    a = to_number(_scalar(book, left))
    if isinstance(a, ExcelError):
        return a
    b = to_number(_scalar(book, right))
    if isinstance(b, ExcelError):
        return b
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        return DIV0_ERROR if b == 0 else a / b
    if op == "^":
        return a**b
    raise FormulaError(op)


def _type_rank(value: object) -> int:
    if isinstance(value, bool):
        return 2
    if isinstance(value, str):
        return 1
    return 0


def _compare(book: Workbook, op: str, left: object, right: object) -> object:
    a = _scalar(book, left)
    b = _scalar(book, right)
    for side in (a, b):
        if isinstance(side, ExcelError):
            return side
    # Empty cells take the type of the other side.
    if a is None:
        a = False if isinstance(b, bool) else "" if isinstance(b, str) else 0.0
    if b is None:
        b = False if isinstance(a, bool) else "" if isinstance(a, str) else 0.0
    if isinstance(a, str) and isinstance(b, str):
        a, b = a.lower(), b.lower()
    elif _type_rank(a) != _type_rank(b):
        a, b = _type_rank(a), _type_rank(b)
    elif not isinstance(a, bool):
        a, b = float(a), float(b)
    return {
        "=": a == b,
        "<>": a != b,
        "<": a < b,
        ">": a > b,
        "<=": a <= b,
        ">=": a >= b,
    }[op]


def _binary(book: Workbook, op: str, left_node, right_node) -> Callable[[], object]:
    if op in {"=", "<>", "<", ">", "<=", ">="}:
        return lambda: _compare(book, op, left_node(), right_node())
    if op == "&":

        def concat():
            a = to_text(_scalar(book, left_node()))
            if isinstance(a, ExcelError):
                return a
            b = to_text(_scalar(book, right_node()))
            return b if isinstance(b, ExcelError) else a + b

        return concat
    return lambda: _arith(book, op, left_node(), right_node())


# --- functions ----------------------------------------------------------------------------


def _fn_if(book: Workbook, args) -> object:
    if not 1 <= len(args) <= 3:
        raise FormulaError("IF takes 1 to 3 arguments")
    condition = to_bool(_scalar(book, args[0]()))
    if isinstance(condition, ExcelError):
        return condition
    if condition:
        return _scalar(book, args[1]()) if len(args) > 1 else True
    return _scalar(book, args[2]()) if len(args) > 2 else False


def _fn_and(book: Workbook, args) -> object:
    result = True
    for arg in args:
        value = arg()
        values = (
            [book.value(*key) for row in value.cells() for key in row]
            if isinstance(value, Range)
            else [value]
        )
        for item in values:
            if item is None or isinstance(item, str) and isinstance(value, Range):
                continue
            flag = to_bool(item)
            if isinstance(flag, ExcelError):
                return flag
            result = result and flag
    return result


def _fn_sum(book: Workbook, args) -> object:
    total = 0.0
    for arg in args:
        value = arg()
        if isinstance(value, Range):
            for row in value.cells():
                for key in row:
                    item = book.value(*key)
                    if isinstance(item, ExcelError):
                        return item
                    if isinstance(item, int | float) and not isinstance(item, bool):
                        total += item
        else:
            number = to_number(value)
            if isinstance(number, ExcelError):
                return number
            total += number
    return total


def _fn_round(book: Workbook, args) -> object:
    if len(args) != 2:
        raise FormulaError("ROUND takes 2 arguments")
    number = to_number(_scalar(book, args[0]()))
    if isinstance(number, ExcelError):
        return number
    digits = to_number(_scalar(book, args[1]()))
    if isinstance(digits, ExcelError):
        return digits
    return excel_round(number, int(digits))


def _fn_left(book: Workbook, args) -> object:
    text = to_text(_scalar(book, args[0]()))
    if isinstance(text, ExcelError):
        return text
    count = 1.0
    if len(args) > 1:
        count = to_number(_scalar(book, args[1]()))
        if isinstance(count, ExcelError):
            return count
    if count < 0:
        return VALUE_ERROR
    return text[: int(count)]


def _fn_concatenate(book: Workbook, args) -> object:
    parts = []
    for arg in args:
        text = to_text(_scalar(book, arg()))
        if isinstance(text, ExcelError):
            return text
        parts.append(text)
    return "".join(parts)


def _fn_vlookup(book: Workbook, args) -> object:
    if len(args) not in (3, 4):
        raise FormulaError("VLOOKUP takes 3 or 4 arguments")
    needle = _scalar(book, args[0]())
    if isinstance(needle, ExcelError):
        return needle
    table = args[1]()
    if not isinstance(table, Range):
        return VALUE_ERROR
    column = to_number(_scalar(book, args[2]()))
    if isinstance(column, ExcelError):
        return column
    exact = True
    if len(args) == 4:
        flag = to_bool(_scalar(book, args[3]()))
        if isinstance(flag, ExcelError):
            return flag
        exact = not flag
    if not exact:
        raise FormulaError("Approximate VLOOKUP is not supported")
    rows = table.cells()
    index = int(column) - 1
    if index < 0 or not rows or index >= len(rows[0]):
        return REF_ERROR
    for row in rows:
        candidate = book.value(*row[0])
        if _compare(book, "=", candidate, needle) is True:
            return book.value(*row[index])
    return NA_ERROR


FUNCTIONS = {
    "AND": _fn_and,
    "CONCATENATE": _fn_concatenate,
    "IF": _fn_if,
    "LEFT": _fn_left,
    "ROUND": _fn_round,
    "SUM": _fn_sum,
    "VLOOKUP": _fn_vlookup,
}
