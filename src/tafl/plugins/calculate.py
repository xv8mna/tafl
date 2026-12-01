"""Calculations: formula columns, numbering rows, aggregating."""

from __future__ import annotations

from decimal import Decimal

import polars as pl

from tafl.api import ActionError, P, action, col, cols, dtypes, expressions, ranges

_ROW = "__etl_row__"
_NUMBER = "__etl_number__"  # Number rows: the numbers of the groups, until they get their name
_EXACT = 10**38  # the units of an exact decimal (its digits without the point) are below this
_PART = 10**19  # a sum of exact decimals is added up in two parts: see _decimal_parts
_WIDE = (pl.Int128, pl.UInt128)  # whole numbers of 128 bits (only a plugin makes them): their sums are added up in parts too
_ORDER = [("asc", "Ascending"), ("desc", "Descending")]
_FUNCTIONS = [
    ("sum", "Sum"),
    ("mean", "Average"),
    ("min", "Minimum"),
    ("max", "Maximum"),
    ("median", "Median"),
    ("count", "Count values (not empty)"),
    ("count_distinct", "Count distinct values"),
    ("count_rows", "Count rows"),
    ("first", "First value"),
    ("last", "Last value"),
    ("join", "Join texts"),
]
_FUNCTION_LABELS = dict(_FUNCTIONS)


@action(
    "calc.columns",
    "Calculate columns",
    category="Calculate",
    params=[
        P.List(
            "columns",
            "New columns",
            fields=[
                P.Text("name", "Column name", required=True),
                P.Expression("formula", "Formula", required=True, placeholder="[Price] * [Quantity]", creates="name"),
            ],
            min_items=1,
        ),
    ],
    summary=lambda p: "Calculate " + ", ".join(c.name for c in p.columns),
)
def calculate_columns(df, p, ctx):
    """Adds columns calculated with SQL-style formulas. A column from an earlier step with the
    same name is replaced; the new columns of one step need different names. Each formula can
    use the columns calculated above it.

    Examples: [Price] * [Quantity] · ROUND([Net] * 1.19, 2) · UPPER(TRIM([Name])) ·
    [First name] || ' ' || [Last name] · IIF([Amount] > 1000, 'big', 'small') ·
    CASE WHEN [Country] = 'DE' THEN 'Germany' ELSE 'Other' END · YEAR([Date]) ·
    [Date] + 30 (days) · SUM([Amount]) OVER (PARTITION BY [Customer])
    """
    ranges.check_count(len(p.columns), ranges.FORMULAS, "formulas", "Calculate columns")  # before the work
    names = [c.name.strip() for c in p.columns]
    for number, name in enumerate(names, start=1):
        if (problem := ranges.name_problem(name)) is not None:  # names that Tafl takes in
            raise ranges.OutsideRange(f"Row {number}: the name “{ranges.shown_name(name)}” can't be used: {problem}")
        first = names.index(name) + 1
        if name and first != number:  # the second would silently replace the first
            raise ActionError(
                f"Two new columns are named “{name}” (rows {first} and {number}). "
                "Give each one its own name."
            )
    return expressions.add_columns(df, list(zip(names, (c.formula for c in p.columns), strict=True)), warn=ctx.warn)


@action(
    "calc.enumerate",
    "Number rows",
    category="Calculate",
    params=[
        P.Text("name", "New column", default="No", required=True),
        P.Choice(
            "mode",
            "Numbering",
            [("rows", "Number the rows: 1, 2, 3, …"), ("groups", "Number the groups: equal values get the same number")],
        ),
        P.Columns("group_by", "Groups (columns)"),
        P.List(
            "order_by",
            "In this order (empty = current row order)",
            fields=[P.Column("column", "Column"), P.Choice("order", "Order", _ORDER)],
        ),
        P.Int("start", "Start at", default=1),
        P.Int("step", "Step", default=1),
    ],
    summary=lambda p: f"Number {'rows' if p.mode == 'rows' else 'groups'} → {p.name}"
    + (f" per {', '.join(p.group_by)}" if p.group_by and p.mode == "rows" else "")
    + (f" by {', '.join(p.group_by)}" if p.group_by and p.mode == "groups" else ""),
)
def enumerate_rows(df, p, ctx):
    """Adds a running number.

    Number the rows: 1, 2, 3, … over the whole table, or restarting for each group (like
    ROW_NUMBER() OVER (PARTITION BY … ORDER BY …) in SQL). Number the groups: every distinct
    combination of the group columns gets its own number (like DENSE_RANK()).
    The order of the rows in the table does not change.
    """
    if (problem := ranges.name_problem(p.name)) is not None:  # a name that Tafl takes in, before the work
        raise ranges.OutsideRange(f"New column: the name “{ranges.shown_name(p.name)}” can't be used: {problem}")
    if p.mode == "groups" and not p.group_by:
        raise ActionError("Choose the columns that form the groups")
    group_by = list(dict.fromkeys(p.group_by))  # a column named twice (in a project file) counts once
    partition = group_by if p.mode == "rows" else []
    work = df.with_row_index(_ROW)
    if p.order_by:
        text = {name for name, dtype in df.schema.items() if dtype == pl.String or dtype == pl.Categorical}  # as Sort sorts
        work = work.sort(
            [*cols(partition), *(dtypes.text_sort_key(col(o.column).cast(pl.String)) if o.column in text else col(o.column) for o in p.order_by)],
            descending=[*([False] * len(partition)), *(o.order == "desc" for o in p.order_by)],
            nulls_last=True,
            maintain_order=True,
        )
    if p.mode == "rows":
        counter = pl.int_range(pl.len(), dtype=pl.Int64)
        if partition:
            counter = counter.over(cols(partition))
        work = work.with_columns((counter * p.step + p.start).alias(p.name))
    else:  # the numbers have a working name until the join is done: New column may be a group column
        number = _NUMBER
        while number in work.columns:
            number += "_"
        groups = work.select(cols(group_by)).unique(maintain_order=True)
        groups = groups.with_columns((pl.int_range(pl.len(), dtype=pl.Int64) * p.step + p.start).alias(number))
        work = work.join(groups, on=cols(group_by), how="left", nulls_equal=True, maintain_order="left")
        if p.name in group_by:  # the numbers replace that group column, in its place (as with "rows")
            work = work.with_columns(col(number).alias(p.name)).drop(col(number))
        else:  # they replace a column of that name, after the other columns
            if p.name in work.columns:
                work = work.drop(col(p.name))
            work = work.rename({number: p.name})
    return work.sort(_ROW).drop(_ROW)


@action(
    "calc.aggregate",
    "Aggregate",
    category="Calculate",
    params=[
        P.Columns("group_by", "Group by (empty = one total row)"),
        P.List(
            "calculations",
            "Calculate",
            fields=[
                P.Choice("function", "Function", _FUNCTIONS),
                P.Column("column", "Column", visible_if={"function": tuple(f for f, _ in _FUNCTIONS if f != "count_rows")}),
                P.Text("name", "Result name (empty = automatic)"),
            ],
            min_items=1,
        ),
        P.Text("separator", "Separator for 'Join texts'", default=", "),
    ],
    summary=lambda p: "Aggregate"
    + (f" by {', '.join(p.group_by)}" if p.group_by else "")
    + ": "
    + ", ".join(_result_name(c) for c in p.calculations),
)
def aggregate(df, p, ctx):
    """Groups rows with equal values in the group columns and calculates one result row per
    group, like GROUP BY in SQL. Groups appear in the order they first occur. A sum of only
    empty values is empty, as in SQL (and in Pivot), also for a table without rows."""
    group_by = list(dict.fromkeys(p.group_by))  # a column named twice (in a project file) groups once
    for number, calc in enumerate(p.calculations, start=1):  # names that Tafl takes in
        if (problem := ranges.name_problem(_result_name(calc))) is not None:
            shown = ranges.shown_name(_result_name(calc))
            if calc.name.strip():
                raise ranges.OutsideRange(f"Row {number}: the name “{shown}” can't be used: {problem}")
            raise ranges.OutsideRange(  # "Sum of" and a column name of 995 characters: say how to go on
                f"Row {number}: the automatic name “{shown}” can't be used: {problem}. Type a shorter name in “Result name”"
            )
    aggregations = []
    wide = []  # sums that might be beyond the type of their values: added up wider, checked below
    for calc in p.calculations:
        if calc.function != "count_rows" and not calc.column:
            raise ActionError(f"Choose a column for '{_FUNCTION_LABELS[calc.function]}'")
        dtype = df.schema.get(calc.column)
        _check_type(calc, dtype)
        as_hex = dtype == pl.Binary and calc.function == "join" and not dtypes.bytes_are_text(df[calc.column])
        aggregation = _aggregation(calc, p.separator, dtype, as_hex)
        if calc.function == "sum" and dtype in (pl.Int64, pl.UInt64, pl.Duration) and _sums_may_overflow(df[calc.column]):
            aggregation = _if_values(col(calc.column), col(calc.column).to_physical().cast(pl.Int128).sum())
            wide.append((_result_name(calc), calc.column, dtype))
        elif calc.function == "sum" and (isinstance(dtype, pl.Decimal) or dtype in _WIDE) and _sums_may_overflow(df[calc.column]):
            aggregation = _if_values(col(calc.column), _decimal_parts(col(calc.column), dtype))
            wide.append((_result_name(calc), calc.column, dtype))
        aggregations.append(aggregation.alias(_result_name(calc)))
    names = [*group_by, *(a.meta.output_name() for a in aggregations)]
    if duplicates := sorted({n for n in names if names.count(n) > 1}):
        raise ActionError(f"Result names used twice: {', '.join(duplicates)}")
    if group_by:
        out = df.group_by(cols(group_by), maintain_order=True).agg(aggregations)
    else:
        out = df.select(aggregations)
    where = " in a group" if group_by else ""
    for name, column, dtype in wide:
        if isinstance(dtype, pl.Decimal):
            units = _decimal_units(out[name])
            total = next((u for u in units if u is not None and abs(u) >= _EXACT), None)
            if total is not None:  # a wrong number would be worse
                raise ActionError(
                    f"“{name}” is {Decimal(f'{total}E-{dtype.scale}'):,}{where}: too many digits for an exact decimal "
                    f"(at most 38). Change “{column}” to a decimal number before this step."
                )
            out = out.with_columns(_from_units(pl.lit(pl.Series(units, dtype=pl.Int128)), dtype.scale).alias(name))
            continue
        low, high = _whole_range(dtype)
        if dtype in _WIDE:  # their parts, as those of exact decimals
            units = _decimal_units(out[name])
            total = next((u for u in units if u is not None and not low <= u <= high), None)
            if total is not None:  # a wrong number would be worse
                raise ActionError(_too_big(name, total, where, low, high, column))
            out = out.with_columns(pl.lit(pl.Series(units, dtype=dtype)).alias(name))
            continue
        beyond = out[name].filter((out[name] < low) | (out[name] > high))
        if beyond.len():  # a wrong number would be worse
            total = beyond[0]
            if dtype == pl.Duration:
                per_day = {"ns": 10**9, "us": 10**6, "ms": 10**3}[dtype.time_unit] * 86_400
                raise ActionError(
                    f"“{name}” is {'-' if total < 0 else ''}{abs(total) // per_day:,} days{where}: too long for a "
                    f"duration (at most {high // per_day:,} days). Change “{column}” to hours before this step, "
                    f"with the formula EPOCH([{column}]) / 3600."
                )
            raise ActionError(_too_big(name, total, where, low, high, column))
        out = out.with_columns(col(name).cast(dtype))
    for calc in p.calculations:  # sums of time spans: up to 10,000 years
        if calc.function == "sum" and df.schema.get(calc.column) == pl.Duration:
            ranges.check_spans(out[_result_name(calc)], _result_name(calc))
    return out


def _too_big(name: str, total: int, where: str, low: int, high: int, column: str) -> str:
    limit = f"big for a whole number (at most {high:,})" if total > high else f"small for a whole number (at least {low:,})"
    return f"“{name}” is {total:,}{where}: too {limit}. Change “{column}” to a decimal number before this step."


def _whole_range(dtype: pl.DataType) -> tuple[int, int]:
    """The smallest and the biggest value of a type of whole numbers (of a duration: Int64)."""
    if dtype == pl.UInt64:
        return 0, 2**64 - 1
    if dtype == pl.Int128:
        return -(2**127), 2**127 - 1
    if dtype == pl.UInt128:
        return 0, 2**128 - 1
    return -(2**63), 2**63 - 1


def _sums_may_overflow(s: pl.Series) -> bool:
    """Whether a sum of these whole numbers (or durations) might be beyond Int64 (beyond their
    type for 128 bits), or one of exact decimals beyond 38 digits (Polars would let it overflow)."""
    limit = _EXACT - 1 if isinstance(s.dtype, pl.Decimal) else _whole_range(s.dtype)[1] if s.dtype in _WIDE else 2**63 - 1
    s = s.alias("value").to_physical()  # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
    low, high = s.min(), s.max()
    return low is not None and max(-low, high) * s.len() > limit


def _decimal_parts(column: pl.Expr, dtype: pl.DataType) -> pl.Expr:
    """A sum of exact decimals as two sums that can't overflow. Polars adds them up in their own
    type, and beyond its 38 digits it gives a wrong number in a group, else an error (also when
    only a part of the sum is beyond): their units (the digits without the point) are split at 19
    digits, and each part is added up as Int128. The same for whole numbers of 128 bits, whose
    sums Polars lets wrap around."""
    units = column.to_physical()
    if dtype == pl.UInt128:  # beyond Int128: split in its own type
        part = pl.lit(_PART, pl.UInt128)
        return pl.struct((units // part).cast(pl.Int128).sum().alias("high"), (units % part).cast(pl.Int128).sum().alias("low"))
    high = units // pl.lit(_PART, pl.Int128)
    return pl.struct(high.sum().alias("high"), (units - high * pl.lit(_PART, pl.Int128)).sum().alias("low"))


def _decimal_units(parts: pl.Series) -> list[int | None]:
    """The units of each sum from ``_decimal_parts`` (Python's whole numbers have no limit); None
    for a sum of only empty values."""
    parts = parts.alias("parts")  # a fixed name, as in _sums_may_overflow: the result can be named like ^a.*$
    pairs = zip(parts.struct.field("high"), parts.struct.field("low"), strict=True)
    return [None if high is None else high * _PART + low for high, low in pairs]


def _if_values(column: pl.Expr, result: pl.Expr) -> pl.Expr:
    """``result``, or empty when ``column`` has only empty values (a sum of them is empty, as in
    SQL, not 0 as Polars gives it)."""
    return pl.when(column.count() > 0).then(result)


def _from_units(units: pl.Expr, scale: int) -> pl.Expr:
    """Exact decimals of this scale from their units (Int128, within 38 digits)."""
    return units.cast(pl.Decimal(38, 0)) * pl.lit(Decimal(1).scaleb(-scale))


def _check_type(calc, dtype: pl.DataType | None) -> None:
    """Sum needs numbers; average and median also take dates. Minimum and maximum can't compare
    lists and records (Polars gives empty values)."""
    if dtype is not None and calc.function in ("min", "max") and (dtype.is_nested() or dtype == pl.Object):
        label = _FUNCTION_LABELS[calc.function]
        raise ActionError(f"“{calc.column}” holds {dtypes.type_label(dtype)} values, which {label} can't compare")
    if dtype is None or dtype == pl.Null or calc.function not in ("sum", "mean", "median"):
        return
    if dtype.is_numeric() or dtype in (pl.Boolean, pl.Duration):
        return
    if calc.function != "sum" and dtype.is_temporal():
        return
    kind = "text" if dtype == pl.String else dtypes.with_article(f"{dtypes.type_label(dtype)} column")
    needs = "a number column" if calc.function == "sum" else "a number or date column"
    raise ActionError(f"{_FUNCTION_LABELS[calc.function]} needs {needs}; {calc.column} is {kind}")


def _aggregation(calc, separator: str, dtype: pl.DataType | None, as_hex: bool) -> pl.Expr:
    column = col(calc.column) if calc.column else None
    if dtype == pl.Null and calc.function in ("sum", "mean", "median"):  # only empty values: an empty number, as in Pivot
        column = column.cast(pl.Int64 if calc.function == "sum" else pl.Float64)
    match calc.function:
        case "sum":
            return _if_values(column, column.sum())
        case "mean":
            return column.mean()
        case "min":
            return column.min()
        case "max":
            return column.max()
        case "median":
            return column.median()
        case "count":
            return column.count().cast(pl.Int64)
        case "count_distinct":
            return column.drop_nulls().n_unique().cast(pl.Int64)
        case "count_rows":
            return pl.len().cast(pl.Int64)
        case "first":
            return column.drop_nulls().first()
        case "last":
            return column.drop_nulls().last()
        case "join":  # each value the same on every PC (17, not 17.0), as Pivot writes it; bytes that are no text as hex digits
            if dtype is not None and (dtype.is_nested() or dtype == pl.Object):
                raise ActionError(f"“{calc.column}” holds {dtypes.type_label(dtype)} values, which Join texts can't join")
            text = column.cast(pl.String) if dtype is None or (dtype == pl.Binary and not as_hex) else dtypes.text_expr(column, dtype)
            return text.drop_nulls().str.join(separator)
    raise ActionError(f"Unknown function '{calc.function}'")


def _result_name(calc) -> str:
    if calc.name.strip():
        return calc.name.strip()
    if calc.function == "count_rows":
        return "Count"
    return f"{_FUNCTION_LABELS[calc.function].split(' (')[0]} of {calc.column or '?'}"
