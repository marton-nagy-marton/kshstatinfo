"""Validation of a get_data() query — all before any HTTP request.

The accepted shapes for ``rows`` / ``columns`` (documented in the README):
- a single member: a string, e.g. ``"[NTAC001]"``, ``"NTAC001"`` or a
  member name such as ``"Népesség száma január 1-jén (fő)"``;
- a flat list of members: ``["[2015]", "[2016]"]`` — one axis level;
- a list of lists: ``[["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]]``
  — several axis levels, joined with CrossJoin (per ``_parse_axis``).

Anything else (``None``, a number, a dict, a list mixing strings and
lists, an empty axis or an empty level) is a :class:`ValidationError`.

Structural checks (all computable from the inventory, before the
network is touched):
- no duplicate member anywhere in the query;
- all members of one axis level belong to a single dimension
  (a level is one dimension's member set);
- no dimension is used by more than one axis level, whether the
  levels are on the same axis or split across rows and columns
  (a years-by-years query is malformed in both wide and long form);
- estimated rendered cells (product of the level sizes on both axes)
  must not exceed the site's 40,000-cell limit.
"""
from .errors import ValidationError
from .scraper import CELL_LIMIT


def normalize_axis(axis, name):
    """Normalise one axis spec to a list of levels (each a list of specs).

    Returns ``[[spec, ...], ...]``. Raises ValidationError on wrong
    types, mixed nesting, or emptiness.
    """
    if axis is None:
        raise ValidationError(f"{name} must not be None.")
    if isinstance(axis, str):
        if not axis.strip():
            raise ValidationError(f"{name} must not be an empty string.")
        return [[axis]]
    if isinstance(axis, tuple):
        axis = list(axis)
    if not isinstance(axis, list):
        raise ValidationError(
            f"{name} must be a member, a list of members, or a list of "
            f"lists of members; got {type(axis).__name__}."
        )
    if not axis:
        raise ValidationError(f"{name} must not be empty.")
    if all(isinstance(x, str) for x in axis):
        if any(not x.strip() for x in axis):
            raise ValidationError(f"{name} contains an empty member spec.")
        return [list(axis)]
    if all(isinstance(x, (list, tuple)) for x in axis):
        levels = []
        for i, level in enumerate(axis):
            if not isinstance(level, (list, tuple)):
                raise ValidationError(f"{name}[{i}] is not a list.")
            if len(level) == 0:
                raise ValidationError(f"{name}[{i}] is an empty level.")
            if not all(isinstance(x, str) for x in level):
                raise ValidationError(
                    f"{name}[{i}] must contain only member specs (strings); "
                    f"got {[type(x).__name__ for x in level]}."
                )
            if any(not x.strip() for x in level):
                raise ValidationError(f"{name}[{i}] contains an empty member spec.")
            levels.append(list(level))
        return levels
    raise ValidationError(
        f"{name} mixes member strings and lists; pass either a flat list "
        f"of members or a list of lists (one list per axis level)."
    )


def estimate_cells(row_levels, col_levels):
    """Rendered-cell estimate: product of level sizes on both axes."""
    n_rows = 1
    for level in row_levels:
        n_rows *= len(level)
    n_cols = 1
    for level in col_levels:
        n_cols *= len(level)
    return n_rows * n_cols


def validate_resolved(row_levels, col_levels):
    """Structural checks on resolved axes.

    ``row_levels`` / ``col_levels`` are lists of levels; each level is
    a list of ``(member_code, dimension_name)`` tuples. Unknown members
    (``allow_unknown=True`` or an allowed compiled code) have
    ``dimension_name == ""``: their dimension cannot be checked, so
    they are exempt from the dimension checks, but still count for
    duplicates and the cell estimate. A level containing both known
    and unknown members is pinned to the known members' dimension
    for the repeated-dimension check.
    """
    seen_members = {}
    for axis_name, levels in (("rows", row_levels), ("columns", col_levels)):
        for li, level in enumerate(levels):
            for code, _ in level:
                if code in seen_members:
                    first_axis, first_level = seen_members[code]
                    raise ValidationError(
                        f"Duplicate member {code!r} in query "
                        f"({first_axis} level {first_level} and "
                        f"{axis_name} level {li})."
                    )
                seen_members[code] = (axis_name, li)
    seen_dimensions = {}
    for axis_name, levels in (("rows", row_levels), ("columns", col_levels)):
        for li, level in enumerate(levels):
            dims = {dim for _, dim in level if dim}
            if len(dims) > 1:
                raise ValidationError(
                    f"{axis_name} level {li} mixes members of different "
                    f"dimensions: {', '.join(sorted(dims))}. One level "
                    "must contain members of a single dimension."
                )
            if dims:
                dim = next(iter(dims))
                if dim in seen_dimensions:
                    first_axis, first_level = seen_dimensions[dim]
                    raise ValidationError(
                        f"Dimension {dim!r} is used by multiple axis "
                        f"levels ({first_axis} level {first_level} and "
                        f"{axis_name} level {li}). Each dimension may "
                        "appear in only one row/column level; combine "
                        "its members into a single level."
                    )
                seen_dimensions[dim] = (axis_name, li)
    cells = estimate_cells(row_levels, col_levels)
    if cells > CELL_LIMIT:
        raise ValidationError(
            f"Estimated rendered cells ({cells}) exceed the Statinfo "
            f"limit of {CELL_LIMIT} per query. Split the query into "
            "smaller row/column selections."
        )
    return cells
