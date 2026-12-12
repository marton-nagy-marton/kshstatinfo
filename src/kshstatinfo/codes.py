"""Code compilers: build member codes from meaning, not from the inventory.

The site's member codes follow grammars that can be *compiled* from
their structure (dates, regions, counties, the canonical sex codes),
so a query for a year or a county that no swept cube happens to list
yet still works. Compilers are pure functions — no HTTP, no inventory
reads — and they raise :class:`ValidationError` on impossible input
(``2020Q5``, month 13, a reversed range) before any request is made.

Compiled codes and the inventory
--------------------------------
Compilers return :class:`CompiledMember`, a ``str`` subclass. When a
compiled code *is* in the cube's inventory it resolves exactly like
any code. When it is *absent* (e.g. ``years(2018, 2020)`` for a cube
whose Időszak starts in 2019), ``get_data`` warns and proceeds with
``allow_unknown=True`` semantics **for that member only** — the code
is grammatically valid, so it is probably a real member the inventory
just has not recorded yet. Pass ``allow_compiled=False`` to
``get_data`` to restore strict inventory-only behaviour for compiled
codes too. ``allow_unknown=True`` implies ``allow_compiled=True``.

Table/tree lookups are *not* compiled: :func:`countries`,
:func:`teaor`, :func:`districts_of`, :func:`settlements_of` and the
cube-aware :func:`sexes` read the bundled tables/inventory and return
plain strings, so they follow the normal ``allow_unknown`` rules.

Date codes (site grammar, verified against the sweep)
-----------------------------------------------------
* year: ``YYYY`` (e.g. ``"2015"``)
* quarter: ``YYYY-N1`` .. ``YYYY-N4`` (e.g. ``"2020-N3"``)
* half-year: ``YYYY-F1`` / ``YYYY-F2`` (site uses ``F`` for félév;
  the compilers also accept ``H`` on input)
* month: ``YYYY-MM`` (e.g. ``"2021-01"``)
* cumulative month: ``YYYY-01MM`` — January through month ``MM``
  (e.g. ``"2024-0106"`` = January–June 2024)

Regions/counties (verified against the sweep)
---------------------------------------------
* regions: ``064_01`` .. ``064_09`` plus ``064_11`` (Budapest régió)
  and ``064_12`` (Pest régió) — the site's Terület dimension breaks
  Közép-Magyarország out in some cubes. Region names on the site
  carry a parenthetical county list (``"Közép-Magyarország (Budapest,
  Pest megye)"``); the compilers use the short name.
* counties: ``T03_01`` .. ``T03_22`` (Budapest, the 19 counties,
  ``T03_21`` "Országhatáron kívüli tevékenység",
  ``T03_22`` "Az ország területre nem bontható adatai"). County names
  vary on the site (``megye`` vs ``vármegye``; ``Csongrád`` vs
  ``Csongrád-Csanád``); matching strips those suffixes and accepts
  ``"Csongrád"`` for ``T03_06``.
"""
import numbers
import re
from datetime import date

import pandas as pd

from .errors import (
    AmbiguousMemberError,
    UnknownMemberError,
    ValidationError,
)
from .naming import dimension_names_for, fold
from .resolve import (CompiledMember, _format_candidates,
                      closest_matches, resolve_cube)


# ------------------------------------------------------------------ dates

def _validate_int(value, what):
    # numbers.Integral covers numpy integers (years pulled from a
    # DataFrame are np.int64); bool is excluded explicitly.
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValidationError(f"{what} must be an integer, got {value!r}.")
    return int(value)


def _validate_year(value, what):
    """A year in the site's ``YYYY`` grammar: 1000-9999.

    No *plausible* range is hard-coded (the sweep spans 1986-2026
    and grows), but a year outside four digits cannot form a
    grammatically valid code, so it is rejected instead of being
    compiled into a bogus ``CompiledMember`` that would warn-and-
    proceed in ``get_data``.
    """
    year = _validate_int(value, what)
    if year < 1000 or year > 9999:
        raise ValidationError(
            f"{what} year must be a four-digit year (1000-9999), "
            f"got {value!r}.")
    return year


def years(a, b=None):
    """Year codes ``YYYY`` for the inclusive range ``a``..``b``.

    ``years(2015, 2024)`` -> ``["2015", ..., "2024"]``;
    ``years(2020)`` -> ``["2020"]``. No plausible year range is
    hard-coded — the sweep's Időszak spans 1986–2026 and grows —
    but years must be four-digit (the site's ``YYYY`` grammar).
    """
    a = _validate_year(a, "years(a)")
    b = a if b is None else _validate_year(b, "years(b)")
    if a > b:
        raise ValidationError(f"Reversed year range: {a} > {b}.")
    return [CompiledMember(str(y)) for y in range(a, b + 1)]


def year_range(a, b=None):
    """Alias for :func:`years`."""
    return years(a, b)


_QUARTER_RE = re.compile(r"^(\d{4})[ -]?[Qq]([1-4])$")
_HALF_RE = re.compile(r"^(\d{4})[ -]?[HhFf]([12])$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{1,2})$")
_CUMULATIVE_RE = re.compile(r"^(\d{4})-01(\d{2})$")


def _parse_quarter(spec, what="quarter"):
    if isinstance(spec, tuple) and len(spec) == 2:
        y, q = spec
        y = _validate_year(y, f"{what} year")
        q = _validate_int(q, f"{what} quarter")
        if q not in (1, 2, 3, 4):
            raise ValidationError(
                f"Quarter must be 1-4, got {q!r} in {spec!r}.")
        return y, q
    m = _QUARTER_RE.match(str(spec).strip())
    if not m:
        raise ValidationError(
            f"{what} must look like '2020Q1' or (2020, 1), got {spec!r}.")
    return _validate_year(int(m.group(1)), f"{what} year"), int(m.group(2))


def _parse_half(spec, what="half-year"):
    if isinstance(spec, tuple) and len(spec) == 2:
        y, h = spec
        y = _validate_year(y, f"{what} year")
        h = _validate_int(h, f"{what} half")
        if h not in (1, 2):
            raise ValidationError(
                f"Half-year must be 1-2, got {h!r} in {spec!r}.")
        return y, h
    m = _HALF_RE.match(str(spec).strip())
    if not m:
        raise ValidationError(
            f"{what} must look like '2020H1' or (2020, 1), got {spec!r}.")
    return _validate_year(int(m.group(1)), f"{what} year"), int(m.group(2))


def _parse_month(spec, what="month"):
    if isinstance(spec, tuple) and len(spec) == 2:
        y, mo = spec
        y = _validate_year(y, f"{what} year")
        mo = _validate_int(mo, f"{what} month")
        if mo < 1 or mo > 12:
            raise ValidationError(
                f"Month must be 1-12, got {mo!r} in {spec!r}.")
        return y, mo
    m = _MONTH_RE.match(str(spec).strip())
    if not m:
        raise ValidationError(
            f"{what} must look like '2021-01' or (2021, 1), got {spec!r}.")
    mo = int(m.group(2))
    if mo < 1 or mo > 12:
        raise ValidationError(f"Month must be 1-12, got {spec!r}.")
    return _validate_year(int(m.group(1)), f"{what} year"), mo


def quarters(a, b=None):
    """Quarter codes ``YYYY-Nq`` for the inclusive range ``a``..``b``.

    Each bound is ``'2020Q1'`` (also ``'2020-Q1'`` / ``'2020q1'``) or
    a ``(2020, 1)`` tuple. ``quarters('2020Q1', '2020Q4')`` ->
    ``["2020-N1", "2020-N2", "2020-N3", "2020-N4"]``.
    """
    y1, q1 = _parse_quarter(a, "quarters(a)")
    y2, q2 = (y1, q1) if b is None else _parse_quarter(b, "quarters(b)")
    if (y1, q1) > (y2, q2):
        raise ValidationError(f"Reversed quarter range: {a!r} > {b!r}.")
    out, y, q = [], y1, q1
    while (y, q) <= (y2, q2):
        out.append(CompiledMember(f"{y}-N{q}"))
        q += 1
        if q == 5:
            y, q = y + 1, 1
    return out


def half_years(a, b=None):
    """Half-year codes ``YYYY-F1`` / ``YYYY-F2`` for ``a``..``b``.

    Each bound is ``'2020H1'`` (also ``'2020F1'``, ``'2020-H1'``) or a
    ``(2020, 1)`` tuple. The site spells half-years with ``F``
    (félév); ``H`` is accepted on input and normalised to ``F``.
    """
    y1, h1 = _parse_half(a, "half_years(a)")
    y2, h2 = (y1, h1) if b is None else _parse_half(b, "half_years(b)")
    if (y1, h1) > (y2, h2):
        raise ValidationError(f"Reversed half-year range: {a!r} > {b!r}.")
    out, y, h = [], y1, h1
    while (y, h) <= (y2, h2):
        out.append(CompiledMember(f"{y}-F{h}"))
        h += 1
        if h == 3:
            y, h = y + 1, 1
    return out


def months(a, b=None):
    """Month codes ``YYYY-MM`` for the inclusive range ``a``..``b``.

    Each bound is ``'2021-01'`` or a ``(2021, 1)`` tuple.
    ``months('2021-01', '2021-06')`` ->
    ``["2021-01", ..., "2021-06"]``.
    """
    y1, m1 = _parse_month(a, "months(a)")
    y2, m2 = (y1, m1) if b is None else _parse_month(b, "months(b)")
    if (y1, m1) > (y2, m2):
        raise ValidationError(f"Reversed month range: {a!r} > {b!r}.")
    out, y, m = [], y1, m1
    while (y, m) <= (y2, m2):
        out.append(CompiledMember(f"{y}-{m:02d}"))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def cumulative_months(year, up_to):
    """Cumulative-month codes ``YYYY-01MM`` for one year.

    ``cumulative_months(2024, 6)`` -> ``["2024-0102", "2024-0103",
    "2024-0104", "2024-0105", "2024-0106"]`` — January through June,
    January through May, and so on. ``up_to`` must be 2..12 (January
    alone is just the month code ``"2024-01"``, not a cumulative one).
    """
    year = _validate_year(year, "cumulative_months(year)")
    if isinstance(up_to, str) and re.fullmatch(r"\d{1,2}", up_to.strip()):
        up_to = int(up_to.strip())
    up_to = _validate_int(up_to, "cumulative_months(up_to)")
    if up_to < 2 or up_to > 12:
        raise ValidationError(
            f"cumulative_months(up_to) must be 2-12, got {up_to!r}.")
    return [CompiledMember(f"{year}-01{m:02d}")
            for m in range(2, up_to + 1)]


_LAST_YEARS_RE = re.compile(r"^last\s+(\d+)\s+years?$", re.IGNORECASE)


def periods(spec):
    """Compile one period spec to member codes.

    Accepted forms (each returns the inclusive range of codes):

    * ``"2015:2024"`` — years; ``"2020Q1:2023Q4"`` — quarters;
      ``"2021-01:2021-06"`` — months; ``"2020H1:2020H2"`` —
      half-years; ``"2024-0102:2024-0106"`` — cumulative months
      (same year only — a cumulative period never spans years).
    * A single period without ``":"``: ``"2020"``, ``"2020Q1"``,
      ``"2021-05"``, ``"2020H1"``, ``"2024-0103"``.
    * ``"last N years"`` — the last N calendar years ending in the
      current year, e.g. ``"last 5 years"`` in 2026 ->
      ``["2022", ..., "2026"]``.

    Both ends of a range must have the same granularity; a mixed
    range (``"2020:2020Q4"``) raises :class:`ValidationError`.
    """
    s = str(spec).strip()
    m = _LAST_YEARS_RE.match(s)
    if m:
        n = int(m.group(1))
        if n < 1:
            raise ValidationError(
                f"'last N years' needs N >= 1, got {spec!r}.")
        current = date.today().year
        return years(current - n + 1, current)
    if ":" in s:
        left, right = s.split(":", 1)
        left, right = left.strip(), right.strip()
        kind = _period_kind(left)
        if _period_kind(right) != kind:
            raise ValidationError(
                f"Mixed-granularity period range: {spec!r} "
                f"({kind} vs {_period_kind(right)}).")
        if kind == "year":
            return years(int(left), int(right))
        if kind == "quarter":
            return quarters(left, right)
        if kind == "half":
            return half_years(left, right)
        if kind == "month":
            return months(left, right)
        if kind == "cumulative":
            y1, m1 = _parse_cumulative(left)
            y2, m2 = _parse_cumulative(right)
            if y1 != y2:
                raise ValidationError(
                    "Cumulative-month range must stay within one year: "
                    f"{spec!r}.")
            if m1 > m2:
                raise ValidationError(
                    f"Reversed cumulative-month range: {spec!r}.")
            return [CompiledMember(f"{y1}-01{m:02d}")
                    for m in range(m1, m2 + 1)]
        raise ValidationError(f"Unrecognised period spec: {spec!r}.")
    kind = _period_kind(s)
    if kind == "year":
        return years(int(s))
    if kind == "quarter":
        return quarters(s)
    if kind == "half":
        return half_years(s)
    if kind == "month":
        return months(s)
    if kind == "cumulative":
        y, m = _parse_cumulative(s)
        return [CompiledMember(f"{y}-01{m:02d}")]
    raise ValidationError(
        f"Unrecognised period spec: {spec!r}. Expected 'YYYY', "
        "'YYYYQ1', 'YYYY-MM', 'YYYY-01MM', 'YYYYH1', a 'A:B' range, "
        "or 'last N years'.")


def _parse_cumulative(spec):
    m = _CUMULATIVE_RE.match(str(spec).strip())
    if not m:
        raise ValidationError(
            f"Cumulative month must look like '2024-0106', got {spec!r}.")
    month = int(m.group(2))
    if month < 2 or month > 12:
        raise ValidationError(
            f"Cumulative month must be 02-12, got {spec!r}.")
    return _validate_year(int(m.group(1)), "cumulative month"), month


def _period_kind(spec):
    """Granularity of one period endpoint: year/quarter/half/month/cumulative."""
    s = str(spec).strip()
    if re.fullmatch(r"\d{4}", s):
        return "year"
    if _QUARTER_RE.match(s):
        return "quarter"
    if _HALF_RE.match(s):
        return "half"
    if _CUMULATIVE_RE.match(s):
        return "cumulative"
    if _MONTH_RE.match(s):
        return "month"
    return "unknown"


# -------------------------------------------------------------- geography

# (code, short name) — short names drop the parenthetical county list
# the site appends to region names. Verified against the sweep.
REGIONS = [
    ("064_01", "Közép-Magyarország"),
    ("064_02", "Közép-Dunántúl"),
    ("064_03", "Nyugat-Dunántúl"),
    ("064_04", "Dél-Dunántúl"),
    ("064_05", "Észak-Magyarország"),
    ("064_06", "Észak-Alföld"),
    ("064_07", "Dél-Alföld"),
    ("064_08", "Az ország területre nem bontható adatai"),
    ("064_09", "Országhatáron kívüli"),
    ("064_11", "Budapest régió"),
    ("064_12", "Pest régió"),
]

# (code, canonical name) — the site spells the county name with
# "megye" or "vármegye" (and "Csongrád" for "Csongrád-Csanád");
# matching strips those suffixes (see _county_key).
COUNTIES = [
    ("T03_01", "Budapest"),
    ("T03_02", "Baranya"),
    ("T03_03", "Bács-Kiskun"),
    ("T03_04", "Békés"),
    ("T03_05", "Borsod-Abaúj-Zemplén"),
    ("T03_06", "Csongrád-Csanád"),
    ("T03_07", "Fejér"),
    ("T03_08", "Győr-Moson-Sopron"),
    ("T03_09", "Hajdú-Bihar"),
    ("T03_10", "Heves"),
    ("T03_11", "Komárom-Esztergom"),
    ("T03_12", "Nógrád"),
    ("T03_13", "Pest"),
    ("T03_14", "Somogy"),
    ("T03_15", "Szabolcs-Szatmár-Bereg"),
    ("T03_16", "Jász-Nagykun-Szolnok"),
    ("T03_17", "Tolna"),
    ("T03_18", "Vas"),
    ("T03_19", "Veszprém"),
    ("T03_20", "Zala"),
    ("T03_21", "Országhatáron kívüli tevékenység"),
    ("T03_22", "Az ország területre nem bontható adatai"),
]

_COUNTY_ALIASES = {"csongrad": "T03_06"}


def _resolve_names(names, table, what):
    """Resolve names/codes against a fixed (code, name) table.

    ``names`` is None (return every code), a single name/code, or a
    list of them. Matching is folded; county names are matched with
    the ``megye``/``vármegye`` suffix stripped.
    """
    if names is None:
        return [CompiledMember(code) for code, _ in table]
    if isinstance(names, str):
        names = [names]
    elif not isinstance(names, (list, tuple)) or not names:
        raise ValidationError(
            f"{what} names must be a name/code or a non-empty list "
            f"of them, got {names!r}.")
    by_code = {code.upper(): code for code, _ in table}
    by_name = {}
    for code, name in table:
        by_name[_county_key(name)] = code
        by_name[fold(name)] = code
    out = []
    for spec in names:
        if not isinstance(spec, str) or not spec.strip():
            raise ValidationError(
                f"{what} names must be non-empty strings, got {spec!r}.")
        s = spec.strip()
        if s.upper() in by_code:
            out.append(CompiledMember(by_code[s.upper()]))
            continue
        key = _county_key(s)
        if key in by_name:
            out.append(CompiledMember(by_name[key]))
            continue
        if key in _COUNTY_ALIASES:
            out.append(CompiledMember(_COUNTY_ALIASES[key]))
            continue
        matches = closest_matches(s, [n for _, n in table])
        raise UnknownMemberError(
            f"Unknown {what} {s!r}."
            + (f" Closest matches: {', '.join(matches)}." if matches else "")
            + f" Pass a code ({', '.join(c for c, _ in table)}) or a name.")
    return out


def _county_key(name):
    """Folded name with a trailing 'megye'/'vármegye' stripped."""
    s = fold(name)
    for suffix in (" varmegye", " megye"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
    return s


def regions(names=None):
    """Region codes ``064_01`` .. ``064_09`` (+ ``064_11``, ``064_12``).

    With no argument, all 11 region codes. With a name or code (or a
    list of them), the matching codes: ``regions("Közép-Magyarország")``
    -> ``["064_01"]``; ``regions(["064_01", "064_02"])`` ->
    ``["064_01", "064_02"]``. Names are matched diacritic- and
    case-insensitively.
    """
    return _resolve_names(names, REGIONS, "region")


def counties(names=None):
    """County codes ``T03_01`` .. ``T03_22``.

    With no argument, all 22 county codes. With a name or code (or a
    list of them), the matching codes: ``counties("Pest")`` ->
    ``["T03_13"]``; ``counties(["Budapest", "Pest"])`` ->
    ``["T03_01", "T03_13"]``. ``"megye"``/``"vármegye"`` suffixes are
    ignored and ``"Csongrád"`` is accepted for ``"Csongrád-Csanád"``.
    """
    return _resolve_names(names, COUNTIES, "county")


# -------------------------------------------------------------------- sex

_CANONICAL_SEX_CODES = ("N101_1", "N101_2")
_CANONICAL_SEX_NAMES = ("Férfi", "Nő")


def sexes(cube=None, data_dir=None, as_names=False):
    """Sex member codes (or names).

    Without a cube, the canonical pair — the most common sex family
    on the site — is returned as compiled codes:
    ``sexes()`` -> ``["N101_1", "N101_2"]``. It is *not* universal:
    some cubes use ``F01_1``/``F01_2``, ``H33_1``/``H33_2``,
    ``YN01_F``/``YN01_M`` or ``L176_1``/``L176_2``, so a compiled
    code absent from a cube's inventory warns (see the module
    docstring) instead of silently querying the wrong member.

    With ``cube`` given, the cube's own sex dimension is read from
    the bundled inventory and its ``Férfi``/``Nő`` codes are returned
    (plain strings — inventory-backed, so the normal
    ``allow_unknown`` rules apply). ``as_names=True`` returns the
    names ``["Férfi", "Nő"]`` instead of codes.
    """
    if not isinstance(as_names, bool):
        raise ValidationError(
            f"as_names must be a bool, got {as_names!r}.")
    if cube is None:
        if as_names:
            return list(_CANONICAL_SEX_NAMES)
        return [CompiledMember(c) for c in _CANONICAL_SEX_CODES]
    from .inventory import load_cube_inventory, load_member_inventory

    cubes = load_cube_inventory(data_dir)
    code = resolve_cube(cube, cubes)
    members = load_member_inventory(data_dir)
    cube_members = members[members["cube_code"] == code]
    sex_dims = [d for d in dimension_names_for("sex")
                if d in set(cube_members["dimension_name"])]
    if not sex_dims:
        raise UnknownMemberError(
            f"Cube {code!r} has no sex dimension (Nem/Nemek) in the "
            "member inventory. Run update_member_inventory(cube) first.")
    if len(sex_dims) > 1:
        raise AmbiguousMemberError(
            f"Cube {code!r} has several sex dimensions: "
            f"{', '.join(sex_dims)}. Pass the dimension explicitly via "
            "query_member_inventory().")
    dim = sex_dims[0]
    rows = cube_members[cube_members["dimension_name"] == dim]
    out = []
    for want in _CANONICAL_SEX_NAMES:
        hit = rows[rows["member_name"].astype(str).map(fold) == fold(want)]
        if hit.empty:
            raise UnknownMemberError(
                f"Cube {code!r} has no {want!r} member in dimension "
                f"{dim!r}.")
        codes = sorted(set(hit["member_code"].astype(str)))
        if len(codes) > 1:
            raise AmbiguousMemberError(
                f"Cube {code!r} has several {want!r} members in "
                f"dimension {dim!r}: {', '.join(codes)}.")
        out.append(codes[0])
    if as_names:
        return list(_CANONICAL_SEX_NAMES)
    return out


# ------------------------------------------------- tree-backed geography

def _find_geo_cube(spec, data_dir):
    """Cube(s) whose geo dimension contains member ``spec``.

    Returns ``(cube_code, dimension_name, member_code)`` when exactly
    one cube matches; raises otherwise. Used by :func:`districts_of`
    and :func:`settlements_of` when no cube is given.

    The full bundled inventory has 1,052 cubes, so this must not
    re-filter the whole member frame per cube (the original version
    did, and a no-cube call took minutes before reporting the
    ambiguity that is now the normal outcome). Geo rows are grouped
    once, folded names/codes are precomputed once, and the scan stops
    after the eleventh matching cube — enough to report ambiguity
    with a capped candidate list.
    """
    from .inventory import load_member_inventory
    from .resolve import strip_brackets

    members = load_member_inventory(data_dir)
    geo_dims = dimension_names_for("geo")
    geo = members[members["dimension_name"].isin(geo_dims)].copy()
    raw = str(spec).strip()
    if not raw:
        raise UnknownMemberError("Empty member specification.")
    code = strip_brackets(raw)
    folded = fold(raw)
    geo["_code"] = geo["member_code"].astype(str)
    geo["_name"] = geo["member_name"].astype(str)
    geo["_fold_name"] = geo["_name"].map(fold)
    geo["_fold_code"] = geo["_code"].map(fold)
    hits = []
    for cube_code, sub in geo.groupby("cube_code", sort=True):
        row = None
        for mask in (
            sub["_code"] == code,
            sub["_name"] == raw,
            sub["_fold_name"] == folded,
            sub["_fold_name"].str.contains(folded, regex=False, na=False)
            | sub["_fold_code"].str.contains(folded, regex=False, na=False),
        ):
            hit = sub.loc[mask]
            if len(hit) == 1:
                row = hit.iloc[0]
                break
            if len(hit) > 1:
                # Ambiguous within this cube: it cannot be the unique
                # inferred cube (mirrors _resolve_member_row).
                row = None
                break
        if row is not None:
            hits.append((str(cube_code), str(row["dimension_name"]),
                         str(row["member_code"])))
            if len(hits) > 10:
                break
    if not hits:
        raise UnknownMemberError(
            f"No geo dimension in the bundled inventory contains "
            f"member {spec!r}. Pass cube= explicitly, or run "
            "update_member_inventory(cube) first.")
    if len(hits) > 1:
        shown = hits[:10]
        cands = ", ".join(f"{c} ({d}: {m})" for c, d, m in shown)
        more = ", and more" if len(hits) > 10 else ""
        raise AmbiguousMemberError(
            f"Member {spec!r} is in a geo dimension of several cubes: "
            f"{cands}{more}. Pass cube= to pick one.")
    return hits[0]


def districts_of(county, cube=None, data_dir=None):
    """District codes below a county, from the bundled member tree.

    Districts are *not* compilable — they exist only as a tree in the
    inventory — so this reads the tree: ``districts_of("T03_13",
    cube="NT5C01")`` is the children of the Pest county node in that
    cube's Terület dimension. ``county`` may be a county code, a
    county name (``"Pest"``, ``"Pest megye"`` — mapped to its
    ``T03_`` code first, because a bare ``"Pest"`` substring-matches
    the Közép-Magyarország region name too), or another geo member
    spec the tree resolver accepts. ``cube`` picks the cube; without
    it, the cube is inferred only when exactly one cube in the
    inventory has the county in a geo dimension — with the full
    1,052-cube inventory that is rarely true, so pass ``cube=``.
    An empty list means the cube's tree has no children for the
    county in the inventory. Returns plain (inventory-backed) codes.
    """
    from .tree import children

    spec = county
    if isinstance(county, str):
        try:
            spec = str(counties(county)[0])
        except (UnknownMemberError, ValidationError):
            spec = county
    if cube is None:
        cube_code, dim, member_code = _find_geo_cube(spec, data_dir)
        return children(cube_code, member_code, dimension=dim,
                        data_dir=data_dir)
    try:
        return children(cube, spec, dimension="geo", data_dir=data_dir)
    except UnknownMemberError:
        if spec == county:
            raise
        # The cube's geo tree may use a different code family for the
        # county; fall back to resolving the original name/spec.
        return children(cube, county, dimension="geo", data_dir=data_dir)


def settlements_of(district, cube=None, data_dir=None):
    """Settlement codes below a district, from the bundled member tree.

    Same rules as :func:`districts_of`: the tree is read, not
    compiled; ``cube`` may be given or inferred when unambiguous; an
    empty list means no children are recorded for the district yet.
    """
    from .tree import children

    if cube is None:
        cube_code, dim, member_code = _find_geo_cube(district, data_dir)
        return children(cube_code, member_code, dimension=dim,
                        data_dir=data_dir)
    return children(cube, district, dimension="geo", data_dir=data_dir)


# --------------------------------------------------------- reference tables

COUNTRIES_FILE = "countries.csv"
TEAOR_FILE = "teaor.csv"
_TEAOR_LEVELS = frozenset({
    "section", "division", "group", "class", "aggregate", "total",
    "unclassified", "other",
})


def _load_reference_table(filename, data_dir):
    """Load a bundled reference table (shadowing rule, like inventories)."""
    from .inventory import resolve_inventory_path

    path = resolve_inventory_path(filename, data_dir)
    if not path.exists():
        raise FileNotFoundError(
            f"Reference table {filename!r} not found at {path}. "
            "Rebuild the tables with scripts/build_reference_tables.py "
            "(see the README).")
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def _match_table_row(df, spec, label, code_col, name_cols):
    """Resolve ``spec`` against one reference table to a single code.

    Match order: exact code, exact ISO code (when the table has one),
    folded-exact name (any name column), unambiguous folded-substring
    name. Ambiguous or unknown specs raise the usual errors.
    """
    s = str(spec).strip()
    if not s:
        raise UnknownMemberError(f"Empty {label} specification.")
    codes = df[code_col].astype(str)
    hit = df.loc[codes.str.lower() == s.lower()]
    if len(hit) == 1:
        return str(hit.iloc[0][code_col])
    if len(hit) > 1:
        cands = sorted(
            f"{r[code_col]} ({r[name_cols[0]]})" for _, r in hit.iterrows())
        raise AmbiguousMemberError(
            f"{label} {s!r} matches {len(hit)} entries: "
            f"{_format_candidates(cands)}.")
    for iso_col in ("iso_alpha2", "iso_alpha3"):
        if iso_col in df.columns:
            iso = df[iso_col].astype(str)
            hit = df.loc[iso.str.lower() == s.lower()]
            if len(hit) == 1:
                return str(hit.iloc[0][code_col])
            if len(hit) > 1:
                cands = sorted(
                    f"{r[code_col]} ({r[name_cols[0]]})"
                    for _, r in hit.iterrows())
                raise AmbiguousMemberError(
                    f"{label} {s!r} matches {len(hit)} entries: "
                    f"{_format_candidates(cands)}. Be more specific.")
    folded = fold(s)
    name_mask = pd.Series(False, index=df.index)
    for col in name_cols:
        if col in df.columns:
            name_mask |= df[col].astype(str).map(fold) == folded
    hit = df.loc[name_mask]
    if len(hit) == 1:
        return str(hit.iloc[0][code_col])
    if len(hit) > 1:
        cands = sorted(
            f"{r[code_col]} ({r[name_cols[0]]})" for _, r in hit.iterrows())
        raise AmbiguousMemberError(
            f"{label} {s!r} matches {len(hit)} entries: "
            f"{_format_candidates(cands)}. Be more specific.")
    sub_mask = pd.Series(False, index=df.index)
    for col in name_cols:
        if col in df.columns:
            sub_mask |= df[col].astype(str).map(fold).str.contains(
                folded, regex=False, na=False)
    sub = df.loc[sub_mask]
    if len(sub) == 1:
        return str(sub.iloc[0][code_col])
    if len(sub) > 1:
        cands = sorted(
            f"{r[code_col]} ({r[name_cols[0]]})" for _, r in sub.iterrows())
        raise AmbiguousMemberError(
            f"{label} {s!r} matches {len(sub)} entries: "
            f"{_format_candidates(cands)}. Be more specific.")
    all_names = []
    for col in name_cols:
        if col in df.columns:
            all_names += list(df[col].astype(str))
    matches = closest_matches(s, set(codes) | set(all_names))
    raise UnknownMemberError(
        f"{label} {s!r} is not in the reference table."
        + (f" Closest matches: {', '.join(matches)}." if matches else ""))


def countries(spec=None, data_dir=None):
    """Country codes ``H54_xxx`` from ISO codes or country names.

    ``countries("DE")`` / ``countries("DEU")`` -> ``"H54_..."`` (the
    site's code for Germany); ``countries("Németország")`` and
    ``countries("Germany")`` work too, as does passing an ``H54_``
    code through. ``countries(["DE", "FR"])`` returns a list of
    codes; ``countries()`` returns every ``H54_`` code in the table.
    Names are matched diacritic- and case-insensitively. Historical
    entries (e.g. ``"Csehszlovákia"`` -> ``CS``/``CSK``) map to their
    ISO 3166-3 codes; a few entries have no ISO code at all
    (``"Korea"`` — ambiguous North/South; ``"Hontalan vagy
    ismeretlen"``) and resolve by name only. When one ISO code maps
    to several site entries (``DE`` -> ``"Németország"`` and
    ``"Német Szövetségi Köztársaság"``), an
    :class:`AmbiguousMemberError` is raised — the site really does
    list the country twice. Returns plain (table-backed) codes.
    """
    df = _load_reference_table(COUNTRIES_FILE, data_dir)
    if spec is None:
        return sorted(df["h54_code"].astype(str))
    if isinstance(spec, (list, tuple)):
        if not spec:
            raise ValidationError(
                "countries() list must not be empty; pass no "
                "argument for every country code.")
        if any(isinstance(s, (list, tuple)) for s in spec):
            raise ValidationError(
                f"countries() takes a flat list of specs, got {spec!r}.")
        return [countries(s, data_dir=data_dir) for s in spec]
    return _match_table_row(df, spec, "Country", "h54_code",
                            ["name_hu", "name_en"])


# ------------------------------------------------------------ TEÁOR parsing

_RANGE3_RE = re.compile(r"^(\d{3})\s*-\s*(\d{3})\b")
_RANGE2_RE = re.compile(r"^(\d{2})\s*-\s*(\d{2})\b")
_RANGE_PLUS_RE = re.compile(r"^(\d{2})\s*\+\s*(\d{2})\b")
# Division-range aggregates with an underscore separator (v0.7.1):
# "C22_23" (section letter + divisions 22-23, YE208C) and bare
# "10_12". Normalised to hyphen form below.
_RANGE_USCORE_RE = re.compile(r"^([A-Z])?(\d{2,3})_(\d{2,3})\b")
_NUMBER_RE = re.compile(r"^(\d{2,4}[A-Z]?(?:\.\d+)?)[=:\s]")

# Code-family prefix -> TEÁOR version, for dimensions whose name does
# not carry a version (e.g. "Nemzetgazdasági ágazatok (UAE ...)").
# Y059NN / Y581LL are the TOTAL-row families of Y059- / Y581-based
# dimensions (their TOTAL codes carry a two-letter suffix).
_FAMILY_VERSION = {
    "Y581": "08", "0581": "08", "Y691": "08", "PP14": "08", "PP15": "08",
    "PP16": "08", "PP17": "08", "PP18": "08", "P74": "08",
    "TEAOR08": "08", "0581DY691": "08", "0691": "08",
    "Y581LL": "08",
    "Y059": "98", "Y059L": "98", "Y059LL": "98", "Y059NN": "98",
    "0583": "25", "Y693": "25", "0583G": "25", "0583DA": "25",
}

# Two-letter sub-sections (NACE CA..CM, DA..DN, JA..JC, MA..MC, QA..QB,
# IA..IE): "CA Élelmiszer...". "NG" is excluded — "NG== Nemzetgazdaság
# összesen" is the economy-total label, not a sub-section.
_COMPOSITE_RE = re.compile(r"^([A-Z](?:\+[A-Z])+)\b")
_SECTION_RANGE_RE = re.compile(r"^([A-Z])-([A-Z])\b")


def _section_letter(s):
    """Section letter at the start of ``s``, or None.

    A letter followed by "=", end of string, a space + an uppercase
    word ("C Feldolgozóipar", "F Építőipar" — ``str.isupper`` is
    Unicode-aware, so "É" counts), or " - <digit>" ("D - 15
    Feldolgozóipar..."). The uppercase check keeps "A forrás
    összesenből: ..." and "A háztartások ..." out — those start with
    the letter A but are not section A.
    """
    if not s or not ("A" <= s[0] <= "Z"):
        return None
    rest = s[1:]
    if rest == "" or rest.startswith("="):
        return s[0]
    if rest.startswith(" ") and len(rest) > 1 and rest[1].isupper():
        return s[0]
    if re.match(r"\s+-\s*\d", rest):
        return s[0]
    return None


def _two_letter_section(s):
    """Two-letter sub-section at the start of ``s``, or None.

    Same rules as :func:`_section_letter`; "NG" is excluded (the
    economy-total label, not a sub-section).
    """
    if (len(s) >= 2 and "A" <= s[0] <= "Z" and "A" <= s[1] <= "Z"
            and s[:2] != "NG"):
        rest = s[2:]
        if rest == "" or rest.startswith("="):
            return s[:2]
        if rest.startswith(" ") and len(rest) > 1 and rest[1].isupper():
            return s[:2]
    return None


def parse_teaor_number(name):
    """TEÁOR number parsed from a member name, or None.

    ``"C Feldolgozóipar"`` -> ``"C"``; ``"10-12 CA Élelmiszer..."``
    -> ``"10-12"``; ``"011-013 Növénytermesztés"`` -> ``"011-013"``;
    ``"C22_23 ..."`` -> ``"C22-23"`` (underscore range, v0.7.1);
    ``"2735 ..."`` -> ``"2735"``; ``"01== Növénytermesztés..."`` ->
    ``"01"``; ``"68A ebből: ..."`` -> ``"68A"``; ``"000= Nincs
    besorolva"`` -> ``"000"``; ``"CA Élelmiszer..."`` -> ``"CA"``
    (two-letter sub-section); ``"B+C+D+E+F Ipar..."`` ->
    ``"B+C+D+E+F"``; ``"G-U Szolgáltatások összesen"`` -> ``"G-U"``;
    totals (``"Mindösszesen ..."``), ``"NG== ..."`` and other
    non-numeric names -> None. The number is the part the site's own
    numbering uses — it is *not* unique across families, versions or
    cubes, which is why :func:`teaor` is scoped.
    """
    s = str(name).strip()
    if not s:
        return None
    m = _RANGE3_RE.match(s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = _RANGE2_RE.match(s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = _RANGE_PLUS_RE.match(s)
    if m:
        return f"{m.group(1)}+{m.group(2)}"
    m = _RANGE_USCORE_RE.match(s)
    if m:
        letter, lo, hi = m.group(1), m.group(2), m.group(3)
        return f"{letter or ''}{lo}-{hi}"
    m = _NUMBER_RE.match(s)
    if m:
        return m.group(1)
    m = re.match(r"^(\d{2,4}[A-Z]?(?:\.\d+)?)$", s)
    if m:
        return m.group(1)
    m = _COMPOSITE_RE.match(s)
    if m:
        return m.group(1)
    m = _SECTION_RANGE_RE.match(s)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    two = _two_letter_section(s)
    if two is not None:
        return two
    letter = _section_letter(s)
    if letter is not None:
        return letter
    if re.fullmatch(r"[A-Z]", s):
        return s
    return None


def teaor_level(number, name, code):
    """Classification level of a TEÁOR row.

    ``"section"`` (``"C"``), ``"division"`` (``"10"``), ``"group"``
    (``"011"``), ``"class"`` (``"2735"``), ``"aggregate"`` (``"10-12"``,
    ``"69+70"``), ``"total"``, ``"unclassified"`` (``"000"`` /
    ``"Nincs besorolva"``), or ``"other"``.
    """
    folded = fold(name)
    if "TOTAL" in str(code) or re.match(
            r"(mindosszesen|osszesen)(?![a-z])", folded):
        return "total"
    if number is None or number == "":
        if "nincs besorolva" in folded:
            return "unclassified"
        return "other"
    if number == "000":
        return "unclassified"
    if re.fullmatch(r"[A-Z]", number):
        return "section"
    if re.fullmatch(r"[A-Z]{2}", number):
        # Two-letter sub-section (CA, DA, JA, ...) — division level.
        return "division"
    if "-" in number or "+" in number:
        return "aggregate"
    if re.fullmatch(r"\d{2}[A-Z]?", number):
        return "division"
    if re.fullmatch(r"\d{3}[A-Z]?(?:\.\d+)?", number):
        return "group"
    if re.fullmatch(r"\d{4}[A-Z]?(?:\.\d+)?", number):
        return "class"
    return "other"


def infer_teaor_version(dimension_name, family):
    """TEÁOR version ('08' / '98' / '25') for a dimension + code family.

    From the dimension name first (``"TEÁOR'08 ..."``, ``"TEÁOR25"``,
    ``"... - TEÁOR 08"``), else from the code family (``Y581``/``0581``
    -> ``'08'``, ``Y059`` -> ``'98'``, ``0583`` -> ``'25'``).
    ``'03'`` maps to ``'98'``: TEÁOR'03 is the 2003 revision of
    TEÁOR'98, not a separate version. Returns ``""`` when neither
    says.
    """
    m = re.search(r"TEÁOR'? ?(03|08|98|25)", str(dimension_name))
    if m:
        return "98" if m.group(1) == "03" else m.group(1)
    return _FAMILY_VERSION.get(str(family), "")


def _normalise_version(version):
    """``"'08"`` / ``"08"`` / ``"2008"`` / ``8`` -> ``"08"``.

    ``'03'``/``2003`` map to ``'98'`` (TEÁOR'03 is the 2003 revision
    of TEÁOR'98, as in :func:`infer_teaor_version`). Anything else
    raises :class:`ValidationError` — an unrecognised version must
    not silently filter the table to empty. None -> None.
    """
    if version is None:
        return None
    if isinstance(version, bool):
        raise ValidationError(
            f"TEÁOR version must be '08', '98' or '25', got {version!r}.")
    if isinstance(version, numbers.Integral):
        version = f"{int(version):02d}"
    v = str(version).strip().strip("'\"").strip()
    if v in ("2008", "1998", "2025", "2003"):
        v = v[2:]
    if v == "03":
        v = "98"
    if v not in ("08", "98", "25"):
        raise ValidationError(
            f"TEÁOR version must be '08', '98' or '25' "
            f"('03' means '98'), got {version!r}.")
    return v


def _teaor_search(spec, cube=None, dimension=None, version=None,
                  level=None, data_dir=None):
    """Rows of teaor.csv matching ``spec`` within the given scope.

    ``spec`` is a TEÁOR number (``"10"``, ``"C"``, ``"05-09"``) or a
    name (``"Élelmiszer gyártása"``) or a site code (``"Y581_CNCCC"``).
    ``cube`` is a cube code or title; ``dimension`` a literal TEÁOR
    dimension name or the canonical ``"teaor"``; ``version`` is
    ``'08'``/``'98'``/``'25'``; ``level`` filters the classification
    level. Returns a DataFrame (possibly empty).
    """
    from .inventory import load_cube_inventory

    df = _load_reference_table(TEAOR_FILE, data_dir)
    if dimension is not None:
        known = {fold(d) for d in df["dimension_name"].astype(str)}
        lits = {fold(d) for d in dimension_names_for(dimension)}
        if not (lits & known) and fold(str(dimension)) != "teaor":
            raise ValidationError(
                f"Unknown TEÁOR dimension {dimension!r}; pass a "
                "literal TEÁOR dimension name or 'teaor'.")
    if cube is not None:
        cubes = load_cube_inventory(data_dir)
        code = resolve_cube(cube, cubes)
        df = df[df["cube_code"] == code]
    if dimension is not None:
        lits = {fold(d) for d in dimension_names_for(dimension)}
        df = df[df["dimension_name"].astype(str).map(fold).isin(lits)]
    if version is not None:
        df = df[df["version"] == _normalise_version(version)]
    if level is not None:
        level = str(level).strip().lower()
        if level not in _TEAOR_LEVELS:
            raise ValidationError(
                f"TEÁOR level must be one of {sorted(_TEAOR_LEVELS)}, "
                f"got {level!r}.")
        df = df[df["level"] == level]
    s = str(spec).strip()
    if not s:
        raise UnknownMemberError("Empty TEÁOR specification.")
    # A site code resolves directly (case-insensitively, like the
    # other code lookups).
    hit = df.loc[df["site_code"].astype(str).str.upper() == s.upper()]
    if not hit.empty:
        return hit
    # A bare section/sub-section letter is a TEÁOR number whatever
    # its case ("c" is section C, not a name substring).
    if re.fullmatch(r"[A-Za-z]{1,2}", s) and s.upper() != "NG":
        number = parse_teaor_number(s.upper())
        if number is not None:
            return df.loc[df["teaor_number"].astype(str) == number]
    number = parse_teaor_number(s)
    if number is not None and fold(s) == fold(number):
        # The spec is just a number: match the parsed number.
        return df.loc[df["teaor_number"].astype(str) == number]
    # A name: folded-exact, then unambiguous folded substring.
    folded = fold(s)
    hit = df.loc[df["name_hu"].astype(str).map(fold) == folded]
    if not hit.empty:
        return hit
    sub = df.loc[df["name_hu"].astype(str).map(fold).str.contains(
        folded, regex=False, na=False)]
    return sub


def _teaor_candidates(df):
    return sorted(
        f"{r['site_code']} ({r['cube_code']}, {r['dimension_name']}: "
        f"{r['name_hu']})" for _, r in df.iterrows())


def teaor(spec, cube=None, dimension=None, version=None, data_dir=None):
    """Resolve a TEÁOR number or name to the site's member code.

    ``teaor("10")`` -> the code for division 10; ``teaor("C")`` ->
    the section code; ``teaor("Élelmiszer gyártása")`` -> the code
    whose name matches. Site codes are cube-family-specific — the
    same number has a different code in the ``Y581`` family than in
    the ``PP16`` family — so the lookup is scoped: pass ``cube=`` (a
    cube code or title) to resolve within one cube, or
    ``version=``/``dimension=`` to narrow it. Without a scope, a
    number that maps to several distinct codes raises
    :class:`AmbiguousMemberError` listing the candidates (e.g.
    ``teaor("D")`` in the ``Y059`` family matches three different
    "D minus ..." members); pick by name instead. Returns a plain
    (table-backed) code string.
    """
    df = _teaor_search(spec, cube=cube, dimension=dimension,
                       version=version, data_dir=data_dir)
    codes = sorted(set(df["site_code"].astype(str)))
    if len(codes) == 1:
        return codes[0]
    if len(codes) > 1:
        raise AmbiguousMemberError(
            f"TEÁOR {str(spec)!r} matches {len(codes)} codes: "
            f"{_format_candidates(_teaor_candidates(df))}. Narrow the scope "
            "with cube=, version= or dimension=, or match by name.")
    all_names = list(df["name_hu"].astype(str)) if not df.empty else []
    all_numbers = list(df["teaor_number"].astype(str)) if not df.empty else []
    full = _load_reference_table(TEAOR_FILE, data_dir)
    matches = closest_matches(
        str(spec),
        set(full["site_code"]) | set(full["name_hu"])
        | set(full["teaor_number"]))
    raise UnknownMemberError(
        f"TEÁOR {str(spec)!r} is not in the TEÁOR table."
        + (f" Closest matches: {', '.join(matches)}." if matches else ""))


def teaor_matches(spec, cube=None, dimension=None, version=None,
                  level=None, data_dir=None):
    """All teaor.csv rows matching ``spec`` within the given scope.

    The inspection form of :func:`teaor`: returns the matching rows
    (cube, dimension, family, version, number, name, level, parent,
    site code) as a DataFrame, empty when nothing matches.
    """
    return _teaor_search(spec, cube=cube, dimension=dimension,
                         version=version, level=level,
                         data_dir=data_dir).reset_index(drop=True)


def teaor_sections(letter=None, cube=None, dimension=None, version=None,
                   data_dir=None):
    """Section codes (``"A"`` .. ``"U"``) of the TEÁOR classification.

    ``teaor_sections("C")`` -> the section-C code(s); with no letter,
    every section code in scope. Same scoping rules as
    :func:`teaor` — a bare letter usually matches several families,
    so pass ``cube=`` or ``version=`` for a single code, or use the
    returned list. Returns a sorted list of distinct site codes.
    """
    if letter is None:
        full = _load_reference_table(TEAOR_FILE, data_dir)
        if cube is not None:
            from .inventory import load_cube_inventory
            code = resolve_cube(cube, load_cube_inventory(data_dir))
            full = full[full["cube_code"] == code]
        if dimension is not None:
            lits = {fold(d) for d in dimension_names_for(dimension)}
            full = full[full["dimension_name"].astype(str).map(fold).isin(lits)]
        if version is not None:
            full = full[full["version"] == _normalise_version(version)]
        df = full[full["level"] == "section"]
        return sorted(set(df["site_code"].astype(str)))
    s = str(letter).strip()
    if not re.fullmatch(r"[A-Za-z]", s):
        raise ValidationError(
            f"TEÁOR section must be a single letter A-Z, got {letter!r}.")
    df = _teaor_search(s.upper(), cube=cube, dimension=dimension,
                       version=version, level="section", data_dir=data_dir)
    return sorted(set(df["site_code"].astype(str)))


def teaor_children(code, cube=None, dimension=None, version=None,
                   data_dir=None):
    """Child codes of a TEÁOR member, via the table's parent links.

    ``teaor_children("Y581_CNCCC")`` -> the divisions under section C
    in the ``Y581`` family. Scoped like :func:`teaor`. Returns a
    sorted list of distinct child site codes; an empty list means
    the member is a leaf (or has no recorded children) in scope.
    An unknown code raises :class:`UnknownMemberError`.
    """
    df = _load_reference_table(TEAOR_FILE, data_dir)
    if cube is not None:
        from .inventory import load_cube_inventory
        ccode = resolve_cube(cube, load_cube_inventory(data_dir))
        df = df[df["cube_code"] == ccode]
    if dimension is not None:
        lits = {fold(d) for d in dimension_names_for(dimension)}
        df = df[df["dimension_name"].astype(str).map(fold).isin(lits)]
    if version is not None:
        df = df[df["version"] == _normalise_version(version)]
    code = str(code).strip()
    if not code:
        raise UnknownMemberError("Empty TEÁOR code specification.")
    # Site codes match case-insensitively; the canonical spelling
    # from the table is what parent links use.
    by_upper = {c.upper(): c for c in df["site_code"].astype(str)}
    if code.upper() not in by_upper:
        matches = closest_matches(code, set(df["site_code"].astype(str)))
        raise UnknownMemberError(
            f"TEÁOR code {code!r} is not in the TEÁOR table."
            + (f" Closest matches: {', '.join(matches)}." if matches else ""))
    code = by_upper[code.upper()]
    kids = df.loc[df["parent_code"].astype(str) == code, "site_code"]
    return sorted(set(kids.astype(str)))
