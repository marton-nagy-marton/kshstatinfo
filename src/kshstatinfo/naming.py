"""Dimension naming: diacritic-insensitive matching and canonical aliases.

Two things live here:

* :func:`fold` — the single normalisation used for every name match in
  the package (member names, cube titles, dimension names, country and
  TEÁOR names): NFKD decomposition, combining marks stripped, then
  ``casefold``. So ``"Terulet"`` matches ``"Terület"``, ``"FÉRFI"``
  matches ``"Férfi"``, and ``"terulet"`` matches both.
* The canonical dimension registry (``data/dimensions.json``) — a
  small, evidence-based map from a canonical concept (``"time"``,
  ``"geo"``, ``"sex"``, ``"country"``, ``"teaor"``, ``"indicator"``,
  ``"age"``) to the literal dimension names the site actually uses.
  Only names present in the swept inventory (or the bundled pilot
  inventory) are listed; the registry is deliberately small, and
  residence/migration dimensions (``"Anya tényleges lakóhelye"`` etc.)
  are *not* under ``"geo"`` — they are distinct concepts with their
  own code families, so they stay literal-only.
"""
import json
import unicodedata
from functools import lru_cache
from pathlib import Path


def _bundled_data_dir():
    """Directory of the package data shipped inside the package.

    Local copy of the inventory module's helper — ``naming`` cannot
    import it from ``inventory`` because ``inventory`` imports this
    module (for the canonical registry), which would be circular.
    """
    try:
        from importlib import resources
        return Path(str(resources.files("kshstatinfo") / "data"))
    except Exception:  # pragma: no cover - fallback for odd installs
        return Path(__file__).resolve().parent / "data"


def fold(text):
    """Diacritic- and case-insensitive form of ``text``.

    ``"Terület"`` -> ``"terulet"``; ``"Csongrád-Csanád"`` ->
    ``"csongrad-csanad"``. Whitespace is collapsed and stripped.
    Non-strings are stringified first (member specs are strings, but
    the resolver passes through anything).
    """
    import re

    s = unicodedata.normalize("NFKD", str(text))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\s+", " ", s).strip()
    return s.casefold()


@lru_cache(maxsize=1)
def _load_registry():
    """Canonical -> [literal dimension names], from data/dimensions.json."""
    path = _bundled_data_dir() / "dimensions.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): [str(v) for v in vals]
            for k, vals in data.items() if isinstance(vals, list)}


def dimension_registry():
    """The canonical registry as ``{canonical: [literal, ...]}``.

    A deep copy: mutating the result must not pollute the cached
    registry for the rest of the process.
    """
    return {canon: list(literals)
            for canon, literals in _load_registry().items()}


def canonical_names():
    """Sorted list of canonical dimension names (``"time"``, ...)."""
    return sorted(_load_registry())


def is_canonical(name):
    """True when ``name`` (case-insensitive) is a canonical concept."""
    return fold(name) in {fold(k) for k in _load_registry()}


def canonical_of(dimension_name):
    """Canonical concept of a literal dimension name, or None.

    ``"Terület"`` -> ``"geo"``; ``"Nem"`` -> ``"sex"``;
    ``"Időszak"`` -> ``"time"``; ``"Mutatók"`` -> ``"indicator"``;
    unknown names (most of the 300+ dimension names) -> None.
    """
    folded = fold(dimension_name)
    for canon, literals in _load_registry().items():
        if folded in {fold(lit) for lit in literals}:
            return canon
    return None


def dimension_names_for(name):
    """Literal dimension names for a canonical name or a literal name.

    ``"geo"`` -> ``["Terület", "Terület kistérséggel'08",
    "Szolgáltatás helye"]``; ``"Terület"`` -> ``["Terület"]`` (the
    name itself, as given). A name that is neither a canonical nor a
    known literal is returned unchanged as a one-element list — the
    caller then matches it literally (folded) against the inventory.
    """
    registry = _load_registry()
    for canon, literals in registry.items():
        if fold(name) == fold(canon):
            return list(literals)
    return [name]
