"""Interpret the supported Python syntax for user-defined CSV criteria."""

import ast
from bisect import bisect_left
from dataclasses import dataclass
from heapq import nsmallest
from io import StringIO
from itertools import islice, repeat
import operator
import re
from string import Formatter
import tokenize
from typing import Callable

import numpy as np
import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype, is_string_dtype
from pandas.api.typing import DataFrameGroupBy, SeriesGroupBy

CODE_LIMIT = 4096
TOKEN_LIMIT = 384
MESSAGE_LIMIT = 1000
MESSAGE_VALUE_LIMIT = 20
MESSAGE_TEXT_LIMIT = 2000
DEBUG_TEXT_LIMIT = 4000
BOOLEAN_TYPES = (bool, np.bool_)
NUMERIC_TYPES = (int, float, np.integer, np.floating)
LITERAL_TYPES = (str, int, float, bool, type(None))
RESULT_COLLECTION_TYPES = (list, np.ndarray, pd.api.extensions.ExtensionArray, pd.Index)
VALUE_COLLECTION_TYPES = (tuple, *RESULT_COLLECTION_TYPES)
ARITHMETIC = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
MASK_OPERATORS = {ast.BitAnd: operator.and_, ast.BitOr: operator.or_, ast.BitXor: operator.xor}
SET_OPERATORS = {ast.Sub: operator.sub, **MASK_OPERATORS}
COMPARISONS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
               ast.Gt: operator.gt, ast.GtE: operator.ge}
MEMBERSHIP_OPERATORS = {ast.In, ast.NotIn}
REDUCTIONS = {"all", "any", "sum", "mean", "median", "min", "max", "std", "count", "nunique"}
GROUP_REDUCTIONS = REDUCTIONS | {"size"}
SET_METHODS = {
    "difference": operator.sub, "union": operator.or_, "intersection": operator.and_,
    "symmetric_difference": operator.xor, "issubset": operator.le, "issuperset": operator.ge,
}
SET_PREDICATES = {"issubset", "issuperset"}
SERIES_METHODS = {
    **{name: (0, 0) for name in REDUCTIONS | {"abs", "notna", "isna", "dropna", "tolist"}},
    "diff": (0, 1), "shift": (0, 1), "round": (0, 1), "between": (2, 2), "isin": (1, 1), "unique": (0, 0),
}
STRING_METHODS = {
    "strip": (0, 0), "casefold": (0, 0), "lower": (0, 0), "upper": (0, 0),
    "contains": (1, 1), "startswith": (1, 1), "endswith": (1, 1),
}
RESERVED = {"df", "pd", "len", "abs"}


class ExpressionError(ValueError):
    def __init__(self, message, *, location=None):
        self.located = location is not None
        super().__init__(f"{location} · {message}" if self.located else message)


def grouped_kind(value):
    return value.attrs.get("criterion_groups") if isinstance(value, pd.Series) else None


def grouped_result(series, kind="values"):
    series.attrs["criterion_groups"] = kind
    return series


def group_index(value):
    if not grouped_kind(value):
        raise ExpressionError(".index needs a grouped result.")
    return value.index


def group_lookup(series, key, *, default=...):
    if not grouped_kind(series):
        raise ExpressionError("Use .loc or .get() on a grouped result, such as df.groupby('State').size().")
    labels = key if isinstance(key, tuple) else (key,)
    if any(not pd.api.types.is_scalar(label) for label in labels):
        raise ExpressionError("Use a single group label or a tuple of labels.")
    # Let pandas distinguish missing keys, partial matches, and empty tuples.
    if default is not ...:
        return series.get(key, default)
    try:
        return series.loc[key]
    except KeyError:
        raise ExpressionError(f"Group key {str(key)[:160]!r} was not found.") from None
    except pd.errors.IndexingError as error:
        raise ExpressionError(str(error)[:220]) from None


def group_call(groups, method):
    if isinstance(groups, DataFrameGroupBy) and method != "size":
        raise ExpressionError(f'Select a column before .{method}(), such as groups["Temperature"].{method}().')
    return grouped_result(getattr(groups, method)())


def group_sets(groups, check_budget):
    if not isinstance(groups, SeriesGroupBy):
        raise ExpressionError('.agg(set) needs a grouped column, such as groups["State"].agg(set).')
    groups_read = 0

    def collect(series):
        nonlocal groups_read
        if groups_read % 128 == 0:
            check_budget()
        groups_read += 1
        return make_set(series.unique(), check_budget)

    return grouped_result(groups.agg(collect), "sets")


def set_scalar(value):
    if isinstance(value, np.generic):
        value = value.item()
    if type(value) not in LITERAL_TYPES:
        if value is pd.NA:
            return None
        raise ExpressionError("Set items must be text, numbers, booleans, or missing values.")
    # NaN values can compare unequal even when they come from the same CSV column.
    return None if pd.isna(value) else value


def make_set(values, check_budget):
    if isinstance(values, frozenset):
        return values
    if isinstance(values, pd.Series) and grouped_kind(values) != "sets":
        values = values.unique()
    if not isinstance(values, VALUE_COLLECTION_TYPES):
        raise ExpressionError("set() needs a list, tuple, Series, Index, or .unique() result.")

    def items():
        for index, value in enumerate(values):
            if index and index % 4096 == 0:
                check_budget()
            yield set_scalar(value)

    return frozenset(items())


def is_set_value(value):
    return isinstance(value, frozenset) or grouped_kind(value) == "sets"


def set_operation(function, left, right, check_budget, *, predicate=False):
    if not is_set_value(left) or not is_set_value(right):
        raise ExpressionError("Set operations need two sets or grouped sets.")
    if isinstance(left, frozenset) and isinstance(right, frozenset):
        return function(left, right)

    if isinstance(left, pd.Series) and isinstance(right, pd.Series) and not left.index.equals(right.index):
        raise ExpressionError("Grouped sets must have the same group keys in the same order.")
    groups = left if isinstance(left, pd.Series) else right

    def results():
        left_values = iter(left) if isinstance(left, pd.Series) else repeat(left)
        right_values = iter(right) if isinstance(right, pd.Series) else repeat(right)
        unchecked_items = 0
        for position, (a, b) in enumerate(zip(left_values, right_values)):
            unchecked_items += len(a) + len(b)
            # Check large allocations individually even when there are few groups.
            if position % 128 == 0 or unchecked_items >= 4096:
                check_budget()
                unchecked_items = 0
            yield function(a, b)

    values = np.fromiter(results(), dtype=bool if predicate else object, count=len(groups))
    return grouped_result(pd.Series(values, index=groups.index), "values" if predicate else "sets")


def set_method(method, left, args, check_budget):
    if isinstance(left, pd.Index) and method == "difference":
        if len(args) != 1:
            raise ExpressionError("Index.difference() takes one argument.")
        return index_difference(left, args[0])
    if not is_set_value(left):
        raise ExpressionError(f".{method}() needs a set or grouped sets.")
    for right in args:
        if not is_set_value(right):
            right = make_set(right, check_budget)
        left = set_operation(SET_METHODS[method], left, right, check_budget, predicate=method in SET_PREDICATES)
    return left


def boolean(value):
    if not isinstance(value, BOOLEAN_TYPES):
        raise ExpressionError("Expected one True or False value. Reduce a Series with .all() or .any().")
    return bool(value)


def numeric(value):
    if isinstance(value, pd.Series):
        return is_numeric_dtype(value.dtype) and not is_bool_dtype(value.dtype)
    return isinstance(value, NUMERIC_TYPES) and not isinstance(value, BOOLEAN_TYPES)


def bounded_number(value):
    if type(value) is int and value.bit_length() > 63:
        raise ExpressionError("Integer is outside the supported 63-bit magnitude.")
    return value


def arithmetic(op, left, right):
    if not numeric(left) or not numeric(right):
        raise ExpressionError("Arithmetic needs numeric inputs. Use pd.to_numeric(...) to convert text.")
    return bounded_number(op(left, right))


def is_mask(value):
    return isinstance(value, pd.Series) and is_bool_dtype(value.dtype)


def mask_operator(op, left, right):
    if not all(is_mask(value) or isinstance(value, BOOLEAN_TYPES) for value in (left, right)):
        raise ExpressionError("Use boolean values or masks with &, | and ^.")
    return op(left, right)


def binary(op, left, right, check_budget):
    if op in SET_OPERATORS and (is_set_value(left) or is_set_value(right)):
        return set_operation(SET_OPERATORS[op], left, right, check_budget)
    if op in ARITHMETIC:
        return arithmetic(ARITHMETIC[op], left, right)
    return mask_operator(MASK_OPERATORS[op], left, right)


def signed(op, value):
    if not numeric(value):
        raise ExpressionError("A numeric input is required.")
    return bounded_number(op(value))


def invert(value):
    if is_mask(value):
        return ~value
    return not boolean(value)


def index_value(value):
    if isinstance(value, (int, np.integer)) and not isinstance(value, BOOLEAN_TYPES):
        return int(value)
    raise ExpressionError("A row position must be an integer.")


@dataclass(frozen=True, eq=False)
class FilteredFrame:
    """Keep only the selected labels until a calculation needs column data."""

    source: pd.DataFrame
    index: pd.Index

    def __len__(self):
        return len(self.index)

    def __getitem__(self, column):
        return self.source[column].loc[self.index]

    def preview(self):
        unit = "row" if len(self) == 1 else "rows"
        lines = [f"DataFrame · {len(self):,} {unit}"]
        if len(self):
            sample = self.source.loc[self.index[:MESSAGE_VALUE_LIMIT]]
            # Slicing alone references no CSV columns. Show the original data row positions.
            if not len(sample.columns):
                sample = pd.DataFrame({"CSV data row": sample.index + 1})
            lines.append(" | ".join(map(str, sample.columns)))
            for row in sample.itertuples(index=False, name=None):
                lines.append(" | ".join(value_label(item, quote=False) for item in row))
            if len(self) > len(sample):
                lines.append(f"… (+{len(self) - len(sample):,} more rows)")
        return "\n".join(lines)


def filter_frame(frame, mask, check_budget):
    source = frame.source if isinstance(frame, FilteredFrame) else frame
    if isinstance(mask, slice):
        if mask.step == 0:
            raise ExpressionError("A slice step cannot be zero.")
        return FilteredFrame(source, frame.index[mask])
    if not is_mask(mask):
        raise ExpressionError("Use a boolean Series to filter DataFrame rows.")
    # A mask from the original CSV can also select rows in a smaller result.
    index = frame.index
    check_budget(len(index) * 9)
    if not mask.index.equals(index):
        if not mask.index.is_unique or not index.isin(mask.index).all():
            raise ExpressionError("The boolean mask must cover every row label in the DataFrame.")
        mask = mask.reindex(index)
    labels = index[mask.to_numpy(dtype=bool, na_value=False)]
    return FilteredFrame(source, labels)


def select_rows(values, rows, positional, check_budget):
    if not positional and isinstance(values, list):
        if isinstance(rows, slice):
            if rows.step == 0:
                raise ExpressionError("A slice step cannot be zero.")
            check_budget(len(range(*rows.indices(len(values)))) * 8)
            return values[rows]
        position = index_value(rows)
        if not -len(values) <= position < len(values):
            raise ExpressionError(f"List index {position} is out of range for {len(values):,} values.")
        return values[position]
    if not positional and isinstance(values, VALUE_COLLECTION_TYPES):
        return values[index_value(rows)]
    if not isinstance(values, pd.Series):
        raise ExpressionError("Select rows from a column or Series.")
    if positional:
        if isinstance(rows, slice) and rows.step == 0:
            raise ExpressionError("A slice step cannot be zero.")
        return values.iloc[rows if isinstance(rows, slice) else index_value(rows)]
    if not is_mask(rows):
        raise ExpressionError("Use a boolean Series to filter rows, or .iloc[...] for positions.")
    return values.loc[rows]


def compare(op, left, right, check_budget):
    if op in MEMBERSHIP_OPERATORS:
        if isinstance(right, frozenset):
            present = set_scalar(left) in right
            return present if op is ast.In else not present
        group_key = isinstance(right, pd.MultiIndex) and isinstance(left, tuple)
        if not (left is None or np.isscalar(left) or group_key) or not isinstance(right, VALUE_COLLECTION_TYPES):
            raise ExpressionError("Check whether a scalar is in a list, tuple, Index, or .unique() result.")
        present = left in right
        return present if op is ast.In else not present
    if is_set_value(left) or is_set_value(right):
        if (op in {ast.Eq, ast.NotEq} and not isinstance(left, pd.Series) and not isinstance(right, pd.Series)
                and not (is_set_value(left) and is_set_value(right))):
            return op is ast.NotEq
        return set_operation(COMPARISONS[op], left, right, check_budget, predicate=True)
    if op in {ast.Eq, ast.NotEq} and isinstance(left, tuple) and isinstance(right, tuple):
        return COMPARISONS[op](left, right)
    if isinstance(left, VALUE_COLLECTION_TYPES) or isinstance(right, VALUE_COLLECTION_TYPES):
        raise ExpressionError("Use a membership check, len(), or .isin(...) with a collection of values.")
    return COMPARISONS[op](left, right)


def check_comparisons(operations, expressions, context):
    left = expressions[0](context)
    for index, (op, expression) in enumerate(zip(operations, expressions[1:], strict=True)):
        right = expression(context)
        result = compare(op, left, right, context.check_budget)
        if index == len(operations) - 1 or not boolean(result):
            return result
        left = right


def check_booleans(is_and, expressions, context):
    for expression in expressions:
        value = boolean(expression(context))
        if value != is_and:
            return value
    return is_and


def series_call(series, method, args):
    if isinstance(series, (DataFrameGroupBy, SeriesGroupBy)) and method in GROUP_REDUCTIONS:
        return group_call(series, method)
    if method == "size":
        raise ExpressionError(".size() needs a GroupBy result. Use len(series) to count rows in a Series.")
    if not isinstance(series, pd.Series):
        raise ExpressionError(f".{method}() needs a Series.")
    if method in {"mean", "median", "std", "abs", "diff", "round"} and not numeric(series):
        raise ExpressionError(f".{method}() needs a numeric Series.")
    if method in {"sum", "all", "any"} and not (is_mask(series) or method == "sum" and numeric(series)):
        raise ExpressionError(f".{method}() needs {'numeric or boolean' if method == 'sum' else 'boolean'} values.")
    if method in {"diff", "shift", "round"} and args:
        value = index_value(args[0])
        if method == "round" and not -15 <= value <= 15:
            raise ExpressionError(".round() supports decimal places from −15 through 15.")
        if method in {"diff", "shift"} and abs(value) > 2**31 - 1:
            raise ExpressionError("The row offset is too large.")
        args = [value]
    if method == "isin" and not isinstance(args[0], VALUE_COLLECTION_TYPES + (frozenset,)):
        raise ExpressionError(".isin() needs a list, tuple, set, Index, or .unique() result.")
    if method == "between" and any(not np.isscalar(value) for value in args):
        raise ExpressionError(".between() needs two scalar endpoints.")
    return getattr(series, method)(*args)


def string_call(series, method, args):
    if not isinstance(series, pd.Series) or not is_string_dtype(series.dtype):
        raise ExpressionError(f".str.{method}() needs a text Series.")
    if args and (not isinstance(args[0], str) or len(args[0]) > 256):
        raise ExpressionError("Enter search text with at most 256 characters.")
    if method == "contains":
        return series.str.contains(args[0], regex=False, na=False)
    if method in {"startswith", "endswith"}:
        return getattr(series.str, method)(args[0], na=False)
    return getattr(series.str, method)()


def make_index(values):
    if not isinstance(values, VALUE_COLLECTION_TYPES):
        raise ExpressionError("pd.Index() needs a list, tuple, Index, or .unique() result.")
    return pd.Index(values)


def index_difference(values, other):
    if not isinstance(values, pd.Index):
        raise ExpressionError(".difference() needs a pandas Index. Use pd.Index(...) first.")
    if not isinstance(other, VALUE_COLLECTION_TYPES):
        raise ExpressionError(".difference() needs a list, tuple, Index, or .unique() result.")
    return values.difference(other, sort=False)


def to_numeric(value, errors):
    if not isinstance(value, (pd.Series, str, *NUMERIC_TYPES)):
        raise ExpressionError("pd.to_numeric() needs a Series or a scalar.")
    return pd.to_numeric(value, errors=errors)


def parse_code(source, mode, label):
    if len(source) > CODE_LIMIT:
        raise ExpressionError(f"{label} supports up to {CODE_LIMIT:,} characters.")
    try:
        # Bound parser work before constructing an AST. No Python bytecode is generated.
        for count, _ in enumerate(tokenize.generate_tokens(StringIO(source).readline), 1):
            if count > TOKEN_LIMIT:
                raise ExpressionError(f"{label} has too many tokens. Simplify the code.")
        return ast.parse(source, mode=mode)
    except SyntaxError as error:
        raise ExpressionError(f"{label}, line {error.lineno or 1} · {error.msg}.") from None
    except tokenize.TokenError as error:
        message, (line, _) = error.args
        raise ExpressionError(f"{label}, line {line} · {message}.") from None
    except RecursionError:
        raise ExpressionError(f"{label} is nested too deeply.") from None


def debug_print(statement):
    match statement:
        case ast.Expr(value=ast.Call(func=ast.Name(id="print")) as call):
            return call
        case _:
            return None


def print_edits(statements, *, nested=False):
    # Branches and loop bodies containing only prints still need a statement after saving.
    needs_pass = nested and all(debug_print(statement) is not None for statement in statements)
    for statement in statements:
        if debug_print(statement) is not None:
            yield statement, "pass" if needs_pass else ""
            needs_pass = False
        elif isinstance(statement, (ast.If, ast.For)):
            yield from print_edits(statement.body, nested=True)
            yield from print_edits(statement.orelse, nested=True)


def strip_debug_prints(source):
    """Remove debug statements while preserving indentation, comments and other code."""
    prints = list(print_edits(parse_code(source, "exec", "Preparation code").body))
    if not prints:
        return source

    source_lines = StringIO(source, newline="").readlines()
    offsets = [0]
    for line in source_lines:
        offsets.append(offsets[-1] + len(line))

    def ast_offset(line, byte_column):
        # AST columns use UTF-8 byte positions. Token and source offsets count characters.
        prefix = source_lines[line - 1].encode()[:byte_column].decode()
        return offsets[line - 1] + len(prefix)

    tokens = [token for token in tokenize.generate_tokens(StringIO(source, newline=None).readline)
              if token.type != tokenize.ENDMARKER]
    positions = [offsets[token.start[0] - 1] + token.start[1] for token in tokens]
    for statement, replacement in reversed(prints):
        start = ast_offset(statement.lineno, statement.col_offset)
        end = ast_offset(statement.end_lineno, statement.end_col_offset)
        following = bisect_left(positions, end)
        if following < len(tokens) and tokens[following].string == ";":
            end = positions[following + 1]
        source = source[:start] + replacement + source[end:]
    return source


def value_label(value, quote=True):
    if isinstance(value, tuple):
        return "(" + ", ".join(value_label(item) for item in value) + ")"
    if pd.isna(value):
        return "<missing>"
    if isinstance(value, str):
        value = value if len(value) <= 40 else value[:39] + "…"
        return repr(value) if quote or not value.isprintable() else value
    return str(value)


def format_preview(labels, count, start="[", end="]", *, budget=750):
    """Bound the display without materializing the entire collection."""
    preview = []
    for label in labels:
        budget -= len(label) + 2
        if budget < 0:
            break
        preview.append(label)
    if omitted := count - len(preview):
        preview.append(f"… (+{omitted:,} more)")
    return start + ", ".join(preview) + end


def format_value_collection(values):
    labels = (value_label(values[index]) for index in range(min(len(values), MESSAGE_VALUE_LIMIT)))
    return format_preview(labels, len(values))


def format_set(values, check_budget, *, budget=750):
    if not values:
        return "set()"

    def items():
        for index, value in enumerate(values):
            if index and index % 4096 == 0:
                check_budget()
            yield value

    # Select a deterministic preview with bounded extra memory even for large sets.
    sample = nsmallest(MESSAGE_VALUE_LIMIT, items(), key=lambda value: (type(value).__name__, value))
    return format_preview(map(value_label, sample), len(values), "{", "}", budget=budget)


def format_grouped(series, check_budget):
    sets = grouped_kind(series) == "sets"
    labels = []
    remaining = 750
    count = 0
    for index, (key, value) in enumerate(series.items()):
        if index % 128 == 0:
            check_budget()
        if sets and not value:
            continue
        count += 1
        if len(labels) >= MESSAGE_VALUE_LIMIT or remaining <= 0:
            if not sets:
                count = len(series)
                break
            continue
        # Keep an oversized set from consuming the entire preview for other groups.
        label = format_set(value, check_budget, budget=280) if sets else value_label(value)
        entry = f"{value_label(key, quote=False)} = {label}"
        remaining -= len(entry) + 2
        if remaining >= 0:
            labels.append(entry)
        elif not sets:
            count = len(series)
            break
    if omitted := count - len(labels):
        labels.append(f"… (+{omitted:,} more)")
    return ", ".join(labels) if labels else "[]"


def debug_item(value):
    if isinstance(value, frozenset):
        # Sampling keeps debug work bounded even when the full set is large.
        sample = sorted(map(value_label, islice(value, MESSAGE_VALUE_LIMIT)))
        return format_preview(sample, len(value), "{", "}", budget=280) if value else "set()"
    return value_label(value)


def debug_value(value, *, annotated=True):
    kind = type(value).__name__
    if isinstance(value, FilteredFrame):
        return value.preview()
    if isinstance(value, (DataFrameGroupBy, SeriesGroupBy)):
        return f"{kind} · Use a grouped reduction or .size() to view results."
    if isinstance(value, str) and not annotated:
        label = value if len(value) <= 160 else value[:159] + "…"
        return label if not label or label.isprintable() else repr(label)
    if isinstance(value, pd.Series):
        groups = grouped_kind(value)
        labels = (
            f"{value_label(key, quote=False)} = {debug_item(item)}"
            for key, item in islice(value.items(), MESSAGE_VALUE_LIMIT)
        )
        preview = format_preview(labels, len(value))
        unit = "group" if groups else "row"
        return f"{preview} ({kind} · {len(value):,} {unit}{'s' if len(value) != 1 else ''})"
    if isinstance(value, frozenset):
        return f"{debug_item(value)} (set · {len(value):,} values)"
    if isinstance(value, VALUE_COLLECTION_TYPES):
        labels = (debug_item(value[index]) for index in range(min(len(value), MESSAGE_VALUE_LIMIT)))
        preview = format_preview(labels, len(value))
        return f"{preview} ({kind} · {len(value):,} values)"
    label = value_label(value, quote=annotated)
    return f"{label} ({kind})" if annotated else label


def debug_field(value, spec):
    if not spec:
        return debug_value(value, annotated=False)
    if not isinstance(value, NUMERIC_TYPES) or isinstance(value, BOOLEAN_TYPES):
        raise ExpressionError("Numeric formatting requires a single number.")
    return format(value, spec)


@dataclass
class Evaluation:
    frame: pd.DataFrame
    names: dict
    check_budget: Callable[..., None]
    debug_length: int = 0

    def lookup(self, name, location):
        if name not in self.names:
            raise ExpressionError(f"{name!r} was not assigned on this execution path.", location=location)
        return self.names[name]

    def require_columns(self, names):
        missing = [name for name in names if name not in self.frame.columns]
        if missing:
            raise ExpressionError("Missing columns · " + ", ".join(missing))


@dataclass(frozen=True)
class PreparationPreview:
    output: str = ""
    error: str | None = None


@dataclass(frozen=True)
class Preparation:
    steps: tuple[Callable, ...]
    has_prints: bool

    def execute(self, context, debug_lines):
        for step in self.steps:
            step(context, debug_lines)


def format_debug_output(lines):
    output = "\n".join(lines)
    if len(output) > DEBUG_TEXT_LIMIT:
        output = output[:DEBUG_TEXT_LIMIT] + "\n… (debug output truncated)"
    return output


def preview_preparation(preparation, frame, check_budget):
    context = Evaluation(frame, {}, check_budget)
    lines = []
    error = None
    try:
        preparation.execute(context, lines)
    except ExpressionError as failure:
        error = str(failure)
    if not preparation.has_prints:
        lines = [f"{name} = {debug_value(value)}" for name, value in context.names.items()]
    return PreparationPreview(format_debug_output(lines), error)


@dataclass(frozen=True)
class Program:
    columns: tuple[str, ...]
    required_columns: frozenset[str]
    preparation: Preparation
    assertion: Callable
    message: tuple

    def evaluate(self, frame, check_budget, *, debug_lines=None):
        context = Evaluation(frame, {}, check_budget)
        self.preparation.execute(context, debug_lines)
        if self.assertion(context):
            return True, "The boolean expression returned True."
        parts = []
        for text, field in self.message:
            parts.append(text)
            if field is not None:
                value = context.lookup(field, "Failure message")
                if grouped_kind(value):
                    parts.append(format_grouped(value, check_budget))
                elif isinstance(value, frozenset):
                    parts.append(format_set(value, check_budget))
                elif isinstance(value, RESULT_COLLECTION_TYPES):
                    parts.append(format_value_collection(value))
                elif value is None or value is pd.NA or np.isscalar(value):
                    parts.append(str(value)[:160])
                else:
                    raise ExpressionError(
                        f"Failure message · {{{field}}} must refer to a scalar value, set, grouped result, "
                        "Index, or .unique() result."
                    )
        message = "".join(parts)
        return False, message if len(message) <= MESSAGE_TEXT_LIMIT else message[:MESSAGE_TEXT_LIMIT - 1] + "…"


class Interpreter:
    """Translate explicitly supported AST nodes into app-owned operations."""

    def __init__(self):
        self.columns = {}
        self.required_columns = set()
        self.in_branch = False
        self.has_prints = False
        self.names = set()
        self.frames = set()
        self.frame_groups = set()
        self.label = "Preparation code"

    def error(self, node, message):
        return ExpressionError(f"{self.label}, line {node.lineno} · {message}")

    def action(self, node, run):
        location = f"{self.label}, line {node.lineno}"

        def execute(context):
            try:
                context.check_budget()
                result = run(context)
                context.check_budget()
                return result
            except ExpressionError as error:
                if error.located:
                    raise
                raise ExpressionError(str(error), location=location) from None
            except (ArithmeticError, IndexError, KeyError, TypeError, ValueError, pd.errors.IndexingError) as error:
                # Bound diagnostic strings and keep implementation tracebacks out of results.
                raise ExpressionError(str(error)[:220], location=location) from None

        return execute

    def read_column(self, node):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            raise self.error(node, 'Use a quoted CSV column name, such as df["Power_1"].')
        self.columns[node.value] = None
        if not self.in_branch:
            self.required_columns.add(node.value)
        return node.value

    def column_action(self, node, names, run):
        # Conditional columns may be absent from the current file. Check them only on access.
        def read(context):
            context.require_columns(names)
            return run(context)

        return self.action(node, read if self.in_branch else run)

    def is_source(self, node):
        # Older suites can shadow df_full with a local variable.
        return isinstance(node, ast.Name) and (node.id == "df" or (node.id == "df_full" and node.id not in self.names))

    def is_frame(self, node):
        match node:
            case ast.Name(id=name):
                return self.is_source(node) or name in self.frames
            case ast.Subscript(value=ast.Attribute(value=frame, attr="iloc"), slice=ast.Slice()):
                return self.is_frame(frame)
            case ast.Subscript(value=target, slice=key):
                return self.is_frame(target) and not isinstance(key, ast.Constant)
            case ast.IfExp(body=body, orelse=other):
                return self.is_frame(body) or self.is_frame(other)
            case _:
                return False

    def frame_reader(self, node):
        if self.is_source(node):
            return lambda ctx: ctx.frame
        read = self.expression(node)

        def resolve(ctx):
            result = read(ctx)
            if not isinstance(result, FilteredFrame):
                raise ExpressionError("Expected a filtered DataFrame.")
            return result

        return resolve

    def is_frame_group(self, node):
        match node:
            case ast.Name(id=name):
                return name in self.frame_groups
            case ast.Call(func=ast.Attribute(value=frame, attr="groupby")) if self.is_frame(frame):
                return True
            case ast.IfExp(body=body, orelse=other):
                return self.is_frame_group(body) or self.is_frame_group(other)
            case _:
                return False

    def groupby(self, node):
        if len(node.args) != 1:
            raise self.error(node, 'Use df.groupby("Column") or df.groupby(["First", "Second"]).')
        by = node.args[0]
        if isinstance(by, (ast.List, ast.Tuple)):
            keys = [self.read_column(column) for column in by.elts]
            if not keys or len(set(keys)) != len(keys):
                raise self.error(node, "Provide one or more distinct grouping columns.")
        else:
            keys = self.read_column(by)
        options = {}
        for keyword in node.keywords:
            if (keyword.arg not in {"sort", "dropna"} or keyword.arg in options
                    or not isinstance(keyword.value, ast.Constant) or type(keyword.value.value) is not bool):
                raise self.error(node, "Use only sort=True or False and dropna=True or False with df.groupby().")
            options[keyword.arg] = keyword.value.value
        names = (keys,) if isinstance(keys, str) else keys
        read = self.frame_reader(node.func.value)

        def group(ctx):
            frame = read(ctx)
            if isinstance(frame, FilteredFrame):
                # GroupBy needs a pandas frame only when the grouping executes.
                ctx.check_budget(len(frame) * 8 * (len(frame.source.columns) + 1))
                frame = frame.source.loc[frame.index]
            return frame.groupby(keys, **options)

        return self.column_action(node, names, group)

    def condition(self, node):
        test = self.expression(node)
        return self.action(node, lambda ctx: boolean(test(ctx)))

    def expression(self, node):
        match node:
            case ast.Constant(value=value) if type(value) in LITERAL_TYPES:
                if type(value) is int:
                    try:
                        bounded_number(value)
                    except ExpressionError as error:
                        raise self.error(node, str(error)) from None
                return lambda _: value
            case ast.Name(id=name) if name in self.names:
                location = f"{self.label}, line {node.lineno}"
                return lambda ctx: ctx.lookup(name, location)
            case ast.Name(id=name):
                raise self.error(node, f"Unknown name {name!r}. Assign it in preparation code first.")
            case ast.IfExp(test=test, body=body, orelse=other):
                condition = self.condition(test)
                outer = self.in_branch
                self.in_branch = True
                when_true = self.expression(body)
                when_false = self.expression(other)
                self.in_branch = outer
                return lambda ctx: when_true(ctx) if condition(ctx) else when_false(ctx)
            case ast.List(elts=items) | ast.Tuple(elts=items):
                if any(not isinstance(item, ast.Constant) and not (
                        isinstance(item, ast.UnaryOp) and isinstance(item.op, (ast.UAdd, ast.USub))
                        and isinstance(item.operand, ast.Constant) and type(item.operand.value) in (int, float)
                ) for item in items):
                    raise self.error(node, "Lists and tuples may only contain literal values.")
                values = [self.expression(item) for item in items]
                return lambda ctx: tuple(value(ctx) for value in values)
            case ast.Set(elts=items):
                values = [self.expression(item) for item in items]
                return self.action(node, lambda ctx: make_set(tuple(value(ctx) for value in values), ctx.check_budget))
            case ast.Subscript(value=ast.Subscript(value=ast.Attribute(value=frame, attr="iloc"),
                                                   slice=position), slice=column) if (
                    self.is_frame(frame) and not isinstance(position, ast.Slice)
            ):
                read = self.frame_reader(frame)
                row = self.expression(position)
                name = self.read_column(column)

                def cell(ctx):
                    # Resolve the original CSV label without constructing a mixed-type row.
                    index = read(ctx).index
                    offset = index_value(row(ctx))
                    if not -len(index) <= offset < len(index):
                        raise ExpressionError(f"Row position {offset} is out of range for {len(index):,} rows.")
                    return ctx.frame.at[index[offset], name]

                return self.column_action(node, (name,), cell)
            # Keep the direct single-column path for inline filters.
            case (ast.Subscript(value=ast.Attribute(value=frame, attr="loc"),
                                slice=ast.Tuple(elts=[mask, column]))
                  | ast.Subscript(value=ast.Subscript(value=frame, slice=mask),
                                  slice=ast.Constant(value=str()) as column)) if (
                      self.is_frame(frame) and not isinstance(mask, ast.Slice)
                  ):
                name = self.read_column(column)
                read = self.frame_reader(frame)
                rows = self.expression(mask)
                return self.column_action(
                    node, (name,), lambda ctx: select_rows(read(ctx)[name], rows(ctx), False, ctx.check_budget)
                )
            case (ast.Subscript(value=ast.Attribute(value=frame, attr="iloc"), slice=ast.Slice() as column)
                  | ast.Subscript(value=frame, slice=column)) if self.is_frame(frame):
                read = self.frame_reader(frame)
                if isinstance(column, ast.Constant):
                    name = self.read_column(column)
                    return self.column_action(node, (name,), lambda ctx: read(ctx)[name])
                rows = self.index_expression(column)
                return self.action(node, lambda ctx: filter_frame(read(ctx), rows(ctx), ctx.check_budget))
            case ast.Subscript(value=target, slice=column) if self.is_frame_group(target):
                groups, name = self.expression(target), self.read_column(column)

                def grouped_column(ctx):
                    group = groups(ctx)
                    if not isinstance(group, DataFrameGroupBy):
                        raise ExpressionError("Select a named column from a DataFrame group.")
                    return group[name]

                return self.column_action(node, (name,), grouped_column)
            case ast.Subscript(value=ast.Attribute(value=target, attr="loc"), slice=selection):
                receiver = self.expression(target)
                key = self.group_key(selection)
                return self.action(node, lambda ctx: group_lookup(receiver(ctx), key(ctx)))
            case ast.Subscript(value=ast.Attribute(value=frame, attr="shape"), slice=index) if self.is_frame(frame):
                if not isinstance(index, ast.Constant) or type(index.value) is not int or index.value != 0:
                    raise self.error(node, "Use .shape[0] to count DataFrame rows.")
                read = self.frame_reader(frame)
                return self.action(node, lambda ctx: len(read(ctx)))
            case ast.Subscript(value=target, slice=selection):
                # Read a single Series value by position without exposing its backing array.
                positional = isinstance(target, ast.Attribute) and target.attr in {"iloc", "values"}
                if positional and target.attr == "values" and isinstance(selection, ast.Slice):
                    raise self.error(node, "Use .iloc[...] for slices or .values[position] for one value.")
                values = self.expression(target.value if positional else target)
                rows = self.index_expression(selection)
                return self.action(node, lambda ctx: select_rows(values(ctx), rows(ctx), positional, ctx.check_budget))
            case ast.Attribute(value=frame, attr="empty") if self.is_frame(frame):
                read = self.frame_reader(frame)
                # A row-only check can have zero projected columns even with matching rows.
                return self.action(node, lambda ctx: len(read(ctx)) == 0)
            case ast.Attribute(value=target, attr="index"):
                values = self.expression(target)
                return self.action(node, lambda ctx: group_index(values(ctx)))
            case ast.BinOp(left=left, op=op, right=right) if type(op) in ARITHMETIC | MASK_OPERATORS:
                a, b = self.expression(left), self.expression(right)
                return self.action(node, lambda ctx: binary(type(op), a(ctx), b(ctx), ctx.check_budget))
            case ast.UnaryOp(op=op, operand=operand):
                value = self.expression(operand)
                if isinstance(op, ast.Not):
                    return self.action(node, lambda ctx: not boolean(value(ctx)))
                if isinstance(op, ast.Invert):
                    return self.action(node, lambda ctx: invert(value(ctx)))
                if isinstance(op, (ast.UAdd, ast.USub)):
                    function = operator.pos if isinstance(op, ast.UAdd) else operator.neg
                    return self.action(node, lambda ctx: signed(function, value(ctx)))
            case ast.BoolOp(op=op, values=values):
                expressions = [self.expression(value) for value in values]
                return self.action(node, lambda ctx: check_booleans(isinstance(op, ast.And), expressions, ctx))
            case ast.Compare(left=left, ops=ops, comparators=right) if all(
                type(op) in COMPARISONS or type(op) in MEMBERSHIP_OPERATORS for op in ops
            ):
                expressions = [self.expression(value) for value in [left, *right]]
                operations = [type(op) for op in ops]
                return self.action(node, lambda ctx: check_comparisons(operations, expressions, ctx))
            case ast.Call():
                return self.call(node)
            case ast.JoinedStr():
                raise self.error(node, "Use f-strings directly inside print() in preparation code.")
        raise self.error(node, f"Unsupported syntax ({type(node).__name__}).")

    def group_key(self, node):
        # Loop labels can supply individual components of a multi-column key.
        if isinstance(node, ast.Tuple):
            parts = [self.expression(item) for item in node.elts]
            return lambda ctx: tuple(part(ctx) for part in parts)
        return self.expression(node)

    def index_expression(self, node):
        if not isinstance(node, ast.Slice):
            return self.expression(node)
        bounds = [self.expression(value) if value is not None else None
                  for value in (node.lower, node.upper, node.step)]
        return lambda ctx: slice(*(index_value(bound(ctx)) if bound is not None else None for bound in bounds))

    def call(self, node):
        function = node.func
        match function:
            case ast.Attribute(value=frame, attr="groupby") if self.is_frame(frame):
                return self.groupby(node)
            case ast.Attribute(value=target, attr="get"):
                if node.keywords or len(node.args) not in (1, 2):
                    raise self.error(node, "Use groups.get(key) or groups.get(key, default).")
                receiver = self.expression(target)
                key = self.group_key(node.args[0])
                fallback = self.expression(node.args[1]) if len(node.args) == 2 else lambda ctx: None
                return self.action(node, lambda ctx: group_lookup(receiver(ctx), key(ctx), default=fallback(ctx)))
            case ast.Attribute(value=target, attr="agg"):
                if (node.keywords or len(node.args) != 1 or not isinstance(node.args[0], ast.Name)
                        or node.args[0].id != "set" or "set" in self.names):
                    raise self.error(node, "Use .agg(set) to collect distinct values in each group.")
                receiver = self.expression(target)
                return self.action(node, lambda ctx: group_sets(receiver(ctx), ctx.check_budget))
        if (isinstance(function, ast.Name) and function.id == "len" and not node.keywords
                and len(node.args) == 1 and self.is_source(node.args[0])):
            return lambda ctx: len(ctx.frame)
        args = [self.expression(argument) for argument in node.args]
        if isinstance(function, ast.Name) and function.id == "set" and "set" not in self.names:
            if len(args) > 1 or node.keywords:
                raise self.error(node, "set() takes zero or one positional argument.")
            return self.action(node, lambda ctx: make_set(args[0](ctx) if args else (), ctx.check_budget))
        if isinstance(function, ast.Name) and len(node.args) == 1 and not node.keywords:
            if function.id == "len":
                return self.action(node, lambda ctx: len(args[0](ctx)))
            if function.id == "abs":
                return self.action(node, lambda ctx: signed(abs, args[0](ctx)))
        if not isinstance(function, ast.Attribute):
            raise self.error(node, "Unsupported function. Use one of the functions listed in the editor.")
        target, method = function.value, function.attr
        if isinstance(target, ast.Name) and target.id == "pd" and method == "Index":
            if len(args) != 1 or node.keywords:
                raise self.error(node, "pd.Index() takes one positional argument.")
            return self.action(node, lambda ctx: make_index(args[0](ctx)))
        if method in SET_METHODS:
            if node.keywords or (method in SET_PREDICATES | {"symmetric_difference"} and len(args) != 1):
                raise self.error(node, f".{method}() requires positional set operands.")
            receiver = self.expression(target)
            return self.action(
                node, lambda ctx: set_method(method, receiver(ctx), [argument(ctx) for argument in args], ctx.check_budget)
            )
        if isinstance(target, ast.Name) and target.id == "pd" and method == "to_numeric":
            errors = "raise"
            if node.keywords:
                match node.keywords:
                    case [ast.keyword(arg="errors", value=ast.Constant(value="coerce" | "raise" as choice))]:
                        errors = choice
                    case _:
                        raise self.error(node, 'Use errors="coerce" or errors="raise" with pd.to_numeric().')
            if len(args) != 1:
                raise self.error(node, "pd.to_numeric() takes one input.")
            return self.action(node, lambda ctx: to_numeric(args[0](ctx), errors))
        string = isinstance(target, ast.Attribute) and target.attr == "str"
        methods = STRING_METHODS if string else {**SERIES_METHODS, "size": (0, 0)}
        if method not in methods:
            raise self.error(node, f".{method}() is unsupported. See the editor's supported operations.")
        minimum, maximum = methods[method]
        if node.keywords or not minimum <= len(args) <= maximum:
            raise self.error(node, f".{method}() takes {minimum}–{maximum} positional arguments.")
        receiver = self.expression(target.value if string else target)
        if method == "tolist":
            def to_list(ctx):
                series = receiver(ctx)
                if not isinstance(series, pd.Series):
                    raise ExpressionError(".tolist() needs a Series.")
                # Reserve space for Python objects, references and decoded text before boxing.
                ctx.check_budget(64 * len(series) + 4 * int(series.memory_usage(index=False, deep=True)))
                return series.tolist()

            return self.action(node, to_list)
        apply = string_call if string else series_call
        return self.action(node, lambda ctx: apply(receiver(ctx), method, [argument(ctx) for argument in args]))

    def print_field(self, node):
        if node.conversion != -1:
            raise self.error(node, "Use {value} or a numeric format such as {value:.3f}.")
        spec = ""
        if node.format_spec is not None:
            # Never pass arbitrary widths, dynamic specifications or objects to format().
            parts = node.format_spec.values
            if (len(parts) != 1 or not isinstance(parts[0], ast.Constant)
                    or not re.fullmatch(r"\.(?:[0-9]|1[0-5])[fFeEgG%]", parts[0].value)):
                raise self.error(node, "Use a numeric precision from 0 to 15, such as {value:.3f}.")
            spec = parts[0].value
        value = self.expression(node.value)
        return self.action(node, lambda ctx: debug_field(value(ctx), spec))

    def print_argument(self, node):
        if isinstance(node, ast.JoinedStr):
            # Python 3.11 counts a complete f-string as one token, including embedded code.
            if sum(1 for _ in ast.walk(node)) > TOKEN_LIMIT:
                raise self.error(node, "This f-string is too complex. Simplify the expressions.")
            parts = [self.print_field(part) if isinstance(part, ast.FormattedValue) else self.expression(part)
                     for part in node.values]
            return lambda ctx: "".join(part(ctx) for part in parts)
        value = self.expression(node)
        return lambda ctx: debug_value(value(ctx), annotated=False)

    def print_step(self, call):
        if call.keywords:
            raise self.error(call, "Debug print() accepts positional arguments only.")
        self.has_prints = True
        args = tuple(self.print_argument(argument) for argument in call.args)
        line = self.action(call, lambda ctx: " ".join(arg(ctx) for arg in args))

        def emit(ctx, debug_lines):
            # Bound the buffer during iteration, before the final join and truncation.
            if debug_lines is not None and ctx.debug_length <= DEBUG_TEXT_LIMIT:
                text = line(ctx)[:DEBUG_TEXT_LIMIT + 1 - ctx.debug_length]
                ctx.debug_length += len(text) + int(bool(debug_lines))
                debug_lines.append(text)

        return emit

    def assignment(self, name, value):
        expression = self.expression(value)
        if self.is_frame(value):
            self.frames.add(name)
        else:
            self.frames.discard(name)
        self.names.add(name)
        if self.is_frame_group(value):
            self.frame_groups.add(name)
        else:
            self.frame_groups.discard(name)

        def assign(ctx, debug_lines):
            ctx.names[name] = expression(ctx)

        return assign

    def conditional_step(self, node, debug):
        condition = self.condition(node.test)
        # Compile siblings against the same incoming names. After the conditional,
        # lookup checks that the chosen path really assigned a referenced name.
        outer = self.in_branch
        self.in_branch = True
        names, groups = self.names.copy(), self.frame_groups.copy()
        frames = self.frames.copy()
        when_true = self.compile_block(node.body, debug)
        true_names, true_groups = self.names, self.frame_groups
        true_frames, self.frames = self.frames, frames
        self.names, self.frame_groups = names, groups
        when_false = self.compile_block(node.orelse, debug)
        self.names.update(true_names)
        self.frame_groups.update(true_groups)
        self.frames.update(true_frames)
        self.in_branch = outer

        def choose(ctx, debug_lines):
            selected = when_true if condition(ctx) else when_false
            selected.execute(ctx, debug_lines)

        return choose

    def group_loop(self, node, debug):
        match node:
            case ast.For(target=ast.Tuple(elts=[key, ast.Name(id=result)]), orelse=[],
                         iter=ast.Call(func=ast.Attribute(value=source, attr="items"), args=[], keywords=[])):
                receiver = self.expression(source)
            case _:
                raise self.error(node, "Use for key, value in groups.items() on a grouped result.")

        unpack = isinstance(key, ast.Tuple)
        targets = key.elts if unpack else [key]
        if not targets or any(not isinstance(target, ast.Name) for target in targets):
            raise self.error(node, "Use a name or a tuple of names for the group key.")
        labels = [target.id for target in targets]
        names = [*labels, result]
        if any(name in RESERVED or name.startswith("_") for name in names):
            raise self.error(node, "Use ordinary variable names for the group labels and value.")

        # An empty result skips the body, so check its columns only when accessed.
        outer = self.in_branch
        self.in_branch = True
        self.names.update(names)
        self.frame_groups.difference_update(names)
        self.frames.difference_update(names)
        body = self.compile_block(node.body, debug)
        self.in_branch = outer

        def iterate(ctx, debug_lines):
            groups = receiver(ctx)
            if not grouped_kind(groups):
                raise self.error(node, ".items() needs a grouped result, such as df.groupby('State').size().")
            for key_value, value in groups.items():
                ctx.check_budget()
                if unpack:
                    if not isinstance(key_value, tuple) or len(key_value) != len(labels):
                        raise self.error(node, "Use one variable per grouping column or a single key variable.")
                    ctx.names.update(zip(labels, key_value, strict=True))
                else:
                    ctx.names[key.id] = key_value
                ctx.names[result] = value
                body.execute(ctx, debug_lines)

        return iterate

    def compile_block(self, statements, debug):
        steps = []
        for statement in statements:
            call = debug_print(statement) if debug else None
            if call is not None:
                steps.append(self.print_step(call))
                continue
            match statement:
                case ast.Assign(targets=[ast.Name(id=name)], value=value) if name not in RESERVED and not name.startswith("_"):
                    steps.append(self.assignment(name, value))
                case ast.If():
                    steps.append(self.conditional_step(statement, debug))
                case ast.For():
                    steps.append(self.group_loop(statement, debug))
                case ast.Pass():
                    continue
                case _:
                    raise self.error(statement, "Use simple variable assignments, if/elif/else blocks "
                                                "or for loops over groups.items().")
        return Preparation(tuple(steps), self.has_prints)

    def compile_preparation(self, preparation, *, debug=False):
        return self.compile_block(parse_code(preparation, "exec", self.label).body, debug)

    def compile(self, preparation, expression, failure_message, *, debug=False):
        steps = self.compile_preparation(preparation, debug=debug)
        self.label = "Boolean expression"
        node = parse_code(expression, "eval", self.label).body
        assertion = self.expression(node)
        message = self.parse_message(failure_message)
        return Program(tuple(self.columns), frozenset(self.required_columns), steps,
                       self.action(node, lambda ctx: boolean(assertion(ctx))), message)

    def parse_message(self, message):
        if len(message) > MESSAGE_LIMIT:
            raise ExpressionError(f"Failure message supports up to {MESSAGE_LIMIT:,} characters.")
        try:
            parts = tuple(Formatter().parse(message))
        except ValueError:
            raise ExpressionError("Use {variable_name} for a value and double braces for literal braces.") from None
        for _, name, spec, conversion in parts:
            if name is not None and (name not in self.names or spec or conversion is not None):
                raise ExpressionError("Failure message placeholders must be simple names from preparation code.")
        return tuple((text, name) for text, name, _, _ in parts)
