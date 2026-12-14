"""Public data API: resolve, validate, then scrape.

``get_data`` is the only function that talks to statinfo.ksh.hu, and
it does so only after every argument has been resolved against the
inventories and validated (see :mod:`kshstatinfo.validate`). A
malformed query therefore fails fast, locally, with a
:class:`~kshstatinfo.errors.ValidationError` — never with a stray
request to the site.
"""
import math
import os
import uuid
import warnings
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, Optional

import pandas as pd
import requests

from .errors import (
    AmbiguousMemberError,
    KSHStatinfoError,
    PartialDataError,
    UnknownMemberError,
    ValidationError,
)
from .inventory import (
    _validate_base,
    _validate_retries,
    _validate_session,
    load_cube_inventory,
    load_member_inventory,
)
from .longform import to_long
from .naming import fold
from .resolve import CompiledMember, resolve_cube, resolve_member
from .scraper import BASE, HEADERS, scrape
from .validate import normalize_axis, validate_resolved

_SHORTHANDS = ("total", "all")


def _is_total_member(code, name):
    """The site's TOTAL rule: code contains TOTAL, or the folded name
    is/starts with 'mindösszesen' / 'összesen'."""
    folded = fold(name)
    return ("TOTAL" in str(code).upper()
            or folded == "mindosszesen"
            or folded.startswith("mindosszesen ")
            or folded == "osszesen"
            or folded.startswith("osszesen "))


def _total_members_of_dimension(cube_members, dimension):
    """Distinct TOTAL member codes of one dimension (inventory order)."""
    rows = cube_members[cube_members["dimension_name"] == dimension]
    out = []
    for _, r in rows.iterrows():
        code = str(r["member_code"])
        if _is_total_member(code, str(r["member_name"])) and code not in out:
            out.append(code)
    return out


def _total_member_label(cube_members, dimension, code):
    row = cube_members[
        (cube_members["dimension_name"] == dimension)
        & (cube_members["member_code"] == code)]
    name = str(row.iloc[0]["member_name"]) if len(row) else ""
    return f"{code} ({dimension}: {name})"


def _expand_shorthands(level, cube_members, allow_unknown, allow_compiled):
    """Expand ``"total"`` / ``"all"`` specs in one axis level to codes.

    * ``"total"`` resolves to the level's dimension's TOTAL member.
      The dimension is pinned by the other (concrete) members of the
      level; a level that is only ``"total"`` resolves only when the
      cube has exactly one dimension with a TOTAL member, otherwise
      an :class:`AmbiguousMemberError` lists the candidates. Never
      guessed.
    * ``"all"`` expands to all top-level (depth 0) members of the
      pinned dimension, excluding members already listed in the
      level (so the expansion can never create a duplicate). A bare
      ``"all"`` needs the cube to have exactly one dimension.
    Shorthands are matched case-insensitively (``"TOTAL"``, ``"All"``).
    The returned list keeps the original order, with each shorthand
    replaced by its expansion in place.
    """
    specs = list(level)
    shorthand_pos = [
        i for i, s in enumerate(specs)
        if isinstance(s, str) and not isinstance(s, CompiledMember)
        and fold(s) in _SHORTHANDS]
    if not shorthand_pos:
        return specs
    if len(shorthand_pos) > 1:
        raise ValidationError(
            "Only one 'total'/'all' shorthand per axis level; "
            f"got {[specs[i] for i in shorthand_pos]}.")
    concrete = [s for i, s in enumerate(specs) if i not in shorthand_pos]
    with warnings.catch_warnings():
        # Concrete specs are resolved again by the caller; warn once.
        warnings.simplefilter("ignore")
        resolved_concrete = [
            resolve_member(s, cube_members, allow_unknown=allow_unknown,
                           allow_compiled=allow_compiled)
            for s in concrete]
    if concrete and not any(d for _, d in resolved_concrete):
        raise AmbiguousMemberError(
            "'total'/'all' cannot pick a dimension: the level's other "
            "members are not in the inventory, so their dimension is "
            "unknown. Name the TOTAL/top-level members explicitly.")
    dims = {d for _, d in resolved_concrete if d}
    if len(dims) == 1:
        pinned = next(iter(dims))
    elif len(dims) > 1:
        raise AmbiguousMemberError(
            f"Axis level mixes members of different dimensions "
            f"({', '.join(sorted(dims))}), so 'total'/'all' cannot "
            "pick a dimension. Put the shorthand in a level whose "
            "other members pin one dimension.")
    else:
        pinned = None
    seen_codes = {c for c, _ in resolved_concrete}
    all_dims = sorted(set(cube_members["dimension_name"].astype(str)))
    out = []
    for i, s in enumerate(specs):
        if i not in shorthand_pos:
            out.append(s)
            continue
        word = fold(s)
        if word == "total":
            if pinned is None:
                dims_with_total = [
                    d for d in all_dims
                    if _total_members_of_dimension(cube_members, d)]
                if not dims_with_total:
                    raise UnknownMemberError(
                        "No dimension of this cube has a TOTAL member, "
                        "so 'total' cannot be resolved. Run "
                        "update_member_inventory(cube) to refresh the "
                        "inventory, or name the member explicitly.")
                if len(dims_with_total) > 1:
                    cands = []
                    for d in dims_with_total:
                        for c in _total_members_of_dimension(cube_members, d):
                            cands.append(
                                _total_member_label(cube_members, d, c))
                    raise AmbiguousMemberError(
                        f"'total' matches {len(cands)} TOTAL members: "
                        f"{', '.join(sorted(cands))}. Put 'total' in a "
                        "level with members of one dimension, or name "
                        "the TOTAL member explicitly.")
                pinned = dims_with_total[0]
            totals = _total_members_of_dimension(cube_members, pinned)
            if not totals:
                raise UnknownMemberError(
                    f"Dimension {pinned!r} has no TOTAL member.")
            if len(totals) > 1:
                cands = [_total_member_label(cube_members, pinned, c)
                         for c in totals]
                raise AmbiguousMemberError(
                    f"Dimension {pinned!r} has {len(totals)} TOTAL "
                    f"members: {', '.join(cands)}. Name the member "
                    "explicitly.")
            out.append(totals[0])
            seen_codes.add(totals[0])
        else:  # "all"
            if pinned is None:
                if not all_dims:
                    raise UnknownMemberError(
                        "Cannot expand 'all': the cube has no members "
                        "in the inventory. Run "
                        "update_member_inventory(cube) first.")
                if len(all_dims) > 1:
                    raise AmbiguousMemberError(
                        f"'all' needs a dimension: this cube has "
                        f"{len(all_dims)} dimensions "
                        f"({', '.join(all_dims)}). Put 'all' in a level "
                        "with members of one dimension.")
                pinned = all_dims[0]
            rows = cube_members[cube_members["dimension_name"] == pinned]
            if not (rows["depth"].astype(str) == "0").any():
                raise UnknownMemberError(
                    f"Cannot expand 'all': dimension {pinned!r} has no "
                    "top-level (depth 0) members in the inventory.")
            for _, r in rows.iterrows():
                if str(r["depth"]) != "0":
                    continue
                code = str(r["member_code"])
                if code not in seen_codes:
                    out.append(code)
                    seen_codes.add(code)
    return out


def _validate_get_data_args(timeout, print_type, allow_unknown,
                            allow_compiled, session=None, base=BASE):
    for name, value in (("allow_unknown", allow_unknown),
                        ("allow_compiled", allow_compiled)):
        if not isinstance(value, bool):
            raise ValidationError(f"{name} must be True or False, got {value!r}.")
    if print_type not in (0, 2) or isinstance(print_type, bool):
        raise ValidationError(
            f"print_type must be 0 or 2, got {print_type!r}.")
    _validate_session(session)
    _validate_base(base)
    timeouts = timeout if isinstance(timeout, tuple) else (timeout,)
    if (not timeouts or len(timeouts) > 2 or any(
            isinstance(t, bool) or not isinstance(t, (int, float))
            or not math.isfinite(t) or t <= 0 for t in timeouts)):
        raise ValidationError(
            f"timeout must be a positive number of seconds, got {timeout!r}.")


class _RawExportTarget(NamedTuple):
    """Where raw artefacts go: a directory, plus an explicit file
    stem (``None`` = generate a unique stem per query) and the
    explicit filename's suffix exactly as given (case preserved)."""
    directory: Path
    stem: Optional[str]
    ext: Optional[str] = None


def _validate_raw_export(raw_export, print_type=0):
    """Validate ``raw_export`` before any HTTP.

    Returns a :class:`_RawExportTarget` or ``None``. Two forms:

    * a directory (created, with parents, if missing) — each query
      saves under a generated unique filename (see
      :func:`_save_raw_export`);
    * a file path ending in ``.csv`` (``print_type=0``) or
      ``.xlsx`` (``print_type=2``) — that exact stem is used for
      both the raw export and the ``.ssq`` sibling, overwriting any
      existing files of those names. The parent directory is
      created if missing. A suffix that does not match
      ``print_type`` raises, rather than saving e.g. xlsx bytes
      under a ``.csv`` name.

    A non-path value, an empty string, an existing non-directory
    without a ``.csv``/``.xlsx`` suffix, a target that is an
    existing directory, or a directory that cannot be
    created/written raises :class:`ValidationError` locally, like
    every other malformed argument.
    """
    if raw_export is None:
        return None
    if isinstance(raw_export, bool) or not isinstance(
            raw_export, (str, os.PathLike)):
        raise ValidationError(
            "raw_export must be a directory or .csv/.xlsx file path "
            f"(str or Path) or None, got {raw_export!r}.")
    if isinstance(raw_export, str) and not raw_export.strip():
        raise ValidationError("raw_export must not be an empty path.")
    path = Path(raw_export).expanduser()
    suffix = path.suffix.lower()
    if path.is_dir():
        # An existing directory is the directory form, even if its
        # name happens to end in .csv/.xlsx.
        directory, stem, ext = path, None, None
    elif suffix in (".csv", ".xlsx"):
        expected = ".csv" if print_type == 0 else ".xlsx"
        if suffix != expected:
            raise ValidationError(
                f"raw_export {str(path)!r} ends in {suffix} but "
                f"print_type={print_type} produces {expected}; "
                "use a matching filename or a directory.")
        if not path.stem:
            raise ValidationError(
                f"raw_export {str(path)!r} has no filename stem.")
        directory, stem, ext = path.parent, path.stem, path.suffix
        for target in (directory / f"{stem}{ext}",
                       directory / f"{stem}.ssq"):
            if target.is_dir():
                raise ValidationError(
                    f"raw_export target {str(target)!r} is an "
                    "existing directory.")
    else:
        if path.exists() and not path.is_dir():
            raise ValidationError(
                f"raw_export {str(path)!r} exists and is not a "
                "directory (give a directory, or a .csv/.xlsx "
                "filename).")
        directory, stem, ext = path, None, None
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValidationError(
            f"raw_export directory {str(directory)!r} cannot be "
            f"created: {exc}") from exc
    if not os.access(directory, os.W_OK | os.X_OK):
        raise ValidationError(
            f"raw_export directory {str(directory)!r} is not "
            "writable.")
    return _RawExportTarget(directory, stem, ext)


def _save_raw_export(target, cube_code, print_type, raw_out):
    """Write the raw export + .ssq for one cube; return their paths.

    Both files share one stem. With an explicit filename
    (``target.stem``) that stem is used as given, overwriting. With
    a directory, the stem is generated unique per query —
    ``<CUBE>_<YYYYMMDD-HHMMSS>_<uuid>`` with a local-time timestamp
    (at save time) and a full UUID4 — so repeat queries of the same
    cube (different members, or the same query after the site's
    data changed) never overwrite earlier artefacts. The raw file
    is ``<stem>.csv`` (print_type=0) or ``<stem>.xlsx``
    (print_type=2); the saved query is ``<stem>.ssq``. Writes go
    through a temp file + ``os.replace`` so a failed save never
    leaves a truncated file behind. A save failure raises
    :class:`KSHStatinfoError` — the caller explicitly asked for the
    raw artefacts, so silently returning the frame without them
    would lose the provenance they wanted.
    """
    ext = target.ext or (".csv" if print_type == 0 else ".xlsx")
    stem = target.stem
    if stem is None:
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        stem = f"{cube_code}_{stamp}_{uuid.uuid4()}"
    raw_path = target.directory / f"{stem}{ext}"
    ssq_path = target.directory / f"{stem}.ssq"
    for dest, payload in ((raw_path, raw_out["raw"]),
                          (ssq_path, raw_out["ssq"])):
        tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp.write_bytes(payload)
            os.replace(tmp, dest)
        except OSError as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise KSHStatinfoError(
                f"Downloaded {cube_code} but could not save raw "
                f"export to {str(dest)!r}: {exc}") from exc
    return raw_path, ssq_path


def get_data(cube, rows, columns, allow_unknown=False, data_dir=None,
             timeout=120, print_type=0, session=None, base=BASE, retries=2,
             format="wide", allow_compiled=True, raw_export=None):
    """Download a Statinfo table as a pandas DataFrame.

    Parameters
    ----------
    cube : str
        Cube code (``"NT5C01"``) or cube title / title substring.
    rows, columns : str | list[str] | list[list[str]]
        Members for the row / column axis, given as member codes
        (``"NTAC001"`` or ``"[NTAC001]"``) or member names. A single
        string is one member; a flat list is one axis level; a list of
        lists is several levels (CrossJoin).
    allow_unknown : bool, default False
        If False (default), a cube/member code not in the inventory
        raises an error naming the closest matches. If True, a warning
        is issued and the value is passed through as a code.
    allow_compiled : bool, default True
        Whether a *compiled* member code (built by a compiler in
        :mod:`kshstatinfo.codes`, e.g. ``years(2018, 2020)``) that is
        absent from the cube's inventory warns and proceeds
        (``True``) or raises (``False``). Applies only to compiled
        codes; ordinary unknown codes follow ``allow_unknown``.
        ``allow_unknown=True`` implies ``allow_compiled=True``.
    format : {"wide", "long"}, default "wide"
        Output shape. ``"wide"`` is the table as exported (one column
        per column-level combination). ``"long"`` reshapes it to one
        row per cell (see :mod:`kshstatinfo.longform`): a column per
        axis dimension (member name in ``{dim}``, code in
        ``{dim}_code``), a ``{dim}_period`` column for an Időszak
        level, and a ``value`` column. Anything else raises
        :class:`ValidationError`.
    data_dir : str | Path, optional
        Inventory directory override (see :mod:`kshstatinfo.inventory`).
    timeout : float, default 120
        Per-request timeout in seconds (the server is slow).
    print_type : int, default 0
        Print export format: 0 = CSV (live default), 2 = .xlsx.
    session : requests.Session, optional
        Reuse a session (mainly for tests).
    base : str
        Statinfo base URL (mainly for tests).
    retries : int, default 2
        Retries per request after the first attempt (up to 3 attempts
        total), with backoff 10 s, 20 s, ...; 429/403 are never retried.
        Set ``retries=0`` for a single attempt per request.
    raw_export : str | os.PathLike, optional
        Also save the raw artefacts of the query: the Print export
        exactly as Statinfo provided it (bytes as received, no
        re-encoding — cp1250 CSV for ``print_type=0``, .xlsx for
        ``print_type=2``) and the saved query that produced it
        (``.ssq``, exactly as uploaded). Two forms:

        * a directory (created if missing): both files are saved
          there under a generated unique stem
          ``<CUBE>_<YYYYMMDD-HHMMSS>_<uuid>`` (local-time timestamp
          at save time, full UUID4), e.g.
          ``NT5C01_20261214-111441_3f6b....csv`` + same stem
          ``.ssq`` — repeat queries never overwrite earlier
          artefacts;
        * a filename ending in ``.csv`` (``print_type=0``) or
          ``.xlsx`` (``print_type=2``): that exact stem is used for
          both files (``myquery.csv`` + ``myquery.ssq``),
          overwriting existing files of those names; the parent
          directory is created if missing. A suffix not matching
          ``print_type`` raises before any HTTP.

        Only the successful attempt's artefacts are saved. The
        parsed DataFrame is returned as usual, with the saved paths
        in ``df.attrs["raw_export"]`` and ``df.attrs["ssq_path"]``.
        An invalid/unwritable path raises :class:`ValidationError`
        before any HTTP; a save failure after a successful download
        raises :class:`KSHStatinfoError`.

    The ``rows`` / ``columns`` specs also accept two shorthands
    (case-insensitive, one per axis level): ``"total"`` resolves to
    the level's dimension's TOTAL member, and ``"all"`` expands to
    all top-level members of the level's dimension. Both need the
    level's other members to pin a single dimension (see
    :func:`_expand_shorthands`); a bare ``"total"`` resolves only
    when the cube has exactly one TOTAL-bearing dimension, and a
    bare ``"all"`` only when the cube has exactly one dimension.

    Returns
    -------
    pandas.DataFrame
        The table as exported (all-NaN columns/rows dropped). Metadata
        is attached as ``df.attrs``: ``cube``, ``cube_title``,
        ``rows`` / ``columns`` (resolved member codes per level),
        ``row_dimensions`` / ``column_dimensions``, ``cells``.
        With ``format="long"``, ``df.attrs["format"] == "long"``.
    """
    _validate_retries(retries)
    _validate_get_data_args(timeout, print_type, allow_unknown,
                            allow_compiled, session=session, base=base)
    raw_target = _validate_raw_export(raw_export, print_type)
    if format not in ("wide", "long"):
        raise ValidationError(
            f"format must be 'wide' or 'long', got {format!r}.")
    # 1. Shapes first — no network, no inventory needed.
    row_levels_raw = normalize_axis(rows, "rows")
    col_levels_raw = normalize_axis(columns, "columns")

    # 2. Resolve the cube, then the members, against local inventories.
    cubes = load_cube_inventory(data_dir)
    cube_code = resolve_cube(cube, cubes, allow_unknown=allow_unknown)
    cube_title = ""
    hit = cubes.loc[cubes["cube_code"] == cube_code, "cube_title"]
    if len(hit):
        cube_title = str(hit.iloc[0])

    members = load_member_inventory(data_dir)
    cube_members = members[members["cube_code"] == cube_code]
    if cube_members.empty and not allow_unknown:
        raise UnknownMemberError(
            f"Cube {cube_code!r} has no members in the member inventory. "
            "Run update_member_inventory(cube) first, or pass "
            "allow_unknown=True to query it with raw codes."
        )

    def _resolve(levels):
        return [
            [resolve_member(spec, cube_members,
                            allow_unknown=allow_unknown,
                            allow_compiled=allow_compiled)
             for spec in _expand_shorthands(
                 level, cube_members, allow_unknown, allow_compiled)]
            for level in levels
        ]

    row_levels = _resolve(row_levels_raw)
    col_levels = _resolve(col_levels_raw)

    # 3. Structural validation — still before any HTTP request.
    cells = validate_resolved(row_levels, col_levels)
    if format == "long":
        dims = []
        for levels in (row_levels, col_levels):
            for lv in levels:
                level_dims = sorted({d for _, d in lv if d})
                if len(level_dims) != 1:
                    raise ValidationError(
                        "format='long' needs every axis level to belong "
                        "to exactly one inventoried dimension; a level "
                        f"with unknown/compiled-only members spans "
                        f"{level_dims}. Add a known member of the "
                        "dimension to the level, or use format='wide'.")
                dims.append(level_dims[0])
        if "value" in dims:
            raise ValidationError(
                "format='long' cannot reshape a query with a dimension "
                "named 'value'; its columns would collide with the "
                "long value column. Use format='wide'.")

    # 4. Scrape.
    def _bracket(levels):
        return [[f"[{code}]" for code, _ in level] for level in levels]

    raw_out = {} if raw_target is not None else None
    scrape_kwargs = {}
    if raw_out is not None:
        scrape_kwargs["_raw_out"] = raw_out
    df = scrape(
        cube_code,
        _bracket(col_levels),
        _bracket(row_levels),
        base=base,
        timeout=timeout,
        session=session,
        print_type=print_type,
        retries=retries,
        **scrape_kwargs,
    )
    if raw_target is not None:
        raw_path, ssq_path = _save_raw_export(
            raw_target, cube_code, print_type, raw_out)
        df.attrs["raw_export"] = str(raw_path)
        df.attrs["ssq_path"] = str(ssq_path)
    df.attrs["cube"] = cube_code
    df.attrs["cube_title"] = cube_title
    df.attrs["rows"] = [[c for c, _ in lv] for lv in row_levels]
    df.attrs["columns"] = [[c for c, _ in lv] for lv in col_levels]
    df.attrs["row_dimensions"] = [
        sorted({d for _, d in lv if d}) for lv in row_levels
    ]
    df.attrs["column_dimensions"] = [
        sorted({d for _, d in lv if d}) for lv in col_levels
    ]
    df.attrs["cells"] = cells
    df.attrs["source"] = "https://statinfo.ksh.hu/Statinfo"
    if format == "long":
        df = to_long(df, data_dir=data_dir)
    return df


def get_data_many(cubes, rows, columns, allow_unknown=False, data_dir=None,
                  timeout=120, print_type=0, session=None, base=BASE,
                  retries=2, format="wide", allow_compiled=True,
                  raw_export=None):
    """Download the same table from several cubes, sequentially.

    ``cubes`` is a list of cube codes or titles; ``rows``/``columns``
    are the same member specs for every cube (codes, names, compiled
    codes and the ``"total"``/``"all"`` shorthands all work as in
    :func:`get_data`). Returns a dict keyed by resolved cube code,
    each value a DataFrame with the same shape and ``df.attrs``
    metadata conventions as :func:`get_data` (including
    ``format="wide"|"long"``). One session is shared across the
    cubes; a caller-supplied ``session`` is used as-is and never
    closed, a session created here is closed at the end.

    The axis *shapes* are validated once up front (a malformed
    ``rows``/``columns`` raises :class:`ValidationError` before any
    HTTP). Per-cube resolution and the 40,000-cell check still run
    inside :func:`get_data` for each cube, before any HTTP for that
    cube — so a cube whose axes would exceed the cell limit fails
    without being fetched, and does not stop the other cubes.

    Partial failure: one cube failing does not drop the others. If
    any cube fails, :class:`PartialDataError` is raised at the end
    listing the failed cubes; the successful results are still
    available on the exception's ``.results`` (keyed by resolved
    cube code) and the per-cube exceptions on ``.errors`` (keyed by
    the cube spec as given, when the cube could not even be
    resolved). When every cube succeeds the dict is returned
    normally. A duplicate cube spec or an empty ``cubes`` raises
    :class:`ValidationError` before any HTTP.

    ``raw_export`` works as in :func:`get_data`. Give a directory:
    each cube's raw export and ``.ssq`` are saved there under a
    generated unique ``<CUBE>_<YYYYMMDD-HHMMSS>_<uuid>`` stem
    (paths in each frame's ``df.attrs``). An explicit ``.csv`` /
    ``.xlsx`` filename is accepted only for a single cube — with
    several cubes it raises :class:`ValidationError` before any
    HTTP, since each cube needs its own file. Cubes that fail
    leave no files; cubes that succeeded keep theirs even when
    :class:`PartialDataError` is raised for the others.
    """
    _validate_retries(retries)
    _validate_get_data_args(timeout, print_type, allow_unknown,
                            allow_compiled, session=session, base=base)
    raw_target = _validate_raw_export(raw_export, print_type)
    if format not in ("wide", "long"):
        raise ValidationError(
            f"format must be 'wide' or 'long', got {format!r}.")
    if isinstance(cubes, (str, bytes)) or not isinstance(cubes, (list, tuple)):
        raise ValidationError(
            "cubes must be a non-empty list of cube codes/titles, "
            f"got {cubes!r}.")
    if not all(isinstance(c, str) for c in cubes):
        raise ValidationError(
            "each cube in get_data_many must be a cube code or title "
            f"string, got {cubes!r}.")
    specs = [str(c).strip() for c in cubes]
    if not specs or any(not s for s in specs):
        raise ValidationError(
            "cubes must be a non-empty list of cube codes/titles.")
    if len(set(specs)) != len(specs):
        dupes = sorted({s for s in specs if specs.count(s) > 1})
        raise ValidationError(
            f"Duplicate cube(s) in get_data_many: {dupes}.")
    if raw_target is not None and raw_target.stem is not None \
            and len(specs) > 1:
        raise ValidationError(
            "raw_export filename cannot be used with get_data_many "
            f"for {len(specs)} cubes: each cube needs its own "
            "file. Give a directory instead (unique generated "
            "filename per cube), or query cubes one at a time.")
    # Malformed axis shapes fail fast, before any cube is fetched.
    normalize_axis(rows, "rows")
    normalize_axis(columns, "columns")
    # Duplicate *resolved* cubes (code + title of the same cube)
    # also fail fast, before any HTTP.
    cube_inventory = load_cube_inventory(data_dir)
    resolved_specs = {}
    for spec in specs:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                resolved_specs[spec] = resolve_cube(
                    spec, cube_inventory, allow_unknown=allow_unknown)
        except Exception:  # noqa: BLE001 - per-cube error path below
            resolved_specs[spec] = None
    resolved_codes = [c for c in resolved_specs.values() if c]
    if len(set(resolved_codes)) != len(resolved_codes):
        dupes = sorted({c for c in resolved_codes
                        if resolved_codes.count(c) > 1})
        raise ValidationError(
            f"Duplicate cube(s) in get_data_many: {dupes} "
            "(different specs resolving to the same cube).")
    own_session = session is None
    if own_session:
        session = requests.Session()
        session.headers.update(HEADERS)
    results, errors = {}, {}
    try:
        for spec in specs:
            try:
                df = get_data(
                    spec, rows, columns, allow_unknown=allow_unknown,
                    data_dir=data_dir, timeout=timeout,
                    print_type=print_type, session=session, base=base,
                    retries=retries, format=format,
                    allow_compiled=allow_compiled, raw_export=raw_export)
            except Exception as exc:  # noqa: BLE001 - per-cube failure
                errors[resolved_specs.get(spec) or spec] = exc
                continue
            results[str(df.attrs.get("cube", spec))] = df
    finally:
        if own_session:
            session.close()
    if errors:
        raise PartialDataError(results, errors)
    return results
