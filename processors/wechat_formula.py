"""Validate the restricted same-sheet formula language without evaluating formulas."""
import math
import re

from openpyxl.formula import Tokenizer
from openpyxl.utils import range_boundaries, coordinate_to_tuple, get_column_letter

ADDRESS = r'\$?[A-Z]{1,3}\$?[1-9][0-9]{0,6}'
ARITY = {'SUM': (1, 255), 'MIN': (1, 255), 'MAX': (1, 255), 'AVERAGE': (1, 255),
         'COUNT': (1, 255), 'COUNTA': (1, 255), 'ROUND': (2, 2), 'IF': (2, 3), 'ABS': (1, 1)}


def bounds(value):
    if not re.fullmatch(fr'{ADDRESS}(?::{ADDRESS})?', value, re.I):
        raise ValueError
    left, top, right, bottom = range_boundaries(value.upper())
    if not (1 <= left <= right <= 16384 and 1 <= top <= bottom <= 1048576):
        raise ValueError
    return left, top, right, bottom


def references(value):
    if len(value) > 512 or not value.startswith('='):
        raise ValueError
    ranges = []
    need_value = True
    stack = []
    for t in Tokenizer(value).items:
        if t.type == 'WHITE-SPACE':
            continue
        if t.type in ('FUNC', 'PAREN') and t.subtype == 'OPEN':
            fn = t.value[:-1].upper()
            if not need_value or len(stack) >= 12 or (t.type == 'FUNC' and fn not in ARITY):
                raise ValueError
            stack.append([fn, 1])
        elif t.type == 'OPERATOR-PREFIX' and t.value in ('+', '-') and need_value:
            continue
        elif t.type == 'OPERAND' and need_value:
            if t.subtype == 'RANGE':
                ranges.append(bounds(t.value))
            elif t.subtype != 'NUMBER' or not math.isfinite(float(t.value)):
                raise ValueError
            need_value = False
        elif need_value:
            raise ValueError
        elif t.type == 'OPERATOR-POSTFIX' and t.value == '%':
            continue
        elif t.type == 'OPERATOR-INFIX' and t.value in ('+', '-', '*', '/', '<', '>', '=', '<=', '>=', '<>'):
            need_value = True
        elif t.type == 'SEP' and t.value == ',' and stack and stack[-1][0]:
            stack[-1][1] += 1
            need_value = True
        elif t.subtype == 'CLOSE' and stack:
            fn, count = stack.pop()
            low, high = ARITY.get(fn, (1, 1))
            if not low <= count <= high:
                raise ValueError
        else:
            raise ValueError
    if stack or need_value:
        raise ValueError
    return ranges


def valid_dependencies(formulas, changed):
    """Walk only reachable formula cells, including those within range references."""
    seen, active = set(), set()
    budget = 2_000_000

    def visit(coord):
        nonlocal budget
        if coord in active or len(active) >= 128:
            raise ValueError
        if coord in seen or coord not in formulas:
            return
        active.add(coord)
        for left, top, right, bottom in references(formulas[coord]):
            if (left, top) == (right, bottom):
                visit(get_column_letter(left) + str(top))
                continue
            budget -= len(formulas)
            if budget < 0:
                raise ValueError
            for ref in formulas:
                row, col = coordinate_to_tuple(ref)
                if left <= col <= right and top <= row <= bottom:
                    visit(ref)
        active.remove(coord)
        seen.add(coord)

    try:
        for target in changed:
            visit(target)
        return True
    except Exception:
        return False
