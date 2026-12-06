"""Numbers typed into Filter rows, Fill empty values and Replace (Whole cell value): the results of
0.7.0 for a list of typed numbers in columns of 7 number types are kept in a file
(``golden_typed_numbers.json``: "results"), with the planned changes since then ("changed"). Since
0.7.1 a step reads all its typed numbers in one query (4,000 of them took 12 to 32 s one at a
time): the other results stay the same. The changes of 0.7.1: in a column of whole numbers,
Replace reads a whole number by the column's type, as Filter rows does (beyond 2^63, and with an
exponent: before, the column became text, "because ... isn't an integer"), and a Replace with that
the column's type can't hold makes the type wider as Fill empty values does, or stops the step with
its message (before, Polars' words stopped it, or the column became text). A number with decimal
places that its decimal number loses (1.00000000000000001, 9223372036854775806,5, 1e-400) is no
whole number, as 1,5 isn't: the column becomes text (before, Replace rounded it). A number beyond
Tafl's ranges stops the step with a plain message: one beyond decimal numbers (1e400, 5e-324)
where it would be a decimal number, and one whose digits a column of decimal numbers doesn't keep
(9007199254740993), which would compare with other rows or be written as another number. In a
column of exact decimals, zeros beyond its decimal places cut nothing: Fill empty values keeps the
column's type (7,00 in a column of whole numbers, 1.0000 in one of 2 decimal places; before, the
column got those decimal places too).

The change of 0.7.2: Replace reads a typed number in every column of numbers as Fill empty values
and Filter rows read it. A number that a column of whole numbers or exact decimals can't hold as it
is (1,5 or NaN for whole numbers, 0,005 or 1e20 for exact decimals of 2 decimal places and 10
digits) finds no cell as a Find, as in Filter rows; as a Replace with it gives the column the type
that Fill empty values gives it with that number (decimal numbers; more decimal places or digits),
or stops the step with the message of Fill. Before, the column became text, with a warning. And 1_000
or digits of other scripts are no number in a column of exact decimals either, as in all other
columns (before, Replace there read them as Python does). A text that is no number makes a column
of whole numbers text with the warning that it "isn't a number" (before: "isn't an integer"). The
characters that count as spaces around a typed number, \\x1c to \\x1f too, are no part of it in
Replace either: \\x1c1.000 is 1000, as in Fill empty values and Filter rows (before, Replace read
it as 1). A Find that is a number finds the cells by their numbers also when a new value that is no
number makes the column text (before, it was compared with their texts there: 1 found no cell
1.00 in exact decimals of 2 decimal places).

For a planned change of other results, set the environment variable TAFL_UPDATE_GOLDEN=1 and run
this file: it writes the current results into the file, with no changes."""

import json
import os
import re
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

import tafl.plugins.rows as rows_plugin
from tafl.api import ActionError, dtypes
from tafl.api.testing import StubContext
from tafl.core import Registry

GOLDEN = Path(__file__).resolve().parent / "golden_typed_numbers.json"
UPDATE = "TAFL_UPDATE_GOLDEN"

TEXTS = [
    # whole numbers, also beyond the types of the columns
    "0", "7", "-1", "+1", "300", "-129", "1000", "9007199254740993", "9223372036854775807", "9223372036854775808",
    "-9223372036854775809", "18446744073709551615", "18446744073709551616", "170141183460469231731687303715884105727",
    "340282366920938463463374607431768211456", "1" + "0" * 40,
    # decimal numbers, with either separator
    "1,5", "1.5", "-1,5", ",5", ".5", "5,", "0,1", "0.1", "1234,5", "1234.50", "1234567890123456,78",
    "0.1234567890123456789", "9223372036854775806,5", "1.00000000000000001", "7,00", "7.000001",
    # exact decimals with many digits
    "1,50", "1234.567", "12345678901234567890123456789012345,67", "123456789012345678901234567890123456789", "0.001",
    "-3,00", "99999999,99",
    # thousands separators
    "1.000", "1,000", "1.0000", "1.234,5", "1,234.5", "1.234.567", "1,234,567.89", "1 000", "1 000", "1 234,5",
    "12.345", "0.500", "1.000-",
    # currency signs and signs
    "€7", "7 €", "-€3,00", "$1.234,50", "£12.50", "3,00-", "--3", "+-3", "€", "-",
    # exponents
    "1e3", "1E3", "1e+3", "1e-3", "-1.5e2", "1,5e2", "1e18", "1e19", "1e20", "1e308", "1e309", "1e400", "-1e400",
    "1e-400", "0e400", "5e-324", "1.55e1",
    # empty and other text
    "", " ", "\t", " 7 ", "x", "1x", "1,2,3", "1.2.3", "nan", "inf", "-inf", "infinity", "1_000", "١٢٣",
    "\x1c1.000", "01067", "0x10", "1\n000",
]

# The values of the column of each type; the first is empty, for Fill empty values
COLUMNS = {
    "Int64": pl.Series([None, 0, 1, -1, 7, 300, 1000, 1500, 1234, 9007199254740993, 2**63 - 1, -(2**63)], dtype=pl.Int64),
    "UInt8": pl.Series([None, 0, 1, 7, 200, 255], dtype=pl.UInt8),
    "UInt64": pl.Series([None, 0, 1, 7, 1000, 2**63 - 1, 2**63, 2**64 - 1], dtype=pl.UInt64),
    "Int128": pl.Series([None, 0, 1, -1, 7, 1000, 2**63, 2**64 - 1, 2**100, 2**127 - 1, -(2**127)], dtype=pl.Int128),
    "Float64": pl.Series([None, 0.0, 1.0, 1.5, -1.5, 0.1, 7.0, 1000.0, 1234.5, 1e18, 1e308, float("inf"), 5e-324], dtype=pl.Float64),
    "Decimal(38, 2)": pl.Series(
        [None, *(Decimal(v) for v in ("0", "1", "1.5", "-1.5", "0.1", "7", "1000", "1234.5", "-3", "1234567890123456.78"))],
        dtype=pl.Decimal(38, 2),
    ),
    "Decimal(10, 0)": pl.Series([None, *(Decimal(v) for v in ("0", "1", "7", "1000", "1234", "9999999999", "-9999999999"))], dtype=pl.Decimal(10, 0)),
}

OPERATIONS = ("=", ">", "in", "fill", "find", "new")  # the order of the results of a text in the file


def shown(value) -> str:
    """A value of a result, with its kind: 7, 7.0, d7.00 (an exact decimal), '7' (a text)."""
    if isinstance(value, Decimal):
        return f"d{value}"
    return repr(value)


def settings(operation: str, text: str, columns: list[str]) -> tuple[str, dict]:
    """The step that uses ``text`` in the ``columns``: Filter rows (=, >, is one of the text and 7, any
    condition), Fill empty values, or Replace (Find the text and Replace with 7; or Find 1 and
    Replace with the text)."""
    if operation in ("=", ">", "in"):
        value = f"{text}; 7" if operation == "in" else text
        return "rows.filter", {"conditions": [{"column": c, "operator": operation, "value": value} for c in columns], "match": "any"}
    if operation == "fill":
        return "rows.fill", {"columns": columns, "method": "value", "value": text}
    pair = {"find": text, "replace": "7"} if operation == "find" else {"find": "1", "replace": text}
    return "text.replace", {"columns": columns, "match": "whole", "replacements": [pair]}


def run(act, operation: str, text: str, frame: pl.DataFrame, columns: list[str]) -> tuple[pl.DataFrame | str, list[str]]:
    """The step's result and warnings, or the message that stopped it."""
    action, params = settings(operation, text, columns)
    ctx = StubContext()
    try:
        return act(action, frame, params, ctx), ctx.warnings
    except ActionError as e:
        return f"stop: {e}", []
    except Exception as e:  # noqa: BLE001 - in 0.7.0 Polars' own words stopped some steps
        return f"error: {type(e).__name__}", []


def described(operation: str, values: pl.Series, out: pl.DataFrame, rows: pl.Series | None, warnings: list[str]) -> str:
    """A result as the file keeps it: the rows that Filter rows keeps, or the type and the changed
    values of Fill empty values and Replace; with the warnings."""
    notes = "".join(f" | {warning}" for warning in warnings)
    if operation in ("=", ">", "in"):
        return "rows " + " ".join(str(n) for n in rows) + notes
    new = out.head(values.len())
    if new.dtype == pl.String:  # as text: the cells whose text is another one
        changed = [(n, v) for n, (old, v) in enumerate(zip(values, new, strict=True)) if v != (None if old is None else str(old))]
    else:
        changed = [(n, v) for n, (old, v) in enumerate(zip(values, new, strict=True)) if shown(v) != shown(old)]
    return f"{new.dtype} " + " ".join(f"{n}={shown(v)}" for n, v in changed) + notes


def alone(act, column: str, text: str, operation: str) -> str:
    """The result of the step on the column of type ``column`` alone (named V)."""
    values = COLUMNS[column]
    frame = pl.DataFrame({"V": values, "N": list(range(values.len()))})
    out, warnings = run(act, operation, text, frame, ["V"])
    if isinstance(out, str):
        return out
    return described(operation, values, out["V"], out["N"], warnings)


NAMES = {column: f"V{k}" for k, column in enumerate(COLUMNS)}  # the columns in a step on all types


def together(act, text: str, operation: str) -> dict[str, str]:
    """The results of one step on the columns of all types, where that gives the results of each
    column alone, in a fraction of the time: Filter rows keeps a row by the condition on its own
    block of rows (the other columns are empty there), Fill empty values and Replace change each
    column on its own. When the step stops for a column, that is the column's result (its message
    names it V), and the step runs again on the others; a stop that names no column (Polars' own
    words in 0.7.0) runs the step on each column alone."""
    found: dict[str, str] = {}
    left = list(COLUMNS)
    while left:
        names = [NAMES[column] for column in left]
        if operation in ("=", ">", "in"):
            blocks = []
            for k, column in enumerate(left):
                values = COLUMNS[column]
                empty = {NAMES[other]: pl.Series([None] * values.len(), dtype=COLUMNS[other].dtype) for other in left}
                blocks.append(pl.DataFrame({**empty, NAMES[column]: values, "B": [k] * values.len(), "N": list(range(values.len()))}))
            frame = pl.concat(blocks)
        else:
            height = max(COLUMNS[column].len() for column in left)
            frame = pl.DataFrame([COLUMNS[c].extend_constant(None, height - COLUMNS[c].len()).alias(NAMES[c]) for c in left])
        out, warnings = run(act, operation, text, frame, names)
        if isinstance(out, str):
            named = [column for column in left if f"'{NAMES[column]}'" in out]
            if len(named) != 1:
                found.update((column, alone(act, column, text, operation)) for column in left)
                return found
            found[named[0]] = out.replace(f"'{NAMES[named[0]]}'", "'V'")
            left.remove(named[0])
            continue
        for k, column in enumerate(left):
            name = NAMES[column]
            own = [re.sub(rf"^'{name}' ", "'V' ", w) for w in warnings if w.startswith(f"'{name}' ")]
            rows = out.filter(pl.col("B") == k)["N"] if operation in ("=", ">", "in") else None
            found[column] = described(operation, COLUMNS[column], out[name], rows, own)
        assert all(w.startswith(tuple(f"'{n}' " for n in names)) for w in warnings)  # each one names its column
        return found
    return found


def current_results(act) -> dict[str, dict[str, list[str]]]:
    found = {column: {text: [""] * len(OPERATIONS) for text in TEXTS} for column in COLUMNS}
    for text in TEXTS:
        for index, operation in enumerate(OPERATIONS):
            for column, result in together(act, text, operation).items():
                found[column][text][index] = result
    return found


@pytest.fixture(scope="module")
def results(registry):
    def act(action_id, df, params, ctx):
        return registry.actions[action_id](df, params, ctx)

    return current_results(act)


def test_typed_numbers_give_the_results_of_0_7_0(results):
    """Whole numbers, decimal numbers, exact decimals, both decimal separators, exponents, thousands
    separators, currency signs, empty and invalid values, in Filter rows (=, >, is one of), Fill
    empty values and Replace (as Find and as Replace with): the results of 0.7.0, but for the
    planned changes."""
    if os.environ.get(UPDATE) == "1":
        current = {"results": results, "changed": {}}
        GOLDEN.write_text(json.dumps(current, indent=0, ensure_ascii=True) + "\n", encoding="ascii", newline="\n")
    golden = json.loads(GOLDEN.read_text(encoding="ascii"))
    expected = golden["results"]
    for column, by_text in golden["changed"].items():
        for text, by_operation in by_text.items():
            for operation, now in by_operation.items():
                assert expected[column][text][OPERATIONS.index(operation)] != now, (column, text, operation)  # a real change
                expected[column][text][OPERATIONS.index(operation)] = now
    differences = [
        f"{column} {text!r} {operation}: {was!r} -> {now!r}"
        for column in COLUMNS
        for text in TEXTS
        for operation, was, now in zip(OPERATIONS, expected[column][text], results[column][text], strict=True)
        if was != now
    ]
    assert not differences, f"{len(differences)} results changed:\n  " + "\n  ".join(differences[:30])


@pytest.fixture
def readings(monkeypatch) -> list[int]:
    """The queries that read typed numbers (``dtypes.parse_typed_numbers``): the texts of each."""
    calls = []
    read = dtypes.parse_typed_numbers

    def counted(texts):
        calls.append(len(texts))
        return read(texts)

    monkeypatch.setattr(dtypes, "parse_typed_numbers", counted)
    return calls


def test_a_step_reads_its_typed_numbers_in_one_query(act, readings, monkeypatch):
    """A query for each value took a millisecond or more: Filter rows with 4,000 typed numbers 12 s,
    is one of with 5,000 numbers on 1M rows 14 s, 4,000 rows of Replace in a number column 32 s."""
    monkeypatch.setattr(rows_plugin, "_KINDS", {})  # none read before (see the next test)
    amounts = pl.Series([n / 4 for n in range(10)])
    df = pl.DataFrame({"Id": list(range(10)), "Amount": amounts, "Exact": amounts.cast(pl.Decimal(38, 2)), "Text": [str(n) for n in range(10)]})
    conditions = [{"column": "Id", "operator": "=", "value": str(n)} for n in range(1333)]  # 4,000 conditions in all
    conditions += [{"column": "Id", "operator": ">", "value": f"{n},5"} for n in range(1333)]  # not a whole number
    conditions += [{"column": "Amount", "operator": ">", "value": f"{n},25"} for n in range(1333)]
    conditions += [{"column": "Exact", "operator": "in", "value": ";".join(str(n) for n in range(4000))}]
    queries = []
    select = pl.select
    monkeypatch.setattr(pl, "select", lambda *a, **k: queries.append(1) or select(*a, **k))
    assert act("rows.filter", df, {"conditions": conditions, "match": "any"}).height == 10
    assert readings == [4000 + 1333 + 1333]  # the different texts (the list has those of the first conditions)
    assert len(queries) < 10  # nor any other query for each value (the range of a column's type, for example)
    monkeypatch.setattr(pl, "select", select)
    readings.clear()
    texts = [{"column": "Text", "operator": ">", "value": f"{n},5"} for n in range(4000)]  # a hint: they would be numbers
    ctx = StubContext()
    assert act("rows.filter", df, {"conditions": texts, "match": "any"}, ctx).height == 9  # "0" is before "0,5"
    assert readings == [4000] and len(ctx.warnings) == 4
    readings.clear()
    pairs = [{"find": str(n), "replace": str(n * 10)} for n in range(4000)]
    replaced = act("text.replace", df, {"columns": ["Id", "Amount", "Exact"], "match": "whole", "replacements": pairs})
    assert replaced["Id"].to_list() == [n * 10 for n in range(10)] and replaced.schema == df.schema
    assert readings == [len({text for pair in pairs for text in pair.values()})]
    readings.clear()
    wide = pl.DataFrame({f"c{k}": pl.Series([None, 1], dtype=(pl.Int64, pl.Float64, pl.Int32, pl.Decimal(38, 2))[k % 4]) for k in range(4000)})
    filled = act("rows.fill", wide, {"columns": wide.columns, "method": "value", "value": "7"})
    assert filled.row(0) == (7, 7.0, 7, Decimal("7.00")) * 1000 and readings == [1]


def test_what_typed_values_would_be_is_read_once_for_categories_and_across_calculations(act, readings, monkeypatch):
    """Ordering conditions on a column of categories compare texts, as on a text column: their values
    are read together too (1,000 of them took 5.8 s one at a time). What a value would be stays known
    for the next calculations, as the window calculates a step again after each change: a small step
    took 6 ms instead of 0.2 ms. Only the latest values stay."""
    monkeypatch.setattr(rows_plugin, "_KINDS", {})
    df = pl.DataFrame({"T": ["a", "b", "10"]}).with_columns(pl.col("T").cast(pl.Categorical).alias("C"))
    ctx = StubContext()
    act("rows.filter", df, {"conditions": [{"column": "C", "operator": ">", "value": f"{n},5"} for n in range(1000)], "match": "any"}, ctx)
    assert readings == [1000] and ctx.warnings  # a hint: they would be numbers
    readings.clear()
    for _ in range(3):
        assert act("rows.filter", df, {"conditions": [{"column": "T", "operator": ">", "value": "5"}]})["T"].to_list() == ["a", "b"]
    assert readings == [1]  # only in the first calculation
    for start in (0, 4000):  # two steps (4,000 conditions at most in one)
        texts = [{"column": "T", "operator": ">", "value": f"x{n}"} for n in range(start, min(start + 4000, 5000))]
        act("rows.filter", df, {"conditions": texts, "match": "any"})
    assert len(rows_plugin._KINDS) == rows_plugin._KINDS_KEPT and "x4999" in rows_plugin._KINDS


def test_values_at_the_limits_of_decimal_numbers_take_no_query_each(act, monkeypatch):
    """0 in each of its forms (-0, 0,0, 0e5, 0e5 €), the words inf and nan, and numbers of more digits
    than a decimal number keeps for sure (1234567890123456) are checked for a column of decimal
    numbers without a query for each value: 4,000 of them in Filter rows, Fill empty values or
    Replace took 3 to 15 s. Only a value that its decimal number doesn't hold takes one, and it still
    stops the step: 1e-400 (it becomes 0), 9007199254740993 (it becomes 9007199254740992)."""
    queries = []
    select = pl.DataFrame.select
    monkeypatch.setattr(pl.DataFrame, "select", lambda self, *a, **k: queries.append(1) or select(self, *a, **k))
    limits = ["0", "-0", "+0", "0,0", "0.00", "0e5", "-0E-5", " 0 ", "0e5 €", "0e5-", "inf", "-Infinity", "nan"]
    values = [limits[k % len(limits)] if k % 2 else str(1234567890123456 + k) for k in range(1000)]
    one = pl.DataFrame({"V": [0.0, 1234567890123456.0, 1.5]})
    wide = pl.DataFrame({f"c{k}": pl.Series([None, 1.5], dtype=pl.Float64) for k in range(1000)})
    steps = [
        ("rows.filter", one, {"conditions": [{"column": "V", "operator": "=", "value": v} for v in values], "match": "any"}),
        ("rows.filter", one, {"conditions": [{"column": "V", "operator": "in", "value": "; ".join(values)}]}),
        ("rows.fill", wide, {"columns": wide.columns, "method": "value", "value": "-0e5"}),
        ("rows.fill", wide, {"columns": wide.columns, "method": "value", "value": "1234567890123456"}),
        ("text.replace", one, {"columns": ["V"], "match": "whole", "replacements": [{"find": v, "replace": "7"} for v in values]}),
        ("text.replace", one, {"columns": ["V"], "match": "whole", "replacements": [{"find": "1,5", "replace": v} for v in values]}),
    ]
    results = []
    for action, df, params in steps:
        queries.clear()
        results.append(act(action, df, params).row(0)[:2])
        assert len(queries) < 10, action  # a few for the step, none for each value
    assert results == [(0.0,), (0.0,), (-0.0, -0.0), (1234567890123456.0,) * 2, (7.0,), (0.0,)]
    for text, message in (("-1e-400", "too close to 0"), ("9007199254740993", "more digits than a decimal number keeps")):
        for action, df, params in (
            ("rows.filter", one, {"conditions": [{"column": "V", "operator": "=", "value": text}]}),
            ("rows.fill", wide, {"columns": ["c0"], "method": "value", "value": text}),
            ("text.replace", one, {"columns": ["V"], "match": "whole", "replacements": [{"find": text, "replace": "7"}]}),
        ):
            with pytest.raises(ActionError, match=message):
                act(action, df, params)


def _replaced(act, df: pl.DataFrame, pair: dict) -> tuple[pl.Series, list[str]]:
    """Column V after Replace (Whole cell value) of one pair, and the warnings."""
    ctx = StubContext()
    out = act("text.replace", df, {"columns": ["V"], "match": "whole", "replacements": [pair]}, ctx)
    return out["V"], ctx.warnings


@pytest.mark.parametrize("dtype", [pl.Decimal(38, 0), pl.Decimal(38, 37), pl.Decimal(10, 2)], ids=str)
def test_zeros_beyond_the_decimal_places_of_exact_decimals_cut_nothing(act, dtype):
    """An exact 0 with more than 38 decimal places (0e-39) stopped Replace with a panic of Polars as
    Find (no except sees one), and with Polars' words as Replace with; so did 7 with 40 zeros after
    the point, and Fill empty values stopped. Zeros beyond the column's decimal places cut nothing:
    Filter rows, Fill empty values, Find and Replace with read the value with the column's decimal
    places, and the column keeps its type. A value with other digits beyond what the column holds
    is no value of it: Filter rows and a Find of Replace find none, and Fill empty values and a
    Replace with stop the step with the same message (before 0.7.2, Replace made the column text,
    with a warning)."""
    values = pl.Series([Decimal(0), Decimal(7), Decimal(-3), None], dtype=dtype)
    df = pl.DataFrame({"V": values, "N": [0, 1, 2, 3]})
    zeros = ["0e-39", "0." + "0" * 39, "-0," + "0" * 400, "0e-400", "7." + "0" * 40, "-3," + "0" * 45, "7,00", "-30e-1"]
    for text in zeros:
        row = 0 if text.lstrip("-").startswith("0") else 1 if text.startswith("7") else 2
        assert act("rows.filter", df, {"conditions": [{"column": "V", "operator": "=", "value": text}]})["N"].to_list() == [row]
        assert act("rows.filter", df, {"conditions": [{"column": "V", "operator": "in", "value": f"{text}; 99"}]})["N"].to_list() == [row]
        filled = act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})["V"]
        assert filled.dtype == dtype and filled[3] == values[row], text
        found, warnings = _replaced(act, df, {"find": text, "replace": "5"})
        assert found.dtype == dtype and found.to_list() == [5 if n == row else v for n, v in enumerate(values)] and not warnings
        written, warnings = _replaced(act, df, {"find": "7", "replace": text})
        assert written.dtype == dtype and written[1] == values[row] and not warnings
    for text in ("1e-39", "0." + "0" * 39 + "1", "7." + "0" * 39 + "1"):
        assert act("rows.filter", df, {"conditions": [{"column": "V", "operator": "=", "value": text}]}).height == 0
        with pytest.raises(ActionError, match=f"^'{re.escape(text)}' has too many digits for column 'V'"):
            act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})
        found, warnings = _replaced(act, df, {"find": text, "replace": "5"})
        assert found.dtype == dtype and found.to_list() == values.to_list() and not warnings
        with pytest.raises(ActionError, match=f"^Replace with: '{re.escape(text)}' has too many digits for column 'V'"):
            _replaced(act, df, {"find": "7", "replace": text})


@pytest.mark.parametrize("zeros", [38, 39, 40, 100])
@pytest.mark.parametrize("dtype", [pl.Decimal(38, 2), pl.Decimal(10, 0)], ids=str)
def test_replace_takes_a_zero_with_many_decimal_places(act, dtype, zeros):
    """From 39 zeros after the point, Find stopped with a panic of Polars and Replace with with
    "scale must be less than or equal to precision"."""
    df = pl.DataFrame({"V": pl.Series([Decimal(0), Decimal(5), None], dtype=dtype)})
    for find, new, expected in (("0." + "0" * zeros, "7", [7, 5, None]), (f"0e-{zeros}", "7", [7, 5, None]), ("5", "0." + "0" * zeros, [0, 0, None])):
        column, warnings = _replaced(act, df, {"find": find, "replace": new})
        assert column.dtype == dtype and column.to_list() == expected and not warnings


@pytest.mark.parametrize(
    ("dtype", "largest", "beyond", "wider"),
    [
        (pl.Decimal(10, 2), ["99999999,99", "-99999999.990"], ["100000000", "-100000000,00"], pl.Decimal(11, 2)),
        (pl.Decimal(38, 37), ["9," + "9" * 37, "-9." + "9" * 37 + "0" * 5], ["10", "-10," + "0" * 40], None),
    ],
    ids=["10,2", "38,37"],
)
def test_replace_with_takes_exact_decimals_up_to_the_digits_of_the_column(act, dtype, largest, beyond, wider):
    """The largest values of a column of exact decimals fit, also with zeros after them. One digit
    more before the decimal point gives the column that digit, as Fill empty values does, up to 38
    digits; beyond them the step stops with the message of Fill (before 0.7.2, the column became
    text, with a warning)."""
    df = pl.DataFrame({"V": pl.Series([Decimal(7), None], dtype=dtype)})
    for text in largest:
        column, warnings = _replaced(act, df, {"find": "7", "replace": text})
        assert column.dtype == dtype and column[0] == Decimal(text.replace(",", ".")) and not warnings
    for text in beyond:
        if wider is None:
            message = f"'{text}' has too many digits for column 'V': an exact decimal holds 38, decimal places included"
            with pytest.raises(ActionError, match=f"^{re.escape('Replace with: ' + message)}$"):
                _replaced(act, df, {"find": "7", "replace": text})
            with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
                act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})
            continue
        column, warnings = _replaced(act, df, {"find": "7", "replace": text})
        assert column.dtype == wider and column.to_list() == [Decimal(text.replace(",", ".")), None] and not warnings
        assert act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})["V"].dtype == wider


def test_exact_decimals_keep_their_digits_and_zero_fits_every_column(act):
    """Replace with a value of more than 28 digits whose last ones are beyond the column's decimal
    places wrote it cut in 0.7.0, without a warning (1234567890123456789012345678.9 was ...679 in a column of
    whole numbers): the column gets the decimal places that the value needs, as Fill empty values
    gives them, and the value keeps all its digits; a Find of it finds no cell (in 0.7.1, the
    column became text, with a warning). In a column of decimal places only (38 of 38), 0 is a
    value (in 0.7.0, the column became text "because '0' has more digits than ... hold")."""
    for dtype, text, wider in (
        (pl.Decimal(38, 0), "1234567890123456789012345678.9", pl.Decimal(38, 1)),
        (pl.Decimal(38, 2), "1234567890123456789012345678.901", pl.Decimal(38, 3)),
    ):
        df = pl.DataFrame({"V": pl.Series([Decimal(7), None], dtype=dtype)})
        column, warnings = _replaced(act, df, {"find": "7", "replace": text})
        assert column.dtype == wider and column.to_list() == [Decimal(text), None] and not warnings
        assert act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})["V"].dtype == wider
        column, warnings = _replaced(act, df, {"find": text, "replace": "5"})
        assert column.dtype == dtype and column.to_list() == [7, None] and not warnings
    places = pl.Series([Decimal(0), Decimal("0.5"), Decimal("-0.25"), None], dtype=pl.Decimal(38, 38))
    df = pl.DataFrame({"V": places})
    for pair, expected in (
        ({"find": "0", "replace": "0,5"}, ["0.5", "0.5", "-0.25", None]),
        ({"find": "-0,25", "replace": "0e-50"}, ["0", "0.5", "0", None]),
        ({"find": "0e-39", "replace": "0,1"}, ["0.1", "0.5", "-0.25", None]),
    ):
        column, warnings = _replaced(act, df, pair)
        assert column.dtype == places.dtype and column.to_list() == [None if v is None else Decimal(v) for v in expected]
        assert not warnings
    assert act("rows.fill", df, {"columns": ["V"], "method": "value", "value": "0e-39"})["V"][3] == 0


@pytest.mark.parametrize("dtype", [pl.Float64, pl.Float32], ids=str)
def test_a_zero_with_its_exponent_before_a_currency_sign_or_a_minus_is_0(act, dtype):
    """0e5 €, 0e5- and 0e1 1 are 0, as in 0.7.0 (a number is read without spaces and currency signs,
    with its minus first: the digits of its exponent are none of the number's), and so is 0e5 with a
    control character after it in Replace, as in Filter rows: they stopped the step as "too close to
    0 for a decimal number". 1e-400 € still does."""
    df = pl.DataFrame({"V": pl.Series([None, 0.0, 1.5, 7.0], dtype=dtype)})
    for text in ["0e5 €", "0e5€", "0e5$", "0e-5 €", "0,0e5 €", "0e5-", "0E5-", "0e5 -", "0e1 1", "0e5\x1c"]:
        assert act("rows.filter", df, {"conditions": [{"column": "V", "operator": "=", "value": text}]})["V"].to_list() == [0.0]
        assert act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})["V"].to_list() == [0.0, 0.0, 1.5, 7.0]
        assert _replaced(act, df, {"find": text, "replace": "7"})[0].to_list() == [None, 7.0, 1.5, 7.0]
        assert _replaced(act, df, {"find": "1,5", "replace": text})[0].to_list() == [None, 0.0, 0.0, 7.0]
    for action, params in (
        ("rows.filter", {"conditions": [{"column": "V", "operator": "=", "value": "1e-400 €"}]}),
        ("rows.fill", {"columns": ["V"], "method": "value", "value": "1e-400 €"}),
        ("text.replace", {"columns": ["V"], "match": "whole", "replacements": [{"find": "1e-400 €", "replace": "7"}]}),
        ("text.replace", {"columns": ["V"], "match": "whole", "replacements": [{"find": "7", "replace": "1e-400 €"}]}),
    ):
        with pytest.raises(ActionError, match="'1e-400 €' is too close to 0 for a decimal number"):
            act(action, df, params)


@pytest.mark.parametrize(
    ("dtype", "largest", "too_long"),
    [
        (pl.Decimal(38, 0), Decimal("9" * 38), "0,5"),
        (pl.Decimal(38, 2), Decimal("9" * 36 + ".99"), "0,001"),
        (pl.Decimal(38, 38), Decimal("-0." + "9" * 38), "7"),
    ],
    ids=["38,0", "38,2", "38,38"],
)
def test_fill_takes_values_next_to_the_largest_of_exact_decimals(act, dtype, largest, too_long):
    """A column with a value of all the digits of its type (38 nines) took no value in Fill empty
    values, not even 0: "'0' has too many decimal places for the values of column 'V'" (the value was
    rounded to 28 digits, to 10^38). The column keeps its type; a value with more decimal places than
    the column's values leave room for still stops the step."""
    df = pl.DataFrame({"V": pl.Series([largest, None], dtype=dtype)})
    for text in ("0", "7", "0e-39"):
        if text == "7" and dtype.scale == 38:  # no room for a digit before the decimal point
            continue
        filled = act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})["V"]
        assert filled.dtype == dtype and filled.to_list() == [largest, Decimal(text)]
    with pytest.raises(ActionError, match=f"^'{too_long}' has too (many decimal places for the values of|many digits for) column 'V'"):
        act("rows.fill", df, {"columns": ["V"], "method": "value", "value": too_long})
    if dtype.scale == 0:  # rounded to 28 digits, -(10^37 - 1) and 10^37 are as long: the one that is too long is named
        df = pl.DataFrame({"V": pl.Series([-(10**37 - 1), 10**37, None], dtype=pl.Decimal(38, 0))})
        with pytest.raises(ActionError, match=rf"^'0,5' has too many decimal places .* \(e.g. 1{'0' * 37}\)"):
            act("rows.fill", df, {"columns": ["V"], "method": "value", "value": "0,5"})


@pytest.mark.parametrize(
    ("dtype", "text"),
    [(pl.Decimal(38, 38), "0." + "9" * 38 + "5"), (pl.Decimal(38, 0), "9" * 38 + ".5"), (pl.Decimal(38, 2), "9" * 36 + ".995")],
    ids=["38,38", "38,0", "38,2"],
)
def test_a_value_that_rounds_to_one_digit_more_than_exact_decimals_hold_is_none_of_them(act, dtype, text):
    """With the column's decimal places, these values would round up to 39 digits: they are no value
    of the column. A Find of one finds no cell; a Replace with stops with the message of Fill empty
    values, as any value with more digits than an exact decimal holds (before 0.7.2, Replace made the
    column text, with a warning)."""
    df = pl.DataFrame({"V": pl.Series([Decimal(0), None], dtype=dtype)})
    column, warnings = _replaced(act, df, {"find": text, "replace": "0"})
    assert column.dtype == dtype and column.to_list() == [0, None] and not warnings
    message = f"'{text}' has too many digits for column 'V': an exact decimal holds 38, decimal places included"
    with pytest.raises(ActionError, match=f"^{re.escape('Replace with: ' + message)}$"):
        _replaced(act, df, {"find": "0", "replace": text})
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        act("rows.fill", df, {"columns": ["V"], "method": "value", "value": text})


@pytest.mark.parametrize(
    ("dtype", "beyond"), [(pl.Decimal(38, 38), ["1", "-1"]), (pl.Decimal(38, 0), ["1e38"]), (pl.Decimal(38, 2), ["1e36", "-1e36"])],
    ids=["38,38", "38,0", "38,2"],
)
def test_is_one_of_finds_no_value_that_exact_decimals_cant_hold(act, dtype, beyond):
    """10^(38 - decimal places) is one digit more than the column holds: no cell has it."""
    df = pl.DataFrame({"V": pl.Series([Decimal(0), None], dtype=dtype)})
    for value in beyond:
        conditions = [{"column": "V", "operator": "in", "value": f"{value}; 0"}]
        assert act("rows.filter", df, {"conditions": conditions}).height == 1  # the 0
        conditions = [{"column": "V", "operator": "in", "value": value}]
        assert act("rows.filter", df, {"conditions": conditions}).height == 0
        conditions = [{"column": "V", "operator": "not_in", "value": value}]
        assert act("rows.filter", df, {"conditions": conditions}).height == 2


def test_the_list_covers_the_kinds_of_typed_numbers():
    """Each kind of typed number is in the list, and the file has a result for each of them."""
    golden = json.loads(GOLDEN.read_text(encoding="ascii"))["results"]
    assert set(golden) == set(COLUMNS)
    assert all(set(by_text) == set(TEXTS) for by_text in golden.values())
    for kind in ("1,5", "1.5", "1.000", "1,234.5", "1e3", "1e400", "", "x", "€7", "18446744073709551615"):
        assert kind in TEXTS


_SMALL_NUMBERS = """
import polars as pl

from tafl.api import action


@action("my.small_numbers", "Small numbers")
def small_numbers(df, p, ctx):
    return pl.DataFrame({"V": pl.Series([1.5, None, 0.1], dtype=pl.Float32)})
"""


def test_a_plugins_decimal_numbers_of_32_bits_take_typed_numbers_of_their_range(tmp_path):
    """A plugin's column of decimal numbers of 32 bits (Float32): Fill empty values, Filter rows (> and
    is one of) and Replace (Find and Replace with) take a typed number up to the largest of 32 bits,
    down to the smallest that keeps its digits, and with as many digits as it keeps; beyond, the step
    stops with a message that names the limits of 32 bits. Before, 3.5e38 became infinity, 1e-46
    became 0 and 16777217 became 16777216, without a message."""
    (tmp_path / "small.py").write_text(_SMALL_NUMBERS, encoding="utf-8")
    registry = Registry()
    registry.load_builtin()
    registry.load_folder(tmp_path)
    assert not registry.errors, registry.errors
    df = registry.actions["my.small_numbers"](None, {}, StubContext())
    assert df.schema["V"] == pl.Float32

    def step(action_id, params):
        return lambda text: registry.actions[action_id](df, params(text), StubContext())

    steps = {
        "fill": step("rows.fill", lambda text: {"columns": ["V"], "method": "value", "value": text}),
        "filter": step("rows.filter", lambda text: {"conditions": [{"column": "V", "operator": ">", "value": text}]}),
        "one of": step("rows.filter", lambda text: {"conditions": [{"column": "V", "operator": "in", "value": f"{text}; 7"}]}),
        "find": step("text.replace", lambda text: {"columns": ["V"], "match": "whole", "replacements": [{"find": text, "replace": "7"}]}),
        "new": step("text.replace", lambda text: {"columns": ["V"], "match": "whole", "replacements": [{"find": "", "replace": text}]}),
    }
    for text, value in (("3,4028235e38", 3.4028234663852886e38), ("-3,4028235e38", -3.4028234663852886e38),
                        ("1,1754944e-38", 1.1754943508222875e-38), ("1234567", 1234567.0), ("0", 0.0)):  # fmt: skip
        assert steps["fill"](text)["V"].to_list()[1] == value
        assert steps["new"](text)["V"].to_list()[1] == value
        for name in ("filter", "one of", "find"):
            assert steps[name](text).schema["V"] == pl.Float32, (name, text)
    for text, words in (("3,4028236e38", "too big for"), ("-1e39", "too big for"), ("1,1754942e-38", "too close to 0 for"),
                        ("1e-46", "too close to 0 for")):  # fmt: skip
        for run in steps.values():
            with pytest.raises(ActionError, match=f"'{re.escape(text)}' is {words} a decimal number of 32 bits"):
                run(text)
    for run in steps.values():
        with pytest.raises(ActionError, match=r"'16777217' has more digits than a decimal number of 32 bits keeps \(about 7\), so "):
            run("16777217")

