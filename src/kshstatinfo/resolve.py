"""Name/code resolution against the inventories.

Resolution order for a user-supplied spec (cube or member):
1. exact code match (member codes may be given with or without
   ``[...]`` brackets),
2. exact name match (cube title / member name),
2b. folded-exact name match (diacritic- and case-insensitive, so
    ``"Terulet"`` matches ``"Terület"``),
3. unambiguous folded substring match on the name (and on the code
   for members),
4. no match: unknown value.

Step 4 is where ``allow_unknown`` matters: with ``allow_unknown=True``
the value is passed through as a code with a :class:`UserWarning`;
with ``allow_unknown=False`` (default) an error is raised naming the
unknown value and the closest inventory matches. An ambiguous
substring match (step 3 with >1 candidate) always raises — a guess
is never made silently.

Compiled codes (:class:`CompiledMember`) skip the name steps
entirely — a compiled code is a code, and substring-matching it
against member names could hijack it (e.g. ``"2019"`` matching a
Mutatók name that mentions 2019). A compiled code absent from the
inventory warns and proceeds when ``allow_compiled`` is on (default:
the value of ``allow_unknown``), and raises otherwise.

Candidate lists in ambiguity errors carry the canonical dimension
label where known: ``"N101_1 (Nem [sex]: Férfi)"``.
"""
import difflib
import re
import warnings

from .errors import (
    AmbiguousCubeError,
    AmbiguousMemberError,
    UnknownCubeError,
    UnknownMemberError,
    ValidationError,
)
from .naming import canonical_of, fold

# Cube codes observed on the site start with at least two letters,
# contain at least one digit, and may carry an underscore suffix
# (_W, _G, _T): NT5C01, LA101, TA2025, LG2001TT, GPEC071, FE0A01_W.
# This only decides whether an unmatched spec "looks like a code"
# (allow_unknown passthrough / error wording); exact inventory
# matches are resolved before it is consulted.
CUBE_CODE_RE = re.compile(r"^[A-Za-z]{2}[A-Za-z0-9]*\d[A-Za-z0-9]*(_[A-Za-z]+)?$")


class CompiledMember(str):
    """A member code built from a grammar, not looked up in the inventory.

    Defined here (not in :mod:`kshstatinfo.codes`) because both that
    module and this one need it, and importing it from ``codes``
    would be circular (``codes`` imports the resolvers from here).
    Re-exported from :mod:`kshstatinfo.codes` and the top level.
    See :mod:`kshstatinfo.codes` for the semantics.
    """


def closest_matches(value, candidates, n=3, cutoff=0.5):
    """Closest inventory entries to ``value`` (for error messages)."""
    return difflib.get_close_matches(value, list(candidates), n=n, cutoff=cutoff)


def _format_candidates(cands, limit=10):
    """Candidate list for error messages, capped (full inventory)."""
    cands = sorted(set(cands))
    if len(cands) <= limit:
        return ", ".join(cands)
    return ", ".join(cands[:limit]) + f", and {len(cands) - limit} more"


def _warn_unknown(kind, value, matches):
    hint = f" Closest matches: {', '.join(matches)}." if matches else ""
    warnings.warn(
        f"{kind} {value!r} is not in the inventory; proceeding as an "
        f"unknown code because allow_unknown=True.{hint}",
        UserWarning,
        stacklevel=3,
    )


def resolve_cube(cube, cubes_df, allow_unknown=False):
    """Resolve a user-supplied cube (code or title) to a cube code.

    ``cubes_df`` has columns theme_code, theme_name, cube_code, cube_title.
    Title matching is diacritic- and case-insensitive (folded-exact,
    then folded substring).
    """
    spec = str(cube).strip()
    if not spec:
        raise UnknownCubeError("Empty cube specification.")
    codes = cubes_df["cube_code"].astype(str)
    if spec in set(codes):
        return spec
    ci = sorted({c for c in codes if c.upper() == spec.upper()})
    if len(ci) == 1:
        return ci[0]
    if len(ci) > 1:
        raise AmbiguousCubeError(
            f"Cube code {spec!r} matches {len(ci)} cubes: "
            f"{_format_candidates(ci)}. Use the exact code.")
    titles = cubes_df["cube_title"].astype(str)
    exact = cubes_df.loc[titles == spec, "cube_code"]
    if len(exact) == 1:
        return str(exact.iloc[0])
    if len(exact) > 1:
        uniq = sorted(set(exact.astype(str)))
        if len(uniq) == 1:
            return uniq[0]
        raise AmbiguousCubeError(
            f"Cube title {spec!r} matches {len(uniq)} cubes: "
            f"{_format_candidates(uniq)}. Be more specific."
        )
    folded = fold(spec)
    if not folded:
        raise UnknownCubeError(f"Cube {spec!r} is not in the cube inventory.")
    fexact = cubes_df.loc[titles.map(fold) == folded, "cube_code"]
    if len(fexact) == 1:
        return str(fexact.iloc[0])
    if len(fexact) > 1:
        uniq = sorted(set(fexact.astype(str)))
        if len(uniq) == 1:
            return uniq[0]
        raise AmbiguousCubeError(
            f"Cube title {spec!r} matches {len(uniq)} cubes: "
            f"{_format_candidates(uniq)}. Be more specific."
        )
    # Unambiguous folded substring on the title.
    sub = cubes_df.loc[
        titles.map(fold).str.contains(folded, regex=False, na=False),
        "cube_code",
    ]
    if len(sub) == 1:
        return str(sub.iloc[0])
    if len(sub) > 1:
        uniq = sorted(set(sub.astype(str)))
        if len(uniq) == 1:
            return uniq[0]
        raise AmbiguousCubeError(
            f"Cube title {spec!r} matches {len(uniq)} cubes: "
            f"{_format_candidates(uniq)}. Be more specific."
        )
    # Unknown value.
    matches = closest_matches(spec, set(codes) | set(titles))
    if CUBE_CODE_RE.match(spec):
        if allow_unknown:
            _warn_unknown("Cube code", spec, matches)
            return spec
        raise UnknownCubeError(
            f"Cube code {spec!r} is not in the cube inventory.{_matches_suffix(matches)} "
            "Run update_cube_inventory() to refresh the inventory, or "
            "pass allow_unknown=True to proceed anyway."
        )
    raise UnknownCubeError(
        f"Cube {spec!r} is not in the cube inventory.{_matches_suffix(matches)} "
        "Run update_cube_inventory() to refresh the inventory. "
        "allow_unknown=True only passes through values that look like "
        "cube codes."
    )


def _matches_suffix(matches):
    return f" Closest matches: {', '.join(matches)}." if matches else ""


def strip_brackets(spec):
    """'[NTAC001]' -> 'NTAC001'; anything else unchanged (stripped)."""
    s = str(spec).strip()
    if len(s) >= 2 and s.startswith("[") and s.endswith("]"):
        return s[1:-1].strip()
    return s


def _candidate_label(row):
    """``"N101_1 (Nem [sex]: Férfi)"`` — canonical label when known."""
    canon = canonical_of(str(row["dimension_name"]))
    if canon:
        return (f"{row['member_code']} ({row['dimension_name']} "
                f"[{canon}]: {row['member_name']})")
    return (f"{row['member_code']} ({row['dimension_name']}: "
            f"{row['member_name']})")


def resolve_member(spec, members_df, allow_unknown=False, allow_compiled=None):
    """Resolve one member spec to ``(member_code, dimension_name)``.

    ``members_df`` is the member inventory filtered to one cube, with
    columns cube_code, dimension_name, dimension_code, member_code,
    member_name. ``spec`` may be a member code (with or without
    ``[...]``) or a member name. Name matching is diacritic- and
    case-insensitive (exact, then folded-exact, then unambiguous
    folded substring on name or code).

    ``allow_compiled`` governs :class:`CompiledMember` specs whose
    code is absent from the inventory (a grammatically valid code the
    inventory has not recorded yet): ``True`` warns and proceeds with
    ``allow_unknown`` semantics for that member only; ``False``
    raises. ``None`` (default) means "follow ``allow_unknown``".
    Compiled codes skip the name steps entirely — they are codes.
    """
    raw = str(spec).strip()
    if not raw:
        raise UnknownMemberError("Empty member specification.")
    code = strip_brackets(raw)
    codes = members_df["member_code"].astype(str)
    # 18 bundled codes contain "]@[" (EB102_W family): an exact
    # inventory-code match wins over the bracket-malformation check,
    # bare or MDX-bracketed ("[TERU_EB1]@[064_01]").
    if ("[" in code or "]" in code) and not (codes == code).any() \
            and not (codes == raw).any():
        raise ValidationError(
            f"Malformed member specification {raw!r}: brackets must "
            "wrap exactly one member code, e.g. '[NTAC001]'.")
    if not code:
        raise ValidationError(
            f"Malformed member specification {raw!r}: brackets must "
            "wrap exactly one member code, e.g. '[NTAC001]'.")
    exact_code = members_df.loc[codes == code]
    if len(exact_code) == 0:
        exact_code = members_df.loc[codes.str.upper() == code.upper()]
    if len(exact_code) >= 1:
        dims = sorted(set(exact_code["dimension_name"].astype(str)))
        canon = sorted(set(exact_code["member_code"].astype(str)))
        if len(dims) > 1 or len(canon) > 1:
            cands = [_candidate_label(r)
                     for _, r in exact_code.iterrows()]
            raise AmbiguousMemberError(
                f"Member code {raw!r} matches {len(set(cands))} "
                f"members: {_format_candidates(cands)}. "
                "The inventory reuses this code; specify the member "
                "by name or fix the inventory.")
        row = exact_code.iloc[0]
        return str(row["member_code"]), str(row["dimension_name"])
    is_compiled = isinstance(spec, CompiledMember)
    if is_compiled:
        # A compiled code is a code: never match it against names.
        if allow_compiled is None:
            allow_compiled = allow_unknown
        if allow_compiled:
            warnings.warn(
                f"Compiled member code {code!r} is not in the member "
                "inventory for this cube; proceeding as an unknown code "
                "because allow_compiled=True (the code is grammatically "
                "valid, so the inventory may just not list it yet).",
                UserWarning,
                stacklevel=3,
            )
            return code, ""
        raise UnknownMemberError(
            f"Compiled member code {code!r} is not in the member "
            "inventory for this cube. Run update_member_inventory(cube) "
            "to refresh the inventory, or pass allow_compiled=True to "
            "proceed with the compiled code anyway."
        )
    names = members_df["member_name"].astype(str)
    exact_name = members_df.loc[names == raw]
    if len(exact_name) == 1:
        row = exact_name.iloc[0]
        return str(row["member_code"]), str(row["dimension_name"])
    if len(exact_name) > 1:
        cands = sorted({_candidate_label(r) for _, r in exact_name.iterrows()})
        if len(cands) == 1:
            row = exact_name.iloc[0]
            return str(row["member_code"]), str(row["dimension_name"])
        raise AmbiguousMemberError(
            f"Member name {raw!r} matches {len(cands)} members: "
            f"{_format_candidates(cands)}. Specify the member code instead."
        )
    folded = fold(raw)
    if not folded:
        raise UnknownMemberError(
            f"Member {raw!r} is not in the member inventory for this cube.")
    fexact = members_df.loc[names.map(fold) == folded]
    if len(fexact) == 1:
        row = fexact.iloc[0]
        return str(row["member_code"]), str(row["dimension_name"])
    if len(fexact) > 1:
        cands = sorted({_candidate_label(r) for _, r in fexact.iterrows()})
        if len(cands) == 1:
            row = fexact.iloc[0]
            return str(row["member_code"]), str(row["dimension_name"])
        raise AmbiguousMemberError(
            f"Member name {raw!r} matches {len(cands)} members: "
            f"{_format_candidates(cands)}. Specify the member code instead."
        )
    # Unambiguous folded substring on name, then on code.
    sub = members_df.loc[
        names.map(fold).str.contains(folded, regex=False, na=False)
        | codes.map(fold).str.contains(folded, regex=False, na=False)
    ]
    if len(sub) == 1:
        row = sub.iloc[0]
        return str(row["member_code"]), str(row["dimension_name"])
    if len(sub) > 1:
        cands = sorted({_candidate_label(r) for _, r in sub.iterrows()})
        if len(cands) == 1:
            row = sub.iloc[0]
            return str(row["member_code"]), str(row["dimension_name"])
        raise AmbiguousMemberError(
            f"Member {raw!r} matches {len(cands)} members: "
            f"{_format_candidates(cands)}. Specify the member code instead."
        )
    matches = closest_matches(raw, set(codes) | set(names))
    if allow_unknown:
        _warn_unknown("Member", raw, matches)
        return code, ""
    raise UnknownMemberError(
        f"Member {raw!r} is not in the member inventory for this cube."
        f"{_matches_suffix(matches)} Run update_member_inventory(cube) "
        "to refresh the inventory, or pass allow_unknown=True to "
        "proceed with the value as a code."
    )
