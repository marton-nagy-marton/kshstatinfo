"""Cube and member inventories.

Where the inventories live
---------------------------
The inventories are **bundled with the package** under
``src/kshstatinfo/data/`` (``cubes.csv`` — the full 1,052-cube catalog;
``members.csv`` — full member inventory, all 1,052 cubes) and are
loaded by default from there via :mod:`importlib.resources`, so the
package works out of the box with no external files.

Shadowing rule (which copy wins on read, where updates go)
----------------------------------------------------------
* **Read:** if a file with the same name exists in the user data
  directory it *shadows* the bundled copy and is used instead.
  Otherwise the bundled copy is used. An explicit ``data_dir``
  argument overrides both.
* **Write** (``update_cube_inventory`` / ``update_member_inventory``):
  the refreshed file is written to the bundled location **when it is
  writable** (e.g. an editable install); when it is not writable
  (e.g. an installed wheel in site-packages) the file is written to
  the user data directory instead, where it then shadows the bundled
  copy on subsequent reads.

The user data directory is ``$KSHSTATINFO_DATA_DIR`` when set, else
``~/.local/share/kshstatinfo``.

Schemas (identical to the workspace originals)
---------------------------------------------
``cubes.csv``: theme_code, theme_name, cube_code, cube_title
``members.csv``: cube_code, dimension_name, dimension_code,
member_code, member_name, parent_code, depth (``dimension_code`` is
blank — the site exposes no dimension codes; the dimension name is
the identifier). ``parent_code`` is the member's parent in a
hierarchical dimension (empty for top-level members) and ``depth``
counts levels below the top (0 = top level). Top-level enumeration
fills only depth-0 rows; ``update_member_inventory(..., expand=True)``
walks the tree and adds the children. Files written before the
``parent_code``/``depth`` columns existed still load: the columns are
added on read with ``parent_code=""`` and ``depth="0"``.

The bundled ``members.csv`` is the full member inventory from the
2026-12-11 sweep of all 1,052 cubes (top-level + expanded rows),
repaired and verified before shipping in 0.8.0.
"""
import csv
import json
import math
import numbers
import os
import re
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .adaptive import AdaptiveContext, adaptive_summary_disabled
from .enumerate import (
    ReconstructionError,
    _fetch_search_view_page,
    fetch_search_view,
    reconstruct_tree,
    return_to_elements,
)
from .errors import ScrapingError, UnknownCubeError, ValidationError
from .fingerprint import compute_fingerprint, fingerprint_from_rows
from .naming import canonical_of, dimension_names_for, fold
from .resolve import closest_matches, resolve_cube
from .scraper import BASE, HEADERS, _collect_form_data, _soup

CUBE_COLUMNS = ["theme_code", "theme_name", "cube_code", "cube_title"]
MEMBER_COLUMNS = [
    "cube_code",
    "dimension_name",
    "dimension_code",
    "member_code",
    "member_name",
    "parent_code",
    "depth",
]
CUBE_FILE = "cubes.csv"
MEMBER_FILE = "members.csv"
MANIFEST_FILE = "inventory_manifest.json"


@dataclass(frozen=True)
class CubeReachability:
    """Result of :func:`cube_reachable`.

    ``cube`` is the resolved cube code (or the supplied spec when it
    could not be resolved), ``reachable`` is True only when the
    server returned the cube's real detail page, ``status`` is a
    machine-readable classification (``"reachable"``, ``"denied"``,
    ``"database_error"``, ``"connection_error"``, ``"http_error"``,
    ``"unknown_cube"``, ``"error_page"``, ``"empty_response"`` or
    ``"unexpected_response"``), and ``detail`` is a human-readable
    explanation including the server's own message where available.
    ``http_status`` and ``url`` describe the detail-page response
    when one was received. The object is truthy exactly when
    ``reachable`` is True, so ``if cube_reachable("NT5C01"): ...``
    works as expected.
    """

    cube: str
    reachable: bool
    status: str
    detail: str
    http_status: int | None = None
    url: str = ""

    def __bool__(self):
        return bool(self.reachable)


class _PartialResult(Exception):
    """Internal: an update path finished partially, not cleanly.

    Raised by the parallel member helper (and the sequential member
    path) when a dimension fails after some dimensions completed, or
    when the detail-page check fails before any dimension. Carries
    the partial summary plus the original exception. The public
    function converts it into a returned failed summary when
    ``sync=True`` (so the caller gets the partial sync report) or
    re-raises the original exception otherwise — preserving the
    pre-0.4.0 behaviour for ``sync=False``.
    """

    def __init__(self, summary, original=None, stopped=False):
        super().__init__(summary.get("error") or "partial update")
        self.summary = summary
        self.original = original
        self.stopped = stopped


def _validate_workers(workers):
    """``workers`` must be a positive integer (bool is not accepted)."""
    if (isinstance(workers, bool)
            or not isinstance(workers, numbers.Integral)
            or workers < 1):
        raise ValueError(
            f"workers must be a positive integer, got {workers!r}")
    return workers


def _validate_retries(retries):
    """``retries`` must be a non-negative integer (bool is not accepted)."""
    if (isinstance(retries, bool)
            or not isinstance(retries, numbers.Integral)
            or retries < 0):
        raise ValueError(
            f"retries must be a non-negative integer, got {retries!r}")
    return retries


def _validate_timeout(timeout):
    """``timeout`` must be a positive number or (connect, read) pair."""
    timeouts = timeout if isinstance(timeout, tuple) else (timeout,)
    if (not timeouts or len(timeouts) > 2 or any(
            isinstance(t, bool) or not isinstance(t, (int, float))
            or not math.isfinite(t) or t <= 0 for t in timeouts)):
        raise ValidationError(
            f"timeout must be a positive number of seconds, got {timeout!r}.")
    return timeout


def _validate_bool(name, value):
    """Boolean flags must be real bools (``"false"`` is truthy)."""
    if not isinstance(value, bool):
        raise ValidationError(f"{name} must be True or False, got {value!r}")
    return value


def _validate_sleep(sleep):
    """``sleep`` must be a finite, non-negative number of seconds."""
    if (isinstance(sleep, bool)
            or not isinstance(sleep, (int, float))
            or not math.isfinite(sleep) or sleep < 0):
        raise ValidationError(
            f"sleep must be a non-negative number of seconds, got {sleep!r}")
    return sleep


def _validate_nonnegative_int(name, value):
    if (isinstance(value, bool)
            or not isinstance(value, numbers.Integral) or value < 0):
        raise ValidationError(
            f"{name} must be a non-negative integer, got {value!r}")
    return int(value)


def _validate_session(session):
    """A supplied session must look like ``requests.Session``."""
    if session is not None and not callable(
            getattr(session, "request", None)):
        raise ValidationError(
            "session must be a requests.Session (or compatible object "
            f"with a request method), got {session!r}.")
    return session


def _validate_base(base):
    if not isinstance(base, str) or not base.strip():
        raise ValidationError(f"base must be a non-empty URL, got {base!r}.")
    return base.strip().rstrip("/")


def _validate_session_factory(session_factory):
    if session_factory is not None and not callable(session_factory):
        raise ValidationError(
            "session_factory must be a callable returning a fresh "
            f"session, got {session_factory!r}")
    return session_factory


def _validate_themes(themes):
    """Normalise ``themes`` to a list of theme codes (or ``None``).

    A bare string (``"AAAB"``) or a generator must not silently
    degrade: the string would be iterated character by character and
    the generator exhausted by a length check, both producing a
    wrong/empty crawl instead of an error.
    """
    if themes is None:
        return None
    if isinstance(themes, (str, bytes)) or not isinstance(
            themes, (list, tuple, set, frozenset)):
        raise ValidationError(
            "themes must be None (all themes) or a non-empty list of "
            f"theme codes, got {themes!r}.")
    out = []
    for theme in themes:
        if not isinstance(theme, str) or not theme.strip():
            raise ValidationError(
                "themes must be None (all themes) or a non-empty list "
                f"of theme codes, got {themes!r}.")
        code = theme.strip()
        if code not in out:
            out.append(code)
    if not out:
        raise ValidationError(
            "themes must be None (all themes) or a non-empty list of "
            "theme codes.")
    return out


def _validate_adaptive(workers_min, workers_max, adaptive_interval):
    """Adaptive parameters: positive-int bounds, min <= max, positive interval.

    Only checked when ``adaptive=True`` (mirroring the sweep runner,
    which validates the same way). No upper cap of 32 is enforced
    here — the non-adaptive path accepts any positive worker count,
    and the cap is a sweep-runner policy, not a package rule.
    """
    for name, value in (("workers_min", workers_min),
                        ("workers_max", workers_max)):
        if (isinstance(value, bool)
                or not isinstance(value, numbers.Integral)
                or value < 1):
            raise ValueError(
                f"{name} must be a positive integer, got {value!r}")
    if workers_min > workers_max:
        raise ValueError(
            f"workers_min ({workers_min}) must be <= "
            f"workers_max ({workers_max})")
    if (isinstance(adaptive_interval, bool)
            or not isinstance(adaptive_interval, (int, float))
            or not math.isfinite(adaptive_interval)
            or adaptive_interval <= 0):
        raise ValueError(
            "adaptive_interval must be a positive number, got "
            f"{adaptive_interval!r}")
    return workers_min, workers_max, adaptive_interval


def _new_session(member=False):
    """A fresh session with the headers the site expects.

    One session per worker thread: ``requests.Session`` is not
    thread-safe, so sessions are never shared between workers.
    """
    session = requests.Session()
    if member:
        session.headers.update({
            "User-Agent": HEADERS["User-Agent"],
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "hu-HU,hu;q=0.9,en;q=0.5",
        })
    else:
        session.headers.update(HEADERS)
    return session


def _check_session_workers(session, workers):
    """A caller-supplied session can only be used sequentially."""
    if session is not None and workers != 1:
        raise ValueError(
            "A single shared session cannot be used with workers > 1 "
            "(sessions are not thread-safe). Pass session_factory "
            "instead, or use workers=1."
        )


# ---------------------------------------------------------------- paths

def bundled_data_dir():
    """Directory of the inventories shipped inside the package."""
    try:
        from importlib import resources
        return Path(str(resources.files("kshstatinfo") / "data"))
    except Exception:  # pragma: no cover - fallback for odd installs
        return Path(__file__).resolve().parent / "data"


def user_data_dir():
    """Per-user data directory (env override, else XDG-style default)."""
    env = os.environ.get("KSHSTATINFO_DATA_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".local" / "share" / "kshstatinfo"


def _is_writable_dir(path):
    return os.access(path, os.W_OK)


def resolve_inventory_path(filename, data_dir=None):
    """Path to read ``filename`` from (shadowing rule, see module doc)."""
    if data_dir is not None:
        return Path(data_dir) / filename
    user_path = user_data_dir() / filename
    if user_path.exists():
        return user_path
    return bundled_data_dir() / filename


def writable_inventory_path(filename, data_dir=None, create=True):
    """Path to write ``filename`` to, and whether it shadows the bundle.

    Returns ``(path, shadows_bundled)``. Rule: an explicit ``data_dir``
    wins; otherwise the update goes to the copy that reads are using —
    the existing user shadow if there is one, else the bundled file
    when it is writable, else a new user shadow.
    """
    if data_dir is not None:
        path = Path(data_dir) / filename
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        return path, True
    user_path = user_data_dir() / filename
    if user_path.exists():
        return user_path, True
    bundled = bundled_data_dir() / filename
    if _is_writable_dir(bundled.parent):
        return bundled, False
    if create:
        user_path.parent.mkdir(parents=True, exist_ok=True)
    return user_path, True


def inventory_locations(filename):
    """Report where an inventory file is read from and written to.

    ``filename`` is a bare inventory/reference filename (``"cubes.csv"``),
    not a path. Reporting the locations creates nothing: the user data
    directory is only created by an actual update that writes there.
    """
    if (not isinstance(filename, str) or not filename.strip()
            or filename.strip() != Path(filename.strip()).name
            or "/" in filename or "\\" in filename
            or filename.strip() in (".", "..")):
        raise ValidationError(
            "filename must be a bare inventory filename such as "
            f"'cubes.csv', got {filename!r}.")
    filename = filename.strip()
    read_path = resolve_inventory_path(filename)
    write_path, shadows = writable_inventory_path(filename, create=False)
    return {
        "filename": filename,
        "read_from": str(read_path),
        "read_from_bundled": read_path.parent == bundled_data_dir(),
        "write_to": str(write_path),
        "write_shadows_bundled": shadows,
    }


# ---------------------------------------------------------------- load/save

def _empty_df(columns):
    return pd.DataFrame({c: pd.Series(dtype=str) for c in columns})


def _read_inventory_csv(path, columns, required):
    """Read an inventory CSV; empty file -> empty frame, corrupt -> error."""
    try:
        if not path.read_bytes().strip():
            return _empty_df(columns)
        import warnings as _warnings
        with _warnings.catch_warnings():
            _warnings.simplefilter("error", pd.errors.ParserWarning)
            df = pd.read_csv(path, dtype=str, keep_default_na=False,
                             index_col=False, on_bad_lines="error")
        if len(set(df.columns)) != len(df.columns):
            raise ValidationError(
                f"Inventory file {path} has duplicate columns "
                f"{list(df.columns)}.")
    except Exception as exc:
        raise ValidationError(
            f"Inventory file {path} is unreadable or corrupt "
            f"({type(exc).__name__}: {exc}). It must be a UTF-8 CSV "
            f"with columns {columns}.") from exc
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValidationError(
            f"Inventory file {path} is missing required column(s) "
            f"{missing}; found {list(df.columns)}. It must be a UTF-8 "
            f"comma-separated CSV with columns {columns}.")
    for col in columns:
        if col not in df.columns:
            df[col] = ""
    return df[columns]


def load_cube_inventory(data_dir=None):
    """Load the cube inventory CSV as a DataFrame (empty if absent)."""
    path = resolve_inventory_path(CUBE_FILE, data_dir)
    if not path.exists():
        return _empty_df(CUBE_COLUMNS)
    return _read_inventory_csv(path, CUBE_COLUMNS, CUBE_COLUMNS)


def load_member_inventory(data_dir=None):
    """Load the member inventory CSV as a DataFrame (empty if absent).

    Files written before the ``parent_code``/``depth`` columns existed
    still load: the missing columns are added on read, with
    ``parent_code=""`` and ``depth="0"`` (top level) for every row.
    """
    path = resolve_inventory_path(MEMBER_FILE, data_dir)
    if not path.exists():
        return _empty_df(MEMBER_COLUMNS)
    df = _read_inventory_csv(path, MEMBER_COLUMNS, MEMBER_COLUMNS[:5])
    df["depth"] = df["depth"].replace("", "0")
    return df


def _atomic_write_csv(df, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_csv(tmp, index=False)
    os.replace(tmp, path)


def _atomic_write_json(obj, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_manifest(path):
    """Load ``inventory_manifest.json`` (empty manifest if absent/unreadable)."""
    path = Path(path)
    if not path.exists():
        return {"cubes": {}, "themes": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"cubes": {}, "themes": {}}
    if not isinstance(data, dict):
        return {"cubes": {}, "themes": {}}
    # Wrong-typed sections/entries (hand-edited or corrupt manifest)
    # degrade to empty rather than crashing readers downstream.
    for section in ("cubes", "themes"):
        entries = data.get(section)
        if not isinstance(entries, dict):
            data[section] = {}
        else:
            data[section] = {
                str(k): v for k, v in entries.items()
                if isinstance(v, dict)}
    return data


def _update_manifest(data_dir, cubes=None, themes=None):
    """Merge entries into the manifest (atomic write).

    ``cubes`` maps cube code -> entry dict (``checked_at``, ``status``,
    ``members``, ``dims``, ``seconds``, ``fingerprint``); ``themes``
    maps theme code -> entry dict (``checked_at``, ``cubes``). Entries
    must already carry their ``checked_at``. Returns ``None`` on
    success, or an error string — a manifest failure must never break
    the inventory write, so callers record the string as a quirk
    instead of raising.
    """
    try:
        path, _shadows = writable_inventory_path(MANIFEST_FILE, data_dir)
        manifest = _load_manifest(path)
        for code, entry in (cubes or {}).items():
            manifest["cubes"][code] = entry
        for code, entry in (themes or {}).items():
            manifest["themes"][code] = entry
        _atomic_write_json(manifest, path)
        return None
    except Exception as exc:  # noqa: BLE001 - manifest must never raise
        return f"manifest update failed: {exc!r}"


def inventory_status(data_dir=None):
    """Freshness report for the inventories in ``data_dir``.

    Returns ``{"cubes", "members", "themes", "newest_check",
    "oldest_check", "never_checked", "failing", "skipped_unchanged",
    "manifest_path"}``.
    ``themes`` is the number of distinct themes in the cube
    inventory; ``newest_check``/``oldest_check`` are UTC ISO strings
    (or ``None`` when nothing has been checked yet) over all
    ``checked_at`` values in the manifest; ``never_checked`` lists
    cube codes in the cube inventory with no manifest entry;
    ``failing`` lists cube codes whose latest manifest status is
    ``"failed"``; ``skipped_unchanged`` lists cube codes whose
    latest check skipped re-enumeration because the fingerprint
    matched (their stored rows were verified current). Works when no
    manifest exists yet (all cubes ``never_checked``, checks ``None``).
    """
    cubes = load_cube_inventory(data_dir)
    members = load_member_inventory(data_dir)
    manifest_path = resolve_inventory_path(MANIFEST_FILE, data_dir)
    manifest = _load_manifest(manifest_path)
    cube_entries = manifest.get("cubes", {})
    theme_entries = manifest.get("themes", {})
    checks = [e.get("checked_at") for e in cube_entries.values()
              if isinstance(e.get("checked_at"), str)
              and e.get("checked_at")]
    checks += [e.get("checked_at") for e in theme_entries.values()
               if isinstance(e.get("checked_at"), str)
               and e.get("checked_at")]
    cube_codes = set(cubes["cube_code"]) if not cubes.empty else set()
    return {
        "cubes": len(cubes),
        "members": len(members),
        "themes": len(set(cubes["theme_code"])) if not cubes.empty else 0,
        "newest_check": max(checks) if checks else None,
        "oldest_check": min(checks) if checks else None,
        "never_checked": sorted(cube_codes - set(cube_entries)),
        "failing": sorted(code for code, e in cube_entries.items()
                          if e.get("status") == "failed"),
        "skipped_unchanged": sorted(
            code for code, e in cube_entries.items()
            if e.get("skipped_unchanged")),
        "manifest_path": str(manifest_path),
    }


# ---------------------------------------------------------------- queries

def _regex_contains(series, pattern):
    """``str.contains(regex=True)`` with a package error on bad regex."""
    try:
        return series.str.contains(pattern, case=False, na=False,
                                   regex=True)
    except Exception as exc:  # re.error and friends
        raise ValidationError(
            f"Invalid regex {pattern!r}: {exc}") from exc


def _validate_optional_filter(name, value):
    """An optional string filter: ``None`` or a non-empty string."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(
            f"{name} must be None or a non-empty string, got {value!r}.")
    return value.strip()


def query_cube_inventory(code=None, theme=None, title=None, regex=False,
                         data_dir=None):
    """Search the cube inventory.

    - ``code``: cube code, exact but case-insensitive (``"NT5C01"``).
    - ``theme``: theme code (case-insensitive, e.g. ``"AAAB"``) or
      theme-name substring (diacritic- and case-insensitive, e.g.
      ``"nepesseg"`` matches ``"Népesség..."``).
    - ``title``: cube-title substring (diacritic- and
      case-insensitive), or a regular expression when ``regex=True``
      (regex matching is case-insensitive but not diacritic-folded).
    All filters combine (AND). Returns a DataFrame with columns
    ``theme_code``, ``theme_name``, ``cube_code``, ``cube_title``
    (empty, with those columns, when nothing matches).
    """
    _validate_bool("regex", regex)
    code = _validate_optional_filter("code", code)
    theme = _validate_optional_filter("theme", theme)
    title = _validate_optional_filter("title", title)
    df = load_cube_inventory(data_dir)
    if code is not None:
        df = df[df["cube_code"].astype(str).str.upper() == code.upper()]
    if theme is not None:
        df = df[
            (df["theme_code"].astype(str).str.upper() == theme.upper())
            | df["theme_name"].astype(str).map(fold).str.contains(
                fold(theme), regex=False, na=False)
        ]
    if title is not None:
        if regex:
            df = df[_regex_contains(df["cube_title"], title)]
        else:
            df = df[df["cube_title"].astype(str).map(fold).str.contains(
                fold(title), regex=False, na=False)]
    return df.reset_index(drop=True)

def query_member_inventory(cube, dimension=None, query=None, regex=False,
                           data_dir=None, allow_unknown=False):
    """Members of one cube, optionally filtered.

    ``cube`` may be a cube code or a cube title (resolved against the
    cube inventory). ``dimension`` filters by dimension name (literal
    or canonical alias, diacritic- and case-insensitive; an alias
    matches every literal dimension name it covers, and an unknown
    dimension yields an empty frame). ``query`` filters member
    code/name by diacritic- and case-insensitive substring (or regex
    when ``regex=True``; regex is case-insensitive, not folded).
    Returns a DataFrame with the member-inventory columns.

    An unknown cube raises :class:`UnknownCubeError` unless
    ``allow_unknown=True``, in which case a warning is issued and an
    empty DataFrame is returned.
    """
    _validate_bool("regex", regex)
    _validate_bool("allow_unknown", allow_unknown)
    dimension = _validate_optional_filter("dimension", dimension)
    query = _validate_optional_filter("query", query)
    cubes = load_cube_inventory(data_dir)
    try:
        code = resolve_cube(cube, cubes, allow_unknown=allow_unknown)
    except UnknownCubeError:
        if allow_unknown:
            warnings.warn(
                f"Cube {cube!r} is not in the cube inventory; returning "
                "an empty member frame.",
                UserWarning,
                stacklevel=2,
            )
            return _empty_df(MEMBER_COLUMNS)
        raise
    df = load_member_inventory(data_dir)
    df = df[df["cube_code"] == code]
    if dimension is not None:
        d = dimension
        # Canonical ("geo", "teaor", ...) expands to its literal names;
        # a literal name matches itself. Matching is folded.
        lits = {fold(x) for x in dimension_names_for(d)}
        df = df[df["dimension_name"].astype(str).map(fold).isin(lits)]
    if query is not None:
        q = query
        if regex:
            df = df[
                _regex_contains(df["member_code"], q)
                | _regex_contains(df["member_name"], q)
            ]
        else:
            fq = fold(q)
            df = df[
                df["member_code"].astype(str).map(fold).str.contains(
                    fq, regex=False, na=False)
                | df["member_name"].astype(str).map(fold).str.contains(
                    fq, regex=False, na=False)
            ]
    return df.reset_index(drop=True)


# ---------------------------------------------------------------- cube info

_TIME_CODE_RES = [
    ("cumulative", re.compile(r"^(\d{4})-01(?:0[2-9]|1[0-2])$")),
    ("quarter", re.compile(r"^(\d{4})-N[1-4]$")),
    ("half-year", re.compile(r"^(\d{4})-F[12]$")),
    ("month", re.compile(r"^(\d{4})-(?:0[1-9]|1[0-2])$")),
    ("year", re.compile(r"^(\d{4})$")),
]
_GRANULARITY_ORDER = ["year", "quarter", "half-year", "month", "cumulative"]


def cube_info(cube, data_dir=None):
    """Describe one cube from the inventories (no HTTP).

    Returns ``{"cube", "cube_title", "theme_code", "theme_name",
    "members", "dimensions", "time", "last_check"}`` where
    ``dimensions`` is a list of ``{"name", "canonical", "members",
    "top_level", "max_depth"}`` (in the site's dimension order),
    ``time`` is ``{"min_year", "max_year", "granularity"}`` over the
    cube's Időszak codes (``granularity`` lists which of
    year/quarter/half-year/month/cumulative are present) or ``None``
    when the cube has no Időszak dimension, and ``last_check`` is
    the cube's manifest entry (``checked_at``, ``status``, ...)
    or ``None`` when it was never checked.
    """
    cubes = load_cube_inventory(data_dir)
    code = resolve_cube(cube, cubes)
    row = cubes.loc[cubes["cube_code"] == code]
    title = str(row.iloc[0]["cube_title"]) if len(row) else ""
    theme_code = str(row.iloc[0]["theme_code"]) if len(row) else ""
    theme_name = str(row.iloc[0]["theme_name"]) if len(row) else ""
    members = load_member_inventory(data_dir)
    cube_members = members[members["cube_code"] == code]
    dimensions = []
    for dim_name, group in cube_members.groupby(
            "dimension_name", sort=False):
        depths = []
        for d in group["depth"].astype(str):
            try:
                depth = int(d)
            except ValueError:
                raise ValidationError(
                    f"Member inventory for {code} dimension "
                    f"{dim_name!r} has non-integer depth {d!r}; "
                    f"the inventory file is corrupt.")
            if depth < 0:
                raise ValidationError(
                    f"Member inventory for {code} dimension "
                    f"{dim_name!r} has negative depth {d!r}; "
                    f"the inventory file is corrupt.")
            depths.append(depth)
        dimensions.append({
            "name": str(dim_name),
            "canonical": canonical_of(str(dim_name)),
            "members": len(group),
            "top_level": sum(1 for d in depths if d == 0),
            "max_depth": max(depths) if depths else 0,
        })
    time_info = None
    time_rows = cube_members[
        cube_members["dimension_name"].isin(dimension_names_for("time"))]
    if not time_rows.empty:
        years_seen, gran = set(), set()
        for c in time_rows["member_code"].astype(str):
            for name, rx in _TIME_CODE_RES:
                m = rx.match(c)
                if m:
                    years_seen.add(int(m.group(1)))
                    gran.add(name)
                    break
        if years_seen:
            time_info = {
                "min_year": min(years_seen),
                "max_year": max(years_seen),
                "granularity": [g for g in _GRANULARITY_ORDER if g in gran],
            }
    manifest_path = resolve_inventory_path(MANIFEST_FILE, data_dir)
    manifest = _load_manifest(manifest_path)
    entry = manifest.get("cubes", {}).get(code)
    return {
        "cube": code,
        "cube_title": title,
        "theme_code": theme_code,
        "theme_name": theme_name,
        "members": len(cube_members),
        "dimensions": dimensions,
        "time": time_info,
        "last_check": entry,
    }


# ---------------------------------------------------------------- cube crawl

def _load_bundled_themes():
    from importlib import resources
    text = (resources.files("kshstatinfo") / "data" / "themes.json").read_text(
        encoding="utf-8"
    )
    return json.loads(text)


# Cube codes may carry an underscore suffix (_W, _G, _T); the character
# class must include "_" or codes like FE0A01_W truncate to FE0A01,
# which is a different (non-public) cube that returns a denial page.
_HA_RE = re.compile(r"QueryServlet\?ha=([A-Za-z0-9_]+)")


def parse_cubes(html_content):
    """Return {cube_code: title} from an index.jsp page after theme select."""
    soup = BeautifulSoup(html_content, "html.parser")
    cubes = {}
    for a in soup.find_all("a", href=True):
        m = _HA_RE.search(a["href"])
        if not m:
            continue
        code = m.group(1)
        title = a.get_text(strip=True)
        if code not in cubes or (not cubes[code] and title):
            cubes[code] = title
    return cubes


def _sync_cube_inventory(out_path, existing_before, crawled):
    """Prune the cube inventory to the freshly crawled set (sync mode).

    ``existing_before`` is the cube inventory as loaded before the
    crawl; ``crawled`` maps theme code -> {cube code: title} for the
    themes actually crawled in this run. Stored cubes of a crawled
    theme that are absent from the fresh crawl are dropped; cubes of
    themes not crawled are untouched. Returns the sync report
    ``{"added", "removed", "unchanged", "skipped_empty"}`` with plain
    cube-code strings (cube codes are unique across the catalog).

    Safety guard: a crawled theme whose fresh crawl returned zero
    cubes is *not* pruned — an empty parse is far more likely a
    site/rendering quirk than a theme that genuinely lost every cube
    — and is listed in ``skipped_empty`` instead. Returns
    ``(sync_report, cubes_total_after_pruning)``.
    """
    current = pd.read_csv(out_path, dtype=str, keep_default_na=False)
    for col in CUBE_COLUMNS:
        if col not in current.columns:
            current[col] = ""
    current = current[CUBE_COLUMNS]
    skipped_empty = sorted(t for t, cs in crawled.items() if not cs)
    prunable = {t for t in crawled if t not in skipped_empty}
    # Only prunable themes contribute to the diff: a skipped-empty
    # theme's stored cubes are neither removed nor reported removed
    # (they stay in the file untouched).
    stored = {(r["theme_code"], r["cube_code"])
              for _, r in existing_before.iterrows()
              if r["theme_code"] in prunable}
    fresh = {(t, c) for t, cs in crawled.items() for c in cs}
    added = sorted(c for (_t, c) in fresh - stored)
    removed = sorted(c for (_t, c) in stored - fresh)
    unchanged = len(fresh & stored)
    keep = [
        not (row.theme_code in prunable
             and (row.theme_code, row.cube_code) not in fresh)
        for row in current.itertuples(index=False)
    ]
    pruned = current[keep].reset_index(drop=True)
    _atomic_write_csv(pruned, out_path)
    return ({"added": added, "removed": removed, "unchanged": unchanged,
             "skipped_empty": skipped_empty}, len(pruned))


def _member_sync_report(pre_rows, post_rows, completed_dims, partial):
    """Diff a cube's member rows before vs after enumeration (sync mode).

    ``pre_rows``/``post_rows`` are DataFrames (or row lists) with
    ``dimension_name``/``member_code``; the diff is scoped to
    ``completed_dims`` — dimensions never enumerated are excluded.
    Identity is the (dimension, member code) pair; ``added``/``removed``
    are reported as sorted, de-duplicated member-code strings and
    ``unchanged`` counts unchanged (dimension, code) pairs. ``partial``
    is True when the enumeration did not complete (failure or stop).
    """
    def _keys(rows):
        if hasattr(rows, "iterrows"):
            return {(r["dimension_name"], r["member_code"])
                    for _, r in rows.iterrows()}
        return {(r["dimension_name"], r["member_code"]) for r in rows}

    pre = {(d, c) for (d, c) in _keys(pre_rows) if d in completed_dims}
    post = {(d, c) for (d, c) in _keys(post_rows) if d in completed_dims}
    return {
        "added": sorted({c for (_d, c) in post - pre}),
        "removed": sorted({c for (_d, c) in pre - post}),
        "unchanged": len(pre & post),
        "partial": bool(partial),
        "dimensions": sorted(completed_dims),
    }


def _fetch_theme_cubes(session, code, timeout, retries=2, stats=None):
    """POST ThemeRequestServlet + re-GET index.jsp, parse the cubes."""
    _timed_request(session, "post", f"{BASE}/ThemeRequestServlet",
                   timeout, data={"szstId": code}, retries=retries,
                   stats=stats)
    r2 = _timed_request(session, "get", f"{BASE}/index.jsp", timeout,
                        retries=retries, stats=stats)
    if "error.jsp" in r2.url or "nincs engedélyezve" in _response_text(r2) \
            or not r2.content.strip():
        raise ScrapingError(
            f"Statinfo error page while crawling theme {code} "
            f"({r2.url}); theme not marked done.")
    return parse_cubes(r2.content)


def _update_cube_inventory_parallel(all_themes, done, progress, progress_path,
                                    out_path, shadows, themes, data_dir,
                                    sleep, timeout, session_factory, workers,
                                    retries=2, adaptive_ctx=None, stop=None):
    """Theme crawl with one worker (and one session) per theme.

    Workers only fetch; all merging and file writes happen here in the
    calling thread, so the CSV and progress file are never written
    concurrently. Returns ``(summary, crawled)`` where ``crawled``
    maps theme code -> {cube code: title} for the themes actually
    crawled in this run (used by the sync post-pass). With
    ``adaptive_ctx``, the executor runs at the ceiling and the pool
    enforces the live count; ``stop`` (a threading.Event) is checked
    before a theme starts. A KeyboardInterrupt returns a partial
    summary with ``stopped_early=True`` instead of propagating (the
    caller skips the sync post-pass for stopped runs); any other
    exception from a theme propagates, aborting the crawl as before.
    """
    existing = load_cube_inventory(data_dir)
    rows = existing.to_dict("records") if not existing.empty else []
    seen = {(r["theme_code"], r["cube_code"]) for r in rows}
    total_new = 0
    quirks = []
    crawled = {}
    todo = [t for t in all_themes
            if not (themes is None and t["code"] in done)]
    stats = adaptive_ctx.stats if adaptive_ctx is not None else None

    def _run_theme(theme):
        code, name = theme["code"], theme["name"]
        if stop is not None and stop.is_set():
            return code, name, None
        if adaptive_ctx is not None:
            adaptive_ctx.acquire()
        if stop is not None and stop.is_set():
            # Woken by a permit release after the stop was set: do not
            # fetch, just hand the permit back.
            if adaptive_ctx is not None:
                adaptive_ctx.release()
            return code, name, None
        sess = (session_factory() if session_factory is not None
                else _new_session())
        try:
            cubes = _fetch_theme_cubes(sess, code, timeout, retries=retries,
                                       stats=stats)
        except BaseException:
            if stats is not None:
                stats.record_unit_failure()
            raise
        finally:
            sess.close()
            if adaptive_ctx is not None:
                adaptive_ctx.release()
        time.sleep(sleep)
        return code, name, cubes

    ex = ThreadPoolExecutor(
        max_workers=adaptive_ctx.hi if adaptive_ctx is not None else workers)
    stopped = False
    try:
        futs = [ex.submit(_run_theme, t) for t in todo]
        for fut in as_completed(futs):
            code, name, cubes = fut.result()
            if cubes is None:
                continue  # stopped before this theme started
            crawled[code] = cubes
            for cube_code, title in sorted(cubes.items()):
                key = (code, cube_code)
                if key in seen:
                    continue
                rows.append({"theme_code": code, "theme_name": name,
                             "cube_code": cube_code, "cube_title": title})
                seen.add(key)
                total_new += 1
            _atomic_write_csv(pd.DataFrame(rows, columns=CUBE_COLUMNS), out_path)
            if cubes:
                progress["done"] = sorted(done | {code})
                progress.setdefault("counts", {})[code] = len(cubes)
                progress_path.write_text(
                    json.dumps(progress, ensure_ascii=False, indent=1),
                    encoding="utf-8")
                done.add(code)
                err = _update_manifest(data_dir, themes={code: {
                    "checked_at": _utc_now(), "cubes": len(cubes)}})
                if err:
                    quirks.append(err)
            else:
                quirks.append(
                    f"theme {code}: crawl returned zero cubes; not "
                    "marked done, will retry on the next run")
    except KeyboardInterrupt:
        stopped = True
        if stop is not None:
            stop.set()
        ex.shutdown(wait=False, cancel_futures=True)
    except BaseException:
        ex.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        ex.shutdown(wait=True)
    return {
        "themes_done": len(done),
        "cubes_total": len(rows),
        "cubes_new_this_run": total_new,
        "output": str(out_path),
        "shadows_bundled": shadows,
        "workers": workers,
        "quirks": quirks,
        "stopped_early": stopped,
    }, crawled


def update_cube_inventory(data_dir=None, themes=None, sleep=2.0, timeout=120,
                          session=None, workers=32, session_factory=None,
                          retries=2, adaptive=False, workers_min=1,
                          workers_max=32, adaptive_interval=30, sync=False):
    """Re-crawl the Statinfo theme tree into the cube inventory CSV.

    For each theme (all 99 by default, or the given theme codes):
    POST ``ThemeRequestServlet {szstId}``, re-GET ``index.jsp`` and
    parse ``QueryServlet?ha=<CODE>`` links. Resumable: progress is
    stored next to the CSV and finished themes are skipped on re-run.

    ``workers`` (default 32) runs themes concurrently in a thread
    pool, one session per worker — the server is slow and mostly
    waited on, so this is where the time goes. Calibrated 2026-12-09:
    request throughput still rises up to ~32 workers (about 90% of
    the ~3,300 requests/hour ceiling the latency trend implies);
    beyond that each doubling buys only a few percent while every
    request gets slower, so lower ``workers`` if the server slows
    down or starts erroring. ``workers=1`` is the original sequential
    path (one session, themes in order). A caller-supplied
    ``session`` can only be used with ``workers=1``; pass
    ``session_factory`` (a callable returning a fresh session, mainly
    for tests) to inject sessions for parallel runs.

    ``retries`` (default 2) is the number of retries per request after
    the first attempt (up to 3 attempts total), with backoff 10 s, 20 s,
    ...; 429/403 are never retried. Set ``retries=0`` for a single
    attempt per request.

    ``adaptive`` (default False) adjusts the live worker count from
    measured request latency and error rate over the last 60 outcomes
    (grow at <=8 s median latency with <=2% errors; shrink at >=20 s
    median or >=8% errors, by 2 at >=20% errors; one step per
    ``adaptive_interval`` seconds, default 30). ``workers`` is the
    initial count (clamped into [``workers_min``, ``workers_max``]);
    the executor runs at the ceiling ``workers_max`` and a permit
    pool enforces the live count. With ``workers=1`` the run is
    sequential, so the target stays 1 and no controller thread runs.
    The summary carries an ``"adaptive"`` block (``enabled``,
    ``initial``, ``final``, ``adjustments``, ``range``).

    ``sync`` (default False) keeps the inventory in sync with the
    site: after a completed crawl, stored cubes of the themes
    actually crawled that are absent from the fresh crawl are dropped,
    and the summary carries a ``sync_report`` (``added``, ``removed``,
    ``unchanged``, ``skipped_empty`` — plain cube-code strings;
    themes whose fresh crawl returned zero cubes are not pruned, see
    :func:`_sync_cube_inventory`). With ``sync=False`` the crawl stays
    append-only, exactly as before. Sync pruning applies only to
    completed runs — a stopped run returns without pruning.

    Each completed theme is recorded in ``inventory_manifest.json``
    next to the CSV (``checked_at``, ``cubes``); a manifest write
    failure never breaks the run — it is recorded in the summary's
    ``"quirks"``. A KeyboardInterrupt returns the normal summary
    with ``"stopped_early": True`` (themes already crawled are saved)
    instead of propagating.

    Returns a summary dict (themes done, cubes written, output path).
    """
    # Validate everything before touching the filesystem or network:
    # a malformed call must not create directories or ping the site.
    workers = int(_validate_workers(workers))
    retries = int(_validate_retries(retries))
    _validate_timeout(timeout)
    _validate_sleep(sleep)
    _validate_bool("adaptive", adaptive)
    _validate_bool("sync", sync)
    _validate_session_factory(session_factory)
    _validate_session(session)
    themes = _validate_themes(themes)
    _check_session_workers(session, workers)
    if adaptive:
        _validate_adaptive(workers_min, workers_max, adaptive_interval)
    # Unknown theme codes also fail before any write/request.
    bundled_themes = _load_bundled_themes()
    if themes is not None:
        known = {t["code"] for t in bundled_themes}
        missing = sorted(set(themes) - known)
        if missing:
            raise ValueError(f"Unknown theme code(s): {missing}")
    out_path, shadows = writable_inventory_path(CUBE_FILE, data_dir)
    out_dir = out_path.parent
    progress_path = out_dir / "progress_cubes.json"
    progress = {"done": [], "counts": {}}
    if progress_path.exists():
        try:
            loaded = json.loads(progress_path.read_text(encoding="utf-8"))
        except Exception:
            loaded = None
        if isinstance(loaded, dict):
            done_list = loaded.get("done")
            counts = loaded.get("counts")
            progress = {
                "done": [str(x) for x in done_list]
                        if isinstance(done_list, list) else [],
                "counts": counts if isinstance(counts, dict) else {},
            }

    all_themes = bundled_themes
    if themes is not None:
        wanted = set(themes)
        all_themes = [t for t in all_themes if t["code"] in wanted]

    existing_before = load_cube_inventory(data_dir)
    ctx = (AdaptiveContext(workers, workers_min, workers_max,
                           adaptive_interval) if adaptive else None)
    stop = threading.Event()
    stats = ctx.stats if ctx is not None else None
    summary = None
    crawled = {}
    try:
        done = set(progress.get("done", []))
        if workers > 1:
            if ctx is not None:
                ctx.start()
            summary, crawled = _update_cube_inventory_parallel(
                all_themes, done, progress, progress_path, out_path, shadows,
                themes, data_dir, sleep, timeout, session_factory, workers,
                retries=retries, adaptive_ctx=ctx, stop=stop)
        else:
            own_session = session is None
            if own_session:
                session = _new_session()
            existing = load_cube_inventory(data_dir)
            rows = existing.to_dict("records") if not existing.empty else []
            seen = {(r["theme_code"], r["cube_code"]) for r in rows}
            total_new = 0
            quirks = []
            try:
                for i, theme in enumerate(all_themes):
                    code, name = theme["code"], theme["name"]
                    if code in done and themes is None:
                        continue
                    try:
                        cubes = _fetch_theme_cubes(
                            session, code, timeout, retries=retries,
                            stats=stats)
                    except BaseException:
                        if stats is not None:
                            stats.record_unit_failure()
                        raise
                    crawled[code] = cubes
                    for cube_code, title in sorted(cubes.items()):
                        key = (code, cube_code)
                        if key in seen:
                            continue
                        rows.append({"theme_code": code, "theme_name": name,
                                     "cube_code": cube_code,
                                     "cube_title": title})
                        seen.add(key)
                        total_new += 1
                    _atomic_write_csv(
                        pd.DataFrame(rows, columns=CUBE_COLUMNS), out_path)
                    if cubes:
                        progress["done"] = sorted(done | {code})
                        progress.setdefault("counts", {})[code] = len(cubes)
                        progress_path.write_text(
                            json.dumps(progress, ensure_ascii=False,
                                       indent=1),
                            encoding="utf-8",
                        )
                        done.add(code)
                        err = _update_manifest(data_dir, themes={code: {
                            "checked_at": _utc_now(),
                            "cubes": len(cubes)}})
                        if err:
                            quirks.append(err)
                    else:
                        quirks.append(
                            f"theme {code}: crawl returned zero cubes; "
                            "not marked done, will retry on the next run")
                    if i < len(all_themes) - 1:
                        time.sleep(sleep)
                summary = {
                    "themes_done": len(done),
                    "cubes_total": len(rows),
                    "cubes_new_this_run": total_new,
                    "output": str(out_path),
                    "shadows_bundled": shadows,
                    "workers": workers,
                    "quirks": quirks,
                    "stopped_early": False,
                }
            except KeyboardInterrupt:
                summary = {
                    "themes_done": len(done),
                    "cubes_total": len(rows),
                    "cubes_new_this_run": total_new,
                    "output": str(out_path),
                    "shadows_bundled": shadows,
                    "workers": workers,
                    "quirks": quirks,
                    "stopped_early": True,
                }
            finally:
                if own_session:
                    session.close()
    except KeyboardInterrupt:
        # Reached only if the interrupt lands outside the two paths
        # (e.g. during setup); nothing new was crawled.
        summary = {
            "themes_done": len(progress.get("done", [])),
            "cubes_total": len(existing_before),
            "cubes_new_this_run": 0,
            "output": str(out_path),
            "shadows_bundled": shadows,
            "workers": workers,
            "quirks": [],
            "stopped_early": True,
        }
    finally:
        if ctx is not None:
            ctx.stop()
    summary["adaptive"] = (ctx.summary() if ctx is not None
                           else adaptive_summary_disabled())
    summary.setdefault("stopped_early", False)
    if sync and not summary.get("stopped_early"):
        report, total = _sync_cube_inventory(
            out_path, existing_before, crawled)
        summary["sync_report"] = report
        summary["cubes_total"] = total
    return summary


# ---------------------------------------------------------------- member enumeration

def clean_dim_name(raw):
    """Strip the default-value annotation the detail page appends to a
    dimension name: 'Nem (Mindösszesen Nem)' -> 'Nem',
    'Ország (ld. Módszertan!) (Összesen)' -> 'Ország (ld. Módszertan!)',
    'Időszak (2024. év)' -> 'Időszak'. Qualifiers that are part of the
    name itself, e.g. '(hosszú)', are kept. '(Import)' is left as-is
    (open cleaning question)."""
    name = re.sub(r"\s+", " ", raw).strip()
    name = re.sub(r"\s*\(Mindösszesen.*$", "", name).strip()
    name = re.sub(r"\s*\(Összesen\)\s*$", "", name).strip()
    name = re.sub(r"\s*\(\d{4}\. év\)\s*$", "", name).strip()
    return name


def parse_detail_page(html, url):
    """Return [(dimension_name, select_button_name, form, form_action)]."""
    soup = _soup(html)
    dims = []
    for form in soup.find_all("form"):
        action = urljoin(url, form.get("action") or url)
        if "haDetails.jsp" not in action:
            continue
        tbl = form.find("table", class_="maintable") or soup.find("table", class_="maintable")
        if tbl is None:
            continue
        for tr in tbl.find_all("tr"):
            if tr.find("table"):
                continue  # outer container row
            btns = [i for i in tr.find_all("input", {"type": "submit"})
                    if (i.get("value") or "").strip().startswith("Elem")]
            if not btns:
                continue
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            name = ""
            for c in cells:
                c = re.sub(r"\s+", " ", c).strip()
                if c and c not in ("Oszlop", "Sor", "Lap") and not c.startswith("Dimenzió"):
                    name = c
                    break
            if not name:
                name = "(unnamed)"
            dims.append((clean_dim_name(name), btns[0].get("name"), form, action))
    seen, out = set(), []
    for d in dims:
        if d[1] not in seen:
            seen.add(d[1])
            out.append(d)
    return out


def parse_member_page(html):
    """Return (members, quirks) from a dimension's member page.

    Member identity is the ``id="box-<CODE>"`` attribute — the ``value``
    attribute is unreliable (time dimensions have no value; hierarchical
    dimensions use radios whose value is a per-session wcf name).
    Inputs with id ``box<CODE>`` (no hyphen) are hidden mirrors of
    ANOTHER dimension's members and are ignored.
    """
    soup = _soup(html)
    members, quirks = [], []
    inputs = soup.find_all("input", {"type": ["checkbox", "radio"]})
    mirrors = 0
    for inp in inputs:
        iid = inp.get("id") or ""
        val = inp.get("value") or ""
        if iid.startswith("box") and not iid.startswith("box-"):
            mirrors += 1
            continue
        if iid.startswith("box-"):
            code = iid[4:]
        elif val:
            code = val[:-1] if val.endswith("-") else val
            if not val.endswith("-"):
                quirks.append(f"member value without trailing '-': {val!r}")
        else:
            quirks.append(
                f"input with neither box- id nor value "
                f"(name={inp.get('name')}, type={inp.get('type')})"
            )
            continue
        name = ""
        parent = inp.parent
        if parent is not None:
            name = re.sub(r"\s+", " ", parent.get_text(" ", strip=True)).strip()
        if not name and iid:
            lab = soup.find("label", {"for": iid})
            if lab:
                name = lab.get_text(" ", strip=True)
        members.append((code, name, inp.get("type"), inp.has_attr("checked")))
    if mirrors:
        quirks.append(
            f"{mirrors} hidden 'box<CODE>' mirror inputs ignored "
            "(members of another dimension rendered invisibly)"
        )
    for ex in soup.find_all("input", {"type": "image"}):
        if (ex.get("name") or "").endswith(".expand"):
            quirks.append(
                f"hierarchical dimension: expand control {ex.get('name')!r} "
                "present — child members are hidden until expanded"
            )
    if not inputs:
        quirks.append("NO checkbox/radio inputs on member page")
    return members, quirks


def parse_expand_controls(html):
    """Collapsed nodes on a member page: ``[(member_code, control_name)]``.

    Each collapsible node has an ``input[type=image]`` whose name ends
    with ``.expand``; it sits in the same table row as the member it
    expands (identified by that row's ``box-<CODE>`` input). Nodes
    that are already expanded carry a ``.collapse`` control instead
    and are not returned. Controls whose row has no member are skipped
    and reported as a quirk.
    """
    soup = _soup(html)
    controls, quirks = [], []
    for ex in soup.find_all("input", {"type": "image"}):
        name = ex.get("name") or ""
        if not name.endswith(".expand"):
            continue
        code = None
        tr = ex.find_parent("tr")
        if tr is not None:
            for box in tr.find_all("input", {"type": ["checkbox", "radio"]}):
                iid = box.get("id") or ""
                if iid.startswith("box-"):
                    code = iid[4:]
                    break
        if code is None:
            quirks.append(f"expand control {name!r} has no member in its row")
            continue
        controls.append((code, name))
    return controls, quirks


def _expand_dimension(session, member_url, member_html, dim_name, timeout,
                      max_depth, max_expands, sleep, on_new_rows, retries=2,
                      stats=None):
    """Breadth-first expansion of one dimension's member tree.

    Starts from the dimension's first member page (top-level members
    only) and repeatedly POSTs one collapsed node's expand control,
    diffing the returned page against the members seen so far: any
    member code that appears for the first time is a child of the
    node just expanded, at that node's depth + 1. The expand map is
    re-parsed from the latest page before every POST, because the
    control names are per-session and the page state changes as nodes
    open. ``on_new_rows`` is called with the new child rows after
    each successful expand so the caller can save incrementally.

    Returns ``(child_rows, expands_done, quirks)``. An expand POST
    that fails is recorded as a quirk and the node is skipped, never
    retried blindly; the depth and expand budgets stop runaway trees.
    """
    members, quirks = parse_member_page(member_html)
    # The caller already parsed this same first page, so drop the
    # "expand control present" note here to avoid recording it twice.
    quirks = [f"{dim_name}: {q}" for q in quirks
              if not q.startswith("hierarchical dimension: expand control")]
    seen = {code: 0 for code, _n, _t, _c in members}  # code -> depth
    child_rows = []
    expands_done = 0
    depth_limited = False
    queue = []  # (member_code, depth), FIFO
    queued = set()
    expanded = set()  # nodes already expanded (or attempted)

    def _enqueue(code, depth):
        if code not in queued and code not in expanded:
            queue.append((code, depth))
            queued.add(code)

    cur_url, cur_html = member_url, member_html
    controls, ctrl_quirks = parse_expand_controls(cur_html)
    quirks += [f"{dim_name}: {q}" for q in ctrl_quirks]
    for code, _name in controls:
        _enqueue(code, seen.get(code, 0))

    while queue and expands_done < max_expands:
        code, depth = queue.pop(0)
        queued.discard(code)
        expanded.add(code)
        if depth >= max_depth:
            if not depth_limited:
                quirks.append(
                    f"{dim_name}: node {code!r} at depth {depth} not "
                    f"expanded (max_depth={max_depth})"
                )
                depth_limited = True
            continue
        controls, _ = parse_expand_controls(cur_html)
        control_by_code = dict(controls)
        if code not in control_by_code:
            quirks.append(
                f"{dim_name}: expand control for {code!r} no longer "
                "present on the page; node skipped"
            )
            continue
        control = control_by_code[code]
        soup = _soup(cur_html)
        ctrl = soup.find("input", {"type": "image", "name": control})
        form = ctrl.find_parent("form") if ctrl is not None else None
        if form is None:
            quirks.append(
                f"{dim_name}: no form found for expand control {control!r}"
            )
            continue
        data = _collect_form_data(form)
        data[control + ".x"] = "30"
        data[control + ".y"] = "30"
        action = urljoin(cur_url, form.get("action") or cur_url)
        try:
            resp = _timed_request(
                session, "post", action, timeout, data=data,
                headers={"Referer": cur_url}, retries=retries, stats=stats,
            )
        except requests.exceptions.RequestException as exc:
            quirks.append(
                f"{dim_name}: expand of {code!r} failed ({exc}); node skipped"
            )
            continue
        expands_done += 1
        cur_url, cur_html = resp.url, resp.content
        new_members, mquirks = parse_member_page(cur_html)
        quirks += [f"{dim_name}: {q}" for q in mquirks]
        new_rows = []
        for mcode, mname, _typ, _chk in new_members:
            if mcode in seen:
                continue
            seen[mcode] = depth + 1
            new_rows.append({
                "member_code": mcode, "member_name": mname,
                "parent_code": code, "depth": str(depth + 1),
            })
        if new_rows:
            child_rows.extend(new_rows)
            on_new_rows(new_rows)
        else:
            quirks.append(
                f"{dim_name}: expand of {code!r} revealed no new members"
            )
        controls, _ = parse_expand_controls(cur_html)
        for ccode, _cname in controls:
            if ccode in seen:
                _enqueue(ccode, seen[ccode])
        time.sleep(sleep)

    if queue and expands_done >= max_expands:
        quirks.append(
            f"{dim_name}: expand budget reached ({max_expands} POSTs); "
            f"{len(queue)} node(s) left unexpanded"
        )
    return child_rows, expands_done, quirks


def _timed_request(session, method, url, timeout, retries=2, stats=None,
                   **kw):
    """One request with up to ``retries`` retries on timeout/connection
    errors and 5xx (backoff 10 s, 20 s, ...). 429/403 raise immediately
    and are never retried.

    When ``stats`` (an :class:`AdaptiveStats`) is given, the *final*
    outcome of this logical request is recorded once — (elapsed
    seconds, ok) — so the adaptive controller sees real request
    latency and failures, not per-attempt noise.
    """
    t0 = time.time()
    for attempt in range(1, retries + 2):
        try:
            resp = session.request(method, url, timeout=timeout, **kw)
            if resp.status_code >= 500 and attempt <= retries:
                time.sleep(10 * attempt)
                continue
            resp.raise_for_status()
            if stats is not None:
                stats.record_request(time.time() - t0, True)
            return resp
        except requests.exceptions.RequestException as exc:
            if isinstance(exc, requests.exceptions.HTTPError):
                if stats is not None:
                    stats.record_request(time.time() - t0, False)
                raise
            if attempt <= retries:
                time.sleep(10 * attempt)
                continue
            if stats is not None:
                stats.record_request(time.time() - t0, False)
            raise
    if stats is not None:
        stats.record_request(time.time() - t0, False)
    raise ScrapingError(f"request failed: {method} {url}")


def _classify_detail_page(resp, code):
    """Classify a detail-page response: ``"ok"`` or raise.

    Any error page raises :class:`~kshstatinfo.errors.ScrapingError`
    — including "Az adatkör nincs engedélyezve!" ("nincs engedélyezve").
    That page is served ad-hoc (it appears while the database backend is
    down, and cubes recorded as denied on one probe return real pages on
    the next), so it is a failed request like any other, not a stable
    property of the cube: there is no separate denied status, no
    ``denied.csv``, and the cube stays retryable like any failed cube.
    """
    if "error.jsp" in resp.url or "nincs engedélyezve" in _response_text(resp):
        snippet = re.sub(
            r"\s+", " ",
            _soup(resp.content).get_text(" ", strip=True))[:200]
        raise ScrapingError(
            f"Statinfo error page for {code} ({resp.url}): {snippet!r}. "
            "Server-side failure; the cube was not recorded anywhere "
            "special and stays retryable."
        )
    return "ok"


def _classify_member_page(resp, code, dim_name):
    """Member-page POST response must not be an error/empty page.

    A denial/error page parses as zero members; recording that as a
    successful enumeration would wipe the cube's stored rows. (A
    legitimately empty member list — e.g. hidden Mutatók indicators —
    still returns a full HTML page, so only error pages and empty
    bodies raise.)
    """
    if "error.jsp" in resp.url or "nincs engedélyezve" in _response_text(resp) \
            or not resp.content.strip():
        raise ScrapingError(
            f"Statinfo error page for {code} dimension {dim_name!r} "
            f"({resp.url}): member enumeration failed; stored rows "
            "were not replaced with an empty enumeration.")
    return "ok"


def _response_text(resp):
    return re.sub(
        r"\s+", " ",
        _soup(resp.content).get_text(" ", strip=True)).strip()


def cube_reachable(cube, allow_unknown=False, data_dir=None, timeout=120,
                   session=None, base=BASE, retries=2):
    """Test whether one cube is reachable on the Statinfo server.

    Resolves ``cube`` (code or title) against the cube inventory,
    opens a session via ``index.jsp`` and fetches the cube's detail
    page once — no member enumeration and no data query. Unlike the
    update/get functions this never raises for a server-side cube
    failure; it classifies it, because the distinctions matter
    operationally (a denial page, a cube-specific database failure
    such as RD1A01's "Nem sikerült csatlakozni az adatbázishoz.",
    and a connection-path failure need different responses).

    Parameters
    ----------
    cube : str
        Cube code (``"NT5C01"``, ``"FE0A01_W"``) or cube title /
        unambiguous title substring, resolved as in :func:`get_data`.
    allow_unknown : bool, default False
        If False, a cube absent from the inventory returns status
        ``"unknown_cube"`` without any HTTP request. If True, an
        unknown value that looks like a cube code warns and is
        fetched anyway (so a newly published cube can be probed
        before refreshing the inventory); an unknown title still
        returns ``"unknown_cube"``. An ambiguous title raises
        :class:`~kshstatinfo.errors.AmbiguousCubeError`, since there
        is no single cube to test.
    data_dir : str | Path, optional
        Inventory directory override for cube resolution.
    timeout : float | tuple[float, float], default 120
        Per-request timeout in seconds (or requests' connect/read
        pair). Must be positive and finite.
    session : requests.Session, optional
        Reuse a session (mainly for tests); it is not closed. A
        session created here is closed before returning.
    base : str, default ``"https://statinfo.ksh.hu/Statinfo"``
        Statinfo base URL (mainly for tests).
    retries : int, default 2
        Retries per request after the first attempt, with backoff
        10 s, 20 s, ...; HTTP 429/403 are never retried.

    Returns
    -------
    CubeReachability
        ``cube``, ``reachable``, ``status``, ``detail``,
        ``http_status`` and ``url``. Truthy exactly when reachable.
        Statuses: ``"reachable"`` (real detail page),
        ``"denied"`` ("nincs engedélyezve" page),
        ``"database_error"`` (database connection/error page),
        ``"connection_error"`` (timeout/DNS/proxy/chunked-encoding
        failure after retries), ``"http_error"``,
        ``"unknown_cube"``, ``"error_page"``, ``"empty_response"``
        and ``"unexpected_response"``.
    """
    _validate_retries(retries)
    _validate_timeout(timeout)
    if not isinstance(allow_unknown, bool):
        raise ValidationError(
            f"allow_unknown must be True or False, got {allow_unknown!r}.")
    if not isinstance(cube, str) or not cube.strip():
        raise ValidationError(
            f"cube must be a non-empty cube code or title, got {cube!r}.")
    base = _validate_base(base)
    _validate_session(session)
    spec = cube.strip()
    cubes = load_cube_inventory(data_dir)
    try:
        code = resolve_cube(spec, cubes, allow_unknown=allow_unknown)
    except UnknownCubeError as exc:
        return CubeReachability(
            cube=spec, reachable=False, status="unknown_cube",
            detail=str(exc))

    own_session = session is None
    if own_session:
        session = _new_session(member=True)
    stage = "index page"
    try:
        try:
            _timed_request(session, "get", f"{base}/index.jsp", timeout,
                           retries=retries)
            stage = "detail page"
            resp = _timed_request(
                session, "get", f"{base}/QueryServlet?ha={code}",
                timeout, retries=retries)
        except requests.exceptions.HTTPError as exc:
            response = getattr(exc, "response", None)
            status_code = getattr(response, "status_code", None)
            url = getattr(response, "url", "") or ""
            if status_code is None:
                # Some session implementations raise HTTPError without
                # attaching the response; recover what the message has.
                m = re.match(r"(\d{3})\b.*?\bfor\s+(\S+)", str(exc))
                if m:
                    status_code = int(m.group(1))
                    url = url or m.group(2)
            return CubeReachability(
                cube=code, reachable=False, status="http_error",
                detail=f"HTTP error while fetching the {stage}: {exc}",
                http_status=status_code, url=url)
        except requests.exceptions.RequestException as exc:
            return CubeReachability(
                cube=code, reachable=False, status="connection_error",
                detail=("Connection-path failure while fetching the "
                        f"{stage}: {type(exc).__name__}: {exc}"))
    finally:
        if own_session:
            session.close()

    text = _response_text(resp)
    common = {"cube": code, "http_status": resp.status_code,
              "url": resp.url}
    if "nincs engedélyezve" in text:
        return CubeReachability(
            reachable=False, status="denied",
            detail=("Server returned the denial page "
                    f"('Az adatkör nincs engedélyezve!'): {text[:200]}"),
            **common)
    if ("Nem sikerült csatlakozni az adatbázishoz" in text
            or "Adatbázis hiba" in text):
        return CubeReachability(
            reachable=False, status="database_error",
            detail=f"Server returned a database error page: {text[:200]}",
            **common)
    if "error.jsp" in resp.url:
        return CubeReachability(
            reachable=False, status="error_page",
            detail=f"Server returned an error page: {text[:200]}",
            **common)
    if not resp.content.strip():
        return CubeReachability(
            reachable=False, status="empty_response",
            detail="Server returned an empty detail-page response.",
            **common)
    dimensions = parse_detail_page(resp.content, resp.url)
    if dimensions or "haDetails.jsp" in resp.url \
            or b"tab.show.button" in resp.content:
        detail = "Server returned the cube detail page"
        if dimensions:
            detail += f" with {len(dimensions)} dimension(s)"
        return CubeReachability(
            reachable=True, status="reachable", detail=detail + ".",
            **common)
    return CubeReachability(
        reachable=False, status="unexpected_response",
        detail=("Server response was not recognisable as a cube "
                f"detail page: {text[:200]}"),
        **common)


def _search_view_dimension(session, code, dim_name, member_html,
                           member_url, top_members, timeout, retries=2,
                           stats=None):
    """Enumerate one dimension via its Keres search view.

    ``top_members`` is the parsed top-level member list (from
    :func:`parse_member_page`) — its codes are the dimension's
    depth-0 set, which :func:`reconstruct_tree` needs. Returns
    ``(rows, note, restored_html, restored_url)``: ``rows`` is the
    reconstructed member-row list (DFS order, with
    ``parent_code``/``depth``) on success, or None when the
    search-view path failed; ``note`` is None on success or a quirk
    string naming the dimension and the reason on failure. The
    caller falls back to the expansion/top-level path on failure —
    a failed search view never produces partial rows. On failure
    after the Keres POST, ``restored_html``/``restored_url`` are the
    member page restored via the Elemek tab (the Keres POST moves
    the server session to the search view, so expanding from the
    stale member-page form would just re-serve the search page);
    they are None when no restore was needed or possible, and the
    caller then expands from the original member page. The
    search-view POST goes through :func:`_timed_request`, so
    retries and adaptive statistics apply exactly as for the other
    requests.
    """
    def _request(method, url, **kw):
        return _timed_request(session, method, url, timeout,
                              retries=retries, stats=stats, **kw)

    def _restore(search_resp):
        if search_resp is None:
            return None, None
        try:
            resp = return_to_elements(
                session, search_resp.content, search_resp.url,
                timeout=timeout, retries=retries, request_fn=_request)
        except Exception:  # noqa: BLE001 - best effort; caller
            # falls back to the original member page.
            return None, None
        return resp.content, resp.url

    try:
        ordered, search_resp = _fetch_search_view_page(
            session, member_html, member_url, timeout=timeout,
            retries=retries, request_fn=_request)
    except Exception as exc:  # noqa: BLE001 - any search-view failure
        # is a fallback, not a fatal error. The session may or may
        # not have moved to the search view; without the response
        # page there is nothing to restore from.
        return None, (f"{dim_name}: search view failed ({exc!r}); "
                      "falling back to the expansion walk"), None, None
    top_codes = [mcode for mcode, _mname, _typ, _chk in top_members]
    try:
        rebuilt = reconstruct_tree(ordered, top_codes, dim_name)
    except ReconstructionError as exc:
        restored_html, restored_url = _restore(search_resp)
        return None, (f"{dim_name}: search-view reconstruction failed "
                      f"({exc}); falling back to the expansion walk"), \
            restored_html, restored_url
    except Exception as exc:  # noqa: BLE001 - never ship a partial tree
        restored_html, restored_url = _restore(search_resp)
        return None, (f"{dim_name}: search-view reconstruction failed "
                      f"({exc!r}); falling back to the expansion walk"), \
            restored_html, restored_url
    rows = [
        {"cube_code": code, "dimension_name": dim_name,
         "dimension_code": "", "member_code": r["member_code"],
         "member_name": r["member_name"],
         "parent_code": r["parent_code"], "depth": r["depth"]}
        for r in rebuilt
    ]
    return rows, None, None, None


def _enumerate_dimension(code, dim_index, dim_name, timeout, sleep, expand,
                         max_depth, max_expands, session_factory, retries=2,
                         stats=None, search_view=False):
    """Enumerate one dimension in a worker-owned session.

    Mirrors the sequential flow for a single dimension: arrive via
    ``index.jsp``, re-GET the detail page (the member POST needs the
    button name as rendered in *this* session), POST the dimension's
    "Elemek kiválasztása" button, then — with ``expand=True`` — walk
    that dimension's tree breadth-first (sequential within the
    dimension: each expand POST depends on the previous page state).

    The dimension is matched by cleaned name on the worker's own
    detail page, falling back to position if the name is not unique.
    Returns ``(dim_index, rows, quirks, expands, expanded_members,
    max_depth_reached)``; rows are plain member dicts, in the same
    shape as the sequential path produces.
    """
    session = (session_factory() if session_factory is not None
               else _new_session(member=True))
    try:
        _timed_request(session, "get", f"{BASE}/index.jsp", timeout,
                       retries=retries, stats=stats)
        resp = _timed_request(
            session, "get", f"{BASE}/QueryServlet?ha={code}", timeout,
            retries=retries, stats=stats,
        )
        detail_url = resp.url
        dims = parse_detail_page(resp.content, detail_url)
        matches = [d for d in dims if d[0] == dim_name]
        if len(matches) == 1:
            _name, btn_name, form, action = matches[0]
        elif len(matches) > 1 and dim_index < len(dims):
            # Duplicate dimension names: position is the only
            # disambiguation. An absent name must never fall back
            # to position — that silently mislabels another
            # dimension's members.
            _name, btn_name, form, action = dims[dim_index]
        else:
            raise ScrapingError(
                f"Dimension {dim_name!r} not found on the detail page "
                f"of {code}."
            )
        data = _collect_form_data(form)
        btn = form.find("input", {"name": btn_name})
        data[btn_name] = btn.get("value", "") if btn is not None else ""
        resp_m = _timed_request(
            session, "post", action, timeout, data=data,
            headers={"Referer": detail_url}, retries=retries, stats=stats,
        )
        _classify_member_page(resp_m, code, dim_name)
        members, quirks = parse_member_page(resp_m.content)
        quirks = [f"{dim_name}: {q}" for q in quirks]
        rows = [
            {"cube_code": code, "dimension_name": dim_name,
             "dimension_code": "", "member_code": mcode,
             "member_name": mname, "parent_code": "", "depth": "0"}
            for mcode, mname, _typ, _chk in members
        ]
        expands = 0
        expanded_members = 0
        max_depth_reached = 0
        resp_m_content, resp_m_url = resp_m.content, resp_m.url
        if search_view:
            # One search-view POST returns the dimension's full tree
            # flat; the rulebook rebuilds it offline. On any failure
            # (search view or reconstruction) fall back to the
            # expansion/top-level path for this dimension and record
            # the reason — never a partial tree.
            sv_rows, sv_note, restored_html, restored_url = \
                _search_view_dimension(
                    session, code, dim_name, resp_m.content, resp_m.url,
                    members, timeout, retries=retries, stats=stats)
            if sv_rows is not None:
                rows = sv_rows
                expanded_members = len(
                    [r for r in rows if r["depth"] != "0"])
                if rows:
                    max_depth_reached = max(
                        int(r["depth"]) for r in rows)
                time.sleep(sleep)
                return (dim_index, rows, quirks, expands,
                        expanded_members, max_depth_reached)
            quirks.append(sv_note)
            if restored_html is not None:
                # Expand from the Elemek-restored member page, not
                # the stale pre-Keres form.
                resp_m_content, resp_m_url = restored_html, restored_url
            else:
                resp_m_content, resp_m_url = resp_m.content, resp_m.url
        if expand:
            def _on_new_rows(new_rows, _rows=rows):
                _rows.extend([
                    {"cube_code": code, "dimension_name": dim_name,
                     "dimension_code": "", "member_code": r["member_code"],
                     "member_name": r["member_name"],
                     "parent_code": r["parent_code"],
                     "depth": r["depth"]}
                    for r in new_rows
                ])

            child_rows, n_expands, exp_quirks = _expand_dimension(
                session, resp_m_url, resp_m_content, dim_name, timeout,
                max_depth, max_expands, sleep, _on_new_rows,
                retries=retries, stats=stats,
            )
            quirks += exp_quirks
            expands = n_expands
            expanded_members = len(child_rows)
            if child_rows:
                max_depth_reached = max(int(r["depth"]) for r in child_rows)
        time.sleep(sleep)
        return (dim_index, rows, quirks, expands, expanded_members,
                max_depth_reached)
    finally:
        session.close()


def _skipped_member_summary(code, out_path, shadows, expand, workers,
                            t0, info):
    """Summary for a cube skipped by the fingerprint check.

    ``info`` is the ``(True, info)`` payload of
    :func:`_fingerprint_skip_check`: the fresh fingerprint, the
    stored row count, the stored dimension names and the stored max
    depth. Nothing is re-written — the rows stay exactly as the last
    successful enumeration left them.
    """
    return {"cube": code, "status": "skipped_unchanged",
            "dims": len(info["dims"]), "members": info["members"],
            "seconds": round(time.time() - t0, 1),
            "quirks": [],
            "output": str(out_path), "shadows_bundled": shadows,
            "expand": expand, "expands": 0, "expanded_members": 0,
            "expansions_by_dimension": {},
            "max_depth_reached": info["max_depth"],
            "workers": workers,
            "dimensions_completed": list(info["dims"]),
            "stopped_early": False,
            "fingerprint": info["fingerprint"],
            "skipped_unchanged": True}


def _fingerprint_skip_check(code, data_dir, session, detail_url, dims,
                            timeout, retries, sleep, stats=None):
    """Decide whether a member update can be skipped (fingerprinting).

    Returns ``(True, info)`` when the cube may be skipped — ``info``
    carries ``fingerprint`` (freshly computed), ``members`` (stored
    row count), ``dims`` (stored dimension names, in the detail
    page's order) and ``max_depth`` — or ``(False, {"note": ...})``
    when it must be enumerated. Skipping requires all of: a stored
    fingerprint in the manifest, a latest manifest status of
    ``"ok"`` (the most recent check completed successfully), stored
    rows for the cube, and a freshly computed fingerprint identical
    to the stored one. Any fetch or parse failure returns
    ``(False, ...)`` — never skip on uncertain evidence — and the
    helper never raises: an unexpected failure is reported in the
    note and the caller enumerates normally.

    The check fetches each dimension's member page and then its
    Keres search view, and hashes the full tree — the sorted
    ``(dimension, code, name)`` triples for every member at every
    depth (see :mod:`kshstatinfo.fingerprint`). The search view is
    used for the hash comparison regardless of the caller's
    ``search_view`` flag: it is the only cheap way to see the full
    tree (2 POSTs per dimension versus one expand POST per tree
    node). If a dimension's search view cannot be fetched or parsed,
    the check fails safe and the cube is enumerated normally — the
    enumeration then follows the caller's ``search_view`` flag
    (search view if True, expansion walk if False).
    """
    try:
        manifest_path = resolve_inventory_path(MANIFEST_FILE, data_dir)
        entry = _load_manifest(manifest_path).get("cubes", {}).get(code)
        stored_fp = (entry or {}).get("fingerprint")
        if not stored_fp:
            return False, {"note": "no stored fingerprint; enumerating"}
        if (entry or {}).get("status") != "ok":
            return False, {"note": (
                "latest manifest status is "
                f"{(entry or {}).get('status')!r}, not 'ok'; enumerating")}
        stored = load_member_inventory(data_dir)
        stored_rows = stored[stored["cube_code"] == code]
        if stored_rows.empty:
            return False, {"note": (
                "no stored rows for the cube; enumerating")}
        triples = []
        try:
            for dim_name, btn_name, form, action in dims:
                data = _collect_form_data(form)
                btn = form.find("input", {"name": btn_name})
                data[btn_name] = (btn.get("value", "")
                                  if btn is not None else "")
                resp_m = _timed_request(
                    session, "post", action, timeout, data=data,
                    headers={"Referer": detail_url}, retries=retries,
                    stats=stats,
                )
                # The search view lists the dimension's full tree
                # flat — one POST instead of an expand walk. A
                # dimension whose search view fails makes the whole
                # check fail safe (enumerate normally).
                def _request(method, url, **kw):
                    return _timed_request(session, method, url, timeout,
                                          retries=retries, stats=stats,
                                          **kw)

                ordered = fetch_search_view(
                    session, resp_m.content, resp_m.url, timeout=timeout,
                    retries=retries, request_fn=_request)
                triples.extend(
                    (dim_name, mcode, mname) for mcode, mname in ordered)
                time.sleep(sleep)
        except Exception as exc:  # noqa: BLE001 - any check failure:
            # enumerate normally; the enumeration will fail (or
            # succeed) on its own terms.
            return False, {"note": (
                f"skip check failed ({exc!r}); enumerating normally")}
        fresh = compute_fingerprint([d[0] for d in dims], triples)
        if fresh != stored_fp:
            return False, {"note": (
                "fingerprint changed; enumerating"),
                           "fingerprint": fresh}
        depths = [int(d) for d in stored_rows["depth"].astype(str)]
        return True, {
            "fingerprint": fresh,
            "members": len(stored_rows),
            "dims": [d[0] for d in dims],
            "max_depth": max(depths) if depths else 0,
        }
    except Exception as exc:  # noqa: BLE001 - never raise from the check
        return False, {"note": f"skip check failed ({exc!r}); enumerating"}


def _update_member_inventory_parallel(code, out_path, shadows,
                                      existing_members, timeout, sleep,
                                      expand, max_depth, max_expands,
                                      session_factory, workers, t0,
                                      retries=2, adaptive_ctx=None, stop=None,
                                      skip_unchanged=False, data_dir=None,
                                      search_view=False):
    """Member enumeration with one worker (and one session) per dimension.

    The dimension list comes from a single setup session (which also
    checks the detail page for error pages — see
    :func:`_classify_detail_page`). Workers only fetch and parse; all
    merging and CSV writes happen here in the calling thread, in
    dimension order, so the saved file is identical in content to the
    sequential path's.

    With ``adaptive_ctx``, the executor runs at the ceiling and the
    pool enforces the live count; ``stop`` (a threading.Event) is
    checked before a dimension starts. A KeyboardInterrupt returns a
    partial summary with ``status="stopped"`` and
    ``stopped_early=True`` instead of propagating. Any other failure
    (setup or a dimension worker) raises
    :class:`_PartialResult` carrying the partial summary — the public
    function turns it into a returned failed summary when
    ``sync=True``, or re-raises the original exception otherwise.
    """
    stats = adaptive_ctx.stats if adaptive_ctx is not None else None
    setup = (session_factory() if session_factory is not None
             else _new_session(member=True))
    try:
        _timed_request(setup, "get", f"{BASE}/index.jsp", timeout,
                       retries=retries, stats=stats)
        resp = _timed_request(
            setup, "get", f"{BASE}/QueryServlet?ha={code}", timeout,
            retries=retries, stats=stats,
        )
        detail_url = resp.url
        _classify_detail_page(resp, code)
        dims = parse_detail_page(resp.content, detail_url)
        if not dims:
            raise ScrapingError(
                f"No dimensions parsed on the detail page of {code}."
            )
        if skip_unchanged:
            do_skip, info = _fingerprint_skip_check(
                code, data_dir, setup, detail_url, dims, timeout,
                retries, sleep, stats=stats)
            if do_skip:
                return _skipped_member_summary(
                    code, out_path, shadows, expand, workers, t0, info)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:
        if stats is not None:
            stats.record_unit_failure()
        summary = {"cube": code, "status": "failed", "dims": 0, "members": 0,
                   "seconds": round(time.time() - t0, 1),
                   "quirks": [], "output": str(out_path),
                   "shadows_bundled": shadows,
                   "expand": expand, "expands": 0, "expanded_members": 0,
                   "expansions_by_dimension": {}, "max_depth_reached": 0,
                   "workers": workers, "dimensions_completed": [],
                   "error": repr(exc)}
        raise _PartialResult(summary, original=exc)
    finally:
        setup.close()

    results = {}  # dim_index -> rows
    quirks_by_dim = {}
    expansions_by_dimension = {}
    total_expands = 0
    expanded_members = 0
    max_depth_reached = 0

    def _run_dimension(i, dim_name):
        if stop is not None and stop.is_set():
            return None
        if adaptive_ctx is not None:
            adaptive_ctx.acquire()
        try:
            if stop is not None and stop.is_set():
                # Woken by a permit release after the stop was set: do
                # not fetch, just hand the permit back.
                return None
            return _enumerate_dimension(
                code, i, dim_name, timeout, sleep, expand, max_depth,
                max_expands, session_factory, retries=retries, stats=stats,
                search_view=search_view)
        except BaseException:
            if stats is not None:
                stats.record_unit_failure()
            raise
        finally:
            if adaptive_ctx is not None:
                adaptive_ctx.release()

    def _partial_summary(status, error=None, stopped=False):
        all_rows = [r for j in sorted(results) for r in results[j]]
        all_quirks = [q for j in sorted(quirks_by_dim)
                      for q in quirks_by_dim[j]]
        summary = {"cube": code, "status": status,
                   "dims": len(results), "members": len(all_rows),
                   "seconds": round(time.time() - t0, 1),
                   "quirks": all_quirks,
                   "output": str(out_path), "shadows_bundled": shadows,
                   "expand": expand, "expands": total_expands,
                   "expanded_members": expanded_members,
                   "expansions_by_dimension": expansions_by_dimension,
                   "max_depth_reached": max_depth_reached,
                   "workers": workers,
                   "dimensions_completed": [dims[j][0]
                                            for j in sorted(results)],
                   "stopped_early": stopped}
        if status == "ok":
            # Fingerprint the full tree (all rows, every depth) so
            # the next skip_unchanged run can compare against it.
            summary["fingerprint"] = fingerprint_from_rows(
                all_rows, [d[0] for d in dims])
        if error is not None:
            summary["error"] = error
        return summary

    ex = ThreadPoolExecutor(
        max_workers=adaptive_ctx.hi if adaptive_ctx is not None else workers)
    stopped = False
    try:
        futs = {
            ex.submit(_run_dimension, i, dim_name): i
            for i, (dim_name, _b, _f, _a) in enumerate(dims)
        }
        for fut in as_completed(futs):
            res = fut.result()
            if res is None:
                continue  # stopped before this dimension started
            idx, rows, quirks, n_exp, n_kids, mdepth = res
            results[idx] = rows
            quirks_by_dim[idx] = quirks
            if expand:
                expansions_by_dimension[dims[idx][0]] = n_exp
            total_expands += n_exp
            expanded_members += n_kids
            max_depth_reached = max(max_depth_reached, mdepth)
            # Save after each completed dimension, rows in dimension
            # order (same content as the sequential path's final file).
            all_rows = [r for j in sorted(results) for r in results[j]]
            _save_member_rows(out_path, code, all_rows, existing_members)
    except KeyboardInterrupt:
        stopped = True
        if stop is not None:
            stop.set()
        ex.shutdown(wait=False, cancel_futures=True)
    except BaseException as exc:
        ex.shutdown(wait=False, cancel_futures=True)
        raise _PartialResult(
            _partial_summary("failed", error=repr(exc)), original=exc)
    else:
        ex.shutdown(wait=True)
    return _partial_summary("stopped" if stopped else "ok",
                            stopped=stopped)


def update_member_inventory(cube, data_dir=None, timeout=120, session=None,
                            allow_unknown=False, sleep=1.0, expand=False,
                            max_depth=10, max_expands=500, workers=32,
                            session_factory=None, retries=2, adaptive=False,
                            workers_min=1, workers_max=32,
                            adaptive_interval=30, sync=False,
                            skip_unchanged=False, search_view=False):
    """Enumerate the members of one cube into the inventory.

    Uses the verified route: detail page -> per-dimension
    "Elemek kiválasztása" POST -> member page, parsed with the
    ``box-<CODE>`` id rule. Saves after each dimension, so a mid-cube
    failure loses nothing. Existing rows for the cube are replaced.

    With ``expand=False`` (default) only the top-level members of
    each dimension are recorded (``parent_code=""``, ``depth="0"``).
    With ``expand=True``, each collapsed node is expanded in turn
    (breadth-first, one POST per node) and its children are recorded
    with their ``parent_code`` and ``depth``; ``max_depth`` caps how
    deep the walk goes (default 10) and ``max_expands`` caps the
    number of expand POSTs per dimension (default 500). A node whose
    expand fails is recorded in the quirks and skipped, not retried.
    Saves after each dimension and after each expand.

    ``workers`` (default 32) enumerates dimensions concurrently in a
    thread pool, one session per worker — each worker re-fetches the
    detail page in its own session (the member POST needs the button
    name as rendered in that session) and expansion stays sequential
    within a dimension, since each expand POST depends on the previous
    page state. Saves after each completed dimension, rows in
    dimension order, so the saved file matches the sequential path's.
    ``workers=1`` is the original sequential path (one session, the
    detail page re-fetched between dimensions). A caller-supplied
    ``session`` can only be used with ``workers=1``; pass
    ``session_factory`` (a callable returning a fresh session, mainly
    for tests) to inject sessions for parallel runs. Calibrated
    2026-12-09: request throughput still rises up to ~32 workers
    (about 90% of the ~3,300 requests/hour ceiling the latency trend
    implies); lower ``workers`` if the server slows down or starts
    erroring.

    ``retries`` (default 2) is the number of retries per request after
    the first attempt (up to 3 attempts total), with backoff 10 s, 20 s,
    ...; 429/403 are never retried. Set ``retries=0`` for a single
    attempt per request.

    ``adaptive`` (default False) adjusts the live worker count from
    measured request latency and error rate (see
    :func:`update_cube_inventory`); ``workers`` is the initial count,
    ``workers_min``/``workers_max`` bound it, and the summary carries
    an ``"adaptive"`` block. With ``workers=1`` the run is
    sequential, so the target stays 1 and no controller thread runs.

    ``sync`` (default False) adds a ``sync_report`` to the summary:
    the diff between the cube's stored rows before the run and the
    rows after it, scoped to the dimensions actually enumerated
    (``added``, ``removed``, ``unchanged``, ``partial``,
    ``dimensions`` — plain member-code strings; see
    :func:`_member_sync_report`). With ``sync=True`` a failed or
    stopped enumeration returns a summary with ``status="failed"``
    or ``"stopped"`` and a partial sync report instead of raising;
    with ``sync=False`` failures raise as before. The cube's rows are
    replaced on a successful enumeration either way.

    The cube is recorded in ``inventory_manifest.json`` next to the
    CSV (``checked_at``, ``status``, ``members``, ``dims``,
    ``seconds``, ``fingerprint``, ``skipped_unchanged`` — see
    :mod:`kshstatinfo.fingerprint` for what the fingerprint covers
    and what it cannot see). A manifest write failure is recorded in
    ``"quirks"``, never raised. A KeyboardInterrupt returns the
    normal summary with ``"stopped_early": True`` (dimensions already
    enumerated are saved) instead of propagating.

    ``skip_unchanged`` (default False) skips re-enumerating a cube
    whose member structure has not changed: the cube's detail page
    is fetched, a fingerprint is computed from the search views of
    its dimensions (the full tree, not just the top level — see
    :mod:`kshstatinfo.fingerprint`), and if it matches the
    fingerprint stored in the manifest — and the cube has a previous
    successful enumeration in the inventory — the stored rows are
    kept as-is and the summary reports ``"status":
    "skipped_unchanged"`` with the carried-over member count
    (``"skipped_unchanged": True``). Any fetch/parse failure, a
    changed fingerprint, or a missing stored fingerprint means the
    cube is enumerated normally — never skipped on uncertain
    evidence. The fingerprint covers the full member tree (since
    0.7.0): a deep-only change — a new district under an existing
    county, a new TEÁOR class — changes the hash. It does not cover
    tree *edges* (a member moved between parents with the same code
    and name leaves the hash unchanged), so run a full (non-skip)
    refresh periodically. The check costs the detail page plus two
    POSTs per dimension (member page + search view) — the same
    requests the search-view enumeration makes. A failed or stopped
    run never wipes the stored fingerprint, so the next skip check
    can still compare against the last successful enumeration.

    ``search_view`` (default False) enumerates each dimension via
    its Keres search view instead of the expansion walk: one
    search-view POST returns the dimension's full member list flat
    (in depth-first preorder) and the rulebook in
    :mod:`kshstatinfo.enumerate` rebuilds the tree offline
    (``parent_code``/``depth``). A dimension whose search view
    cannot be fetched, or whose tree the rulebook cannot reconstruct
    (an unresolved member, or a rebuilt order that disagrees with
    the search view), falls back to the existing expansion/top-level
    path for that dimension and the reason is recorded in the
    summary's ``"quirks"`` — never a partial or unverified tree.
    With ``search_view=True`` the ``expand`` flag is moot for
    dimensions the search view covers (the full tree is already
    returned); it still governs the fallback path. The rulebook was
    validated offline against the swept inventory and used across the
    full 1,052-cube sweep/repair with per-dimension fallback (see
    README for the known limits, including the degenerate last-child
    case verification cannot catch).

    Any error page — including "Az adatkör nincs engedélyezve!" — raises
    ``ScrapingError``. That page is served ad-hoc (it appears while the
    database backend is down, and cubes recorded as denied on one probe
    return real pages on the next), so it is a failed request like any
    other, not a stable property of the cube: there is no separate
    denied status and no ``denied.csv``. Returns a summary dict.
    """
    workers = int(_validate_workers(workers))
    retries = int(_validate_retries(retries))
    _validate_timeout(timeout)
    _validate_sleep(sleep)
    _validate_bool("allow_unknown", allow_unknown)
    _validate_bool("expand", expand)
    _validate_bool("adaptive", adaptive)
    _validate_bool("sync", sync)
    _validate_bool("skip_unchanged", skip_unchanged)
    _validate_bool("search_view", search_view)
    max_depth = _validate_nonnegative_int("max_depth", max_depth)
    max_expands = _validate_nonnegative_int("max_expands", max_expands)
    _validate_session_factory(session_factory)
    _validate_session(session)
    _check_session_workers(session, workers)
    if adaptive:
        _validate_adaptive(workers_min, workers_max, adaptive_interval)
    cubes = load_cube_inventory(data_dir)
    code = resolve_cube(cube, cubes, allow_unknown=allow_unknown)
    out_path, shadows = writable_inventory_path(MEMBER_FILE, data_dir)
    # Seed for the merge: the rows currently visible for reads.
    existing_members = load_member_inventory(data_dir)
    pre_rows = existing_members[existing_members["cube_code"] == code]

    t0 = time.time()
    ctx = (AdaptiveContext(workers, workers_min, workers_max,
                           adaptive_interval) if adaptive else None)
    stop = threading.Event()
    stats = ctx.stats if ctx is not None else None
    summary = None
    partial_exc = None
    try:
        if workers > 1:
            if ctx is not None:
                ctx.start()
            try:
                summary = _update_member_inventory_parallel(
                    code, out_path, shadows, existing_members,
                    timeout, sleep, expand, max_depth, max_expands,
                    session_factory, workers, t0, retries=retries,
                    adaptive_ctx=ctx, stop=stop,
                    skip_unchanged=skip_unchanged, data_dir=data_dir,
                    search_view=search_view)
            except _PartialResult as pr:
                summary = pr.summary
                partial_exc = pr
            except KeyboardInterrupt:
                # Setup-phase interrupt (the parallel path re-raises it).
                summary = {"cube": code, "status": "stopped", "dims": 0,
                           "members": 0,
                           "seconds": round(time.time() - t0, 1),
                           "quirks": [],
                           "output": str(out_path),
                           "shadows_bundled": shadows, "expand": expand,
                           "expands": 0, "expanded_members": 0,
                           "expansions_by_dimension": {},
                           "max_depth_reached": 0, "workers": workers,
                           "dimensions_completed": [],
                           "stopped_early": True}
        else:
            own_session = session is None
            if own_session:
                session = _new_session(member=True)
            all_rows, all_quirks = [], []
            expansions_by_dimension = {}
            total_expands = 0
            expanded_members = 0
            max_depth_reached = 0
            dims_done = []
            try:
                # Establish the session as a real user arrives (index.jsp
                # first); without it, disabled cubes return an empty 200
                # body.
                _timed_request(session, "get", f"{BASE}/index.jsp", timeout,
                               retries=retries, stats=stats)
                resp = _timed_request(
                    session, "get", f"{BASE}/QueryServlet?ha={code}", timeout,
                    retries=retries, stats=stats,
                )
                detail_url = resp.url
                _classify_detail_page(resp, code)
                dims = parse_detail_page(resp.content, detail_url)
                if not dims:
                    raise ScrapingError(
                        f"No dimensions parsed on the detail page of {code}."
                    )
                skipped = None
                if skip_unchanged:
                    do_skip, info = _fingerprint_skip_check(
                        code, data_dir, session, detail_url, dims,
                        timeout, retries, sleep, stats=stats)
                    if do_skip:
                        skipped = info
                expected_dim_names = [d[0] for d in dims]
                i = 0
                while skipped is None and i < len(dims):
                    dim_name, btn_name, form, action = dims[i]
                    data = _collect_form_data(form)
                    btn = form.find("input", {"name": btn_name})
                    data[btn_name] = btn.get("value", "") if btn is not None else ""
                    resp_m = _timed_request(
                        session, "post", action, timeout, data=data,
                        headers={"Referer": detail_url}, retries=retries,
                        stats=stats,
                    )
                    _classify_member_page(resp_m, code, dim_name)
                    members, quirks = parse_member_page(resp_m.content)
                    all_quirks += [f"{dim_name}: {q}" for q in quirks]
                    dim_rows = [
                        {"cube_code": code, "dimension_name": dim_name,
                         "dimension_code": "", "member_code": mcode,
                         "member_name": mname, "parent_code": "",
                         "depth": "0"}
                        for mcode, mname, _typ, _chk in members
                    ]
                    sv_done = False
                    resp_m_content, resp_m_url = resp_m.content, resp_m.url
                    if search_view:
                        # One search-view POST returns the dimension's
                        # full tree flat; the rulebook rebuilds it
                        # offline. On any failure fall back to the
                        # expansion/top-level path for this dimension
                        # and record the reason — never a partial tree.
                        sv_rows, sv_note, restored_html, restored_url = \
                            _search_view_dimension(
                                session, code, dim_name, resp_m.content,
                                resp_m.url, members, timeout,
                                retries=retries, stats=stats)
                        if sv_rows is not None:
                            dim_rows = sv_rows
                            expanded_members += len(
                                [r for r in dim_rows
                                 if r["depth"] != "0"])
                            if dim_rows:
                                max_depth_reached = max(
                                    max_depth_reached,
                                    max(int(r["depth"]) for r in dim_rows))
                            sv_done = True
                        else:
                            all_quirks.append(sv_note)
                            if restored_html is not None:
                                resp_m_content = restored_html
                                resp_m_url = restored_url
                    all_rows.extend(dim_rows)
                    _save_member_rows(out_path, code, all_rows,
                                      existing_members)
                    dims_done.append(dim_name)
                    if expand and not sv_done:
                        def _on_new_rows(new_rows, _dim=dim_name):
                            all_rows.extend([
                                {"cube_code": code, "dimension_name": _dim,
                                 "dimension_code": "",
                                 "member_code": r["member_code"],
                                 "member_name": r["member_name"],
                                 "parent_code": r["parent_code"],
                                 "depth": r["depth"]}
                                for r in new_rows
                            ])
                            _save_member_rows(out_path, code, all_rows,
                                              existing_members)

                        child_rows, n_expands, exp_quirks = _expand_dimension(
                            session, resp_m_url, resp_m_content, dim_name,
                            timeout, max_depth, max_expands, sleep,
                            _on_new_rows, retries=retries, stats=stats,
                        )
                        all_quirks += exp_quirks
                        expansions_by_dimension[dim_name] = n_expands
                        total_expands += n_expands
                        expanded_members += len(child_rows)
                        if child_rows:
                            max_depth_reached = max(
                                max_depth_reached,
                                max(int(r["depth"]) for r in child_rows),
                            )
                    i += 1
                    time.sleep(sleep)
                    if i < len(expected_dim_names):
                        # Re-GET the detail page for fresh form state.
                        # A truncated/error re-GET must never silently
                        # end the loop with dimensions unprocessed
                        # (the MO-family sweep entries recorded dims=0
                        # as ok this way): retry, then fail loudly.
                        fresh = []
                        for _attempt in range(retries + 1):
                            resp = _timed_request(
                                session, "get",
                                f"{BASE}/QueryServlet?ha={code}",
                                timeout, retries=retries, stats=stats,
                            )
                            detail_url = resp.url
                            fresh = parse_detail_page(
                                resp.content, detail_url)
                            if [d[0] for d in fresh] == expected_dim_names:
                                break
                            time.sleep(sleep)
                        if [d[0] for d in fresh] != expected_dim_names:
                            raise ScrapingError(
                                f"Detail re-GET for {code} returned "
                                f"dimensions {[d[0] for d in fresh]!r} "
                                f"after {i}/{len(expected_dim_names)} "
                                f"dimensions, expected "
                                f"{expected_dim_names!r}; refusing to "
                                f"record a truncated enumeration as ok.")
                        dims = fresh
                    time.sleep(sleep)
                if skipped is None and dims_done != expected_dim_names:
                    raise ScrapingError(
                        f"Enumeration of {code} completed dimensions "
                        f"{dims_done!r}, expected {expected_dim_names!r}.")
                summary = {"cube": code, "status": "ok",
                           "dims": len(expected_dim_names),
                           "members": len(all_rows),
                           "seconds": round(time.time() - t0, 1),
                           "quirks": all_quirks,
                           "output": str(out_path),
                           "shadows_bundled": shadows,
                           "expand": expand, "expands": total_expands,
                           "expanded_members": expanded_members,
                           "expansions_by_dimension": expansions_by_dimension,
                           "max_depth_reached": max_depth_reached,
                           "workers": workers,
                           "dimensions_completed": list(dims_done),
                           "stopped_early": False}
                if skipped is not None:
                    # The fingerprint matched: keep the stored rows
                    # exactly as the last successful enumeration left
                    # them; nothing was re-written.
                    summary = _skipped_member_summary(
                        code, out_path, shadows, expand, workers, t0,
                        skipped)
                else:
                    summary["fingerprint"] = fingerprint_from_rows(
                        all_rows, expected_dim_names)
            except KeyboardInterrupt:
                summary = {"cube": code, "status": "stopped",
                           "dims": len(dims_done),
                           "members": len(all_rows),
                           "seconds": round(time.time() - t0, 1),
                           "quirks": all_quirks,
                           "output": str(out_path),
                           "shadows_bundled": shadows,
                           "expand": expand, "expands": total_expands,
                           "expanded_members": expanded_members,
                           "expansions_by_dimension": expansions_by_dimension,
                           "max_depth_reached": max_depth_reached,
                           "workers": workers,
                           "dimensions_completed": list(dims_done),
                           "stopped_early": True}
            except Exception as exc:
                if stats is not None:
                    stats.record_unit_failure()
                summary = {"cube": code, "status": "failed",
                           "dims": len(dims_done),
                           "members": len(all_rows),
                           "seconds": round(time.time() - t0, 1),
                           "quirks": all_quirks,
                           "output": str(out_path),
                           "shadows_bundled": shadows,
                           "expand": expand, "expands": total_expands,
                           "expanded_members": expanded_members,
                           "expansions_by_dimension": expansions_by_dimension,
                           "max_depth_reached": max_depth_reached,
                           "workers": workers,
                           "dimensions_completed": list(dims_done),
                           "stopped_early": False,
                           "error": repr(exc)}
                if not sync:
                    # Preserves pre-0.4.0 behaviour: the exception
                    # propagates. The manifest entry (failed) is still
                    # recorded by the common tail below before re-raising.
                    partial_exc = _PartialResult(summary, original=exc)
            finally:
                if own_session:
                    session.close()
    finally:
        if ctx is not None:
            ctx.stop()
    summary["adaptive"] = (ctx.summary() if ctx is not None
                           else adaptive_summary_disabled())
    summary.setdefault("stopped_early", False)
    if partial_exc is not None and partial_exc.stopped:
        summary["stopped_early"] = True
    if sync:
        post = load_member_inventory(data_dir)
        post_rows = post[post["cube_code"] == code]
        summary["sync_report"] = _member_sync_report(
            pre_rows, post_rows,
            summary.get("dimensions_completed", []),
            partial=(summary.get("status") != "ok"
                     or summary.get("stopped_early", False)))
    # The fingerprint survives failed/stopped runs: it still describes
    # the last successful enumeration, which is what the next skip
    # check compares against. A skipped run refreshes checked_at and
    # keeps the (matching) fingerprint; a successful run stores the
    # freshly computed one.
    manifest_path = resolve_inventory_path(MANIFEST_FILE, data_dir)
    stored_entry = _load_manifest(manifest_path).get("cubes", {}).get(code, {})
    fp = summary.get("fingerprint") or stored_entry.get("fingerprint")
    err = _update_manifest(data_dir, cubes={code: {
        "checked_at": _utc_now(),
        "status": ("ok" if summary.get("status") in
                   ("ok", "skipped_unchanged") else "failed"),
        "members": summary.get("members", 0),
        "dims": summary.get("dims", 0),
        "seconds": summary.get("seconds"),
        "fingerprint": fp,
        "skipped_unchanged": bool(summary.get("skipped_unchanged"))}})
    if err:
        summary.setdefault("quirks", []).append(err)
    if partial_exc is not None and not partial_exc.stopped and not sync:
        raise partial_exc.original
    return summary


def _save_member_rows(out_path, cube_code, new_rows, existing):
    """Rewrite members.csv with this cube's rows replaced by ``new_rows``.

    ``existing`` is the member frame visible for reads (the merge seed).
    """
    keep = existing[existing["cube_code"] != cube_code]
    merged = pd.concat(
        [keep, pd.DataFrame(new_rows, columns=MEMBER_COLUMNS)],
        ignore_index=True,
    )
    _atomic_write_csv(merged, out_path)
