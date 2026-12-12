"""Long (tidy) reshaping of a wide ``get_data`` result.

:func:`to_long` turns one wide table into one row per cell: a column
per axis dimension (member name in ``{dim}``, code in ``{dim}_code``),
a ``value`` column, and — for an Időszak (canonical ``time``) level —
a ``{dim}_period`` column with a proper period (``int`` year for
``YYYY``; ``"YYYYQN"`` for quarters; ``"YYYYH1"``/``"YYYYH2"`` for
half-years; ``"YYYY-MM"`` for months; ``"YYYY-01:YYYY-MM"`` for a
cumulative ``YYYY-01MM``). Rows with a NaN value are kept (a missing
cell is data, not an artefact).

How the mapping works
---------------------
* **Value columns are mapped positionally**, not by parsing headers:
  the wide table's value columns follow the CrossJoin product order
  of ``df.attrs["columns"]``, so the *i*-th value column is the
  *i*-th combination. Header text is never parsed (it is truncated
  and merged-cell prone).
* **Row-dimension values are mapped by name**: the wide table's row
  headers are member *names* (merged cells forward-filled). Each name
  is looked up in the cube's member inventory for that dimension
  (exact code, or folded-exact unique name); a name with no match
  keeps its name and gets a missing code (NaN) — it is never guessed.
* Requires the ``df.attrs`` metadata ``get_data`` attaches
  (``cube``, ``rows``, ``columns``, ``row_dimensions``,
  ``column_dimensions``); without it a :class:`ValidationError` is
  raised. If the wide table lost a value column (``clean_result``
  drops all-NaN columns, so a fully-empty combination disappears),
  the positional mapping no longer holds and a
  :class:`ScrapingError` is raised instead of reshaping wrongly.
"""
import itertools
import re

import pandas as pd

from .errors import ScrapingError, ValidationError
from .inventory import load_member_inventory
from .naming import canonical_of, fold

_YEAR_RE = re.compile(r"^(\d{4})$")
_QUARTER_RE = re.compile(r"^(\d{4})-N([1-4])$")
_HALF_RE = re.compile(r"^(\d{4})-F([12])$")
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_CUMULATIVE_RE = re.compile(r"^(\d{4})-01(0[2-9]|1[0-2])$")


def period_of(code):
    """Proper period for an Időszak code (or the code itself).

    ``"2015"`` -> ``2015`` (int); ``"2020-N3"`` -> ``"2020Q3"``;
    ``"2020-F1"`` -> ``"2020H1"``; ``"2021-05"`` -> ``"2021-05"``;
    ``"2024-0106"`` -> ``"2024-01:2024-06"``. Anything else is
    returned unchanged.
    """
    s = str(code).strip()
    m = _YEAR_RE.match(s)
    if m:
        return int(m.group(1))
    m = _QUARTER_RE.match(s)
    if m:
        return f"{m.group(1)}Q{m.group(2)}"
    m = _HALF_RE.match(s)
    if m:
        return f"{m.group(1)}H{m.group(2)}"
    m = _MONTH_RE.match(s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = _CUMULATIVE_RE.match(s)
    if m:
        return f"{m.group(1)}-01:{m.group(1)}-{m.group(2)}"
    return s


def _name_to_code_map(cube_members, dimension):
    """Folded member name -> code for one dimension (unique names only)."""
    rows = cube_members[cube_members["dimension_name"] == dimension]
    mapping = {}
    ambiguous = set()
    exact = {}
    exact_ambiguous = set()
    for _, r in rows.iterrows():
        key = fold(r["member_name"])
        code = str(r["member_code"])
        if key in mapping and mapping[key] != code:
            ambiguous.add(key)
        else:
            mapping[key] = code
        name = str(r["member_name"]).strip()
        if name in exact and exact[name] != code:
            exact_ambiguous.add(name)
        else:
            exact[name] = code
    for key in ambiguous:
        del mapping[key]
    for name in exact_ambiguous:
        del exact[name]
    by_code = {str(r["member_code"]): str(r["member_code"])
               for _, r in rows.iterrows()}
    return mapping, by_code, exact


def to_long(df, data_dir=None):
    """Reshape a wide ``get_data`` result to long (tidy) form.

    One row per cell. Columns: for each row dimension then each
    column dimension, ``{dim}`` (member name) and ``{dim}_code``
    (member code), plus ``{dim}_period`` after a time dimension's
    code column; finally ``value``. ``df.attrs`` is carried over
    with ``format="long"`` added.
    """
    attrs = getattr(df, "attrs", None) or {}
    for key in ("cube", "rows", "columns", "row_dimensions",
                "column_dimensions"):
        if key not in attrs:
            raise ValidationError(
                f"to_long() needs get_data() metadata (missing "
                f"df.attrs[{key!r}]); pass a DataFrame returned by "
                "get_data().")
    row_levels = attrs["rows"]
    col_levels = attrs["columns"]
    row_dims = attrs["row_dimensions"]
    col_dims = attrs["column_dimensions"]
    for key, levels, dims in (("rows", row_levels, row_dims),
                              ("columns", col_levels, col_dims)):
        if (not isinstance(levels, (list, tuple))
                or not isinstance(dims, (list, tuple))
                or len(levels) != len(dims)
                or any(not isinstance(lv, (list, tuple)) or not lv
                       for lv in levels)
                or any(not isinstance(d, (list, tuple)) or len(d) != 1
                       for d in dims)):
            raise ValidationError(
                f"to_long() metadata is malformed: df.attrs[{key!r}] "
                "must be a list of non-empty member levels with a "
                "matching one-dimension-per-level list; pass a "
                "DataFrame returned by get_data().")
    all_dims = [d[0] for d in row_dims] + [d[0] for d in col_dims]
    if len(set(all_dims)) != len(all_dims):
        raise ValidationError(
            f"to_long() metadata repeats a dimension {all_dims}; "
            "each dimension may appear in only one axis level.")
    if "value" in all_dims:
        raise ValidationError(
            "to_long() cannot label a dimension named 'value' "
            "(it would collide with the value column).")
    n_row = len(row_dims)
    if len(df.columns) < n_row:
        raise ScrapingError(
            "Cannot reshape to long form: the wide table has fewer "
            f"columns ({len(df.columns)}) than row dimensions ({n_row}).")
    combos = list(itertools.product(*col_levels)) if col_levels else [()]
    value_cols = list(df.columns[n_row:])
    if len(value_cols) != len(combos):
        raise ScrapingError(
            "Cannot reshape to long form: the wide table has "
            f"{len(value_cols)} value columns but the query has "
            f"{len(combos)} column combinations (a fully-empty "
            "combination was probably dropped from the export). "
            "Reshape the wide table yourself, or re-run the query.")
    cube_members = load_member_inventory(data_dir)
    cube_members = cube_members[cube_members["cube_code"] == attrs["cube"]]

    # Row-dimension name -> code maps (one per row level).
    row_maps = []
    for level_dims in row_dims:
        if len(level_dims) != 1:
            raise ScrapingError(
                "Cannot reshape to long form: a row level spans "
                f"{len(level_dims)} dimensions {level_dims}.")
        row_maps.append(_name_to_code_map(cube_members, level_dims[0]))
    # Column-dimension code -> name maps (one per column level).
    col_maps = []
    for level, level_dims in zip(col_levels, col_dims):
        if len(level_dims) != 1:
            raise ScrapingError(
                "Cannot reshape to long form: a column level spans "
                f"{len(level_dims)} dimensions {level_dims}.")
        dim = level_dims[0]
        rows = cube_members[cube_members["dimension_name"] == dim]
        col_maps.append({str(r["member_code"]): str(r["member_name"])
                         for _, r in rows.iterrows()})

    wide = df.reset_index(drop=True)
    row_dim_cols = list(wide.columns[:n_row])
    # Merged-cell headers: the year (etc.) shows only on the first
    # row of each group — forward-fill the row-dimension columns.
    if row_dim_cols:
        wide[row_dim_cols] = wide[row_dim_cols].ffill()

    out_rows = []
    for _idx, wrow in enumerate(wide.itertuples(index=False, name=None)):
        wrow = list(wrow)
        row_cells = []  # (dim, name, code, period-or-None) per row level
        for i, level_dims in enumerate(row_dims):
            dim = level_dims[0]
            raw = wrow[i]
            name = "" if pd.isna(raw) else str(raw).strip()
            mapping, by_code, exact = row_maps[i]
            if name in by_code:
                code, disp = name, name
            elif name in exact:
                code, disp = exact[name], name
            elif fold(name) in mapping:
                code, disp = mapping[fold(name)], name
            else:
                code, disp = None, name
            row_cells.append((dim, disp, code))
        for vi, combo in enumerate(combos):
            cells = list(row_cells)
            for j, (code, level_dims) in enumerate(zip(combo, col_dims)):
                dim = level_dims[0]
                name = col_maps[j].get(str(code), str(code))
                cells.append((dim, name, str(code)))
            record = {}
            for dim, name, code in cells:
                record[dim] = name
                record[f"{dim}_code"] = code
                if canonical_of(dim) == "time":
                    record[f"{dim}_period"] = (
                        period_of(code) if code is not None else None)
            record["value"] = wrow[n_row + vi]
            out_rows.append(record)
    if not out_rows:
        cols = []
        for dim in [d[0] for d in row_dims] + [d[0] for d in col_dims]:
            cols += [dim, f"{dim}_code"]
            if canonical_of(dim) == "time":
                cols.append(f"{dim}_period")
        cols.append("value")
        long_df = pd.DataFrame(columns=cols)
    else:
        long_df = pd.DataFrame(out_rows)
    new_attrs = dict(attrs)
    new_attrs["format"] = "long"
    long_df.attrs = new_attrs
    return long_df
