"""Member-structure fingerprints for ``update_member_inventory``.

A fingerprint is a SHA-256 hash over the *full* member tree of a
cube (since 0.7.0): the sorted list of (cleaned) dimension names from
the detail page, plus the sorted set of ``(dimension, member code,
member name)`` triples for **every** member at **every** depth —
from the search-view tree (see :mod:`kshstatinfo.enumerate`), not
just the top level. It is stored in ``inventory_manifest.json`` per
cube (``"fingerprint": "sha256:<hex>"``) and lets
``update_member_inventory(..., skip_unchanged=True)`` skip
re-enumerating a cube whose structure has not changed.

**0.7.0 changed the fingerprint semantics.** Versions up to 0.6.0
hashed the top level only (``FINGERPRINT_VERSION = 1``); 0.7.0
hashes the full tree (``FINGERPRINT_VERSION = 2``). The version is
embedded in the hashed payload, so an old stored fingerprint can
never match a new full-tree hash — a cube simply gets re-enumerated
once after the upgrade and the new hash stored. No cube can be
wrongly skipped by the upgrade.

What the hash is built from — and what it deliberately excludes
---------------------------------------------------------------
The hash input is *parsed* member identity, never raw page bytes:

* member codes come from the ``id="box-<CODE>"`` rule (the same rule
  the enumerator uses) for top-level members, and from the search
  view's ``<select name="searchselect">`` option values (brackets
  stripped) for the full tree; hidden ``box<CODE>`` mirror inputs
  are ignored by the parser, so another dimension's members never
  leak into this dimension's triples;
* the per-session control names (``wcf…`` button names, expand
  controls), form hidden fields, session cookies and the
  checked/unchecked state are never part of the input — they change
  on every fetch and carry no member information;
* dimension names are the cleaned names (``clean_dim_name``), so the
  default-value annotation (``"Nem (Mindösszesen Nem)"``) does not
  affect the hash;
* triples are de-duplicated and sorted, so member *order* on the
  page does not affect the hash.

What the fingerprint can and cannot see
----------------------------------------
It detects: a dimension added/removed/renamed; any member added,
removed or renamed at **any** depth (a new district under an
existing county, a new TEÁOR class, a new age band); a TOTAL node
renamed.

It does **not** detect changes to a member's *parent* that leave the
member set unchanged — the hash is over the flat set of
``(dimension, code, name)`` triples, not the tree edges. A member
moved from one parent to another with the same code and name would
not change the hash (the next full enumeration would still pick up
the move, since it re-reads the tree). It also does not detect
changes in the site's data values — only the member structure.

Cost note: computing the fingerprint needs the detail page plus two
POSTs per dimension (the member page and the search view) — the
search view is what makes the full-tree hash cheap (one POST returns
the whole tree flat, versus one expand POST per tree node). The
saving is the *enumeration*: a skipped cube avoids re-writing the
CSV and, with ``expand=True``, avoids the expansion walk. The
fingerprint is a member-structure hash, not a cheap ETag — the
server sends no usable ``ETag``/``Last-Modified`` that could be
verified offline, so no header-based shortcut is used.

Live stability (two real fetches of the same cube producing the same
hash) was **verified 2026-12-10**: two live search-view fetches of
NT5C01/Terület (251 options each) produced the same hash. The
full-cube hash is a deterministic function of the per-dimension
search views, so a stable search view implies a stable cube hash.
Search-view enumeration was subsequently used across the full
1,052-cube sweep/repair (2026-12-11), with per-dimension fallback to the
expansion walk wherever reconstruction could not be verified.
"""
import hashlib
import json

import pandas as pd

from .errors import ValidationError

FINGERPRINT_VERSION = 2


def _s(value):
    """Stringify a cell for hashing (NaN becomes empty)."""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value)


def compute_fingerprint(dimensions, members):
    """Hash the full member tree to ``"sha256:<hex>"``.

    ``dimensions`` is an iterable of (cleaned) dimension names;
    ``members`` is an iterable of ``(dimension, code, name)``
    triples — **every** member at **every** depth (from the
    search-view tree), not just the top level. Both are sorted and
    de-duplicated before hashing, so page order never affects the
    result. The payload carries a ``version`` so the scheme can
    change without silently invalidating stored fingerprints (a
    version bump makes old fingerprints simply not match, which is
    the safe direction).
    """
    if isinstance(dimensions, (str, bytes)) or dimensions is None:
        raise ValidationError(
            "dimensions must be an iterable of dimension names, "
            f"got {dimensions!r}.")
    if isinstance(members, (str, bytes)) or members is None:
        raise ValidationError(
            "members must be an iterable of (dimension, code, name) "
            f"triples, got {members!r}.")
    try:
        dims = sorted({_s(d) for d in dimensions})
        triples = sorted(
            {(_s(d), _s(c), _s(n)) for d, c, n in members})
    except (TypeError, ValueError) as exc:
        raise ValidationError(
            "members must be (dimension, code, name) triples: "
            f"{exc}") from exc
    payload = json.dumps(
        {"version": FINGERPRINT_VERSION, "dimensions": dims,
         "members": [list(t) for t in triples]},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def fingerprint_from_rows(rows, dimensions=None):
    """Fingerprint the full member tree of an enumeration.

    ``rows`` is a list of member row dicts (``MEMBER_COLUMNS`` shape)
    or a DataFrame; **all** rows contribute triples, at every depth
    (0.7.0 changed this from depth-0-only: a deep-only change — a
    new district, a new TEÁOR class — now changes the hash).
    ``dimensions`` optionally pins the dimension list explicitly
    (the enumerator's parsed detail page); otherwise the distinct
    dimension names in ``rows`` are used — so a dimension whose
    member page was empty still contributes its name when it is
    passed explicitly.
    """
    if isinstance(dimensions, (str, bytes)):
        raise ValidationError(
            "dimensions must be an iterable of dimension names, "
            f"got {dimensions!r}.")
    if hasattr(rows, "iterrows"):
        df = rows
        missing = [c for c in ("dimension_name", "member_code",
                               "member_name") if c not in df.columns]
        if missing:
            raise ValidationError(
                f"rows DataFrame is missing column(s) {missing}.")
        triples = [
            (_s(r["dimension_name"]), _s(r["member_code"]),
             _s(r["member_name"]))
            for _, r in df.iterrows()
        ]
        dims = (list(dimensions) if dimensions is not None
                else sorted({_s(d) for d in df["dimension_name"]}))
    else:
        if isinstance(rows, (str, bytes)) or rows is None:
            raise ValidationError(
                "rows must be member row dicts or a DataFrame, "
                f"got {rows!r}.")
        rows = list(rows)
        for r in rows:
            if not isinstance(r, dict) or any(
                    k not in r for k in ("dimension_name",
                                         "member_code",
                                         "member_name")):
                raise ValidationError(
                    "each row must be a dict with dimension_name, "
                    f"member_code and member_name, got {r!r}.")
        triples = [
            (_s(r.get("dimension_name", "")),
             _s(r.get("member_code", "")),
             _s(r.get("member_name", "")))
            for r in rows
        ]
        dims = (list(dimensions) if dimensions is not None
                else sorted({_s(r.get("dimension_name", ""))
                             for r in rows}))
    return compute_fingerprint(dims, triples)
