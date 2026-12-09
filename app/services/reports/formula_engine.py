"""A small Excel formula evaluator for the official workbook templates (SCCA and RA).

It supports what those workbooks use: cell and range references (also across sheets), defined
names, + - * / & and comparisons, unary minus, percent, and the functions AND, CONCAT,
CONCATENATE, COUNTA, COUNTIF, COUNTIFS, IF, IFERROR, INDEX, INDIRECT, ISBLANK, ISNUMBER, LEFT,
LEN, MATCH (exact), MAX, MAXIFS, MID, MIN, OR, RIGHT, ROUND, SUBSTITUTE, SUM, SUMIFS, TRIM and
VLOOKUP (exact). A range where one value is wanted gives the cell in the formula's row or
column (Excel's implicit intersection).
Results follow Excel's rules closely enough to write the cached values Excel shows before it
recalculates (for example in Protected View).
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
    Both are keyed by (sheet name, "A1" reference). `names` are the defined names, keyed by
    (sheet name for a name of one sheet, or None for the workbook's, upper-case name), each the
    reference it stands for ("'Sheet 1'!$B$6").
    """

    def __init__(
        self,
        values: Mapping[CellKey, object],
        formulas: Mapping[CellKey, str],
        names: Mapping[tuple[str | None, str], str] | None = None,
    ):
        self.values = dict(values)
        self.formulas = dict(formulas)
        self.names = dict(names or {})
        self._cache: dict[CellKey, object] = {}
        self._parsed: dict[CellKey, Callable[[], object]] = {}
        self._active: set[CellKey] = set()
        self._at: list[CellKey] = []

    def value(self, sheet: str, ref: str) -> object:
        key = (sheet, normalise_ref(ref))
        if key in self._cache:
            return self._cache[key]
        if key not in self.formulas:
            return self.values.get(key)
        if key in self._active:
            raise FormulaError(f"Circular reference at {sheet}!{ref}")
        self._active.add(key)
        self._at.append(key)
        try:
            node = self._parsed.get(key)
            if node is None:
                node = _Parser(self, key[0], self.formulas[key]).parse()
                self._parsed[key] = node
            result = node()
            if isinstance(result, Range):
                result = _single(self, result)
        finally:
            self._active.discard(key)
            self._at.pop()
        self._cache[key] = result
        return result

    def name(self, sheet: str, name: str) -> str | None:
        """What a defined name stands for, seen from `sheet` (its own names first)."""
        upper = name.upper()
        return self.names.get((sheet, upper), self.names.get((None, upper)))

    def evaluate_all(self, skip_unsupported: bool = False) -> dict[CellKey, object]:
        """Every formula's value. With `skip_unsupported`, a formula this evaluator can't work
        out (an unsupported function, a circular reference) is left out instead of failing."""
        if not skip_unsupported:
            return {key: self.value(*key) for key in self.formulas}
        results = {}
        for key in self.formulas:
            try:
                results[key] = self.value(*key)
            except FormulaError:
                self._active.clear()
                self._at.clear()
        return results


def _single(book: Workbook, rng: Range) -> object:
    """One value from a range: its only cell, or the one in the row or the column of the formula
    asking (implicit intersection)."""
    cells = rng.cells()
    if len(cells) == 1 and len(cells[0]) == 1:
        return book.value(*cells[0][0])
    if book._at:
        column, row = _split(book._at[-1][1])
        if len(cells) == 1:
            match = [key for key in cells[0] if _split(key[1])[0] == column]
        elif all(len(line) == 1 for line in cells):
            match = [line[0] for line in cells if _split(line[0][1])[1] == row]
        else:
            match = []
        if match:
            return book.value(*match[0])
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
        if text.upper().endswith("#REF!"):
            return lambda: REF_ERROR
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
        if "!" not in text and not _CELL.match(text.upper()):
            return self._name(text)
        ref = normalise_ref(text)
        book = self.book
        return lambda: book.value(sheet, ref)

    def _name(self, name: str) -> Callable[[], object]:
        target = self.book.name(self.sheet, name)
        if target is None:
            return lambda: NAME_ERROR
        target = target.lstrip("=").strip()
        if "#REF!" in target.upper() or "[" in target:
            return lambda: REF_ERROR
        return _Parser(self.book, self.sheet, target).parse()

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
        function = FUNCTIONS.get(name.removeprefix("_XLFN."))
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


def _fn_iferror(book: Workbook, args) -> object:
    if len(args) != 2:
        raise FormulaError("IFERROR takes 2 arguments")
    value = _scalar(book, args[0]())
    return _scalar(book, args[1]()) if isinstance(value, ExcelError) else value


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


def _range_values(book: Workbook, value: object) -> list[object]:
    if isinstance(value, Range):
        return [book.value(*key) for row in value.cells() for key in row]
    return [value]


def _fn_or(book: Workbook, args) -> object:
    result = False
    seen = False
    for arg in args:
        value = arg()
        for item in _range_values(book, value):
            if item is None or isinstance(item, str) and isinstance(value, Range):
                continue
            flag = to_bool(item)
            if isinstance(flag, ExcelError):
                return flag
            seen = True
            result = result or flag
    return result if seen else VALUE_ERROR


def _fn_isblank(book: Workbook, args) -> object:
    if len(args) != 1:
        raise FormulaError("ISBLANK takes 1 argument")
    return _scalar(book, args[0]()) is None


def _fn_max(book: Workbook, args) -> object:
    """Numbers only from ranges (text and empty cells are skipped); 0 when there are none."""
    best = None
    for arg in args:
        value = arg()
        if isinstance(value, Range):
            items = _range_values(book, value)
            for item in items:
                if isinstance(item, ExcelError):
                    return item
            numbers = [
                float(item)
                for item in items
                if isinstance(item, int | float) and not isinstance(item, bool)
            ]
        else:
            number = to_number(value)
            if isinstance(number, ExcelError):
                return number
            numbers = [number]
        for number in numbers:
            best = number if best is None else max(best, number)
    return 0.0 if best is None else best


def _text_arg(book: Workbook, arg) -> str | ExcelError:
    return to_text(_scalar(book, arg()))


def _count_arg(book: Workbook, args, index: int, default: float) -> float | ExcelError:
    if len(args) <= index:
        return default
    return to_number(_scalar(book, args[index]()))


def _fn_right(book: Workbook, args) -> object:
    text = _text_arg(book, args[0])
    if isinstance(text, ExcelError):
        return text
    count = _count_arg(book, args, 1, 1.0)
    if isinstance(count, ExcelError):
        return count
    if count < 0:
        return VALUE_ERROR
    count = int(count)
    return text[-count:] if count else ""


def _fn_mid(book: Workbook, args) -> object:
    if len(args) != 3:
        raise FormulaError("MID takes 3 arguments")
    text = _text_arg(book, args[0])
    if isinstance(text, ExcelError):
        return text
    start = _count_arg(book, args, 1, 1.0)
    count = _count_arg(book, args, 2, 0.0)
    for number in (start, count):
        if isinstance(number, ExcelError):
            return number
    if start < 1 or count < 0:
        return VALUE_ERROR
    begin = int(start) - 1
    return text[begin : begin + int(count)]


def _fn_len(book: Workbook, args) -> object:
    text = _text_arg(book, args[0])
    return text if isinstance(text, ExcelError) else float(len(text))


def _fn_trim(book: Workbook, args) -> object:
    """Excel's TRIM: no leading or trailing spaces, single spaces inside (spaces only)."""
    text = _text_arg(book, args[0])
    if isinstance(text, ExcelError):
        return text
    return " ".join(part for part in text.split(" ") if part)


def _fn_substitute(book: Workbook, args) -> object:
    if len(args) not in (3, 4):
        raise FormulaError("SUBSTITUTE takes 3 or 4 arguments")
    texts = [_text_arg(book, arg) for arg in args[:3]]
    for text in texts:
        if isinstance(text, ExcelError):
            return text
    text, old, new = texts
    if not old:
        return text
    if len(args) == 3:
        return text.replace(old, new)
    instance = to_number(_scalar(book, args[3]()))
    if isinstance(instance, ExcelError):
        return instance
    if instance < 1:
        return VALUE_ERROR
    position = -1
    for _ in range(int(instance)):
        position = text.find(old, position + 1)
        if position < 0:
            return text
    return text[:position] + new + text[position + len(old) :]


def _fn_concat(book: Workbook, args) -> object:
    """CONCAT: like CONCATENATE, but ranges are joined cell by cell."""
    parts = []
    for arg in args:
        for item in _range_values(book, arg()):
            text = to_text(item)
            if isinstance(text, ExcelError):
                return text
            parts.append(text)
    return "".join(parts)


def _fn_indirect(book: Workbook, args) -> object:
    """INDIRECT with an A1 reference as text ("Formula!AJ50"); sheet names ignore case."""
    if len(args) not in (1, 2):
        raise FormulaError("INDIRECT takes 1 or 2 arguments")
    text = _text_arg(book, args[0])
    if isinstance(text, ExcelError):
        return text
    if "!" not in text:
        return REF_ERROR
    sheet, ref = text.rsplit("!", 1)
    sheet = sheet.strip("'").replace("''", "'")
    names = {key[0] for key in book.values} | {key[0] for key in book.formulas}
    match = next((name for name in names if name.lower() == sheet.lower()), None)
    if match is None or not _CELL.match(ref.upper()):
        return REF_ERROR
    return book.value(match, ref)


# --- counting and lookups (the BIA report, bianca/report_xlsx.py) ----------------------------

_CRITERION = re.compile(r"^(<>|>=|<=|<|>|=)?(.*)$", re.S)


def _criterion(book: Workbook, value: object) -> Callable[[object], bool] | ExcelError:
    """COUNTIF's criterion: "Yes", 3, ">0", "<>NA" ("<>" also takes empty cells)."""
    value = _scalar(book, value)
    if isinstance(value, ExcelError):
        return value
    if isinstance(value, str):
        op, rest = _CRITERION.match(value).groups()  # type: ignore[union-attr]
        op = op or "="
        try:
            target: object = float(rest)
        except ValueError:
            target = rest
    else:
        op, target = "=", 0.0 if value is None else value

    def test(item: object) -> bool:
        if isinstance(item, ExcelError):
            return False
        if isinstance(target, str):
            if op in ("=", "<>"):
                same = (item if isinstance(item, str) else "" if item is None else None) is not None
                same = same and str(item or "").casefold() == target.casefold()
                return same if op == "=" else not same
            if not isinstance(item, str):
                return False
            text, word = item.casefold(), target.casefold()
            order = {"<": text < word, ">": text > word, "<=": text <= word, ">=": text >= word}
            return order[op]
        number = item if isinstance(item, int | float) and not isinstance(item, bool) else None
        if number is None and isinstance(item, str):
            try:
                number = float(item)
            except ValueError:
                number = None
        if number is None:
            return op == "<>"
        wanted = float(target)  # type: ignore[arg-type]  # a number criterion
        checks = {
            "=": number == wanted,
            "<>": number != wanted,
            "<": number < wanted,
            ">": number > wanted,
            "<=": number <= wanted,
            ">=": number >= wanted,
        }
        return checks[op]

    return test


def _cells(book: Workbook, value: object) -> list[object] | ExcelError:
    if not isinstance(value, Range):
        return VALUE_ERROR
    return [book.value(*key) for row in value.cells() for key in row]


def _matching(book: Workbook, pairs) -> list[bool] | ExcelError:
    """Which positions meet every (range, criterion) pair of COUNTIFS / SUMIFS / MAXIFS."""
    hits: list[bool] | None = None
    for rng, crit in pairs:
        items = _cells(book, rng())
        if isinstance(items, ExcelError):
            return items
        test = _criterion(book, crit())
        if isinstance(test, ExcelError):
            return test
        flags = [test(item) for item in items]
        if hits is None:
            hits = flags
        elif len(flags) != len(hits):
            return VALUE_ERROR
        else:
            hits = [a and b for a, b in zip(hits, flags, strict=True)]
    return hits or []


def _pairs(args, start: int) -> list:
    if (len(args) - start) % 2 or len(args) <= start:
        raise FormulaError("Criteria come in range, criterion pairs")
    return [(args[i], args[i + 1]) for i in range(start, len(args), 2)]


def _fn_countif(book: Workbook, args) -> object:
    if len(args) != 2:
        raise FormulaError("COUNTIF takes 2 arguments")
    return _fn_countifs(book, args)


def _fn_countifs(book: Workbook, args) -> object:
    hits = _matching(book, _pairs(args, 0))
    return hits if isinstance(hits, ExcelError) else float(sum(hits))


def _numbers_where(book: Workbook, args) -> list[float] | ExcelError:
    values = _cells(book, args[0]())
    if isinstance(values, ExcelError):
        return values
    hits = _matching(book, _pairs(args, 1))
    if isinstance(hits, ExcelError):
        return hits
    if len(hits) != len(values):
        return VALUE_ERROR
    return [
        float(value)  # type: ignore[arg-type]
        for value, hit in zip(values, hits, strict=True)
        if hit and isinstance(value, int | float) and not isinstance(value, bool)
    ]


def _fn_sumifs(book: Workbook, args) -> object:
    numbers = _numbers_where(book, args)
    return numbers if isinstance(numbers, ExcelError) else sum(numbers)


def _fn_maxifs(book: Workbook, args) -> object:
    numbers = _numbers_where(book, args)
    return numbers if isinstance(numbers, ExcelError) else max(numbers, default=0.0)


def _fn_min(book: Workbook, args) -> object:
    """Numbers only from ranges (text and empty cells are skipped); 0 when there are none."""
    best = None
    for arg in args:
        for item in _range_values(book, arg()):
            if isinstance(item, ExcelError):
                return item
            if isinstance(item, int | float) and not isinstance(item, bool):
                best = float(item) if best is None else min(best, float(item))
    return 0.0 if best is None else best


def _fn_counta(book: Workbook, args) -> object:
    return float(
        sum(
            1
            for arg in args
            for item in _range_values(book, arg())
            if item is not None and item != ""
        )
    )


def _fn_isnumber(book: Workbook, args) -> object:
    value = _scalar(book, args[0]())
    return isinstance(value, int | float) and not isinstance(value, bool)


def _fn_match(book: Workbook, args) -> object:
    if len(args) not in (2, 3):
        raise FormulaError("MATCH takes 2 or 3 arguments")
    if len(args) == 3 and to_number(_scalar(book, args[2]())) != 0:
        raise FormulaError("Only an exact MATCH is supported")
    needle = _scalar(book, args[0]())
    if isinstance(needle, ExcelError):
        return needle
    items = _cells(book, args[1]())
    if isinstance(items, ExcelError):
        return items
    for position, item in enumerate(items, start=1):
        if _compare(book, "=", item, needle) is True:
            return float(position)
    return NA_ERROR


def _fn_index(book: Workbook, args) -> object:
    if len(args) not in (2, 3):
        raise FormulaError("INDEX takes 2 or 3 arguments")
    table = args[0]()
    if not isinstance(table, Range):
        return VALUE_ERROR
    rows = table.cells()
    first = to_number(_scalar(book, args[1]()))
    if isinstance(first, ExcelError):
        return first
    second = to_number(_scalar(book, args[2]())) if len(args) == 3 else 1.0
    if isinstance(second, ExcelError):
        return second
    row, column = int(first), int(second)
    if len(rows) == 1 and len(args) == 2:  # one row: the number is a column
        row, column = 1, row
    if not (1 <= row <= len(rows)) or not (1 <= column <= len(rows[0])):
        return REF_ERROR
    return book.value(*rows[row - 1][column - 1])


FUNCTIONS = {
    "AND": _fn_and,
    "COUNTA": _fn_counta,
    "COUNTIF": _fn_countif,
    "COUNTIFS": _fn_countifs,
    "INDEX": _fn_index,
    "ISNUMBER": _fn_isnumber,
    "MATCH": _fn_match,
    "MAXIFS": _fn_maxifs,
    "MIN": _fn_min,
    "SUMIFS": _fn_sumifs,
    "CONCAT": _fn_concat,
    "CONCATENATE": _fn_concatenate,
    "IF": _fn_if,
    "IFERROR": _fn_iferror,
    "INDIRECT": _fn_indirect,
    "ISBLANK": _fn_isblank,
    "LEFT": _fn_left,
    "LEN": _fn_len,
    "MAX": _fn_max,
    "MID": _fn_mid,
    "OR": _fn_or,
    "RIGHT": _fn_right,
    "ROUND": _fn_round,
    "SUBSTITUTE": _fn_substitute,
    "SUM": _fn_sum,
    "TRIM": _fn_trim,
    "VLOOKUP": _fn_vlookup,
}
