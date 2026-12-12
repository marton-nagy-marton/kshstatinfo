"""Tree navigation over the bundled member inventory.

Hierarchical dimensions (Terület, TEÁOR, ...) are stored as trees:
every member row carries ``parent_code`` (empty for top-level
members) and ``depth`` (0 = top level). These functions walk that
tree — pure inventory reads, no HTTP. Members may be given as a code
or a name (diacritic- and case-insensitive); ``dimension`` pins the
dimension (literal name or canonical alias, e.g. ``"geo"`` or
``"teaor"``) and is required when the member spec is ambiguous across
dimensions. Unknown/ambiguous members raise the usual errors.

Return convention: functions return a list of member codes in
inventory order (breadth-first for :func:`descendants`), or — with
``as_dataframe=True`` — a DataFrame with the inventory columns
(cube, dimension, code, name, parent, depth). :func:`parent` returns
a single code or ``None`` (top-level members have no parent);
:func:`subtree` always returns a DataFrame.
"""
from collections import defaultdict

import pandas as pd

from .errors import AmbiguousMemberError, UnknownMemberError, ValidationError
from .inventory import load_cube_inventory, load_member_inventory
from .naming import dimension_names_for, fold
from .resolve import (_format_candidates, closest_matches,
                      resolve_cube, strip_brackets)


def _cube_members(cube, data_dir):
    """Member rows of one cube (resolved code or title)."""
    cubes = load_cube_inventory(data_dir)
    code = resolve_cube(cube, cubes)
    members = load_member_inventory(data_dir)
    sub = members[members["cube_code"] == code]
    if sub.empty:
        raise UnknownMemberError(
            f"Cube {code!r} has no members in the member inventory. "
            "Run update_member_inventory(cube) first.")
    return code, sub.reset_index(drop=True)


def _resolve_member_row(spec, members_df, dimension=None):
    """Resolve ``spec`` to a single member row of ``members_df``.

    ``dimension`` (literal or canonical) restricts the search first.
    Exact code, then exact name, then folded-exact name, then an
    unambiguous folded substring on name or code.
    """
    df = members_df
    if dimension is not None:
        lits = {fold(d) for d in dimension_names_for(dimension)}
        df = df[df["dimension_name"].astype(str).map(fold).isin(lits)]
        if df.empty:
            raise UnknownMemberError(
                f"Dimension {dimension!r} is not in this cube's member "
                "inventory.")
    raw = str(spec).strip()
    if not raw:
        raise UnknownMemberError("Empty member specification.")
    code = strip_brackets(raw)
    codes = df["member_code"].astype(str)
    hit = df.loc[codes == code]
    if len(hit) == 0:
        hit = df.loc[codes.str.upper() == code.upper()]
    if len(hit) >= 1:
        uniq = {(str(r["member_code"]), str(r["dimension_name"]),
                 str(r["member_name"])) for _, r in hit.iterrows()}
        if len(uniq) == 1:
            return hit.iloc[0]
    if len(hit) > 1:
        cands = sorted(
            f"{r['member_code']} ({r['dimension_name']}: {r['member_name']})"
            for _, r in hit.iterrows())
        raise AmbiguousMemberError(
            f"Member code {raw!r} matches {len(hit)} members: "
            f"{_format_candidates(cands)}.")
    names = df["member_name"].astype(str)
    hit = df.loc[names == raw]
    if len(hit) == 1:
        return hit.iloc[0]
    if len(hit) > 1 and len({(str(r["member_code"]),
                              str(r["dimension_name"]),
                              str(r["member_name"]))
                             for _, r in hit.iterrows()}) == 1:
        return hit.iloc[0]
    if len(hit) > 1:
        cands = sorted(
            f"{r['member_code']} ({r['dimension_name']}: {r['member_name']})"
            for _, r in hit.iterrows())
        raise AmbiguousMemberError(
            f"Member name {raw!r} matches {len(hit)} members: "
            f"{_format_candidates(cands)}. Specify the member code instead.")
    folded = fold(raw)
    if not folded:
        raise UnknownMemberError(
            f"Member {raw!r} is not in this cube's member inventory.")
    hit = df.loc[names.map(fold) == folded]
    if len(hit) == 1:
        return hit.iloc[0]
    if len(hit) > 1 and len({(str(r["member_code"]),
                              str(r["dimension_name"]),
                              str(r["member_name"]))
                             for _, r in hit.iterrows()}) == 1:
        return hit.iloc[0]
    if len(hit) > 1:
        cands = sorted(
            f"{r['member_code']} ({r['dimension_name']}: {r['member_name']})"
            for _, r in hit.iterrows())
        raise AmbiguousMemberError(
            f"Member name {raw!r} matches {len(hit)} members: "
            f"{_format_candidates(cands)}. Specify the member code instead.")
    sub = df.loc[
        names.map(fold).str.contains(folded, regex=False, na=False)
        | codes.map(fold).str.contains(folded, regex=False, na=False)]
    if len(sub) == 1:
        return sub.iloc[0]
    if len(sub) > 1:
        cands = sorted(
            f"{r['member_code']} ({r['dimension_name']}: {r['member_name']})"
            for _, r in sub.iterrows())
        raise AmbiguousMemberError(
            f"Member {raw!r} matches {len(sub)} members: "
            f"{_format_candidates(cands)}. Specify the member code instead.")
    matches = closest_matches(raw, set(codes) | set(names))
    raise UnknownMemberError(
        f"Member {raw!r} is not in the member inventory for this cube."
        + (f" Closest matches: {', '.join(matches)}." if matches else ""))


def _tree_index(members_df, dimension):
    """(rows-by-code, children-map) for one dimension's tree."""
    rows = members_df[members_df["dimension_name"] == dimension]
    by_code = {}
    kids = defaultdict(list)
    for _, r in rows.iterrows():
        code = str(r["member_code"])
        by_code[code] = r
        kids[str(r["parent_code"])].append(code)
    return rows, by_code, kids


def _as_result(codes, by_code, as_dataframe):
    if not isinstance(as_dataframe, bool):
        raise ValidationError(
            f"as_dataframe must be a bool, got {as_dataframe!r}.")
    if not as_dataframe:
        return list(codes)
    if not codes:
        return pd.DataFrame(
            columns=["cube_code", "dimension_name", "dimension_code",
                     "member_code", "member_name", "parent_code", "depth"])
    return pd.DataFrame([by_code[c] for c in codes]).reset_index(drop=True)


def children(cube, member, dimension=None, data_dir=None, as_dataframe=False):
    """Direct children of ``member`` in the tree (codes, inventory order)."""
    _code, members = _cube_members(cube, data_dir)
    row = _resolve_member_row(member, members, dimension=dimension)
    _rows, by_code, kids = _tree_index(members, str(row["dimension_name"]))
    return _as_result(kids.get(str(row["member_code"]), []), by_code,
                      as_dataframe)


def parent(cube, member, dimension=None, data_dir=None):
    """Parent code of ``member``, or None for a top-level member."""
    _code, members = _cube_members(cube, data_dir)
    row = _resolve_member_row(member, members, dimension=dimension)
    p = str(row["parent_code"])
    return p if p else None


def ancestors(cube, member, dimension=None, data_dir=None,
              as_dataframe=False):
    """Ancestors of ``member``, nearest first (parent, grandparent, ...)."""
    _code, members = _cube_members(cube, data_dir)
    row = _resolve_member_row(member, members, dimension=dimension)
    _rows, by_code, _kids = _tree_index(members, str(row["dimension_name"]))
    out = []
    seen = {str(row["member_code"])}
    p = str(row["parent_code"])
    while p:
        if p in seen:
            raise UnknownMemberError(
                f"Member {row['member_code']!r} has a parent cycle "
                f"at {p!r} in dimension {row['dimension_name']!r} "
                "(corrupt inventory; re-run "
                "update_member_inventory).")
        seen.add(p)
        if p not in by_code:
            # Orphan parent (inventory defect): parent() returns the
            # code, but the chain cannot be walked — say so instead
            # of silently truncating it.
            raise UnknownMemberError(
                f"Member {row['member_code']!r} has parent {p!r}, "
                f"which is not in dimension "
                f"{row['dimension_name']!r} of this cube's inventory "
                f"(orphan parent; re-run update_member_inventory).")
        out.append(p)
        p = str(by_code[p]["parent_code"])
    return _as_result(out, by_code, as_dataframe)


def descendants(cube, member, dimension=None, data_dir=None,
                as_dataframe=False):
    """All descendants of ``member``, breadth-first, inventory order."""
    _code, members = _cube_members(cube, data_dir)
    row = _resolve_member_row(member, members, dimension=dimension)
    _rows, by_code, kids = _tree_index(members, str(row["dimension_name"]))
    out, queue = [], [str(row["member_code"])]
    seen = {str(row["member_code"])}
    while queue:
        cur = queue.pop(0)
        for child in kids.get(cur, []):
            if child not in seen:
                seen.add(child)
                out.append(child)
                queue.append(child)
    return _as_result(out, by_code, as_dataframe)


def leaves(cube, member, dimension=None, data_dir=None, as_dataframe=False):
    """Descendants of ``member`` that have no children (the leaf nodes)."""
    _code, members = _cube_members(cube, data_dir)
    row = _resolve_member_row(member, members, dimension=dimension)
    _rows, by_code, kids = _tree_index(members, str(row["dimension_name"]))
    desc = descendants(cube, member, dimension=dimension, data_dir=data_dir)
    out = [c for c in desc if not kids.get(c)]
    return _as_result(out, by_code, as_dataframe)


def siblings(cube, member, dimension=None, data_dir=None,
             as_dataframe=False):
    """Members sharing ``member``'s parent (excluding ``member`` itself)."""
    _code, members = _cube_members(cube, data_dir)
    row = _resolve_member_row(member, members, dimension=dimension)
    _rows, by_code, kids = _tree_index(members, str(row["dimension_name"]))
    sibs = [c for c in kids.get(str(row["parent_code"]), [])
            if c != str(row["member_code"])]
    return _as_result(sibs, by_code, as_dataframe)


def subtree(cube, member, dimension=None, data_dir=None):
    """``member`` plus all its descendants, as a DataFrame (BFS order).

    Always a DataFrame (the point of this function is the table):
    the member row first, then descendants breadth-first, with the
    inventory columns (code, name, parent, depth).
    """
    _code, members = _cube_members(cube, data_dir)
    row = _resolve_member_row(member, members, dimension=dimension)
    _rows, by_code, _kids = _tree_index(members, str(row["dimension_name"]))
    desc = descendants(cube, member, dimension=dimension, data_dir=data_dir)
    codes = [str(row["member_code"])] + list(desc)
    return pd.DataFrame([by_code[c] for c in codes]).reset_index(drop=True)
