"""Bounded arithmetic in mission plans. Never execute model-provided code."""
import ast
import operator
import re
from decimal import Decimal, DecimalException, localcontext

_WORDS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_CLOCK = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


class CalculationError(ValueError):
    pass


def normalize_numbers(text: str) -> str:
    return re.sub(r"\b[a-z]+\b", lambda m: str(_WORDS.index(m[0])) if m[0] in _WORDS else m[0], text.lower())


def calculate(expression: str, facts: str) -> str:
    """Compute one numeric, clock-offset or elapsed-minute expression."""
    words = set(re.findall(r"[a-z]+", facts.lower()))
    allowed = {Decimal(i) for i, word in enumerate(_WORDS) if word in words}
    allowed.update(Decimal(n) for n in re.findall(r"\b\d+(?:\.\d+)?\b", _CLOCK.sub(" ", facts)))
    clocks = {m.group() for m in _CLOCK.finditer(facts)}

    def minute_of_day(clock):
        if clock.group() not in clocks:
            raise CalculationError
        return int(clock[1])*60 + int(clock[2])

    def evaluate(expression):
        expression = expression.strip()
        if len(expression) > 120 or not re.fullmatch(r"[0-9.: +*/()-]+", expression):
            raise CalculationError
        clock = _CLOCK.match(expression)
        if clock:
            remainder = expression[clock.end():].strip()
            start = minute_of_day(clock)
            if not remainder:
                return clock.group()
            earlier = _CLOCK.fullmatch(remainder[1:].strip()) if remainder.startswith("-") else None
            if earlier:
                elapsed = start - minute_of_day(earlier)
                if elapsed < 0:
                    raise CalculationError
                return str(elapsed)
            if not remainder.startswith(("+", "-")):
                raise CalculationError
            expression = remainder

        def visit(node):
            if isinstance(node, ast.Constant) and type(node.value) in (float, int):
                n = Decimal(ast.get_source_segment(expression, node))
                if n in allowed:
                    return n
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
                n = visit(node.operand)
                return -n if isinstance(node.op, ast.USub) else n
            if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
                return _OPS[type(node.op)](visit(node.left), visit(node.right))
            raise CalculationError

        try:
            with localcontext() as ctx:
                ctx.prec = 32
                value = visit(ast.parse(expression, mode="eval").body)
                if abs(value) > 10**15 or value != value.quantize(Decimal(".000001")):
                    raise CalculationError
        except (DecimalException, SyntaxError) as exc:
            raise CalculationError from exc
        if clock:
            minutes = start + value
            if not 0 <= minutes < 1440 or minutes != int(minutes):
                raise CalculationError
            hours, minute = divmod(int(minutes), 60)
            result = f"{hours:02d}:{minute:02d}"
            return result
        return format(value.normalize(), "f")

    return evaluate(expression)
