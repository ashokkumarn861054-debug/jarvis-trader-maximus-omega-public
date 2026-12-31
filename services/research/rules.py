"""A small, safe language for writing trading rules, such as ``close > sma(close, 50) and rsi(14) < 30``.

Rules are parsed into a tree and only the nodes and functions listed here are accepted. Nothing is ever handed to
Python to run, so a rule cannot reach files, the network, or the rest of the program. Every function looks backwards
only, so a rule cannot see the future either.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from core.contracts.market import CandleSeries, FloatArray
from core.exceptions import InvalidRequestError
from services.quantitative import arrays, indicators

MAX_LENGTH = 500
MAX_NODES = 120
MAX_PERIOD = 500

_FIELDS = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class RuleFunction:
    name: str
    #: ``series`` for a value that changes by bar and ``period`` for a whole number written in the rule.
    arguments: tuple[str, ...]
    description: str
    call: Callable[..., Any]
    #: How many earlier bars the function needs, given its periods.
    history: Callable[..., int]
    returns_condition: bool = False


def _ohlc(series: CandleSeries) -> tuple[FloatArray, FloatArray, FloatArray]:
    return series.highs, series.lows, series.closes


_FUNCTIONS: dict[str, RuleFunction] = {
    f.name: f
    for f in (
        RuleFunction("sma", ("series", "period"), "Simple average", lambda s, x, n: indicators.sma(x, n), lambda n: n),
        RuleFunction(
            "ema", ("series", "period"), "Exponential average", lambda s, x, n: indicators.ema(x, n), lambda n: 4 * n
        ),
        RuleFunction(
            "rsi", ("period",), "Relative strength index, 0 to 100", lambda s, n: indicators.rsi(s.closes, n),
            lambda n: 8 * n,
        ),
        RuleFunction(
            "atr", ("period",), "Average true range, in price", lambda s, n: indicators.atr(*_ohlc(s), n),
            lambda n: 8 * n,
        ),
        RuleFunction(
            "adx", ("period",), "Trend strength, 0 to 100", lambda s, n: indicators.adx(*_ohlc(s), n).adx,
            lambda n: 10 * n,
        ),
        RuleFunction(
            "highest", ("series", "period"), "Highest value of the last bars, this one included",
            lambda s, x, n: arrays.rolling_max(x, n), lambda n: n,
        ),
        RuleFunction(
            "lowest", ("series", "period"), "Lowest value of the last bars, this one included",
            lambda s, x, n: arrays.rolling_min(x, n), lambda n: n,
        ),
        RuleFunction(
            "stdev", ("series", "period"), "Standard deviation", lambda s, x, n: arrays.rolling_std(x, n), lambda n: n
        ),
        RuleFunction(
            "zscore", ("series", "period"), "Distance from the average in standard deviations",
            lambda s, x, n: indicators.zscore(x, n), lambda n: n,
        ),
        RuleFunction(
            "change", ("series", "period"), "Percent change over a number of bars",
            lambda s, x, n: 100.0 * (x / arrays.lag(x, n) - 1.0), lambda n: n + 1,
        ),
        RuleFunction(
            "previous", ("series", "period"), "The value a number of bars ago", lambda s, x, n: arrays.lag(x, n),
            lambda n: n + 1,
        ),
        RuleFunction(
            "macd_histogram", (), "MACD line minus its signal line", lambda s: indicators.macd(s.closes).histogram,
            lambda: 120,
        ),
        RuleFunction(
            "upper_band", ("period",), "Upper Bollinger band, two deviations",
            lambda s, n: indicators.bollinger(s.closes, n).upper, lambda n: n,
        ),
        RuleFunction(
            "lower_band", ("period",), "Lower Bollinger band, two deviations",
            lambda s, n: indicators.bollinger(s.closes, n).lower, lambda n: n,
        ),
        RuleFunction(
            "crosses_above", ("series", "series"), "The first value moves above the second on this bar",
            lambda s, a, b: arrays.crosses_above(a, b), lambda: 2, True,
        ),
        RuleFunction(
            "crosses_below", ("series", "series"), "The first value moves below the second on this bar",
            lambda s, a, b: arrays.crosses_below(a, b), lambda: 2, True,
        ),
    )
}  # fmt: skip

_COMPARE: dict[type[ast.cmpop], Callable[[Any, Any], Any]] = {
    ast.Gt: np.greater,
    ast.GtE: np.greater_equal,
    ast.Lt: np.less,
    ast.LtE: np.less_equal,
}
_ARITHMETIC: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: np.add,
    ast.Sub: np.subtract,
    ast.Mult: np.multiply,
    ast.Div: np.divide,
}


def language_reference() -> list[dict[str, Any]]:
    """What a rule may contain, for the interface to show."""
    fields = [{"name": name, "arguments": [], "description": f"The bar's {name}"} for name in _FIELDS]
    functions = [
        {"name": f.name, "arguments": list(f.arguments), "description": f.description} for f in _FUNCTIONS.values()
    ]
    return fields + functions


@dataclass(frozen=True)
class Rule:
    text: str
    tree: ast.expr
    history: int
    needs_volume: bool

    def evaluate(self, series: CandleSeries) -> np.ndarray:
        """True or false for every bar. A bar without enough history is false."""
        if self.needs_volume and not series.has_volume:
            raise InvalidRequestError(f"This rule uses volume, and {series.symbol} has none.")
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            result = np.asarray(_evaluate(self.tree, series), dtype=bool)
        result = np.broadcast_to(result, (len(series),)).copy()
        result[: min(self.history, len(series))] = False
        return result


def compile_rule(text: str) -> Rule:
    """Check a rule and prepare it. Anything outside the language is refused with a reason."""
    cleaned = " ".join(text.split())
    if not cleaned:
        raise InvalidRequestError("The rule is empty.")
    if len(cleaned) > MAX_LENGTH:
        raise InvalidRequestError(f"A rule can have at most {MAX_LENGTH} characters.")
    try:
        parsed = ast.parse(cleaned, mode="eval")
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise InvalidRequestError("The rule could not be read. Check brackets, commas, and spelling.") from None
    if sum(1 for _ in ast.walk(parsed)) > MAX_NODES:
        raise InvalidRequestError("The rule is too complicated. Split it into two strategies.")
    kind, history = _check(parsed.body)
    if kind != "condition":
        raise InvalidRequestError("The rule must be a comparison, such as close > sma(close, 50).")
    names = {node.id for node in ast.walk(parsed) if isinstance(node, ast.Name)}
    return Rule(cleaned, parsed.body, history, "volume" in names)


def _check(node: ast.expr) -> tuple[str, int]:
    """The kind of value a part of the rule gives, ``series`` or ``condition``, and the history it needs."""
    if isinstance(node, ast.BoolOp):
        parts = [_check(value) for value in node.values]
        if any(kind != "condition" for kind, _ in parts):
            raise InvalidRequestError("Both sides of 'and' and 'or' must be comparisons.")
        return "condition", max(history for _, history in parts)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        kind, history = _check(node.operand)
        if kind != "condition":
            raise InvalidRequestError("'not' must be followed by a comparison.")
        return "condition", history
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return _series(node.operand)
    if isinstance(node, ast.BinOp):
        if type(node.op) not in _ARITHMETIC:
            raise InvalidRequestError("Only +, -, *, and / can be used for arithmetic.")
        return "series", max(_series(node.left)[1], _series(node.right)[1])
    if isinstance(node, ast.Compare):
        if any(type(op) not in _COMPARE for op in node.ops):
            raise InvalidRequestError("Compare with >, >=, <, or <=.")
        return "condition", max(_series(part)[1] for part in [node.left, *node.comparators])
    if isinstance(node, ast.Constant):
        value = node.value
        # NaN fails the comparison, and infinity and very long integers are above the limit.
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) <= 1e15:
            raise InvalidRequestError("Only ordinary numbers can be written in a rule.")
        return "series", 0
    if isinstance(node, ast.Name):
        if node.id not in _FIELDS:
            raise InvalidRequestError(f"'{node.id[:40]}' is not known. Use open, high, low, close, or volume.")
        return "series", 1
    if isinstance(node, ast.Call):
        return _check_call(node)
    raise InvalidRequestError(f"A rule cannot contain {type(node).__name__}.")


def _series(node: ast.expr) -> tuple[str, int]:
    kind, history = _check(node)
    if kind != "series":
        raise InvalidRequestError("A comparison cannot be used as a number.")
    return kind, history


def _check_call(node: ast.Call) -> tuple[str, int]:
    if not isinstance(node.func, ast.Name) or node.func.id not in _FUNCTIONS:
        name = node.func.id if isinstance(node.func, ast.Name) else "that"
        raise InvalidRequestError(f"'{name[:40]}' is not a known function.")
    spec = _FUNCTIONS[node.func.id]
    if node.keywords or len(node.args) != len(spec.arguments):
        raise InvalidRequestError(f"{spec.name} takes {len(spec.arguments)} values: {', '.join(spec.arguments)}.")
    periods, inner = [], 0
    for argument, kind in zip(node.args, spec.arguments, strict=True):
        if kind == "period":
            periods.append(_period(argument, spec.name))
        else:
            inner = max(inner, _series(argument)[1])
    return ("condition" if spec.returns_condition else "series"), inner + spec.history(*periods)


def _period(node: ast.expr, name: str) -> int:
    value = node.value if isinstance(node, ast.Constant) else None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_PERIOD:
        raise InvalidRequestError(f"The period in {name} must be a whole number from 1 to {MAX_PERIOD}.")
    if value == 1 and name in ("stdev", "zscore", "upper_band", "lower_band", "rsi", "adx"):
        raise InvalidRequestError(f"{name} needs a period of at least 2.")
    return value


def _evaluate(node: ast.expr, series: CandleSeries) -> Any:
    if isinstance(node, ast.BoolOp):
        combine = np.logical_and if isinstance(node.op, ast.And) else np.logical_or
        result = _evaluate(node.values[0], series)
        for value in node.values[1:]:
            result = combine(result, _evaluate(value, series))
        return result
    if isinstance(node, ast.UnaryOp):
        value = _evaluate(node.operand, series)
        return np.logical_not(value) if isinstance(node.op, ast.Not) else np.negative(value)
    if isinstance(node, ast.BinOp):
        return _ARITHMETIC[type(node.op)](_evaluate(node.left, series), _evaluate(node.right, series))
    if isinstance(node, ast.Compare):
        left, result = _evaluate(node.left, series), np.bool_(True)
        for op, right_node in zip(node.ops, node.comparators, strict=True):
            right = _evaluate(right_node, series)
            result = np.logical_and(result, _COMPARE[type(op)](left, right))
            left = right
        return result
    if isinstance(node, ast.Constant):
        return float(node.value)  # type: ignore[arg-type]
    if isinstance(node, ast.Name):
        return getattr(series, node.id + "s")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        spec = _FUNCTIONS[node.func.id]
        values: list[Any] = []
        for argument, kind in zip(node.args, spec.arguments, strict=True):
            if kind == "period" and isinstance(argument, ast.Constant):
                values.append(argument.value)
            else:
                values.append(np.broadcast_to(np.asarray(_evaluate(argument, series), dtype=float), (len(series),)))
        return spec.call(series, *values)
    raise InvalidRequestError("The rule could not be evaluated.")
