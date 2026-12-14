"""kshstatinfo — scrape KSH Statinfo (statinfo.ksh.hu) by cube/member.

Top-level API (all importable from ``kshstatinfo``):

- :func:`update_cube_inventory` — re-crawl the theme tree into the
  bundled cube inventory.
- :func:`update_member_inventory` — enumerate one cube's members
  into the bundled member inventory (top level by default;
  ``expand=True`` walks the hierarchy; ``search_view=True`` uses
  the Keres search view to fetch each dimension's full tree in one
  request and rebuild it offline, falling back to the expansion
  walk per dimension on any reconstruction failure).
- :func:`query_cube_inventory` — search the cube inventory.
- :func:`query_member_inventory` — members of one cube, filterable.
- :func:`inventory_locations` — where an inventory file is read/written.
- :func:`inventory_status` — freshness report for the inventories
  (counts, newest/oldest check, never-checked and failing cubes,
  from ``inventory_manifest.json``).
- :func:`get_data` — resolve cube + members by code or name, validate,
  then download the table as a pandas DataFrame.
- :func:`get_data_many` — the same table from several cubes sequentially;
  returns a dict keyed by cube code and raises
  :class:`PartialDataError` (with ``.results``) when some cubes fail.
- Fingerprinting (:mod:`kshstatinfo.fingerprint`) — :func:`compute_fingerprint`
  hashes a cube's full member tree (since 0.7.0; earlier versions
  hashed the top level only); ``update_member_inventory``
  stores it in the manifest and ``skip_unchanged=True`` skips
  re-enumerating a cube whose fingerprint matches.
- Search-view enumeration (:mod:`kshstatinfo.enumerate`) —
  :func:`fetch_search_view` fetches a dimension's full member list
  from the Keres view, :func:`reconstruct_tree` rebuilds the tree
  from that list (raising :class:`ReconstructionError` when the
  rulebook cannot place a member or the rebuilt order disagrees
  with the search view), and :func:`parse_search_view` parses a
  saved search-view page.
- Code compilers (:mod:`kshstatinfo.codes`) — build member codes from
  their grammar: :func:`years`, :func:`year_range`, :func:`quarters`,
  :func:`months`,
  :func:`cumulative_months`, :func:`half_years`, :func:`periods`,
  :func:`regions`, :func:`counties`, :func:`sexes`,
  :func:`districts_of`, :func:`settlements_of`, :func:`countries`,
  :func:`teaor`, :func:`teaor_matches`, :func:`teaor_sections`,
  :func:`teaor_children`; :class:`CompiledMember` marks compiled codes.
- Tree navigation (:mod:`kshstatinfo.tree`) — :func:`children`,
  :func:`parent`, :func:`ancestors`, :func:`descendants`,
  :func:`leaves`, :func:`siblings`, :func:`subtree`.
- :func:`cube_info` — describe one cube from the inventories.
- :func:`cube_reachable` — probe one cube's detail page and classify
  reachable / denied / database-error / connection failure.
- :func:`to_long` — reshape a wide result to one row per cell;
  :func:`period_of` — proper period for an Időszak code.
- Error classes: :class:`KSHStatinfoError`, :class:`ValidationError`,
  :class:`UnknownCubeError`, :class:`UnknownMemberError`,
  :class:`AmbiguousCubeError`, :class:`AmbiguousMemberError`,
  :class:`ScrapingError`, :class:`PartialDataError`,
  :class:`ReconstructionError`; plus ``__version__``.

Both update functions run concurrently (``workers=32`` by default,
configurable; ``workers=1`` is the original sequential path) with
one session per worker thread.

Inventories are bundled inside the package (``src/kshstatinfo/data/``)
and work out of the box; see :mod:`kshstatinfo.inventory` for the
shadowing rules that apply when an update cannot write to the install
location. The bundled member inventory covers all 1,052 cubes (full sweep
2026-12-11; see README).
"""
from .api import get_data, get_data_many
from .codes import (
    CompiledMember,
    countries,
    counties,
    cumulative_months,
    districts_of,
    half_years,
    months,
    periods,
    quarters,
    regions,
    settlements_of,
    sexes,
    teaor,
    teaor_children,
    teaor_matches,
    teaor_sections,
    year_range,
    years,
)
from .enumerate import fetch_search_view, parse_search_view, reconstruct_tree
from .errors import (
    AmbiguousCubeError,
    AmbiguousMemberError,
    KSHStatinfoError,
    PartialDataError,
    ReconstructionError,
    ScrapingError,
    UnknownCubeError,
    UnknownMemberError,
    ValidationError,
)
from .fingerprint import compute_fingerprint, fingerprint_from_rows
from .inventory import (
    CubeReachability,
    cube_info,
    cube_reachable,
    inventory_locations,
    inventory_status,
    query_cube_inventory,
    query_member_inventory,
    update_cube_inventory,
    update_member_inventory,
)
from .longform import period_of, to_long
from .tree import (
    ancestors,
    children,
    descendants,
    leaves,
    parent,
    siblings,
    subtree,
)

__version__ = "0.8.3"

__all__ = [
    "get_data",
    "get_data_many",
    "update_cube_inventory",
    "update_member_inventory",
    "query_cube_inventory",
    "query_member_inventory",
    "inventory_locations",
    "inventory_status",
    "cube_info",
    "cube_reachable",
    "CubeReachability",
    # code compilers
    "CompiledMember",
    "years",
    "year_range",
    "quarters",
    "half_years",
    "months",
    "cumulative_months",
    "periods",
    "regions",
    "counties",
    "districts_of",
    "settlements_of",
    "sexes",
    "countries",
    "teaor",
    "teaor_matches",
    "teaor_sections",
    "teaor_children",
    # tree navigation
    "children",
    "parent",
    "ancestors",
    "descendants",
    "leaves",
    "siblings",
    "subtree",
    # long form
    "to_long",
    "period_of",
    # fingerprinting
    "compute_fingerprint",
    "fingerprint_from_rows",
    # search-view enumeration
    "fetch_search_view",
    "parse_search_view",
    "reconstruct_tree",
    "KSHStatinfoError",
    "ValidationError",
    "UnknownCubeError",
    "UnknownMemberError",
    "AmbiguousCubeError",
    "AmbiguousMemberError",
    "ScrapingError",
    "PartialDataError",
    "ReconstructionError",
    "__version__",
]
