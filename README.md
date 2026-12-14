# kshstatinfo

Scrape [KSH Statinfo](https://statinfo.ksh.hu/Statinfo) (Hungarian Central
Statistical Office) tables by cube and member — from Python, as pandas
DataFrames. Built on a port of
[tamas-ferenci/KSHStatinfoScraper](https://github.com/tamas-ferenci/KSHStatinfoScraper)
(R), verified against the live site.

Statinfo has no usable public API for the full catalog: a table is shown by
running a saved query (`.ssq` file) in the background. This package keeps the
site's cube and member codes in bundled inventories, resolves your query by
code **or** by name, validates it **before** any request, and downloads the
result. The bundled inventories cover the full catalog as swept and repaired
on 2026-12-11: **1,052 cubes** across 99 themes and **721,463 member rows**
(71,229 top-level + 650,234 expanded). 117 cube codes carry an underscore
suffix (`_W`, `_G`, `_T`, e.g. `FE0A01_W`); the bare truncated code is a
different, non-public cube that returns the "nincs engedélyezve" denial page.

Examples below are marked **Offline** (run against the bundled inventories,
no network) or **Live** (they query statinfo.ksh.hu; update examples also
write inventory files). Offline examples were verified against the bundled
0.8.1 inventories.

## Installation

Requires Python ≥ 3.10. [uv](https://docs.astral.sh/uv/) is the convenient
route. Use from a fork of the repository or:

```bash
uv add kshstatinfo
```

**Offline** — check what you imported:

```python
from kshstatinfo import __version__
__version__
```

## Quickstart

**Live** — population by year × sex from cube `NT5C01`, by member codes:

```python
from kshstatinfo import get_data

df = get_data(
    "NT5C01",
    rows=[["2015", "2016"], ["N101_1", "N101_2"]],
    columns="[NTAC001]",
)
print(df)
#    Időszak    Nem  Népesség száma január 1-jén (fő)
# 0  2015. év  Férfi                           4687436
# 1       NaN     Nő                           5128422
# 2  2016. év  Férfi                           4678478
# 3       NaN     Nő                           5101174
```

**Live** — the same query by names; codes are resolved from the inventory:

```python
df = get_data(
    "NT5C01",
    rows=[["2015", "2016"], ["Férfi", "Nő"]],
    columns="Népesség száma január 1-jén (fő)",
)
print(df.attrs["cube"], df.attrs["cells"])  # NT5C01 4
```

**Live** — compilers build codes from meaning, so you rarely need the site's
code grammar; `"total"`/`"all"` shorthands and long form are built in:

```python
from kshstatinfo import get_data, years, quarters, counties, sexes

df = get_data("NT5C01", rows=[years(2015, 2017), sexes()],
              columns="Népesség száma január 1-jén (fő)")
df = get_data("NT5C01", rows=[["2015", "2016"], ["N101_1", "total"]],
              columns="Népesség száma január 1-jén (fő)")
df = get_data("NT5C01", rows=["2015", "all"],
              columns="Népesség száma január 1-jén (fő)")
df = get_data("NT5C01", rows=[["2015", "2016"], ["N101_1", "N101_2"]],
              columns="Népesség száma január 1-jén (fő)", format="long")
#    Időszak  Időszak_code  Időszak_period    Nem Nem_code  ...  value
# 0  2015. év         2015             2015  Férfi   N101_1  ...  4687436
```

A compiled code that is absent from the cube's inventory (e.g.
`years(2018, 2020)` for a cube whose Időszak starts in 2019) warns and
proceeds by default — the code is grammatically valid, so the inventory may
just not list it yet. Pass `allow_compiled=False` for strict
inventory-only behaviour.

## Concepts and parameter conventions

Everything in `kshstatinfo.__all__` is importable from the top level:
`from kshstatinfo import get_data, cube_reachable, years, ...`. The API
reference below documents every exported name. These conventions apply
throughout and are not repeated in full under each function:

- **`cube`** (`str`): a cube code (`"NT5C01"`, `"FE0A01_W"`; case-insensitive)
  or a cube title / unambiguous title substring. Title matching is exact,
  then diacritic- and case-insensitive ("folded") exact, then unambiguous
  folded substring. Ambiguity always raises `AmbiguousCubeError` listing
  candidates — never a silent guess. An unknown value raises
  `UnknownCubeError`; with `allow_unknown=True` (where the function has it)
  an unknown value that *looks like a cube code* warns and is passed through,
  while an unknown title still raises.
- **Member specs** (`str`): a member code (`"NTAC001"` or `"[NTAC001]"`,
  case-insensitive) or a member name, resolved exact → folded-exact →
  unambiguous folded substring (on name, and on code for members).
  Ambiguity raises `AmbiguousMemberError`. Malformed brackets (`"[]"`,
  `"[NTAC001"`) raise `ValidationError`.
- **`dimension`** (`str | None`, default `None`): a literal dimension name
  (`"Terület"`, folded matching, so `"Terulet"` works) or a canonical alias
  (`"time"`, `"geo"`, `"sex"`, `"country"`, `"teaor"`, `"indicator"`,
  `"age"` — see [Dimension aliases](#dimension-aliases)). An alias matches
  *every* literal dimension name it covers in that cube/table; it does not
  pick one.
- **`data_dir`** (`str | pathlib.Path | None`, default `None`): inventory
  directory override. `None` uses the shadowing rule (user shadow if present,
  else the bundled copy — see [Where the inventories live](#where-the-inventories-live)).
  An explicit directory is used for both reads and writes; update functions
  create it if needed. Two bundled files ignore `data_dir`:
  `dimensions.json` (the alias registry, always read from the bundle) and
  `themes.json` (the theme list `update_cube_inventory` crawls).
- **`timeout`** (`float | tuple[float, float]`, default `120`): per-request
  timeout in seconds, or requests' `(connect, read)` pair. Must be positive
  and finite. The server is slow (typically 2–10 s per request); 120 s is
  deliberate.
- **`retries`** (`int`, default `2`): retries per request after the first
  attempt (so up to 3 attempts), with backoff 10 s, 20 s, … on timeout /
  connection errors and HTTP 5xx. HTTP 429/403 are never retried.
  `retries=0` means a single attempt. Must be a non-negative integer
  (bool is rejected); invalid values raise `ValueError` before any request.
  There is no separate "denied" status anywhere in the package: a
  "nincs engedélyezve" page is a failed, retryable request like any other.
- **`session`** (`requests.Session | None`, default `None`): reuse a session
  (mainly for tests; any object with a `request` method works). A supplied
  session is never closed by the package; a session the package creates is
  closed before returning. In the update functions a supplied session can
  only be used with `workers=1` (sessions are not thread-safe).
- **`base`** (`str`, default `"https://statinfo.ksh.hu/Statinfo"`): Statinfo
  base URL, mainly for tests. Must be a non-empty string.
- **`workers`** (`int`, default `32` in the update functions): concurrent
  worker threads, one session each; `workers=1` is the sequential path.
  Must be a positive integer; there is no hard cap, but throughput was
  calibrated to flatten around 32 and higher counts strain the server —
  lower it if the server slows or errors.
- **Boolean flags** must be real `True`/`False`; `"false"`, `1`, `None`
  etc. raise `ValidationError`/`ValueError` before any request, because a
  truthy string would silently flip behaviour.
- **Validation before HTTP.** Malformed arguments and queries raise locally
  (`ValidationError`, a `ValueError` subclass) before any request is made.
  Failures while talking to the site raise `ScrapingError` (a
  `RuntimeError` subclass). See [Errors](#errors).

### Axis specs (`rows` / `columns`)

`get_data`/`get_data_many` take the same axis shapes:

- a single member: `"[NTAC001]"`, `"NTAC001"`, or a name;
- a flat list/tuple: `["2015", "2016"]` — one axis level;
- a list of lists/tuples: `[["2015", "2016"], ["N101_1", "N101_2"]]` —
  several levels, joined with CrossJoin.

Each level also accepts one shorthand (case-insensitive): `"total"`
resolves to the level's dimension's TOTAL member, `"all"` expands to all
top-level (depth-0) members of that dimension (excluding members already
listed). The dimension is pinned by the level's other members; a bare
`"total"` resolves only when the cube has exactly one TOTAL-bearing
dimension, a bare `"all"` only when the cube has exactly one dimension.
Unknown/compiled-only siblings cannot pin a dimension. Ambiguity raises.

Structural rules, all checked locally before HTTP in **both** wide and long
format (since 0.8.1; before that, wide let same-dimension queries through
to the site):

- no duplicate member anywhere in the query (across levels and axes);
- one level contains members of a single dimension;
- **each dimension appears in at most one axis level** — within rows,
  within columns, or split across rows and columns. A years-by-years query
  (`rows=["2015", "2016"], columns=["2017"]`) raises `ValidationError`
  before any request. Combine the members into a single level instead.
  Unknown/compiled-only members have no inventoried dimension and are
  exempt from the dimension checks (a level mixing known and unknown
  members is pinned by the known ones); they still count for duplicates
  and the cell estimate;
- estimated rendered cells (product of all level sizes) must not exceed
  the site's **40,000**-cell limit.

Long format additionally requires every level to belong to exactly one
inventoried dimension (an unknown/compiled-only level cannot be labelled)
and rejects a dimension literally named `"value"` (its columns would
collide with the long value column). Those two are reshape limitations,
not malformed queries, so wide format accepts them.

## API reference

### `get_data(cube, rows, columns, allow_unknown=False, data_dir=None, timeout=120, print_type=0, session=None, base="https://statinfo.ksh.hu/Statinfo", retries=2, format="wide", allow_compiled=True, raw_export=None)`

Download one Statinfo table as a pandas DataFrame. The cube and every
member are resolved against the local inventories and the query is fully
validated before the first HTTP request; only then is the saved-query
download run against the site.

Parameters:

- `cube` (`str`, required): cube code or title (see conventions).
- `rows`, `columns` (required): axis specs (see
  [Axis specs](#axis-specs-rows--columns)) — a member string, a flat
  list/tuple (one level), or a list of lists/tuples (several levels).
  Members may be codes, names, compiled codes, or the `"total"`/`"all"`
  shorthands. `None`, numbers, dicts, empty axes/levels, and lists mixing
  strings and lists raise `ValidationError`.
- `allow_unknown` (`bool`, default `False`): if `False`, a cube/member not
  in the inventory raises `UnknownCubeError`/`UnknownMemberError` naming
  the closest matches. If `True`, a `UserWarning` is issued and the value
  is passed through as a code (cube specs only when they look like codes).
  Ambiguity raises either way.
- `data_dir`, `timeout`, `session`, `base`, `retries`: see conventions.
- `print_type` (`int`, default `0`): Print export format; only `0` (CSV,
  the live default) and `2` (.xlsx) are accepted. The .xlsx export appends
  methodology footnote rows, which survive into the returned frame; CSV
  does not have them.
- `format` (`str`, default `"wide"`): `"wide"` returns the table as
  exported (one column per column-level combination); `"long"` reshapes
  to one row per cell (see [`to_long`](#long-form-and-periods)).
  Anything else raises `ValidationError`.
- `allow_compiled` (`bool`, default `True`): a *compiled* member code
  (from a code compiler, e.g. `years(2018, 2020)`) absent from the cube's
  inventory warns and proceeds if `True`, raises `UnknownMemberError` if
  `False`. Applies only to compiled codes; `allow_unknown=True` implies
  `allow_compiled=True`. Compiled codes are resolved as codes only, never
  name-matched.
- `raw_export` (`str | Path`, default `None`): also save the raw
  artefacts of the query — the Print export exactly as Statinfo
  provided it (bytes as received, no re-encoding: cp1250 CSV for
  `print_type=0`, .xlsx for `print_type=2`) and the saved query that
  produced it (`.ssq`, exactly as uploaded). Two forms: a **directory**
  (created if missing), in which both files are saved under a generated
  unique stem `<CUBE>_<YYYYMMDD-HHMMSS>_<uuid>` (local-time timestamp at
  save time, full UUID4; e.g. `NT5C01_20261214-111441_3f6b....csv` plus
  the same stem `.ssq`), so repeat queries never overwrite earlier
  artefacts; or a **filename** ending in `.csv` (`print_type=0`) /
  `.xlsx` (`print_type=2`), whose exact stem is used for both files
  (`myquery.csv` + `myquery.ssq`, overwriting, parent directory created
  if missing; a suffix not matching `print_type` raises before any
  HTTP). Only the successful attempt's artefacts are saved. The parsed
  DataFrame is returned as usual, with the saved paths in
  `df.attrs["raw_export"]` and `df.attrs["ssq_path"]`. An
  invalid/unwritable path raises `ValidationError` before any HTTP; a
  save failure after a successful download raises `KSHStatinfoError`.

Returns a `pandas.DataFrame`. Wide form: row-dimension name columns first,
then one value column per column combination, with all-NaN rows/columns
dropped (so a fully-empty combination disappears; with `print_type=2`
footnote rows with text survive). Long form: see `to_long`. Metadata is in
`df.attrs`: `cube` (resolved code), `cube_title`, `rows`/`columns`
(resolved member codes per level), `row_dimensions`/`column_dimensions`
(list of dimension names per level), `cells` (estimated rendered cells),
`source`, `format="long"` in long form, and `raw_export`/`ssq_path`
(saved raw-artefact paths) when `raw_export` was given.

Errors: `ValidationError` family before HTTP (malformed shape, duplicate
member, mixed/repeated dimension, >40,000 cells, unknown/ambiguous
cube/member, bad argument values); `ScrapingError` after HTTP (site error
or denial page, missing form, unparseable export, cell-limit page).

**Live** example: see [Quickstart](#quickstart). **Offline** — malformed
queries are rejected locally, no request is made:

```python
from kshstatinfo import get_data, ValidationError

try:
    get_data("NT5C01", rows=["2015", "2016"], columns=["2017"])
except ValidationError as exc:
    print(exc)
# Dimension 'Időszak' is used by multiple axis levels (rows level 0 and
# columns level 0). Each dimension may appear in only one row/column
# level; combine its members into a single level.
```

### `get_data_many(cubes, rows, columns, allow_unknown=False, data_dir=None, timeout=120, print_type=0, session=None, base="https://statinfo.ksh.hu/Statinfo", retries=2, format="wide", allow_compiled=True, raw_export=None)`

Download the same table from several cubes. Execution is **sequential**
over one shared session (a supplied session is used as-is and never
closed; a created one is closed at the end).

Parameters: `cubes` (`list[str] | tuple[str, ...]`, required) is a non-empty
list of cube codes/titles; duplicate specs, and different specs resolving
to the same cube, raise `ValidationError` before any HTTP. `rows`,
`columns`, and all other parameters are exactly as in `get_data` and apply
to every cube. Axis shapes are validated once up front; per-cube
resolution, dimension and cell-limit checks run inside `get_data` for each
cube, before any HTTP for that cube. `raw_export` as in `get_data`:
give a directory and each cube's raw export + `.ssq` are saved there
under a generated unique `<CUBE>_<YYYYMMDD-HHMMSS>_<uuid>` stem; an
explicit `.csv`/`.xlsx` filename is accepted only for a single cube
(several cubes raise `ValidationError` before any HTTP). Failed cubes
leave no files, successful cubes keep theirs even under
`PartialDataError`.

Returns `dict[str, pandas.DataFrame]` keyed by resolved cube code, each
frame with the same shape/`df.attrs` conventions as `get_data`. Partial
failure: one cube failing does not drop the others — at the end
`PartialDataError` is raised with `.results` (successful frames by
resolved code), `.errors` (exception per failed cube, keyed by resolved
code when resolvable, else by the spec as given) and `.failed` (sorted
failed keys). Argument/shape/duplicate errors raise directly, not via
`PartialDataError`.

**Live** example (both cubes carry that indicator; 2017 overlaps):

```python
from kshstatinfo import get_data_many, years, PartialDataError

try:
    frames = get_data_many(
        ["NT5C01", "NT6C01"], rows=years(2017),
        columns="Népesség száma január 1-jén (fő)")
except PartialDataError as exc:
    frames = exc.results          # keep what succeeded
    print("failed:", exc.failed, exc.errors)
frames["NT5C01"]
```

### `query_cube_inventory(code=None, theme=None, title=None, regex=False, data_dir=None)`

Search the cube inventory offline. All filters combine (AND); with no
filters the whole inventory is returned.

Parameters:

- `code` (`str | None`, default `None`): cube code, exact but
  case-insensitive, surrounding whitespace ignored.
- `theme` (`str | None`, default `None`): theme code (case-insensitive)
  or theme-name substring (diacritic- and case-insensitive).
- `title` (`str | None`, default `None`): cube-title substring
  (diacritic- and case-insensitive), or a regular expression when
  `regex=True` (case-insensitive, not diacritic-folded; an invalid regex
  raises `ValidationError`).
- `regex` (`bool`, default `False`): applies to `title` only.
- `data_dir`: see conventions.

Empty-string filters and a non-bool `regex` raise `ValidationError`.
Returns a DataFrame with columns `theme_code`, `theme_name`, `cube_code`,
`cube_title` and a reset index; no match is an empty frame, not an error.

**Offline** example:

```python
from kshstatinfo import query_cube_inventory

query_cube_inventory(code="NT5C01")        # 1 row
query_cube_inventory(theme="AAAB").shape   # (16, 4)
query_cube_inventory(theme="nepesseg")     # folded theme-name match
query_cube_inventory(title="jarasok szerint")
```

### `query_member_inventory(cube, dimension=None, query=None, regex=False, data_dir=None, allow_unknown=False)`

Members of one cube from the inventory, optionally filtered. Offline.

Parameters:

- `cube` (`str`, required): cube code or title. Unknown cubes raise
  `UnknownCubeError`, unless `allow_unknown=True`, which warns and returns
  an empty frame. Ambiguous titles raise `AmbiguousCubeError` either way.
- `dimension` (`str | None`, default `None`): literal dimension name or
  canonical alias (folded matching). An alias returns *all* literal
  dimensions it covers; an unknown dimension returns an empty frame.
- `query` (`str | None`, default `None`): member code/name substring
  (diacritic- and case-insensitive), or regex when `regex=True`
  (case-insensitive, not folded; invalid regex raises `ValidationError`).
- `regex` (`bool`, default `False`), `data_dir`, `allow_unknown`
  (`bool`, default `False`): as above / conventions.

Returns a DataFrame with the seven member columns (`cube_code`,
`dimension_name`, `dimension_code`, `member_code`, `member_name`,
`parent_code`, `depth`) and a reset index.

**Offline** example:

```python
from kshstatinfo import query_member_inventory

query_member_inventory("NT5C01", dimension="geo").shape   # (251, 7)
query_member_inventory("NT5C01", query="ferfi")
#   cube_code dimension_name ... member_code member_name ...
# 0    NT5C01            Nem ...      N101_1        Férfi ...
```

### `cube_info(cube, data_dir=None)`

Describe one cube from the inventories. No HTTP.

Parameters: `cube` (`str`, required) code or title (unknown/ambiguous
raise; there is no `allow_unknown`); `data_dir` as in conventions.

Returns a dict: `cube`, `cube_title`, `theme_code`, `theme_name`,
`members` (total member rows), `dimensions` (list of
`{"name", "canonical", "members", "top_level", "max_depth"}` in
first-appearance order; `canonical` is the alias or `None`), `time`
(`{"min_year", "max_year", "granularity"}` over the cube's Időszak codes,
where `granularity` lists which of `year`/`quarter`/`half-year`/`month`/
`cumulative` occur, or `None` when there is no Időszak dimension or no
recognisable period code), and `last_check` (the cube's manifest entry or
`None`).

**Offline** example:

```python
from kshstatinfo import cube_info

cube_info("NT5C01")
# {"cube": "NT5C01",
#  "cube_title": "A továbbszámított népesség száma járások szerint 2015-től",
#  "theme_code": "AAAB", "theme_name": "Továbbvezetett népesség",
#  "members": 282,
#  "dimensions": [
#    {"name": "Mutatók", "canonical": "indicator", "members": 2,
#     "top_level": 2, "max_depth": 0},
#    {"name": "Időszak", "canonical": "time", "members": 3,
#     "top_level": 3, "max_depth": 0},
#    {"name": "Nem", "canonical": "sex", "members": 3,
#     "top_level": 1, "max_depth": 1},
#    {"name": "Korcsoport", "canonical": "age", "members": 23,
#     "top_level": 1, "max_depth": 2},
#    {"name": "Terület", "canonical": "geo", "members": 251,
#     "top_level": 1, "max_depth": 3}],
#  "time": {"min_year": 2015, "max_year": 2017, "granularity": ["year"]},
#  "last_check": None}
```

### `cube_reachable(cube, allow_unknown=False, data_dir=None, timeout=120, session=None, base="https://statinfo.ksh.hu/Statinfo", retries=2)`

Test whether one cube is reachable on the server. Resolves the cube
against the inventory, opens a session via `index.jsp`, and fetches the
cube's detail page once — no member enumeration, no data query. Use it as
a pre-flight check before `update_member_inventory`/`get_data`, and to
tell apart failures that need different responses: a denial page, a
cube-specific database failure (e.g. `RD1A01`, whose detail page returns
"Nem sikerült csatlakozni az adatbázishoz." while sibling `RD1A02` works),
and a connection-path failure (timeout/DNS/proxy) that says nothing about
the cube.

Parameters:

- `cube` (`str`, required): cube code or title, resolved as in `get_data`.
  An ambiguous title raises `AmbiguousCubeError` (there is no single cube
  to test); malformed arguments raise `ValidationError` before HTTP.
- `allow_unknown` (`bool`, default `False`): if `False`, a cube absent
  from the inventory returns status `"unknown_cube"` with **no HTTP
  request**. If `True`, an unknown code-like value warns and is probed
  anyway (a newly published cube can be checked before refreshing the
  inventory); an unknown title still returns `"unknown_cube"`.
- `data_dir`, `timeout`, `session`, `base`, `retries`: see conventions.

Returns a `CubeReachability` (below). Server-side failures are
*classified*, never raised. Statuses: `"reachable"` (real detail page),
`"denied"` ("nincs engedélyezve" page), `"database_error"` (database
connection/error page), `"connection_error"` (timeout/DNS/proxy/chunked
failure after retries), `"http_error"` (e.g. 403), `"unknown_cube"`,
`"error_page"` (other error.jsp), `"empty_response"`,
`"unexpected_response"`. Note what reachable proves: the detail page
loads. It does not prove member enumeration or a data query will succeed.

**Live** example:

```python
from kshstatinfo import cube_reachable

result = cube_reachable("NT5C01")
result.reachable, result.status        # (True, 'reachable')
if cube_reachable("NT5C01"):           # truthiness == reachable
    print("detail page loads")

cube_reachable("RD1A01").status        # 'database_error' (site-side)
cube_reachable("NT5C99").status        # 'unknown_cube', no request made
```

### `CubeReachability(cube, reachable, status, detail, http_status=None, url="")`

Frozen dataclass returned by `cube_reachable`. Fields: `cube` (`str`,
resolved code, or the supplied spec when unresolved), `reachable`
(`bool`, true only for the real detail page), `status` (`str`, see above),
`detail` (`str`, human-readable, including the server's own message where
available), `http_status` (`int | None`), `url` (`str`, detail-page URL
when a response was received). `bool(result)` is `result.reachable`.
Users normally only read it; constructing one directly is allowed.

**Offline** example:

```python
from kshstatinfo import CubeReachability

r = CubeReachability(cube="NT5C01", reachable=True, status="reachable",
                     detail="Server returned the cube detail page.")
bool(r)        # True
r.status       # 'reachable'
```

### `inventory_status(data_dir=None)`

Freshness report for the inventories, from `inventory_manifest.json`
(see [Where the inventories live](#where-the-inventories-live)). Offline.

Parameter: `data_dir` as in conventions.

Returns a dict: `cubes` (cube-inventory rows), `members` (member rows),
`themes` (distinct theme codes), `newest_check`/`oldest_check` (UTC ISO
strings over all cube *and theme* manifest entries, or `None`),
`never_checked` (cube codes with no manifest entry), `failing` (codes
whose latest manifest status is `"failed"`), `skipped_unchanged` (codes
whose latest check skipped re-enumeration), `manifest_path` (the manifest
*read* path, which can differ from where updates write). Works with no
manifest (all cubes `never_checked`, checks `None`); a corrupt manifest
degrades to empty rather than raising. `failing`/`skipped_unchanged` can
contain codes no longer in the cube inventory.

**Offline** example (bundled inventories, no manifest yet):

```python
from kshstatinfo import inventory_status

status = inventory_status()
status["cubes"], status["members"], status["themes"]   # (1052, 721463, 99)
len(status["never_checked"]), status["failing"]        # (1052, [])
```

### `inventory_locations(filename)`

Report where an inventory/reference file is read from and written to.
Offline, and creates nothing (the user data directory is only created by
an actual update that writes there).

Parameter: `filename` (`str`, required): a bare filename such as
`"cubes.csv"` — not a path; empty strings, paths (`"sub/cubes.csv"`,
`"../cubes.csv"`) and non-strings raise `ValidationError`. There is no
`data_dir` parameter; this reports the default shadowing-rule locations.

Returns a dict: `filename`, `read_from`, `read_from_bundled` (`bool`),
`write_to`, `write_shadows_bundled` (`bool`).

**Offline** example (in a source checkout the bundled copy is writable):

```python
from kshstatinfo import inventory_locations

loc = inventory_locations("cubes.csv")
loc["read_from_bundled"], loc["write_shadows_bundled"]   # (True, False)
loc["read_from"].endswith("cubes.csv")                   # True
```

## Code compilers

Compilers build member codes from meaning. Grammar compilers (dates,
regions, counties, canonical sexes) return `CompiledMember` codes and read
nothing; table/tree lookups (`countries`, `teaor*`, `districts_of`,
`settlements_of`, cube-aware `sexes`) read the bundled tables/inventory
and return plain strings, so they follow the normal `allow_unknown` rules
in `get_data`. All examples in this section are **Offline**.

### `CompiledMember(code)`

A `str` subclass marking a code built from a grammar rather than looked
up. It has no extra attributes and compares/hashes as its string value.
`get_data` treats it specially only when absent from the cube's inventory
(see `allow_compiled`); a compiled code never name-matches. You may
construct one directly to get warn-and-proceed semantics for a code you
know is grammatically valid.

```python
from kshstatinfo import CompiledMember, years

CompiledMember("2015")                 # '2015'
isinstance(years(2015)[0], CompiledMember)   # True
type(years(2015)[0]).__name__          # 'CompiledMember'
```

### `years(a, b=None)`

Year codes `YYYY` for the inclusive range `a`..`b`.

Parameters: `a` (`int`, required), `b` (`int | None`, default `None` =
single year `a`). Numpy integers are accepted; bool is rejected. Years
must be four-digit (1000–9999, the site's grammar — no narrower plausible
range is hard-coded); a reversed range raises `ValidationError`.

Returns `list[CompiledMember]`.

```python
from kshstatinfo import years
years(2015, 2017)   # ['2015', '2016', '2017']
years(2020)         # ['2020']
```

### `year_range(a, b=None)`

Alias for `years`, with identical parameters, constraints and return.

```python
from kshstatinfo import year_range
year_range(2015)        # ['2015']
year_range(2015, 2017)  # ['2015', '2016', '2017']
```

### `quarters(a, b=None)`

Quarter codes `YYYY-Nq` for the inclusive range `a`..`b` (cross-year
ranges allowed).

Parameters: `a` (required), `b` (default `None` = single quarter). Each
bound is `"2020Q1"` (also `"2020-Q1"`, `"2020 q1"`, any case) or a
`(2020, 1)` tuple (tuple only, not a list). Quarter must be 1–4, year
four-digit; reversed/invalid bounds raise `ValidationError`.

Returns `list[CompiledMember]`.

```python
from kshstatinfo import quarters
quarters("2020Q1", "2020Q4")   # ['2020-N1', '2020-N2', '2020-N3', '2020-N4']
quarters((2020, 1))            # ['2020-N1']
```

### `half_years(a, b=None)`

Half-year codes `YYYY-F1`/`YYYY-F2` for the inclusive range `a`..`b`. The
site spells half-years with `F` (félév); `H` is accepted on input and
normalised to `F`.

Parameters: `a` (required), `b` (default `None`). Each bound is `"2020H1"`
(also `"2020F1"`, `"2020-H1"`, space/case variants) or a `(2020, 1)` tuple.
Half must be 1–2, year four-digit; reversed/invalid raises
`ValidationError`.

Returns `list[CompiledMember]`.

```python
from kshstatinfo import half_years
half_years("2020H1", "2020H2")   # ['2020-F1', '2020-F2']
```

### `months(a, b=None)`

Month codes `YYYY-MM` for the inclusive range `a`..`b` (cross-year allowed).

Parameters: `a` (required), `b` (default `None`). Each bound is `"2021-01"`
(also `"2021-1"`) or a `(2021, 1)` tuple. Month must be 1–12, year
four-digit; reversed/invalid raises `ValidationError`.

Returns `list[CompiledMember]`.

```python
from kshstatinfo import months
months("2021-01", "2021-03")   # ['2021-01', '2021-02', '2021-03']
```

### `cumulative_months(year, up_to)`

Cumulative-month codes for one year: January–February through
January–`up_to`. Note the return is a **list** of cumulative codes, not a
single code.

Parameters: `year` (`int`, required, four-digit), `up_to` (`int` or digit
string, required, 2–12; January alone is just the month code `"2024-01"`,
not a cumulative one). Invalid values raise `ValidationError`.

Returns `list[CompiledMember]` of `YYYY-0102` … `YYYY-01MM`.

```python
from kshstatinfo import cumulative_months
cumulative_months(2024, 6)
# ['2024-0102', '2024-0103', '2024-0104', '2024-0105', '2024-0106']
```

### `periods(spec)`

Compile one period spec to member codes.

Parameter: `spec` (`str`, required; non-strings are coerced to string).
Accepted forms, each returning the inclusive range: a single period
(`"2020"`, `"2020Q1"`, `"2021-05"`, `"2020H1"`, `"2024-0103"`), a range
with `:` (`"2015:2024"`, `"2020Q1:2023Q4"`, `"2021-01:2021-06"`,
`"2020H1:2020H2"`, `"2024-0102:2024-0106"` — cumulative ranges stay within
one year), or `"last N years"` / `"last 1 year"` (the last N calendar years
ending in the *current* year, so the result is date-dependent; N ≥ 1).
Both ends of a range must have the same granularity; mixed, reversed or
unrecognised specs raise `ValidationError`.

Returns `list[CompiledMember]`.

```python
from kshstatinfo import periods
periods("2015:2017")     # ['2015', '2016', '2017']
periods("2020Q1")        # ['2020-N1']
periods("2020Q1:2020Q4") # ['2020-N1', '2020-N2', '2020-N3', '2020-N4']
```

### `regions(names=None)`

Region codes `064_01` … `064_09` plus `064_11` (Budapest régió) and
`064_12` (Pest régió) — 11 in all; the site breaks Közép-Magyarország out
in some cubes. `064_08`/`064_09` are pseudo-regions in the site's table.

Parameter: `names` (`str | list[str] | tuple[str, ...] | None`, default
`None` = all 11 codes). A name or code, or a list of them; matching is
exact after diacritic/case folding (no substring matching), duplicates are
preserved, an empty list returns `[]`, and an unknown name raises
`UnknownMemberError` with closest matches. Region names on the site carry
a parenthetical county list; the compiler uses the short name.

Returns `list[CompiledMember]`.

```python
from kshstatinfo import regions
regions("Közép-Magyarország")   # ['064_01']
regions()                      # 11 codes: 064_01..064_09, 064_11, 064_12
```

### `counties(names=None)`

County codes `T03_01` … `T03_22`: Budapest, the 19 counties, plus
pseudo-counties `T03_21` ("Országhatáron kívüli tevékenység") and `T03_22`
("Az ország területre nem bontható adatai").

Parameter: `names` as in `regions` (`None` = all 22). `megye`/`vármegye`
suffixes are ignored and `"Csongrád"` is accepted for `"Csongrád-Csanád"`.

Returns `list[CompiledMember]`.

```python
from kshstatinfo import counties
counties(["Budapest", "Pest"])   # ['T03_01', 'T03_13']
counties("Pest megye")           # ['T03_13']
len(counties())                  # 22
```

### `sexes(cube=None, data_dir=None, as_names=False)`

Sex member codes (or names), Férfi first, then Nő.

Parameters:

- `cube` (`str | None`, default `None`): without a cube, the canonical
  pair — the most common sex family on the site — is returned as compiled
  codes. It is *not* universal (some cubes use `F01_1`/`F01_2`,
  `H33_1`/`H33_2`, `YN01_F`/`YN01_M`, `L176_1`/`L176_2`), so a compiled
  code absent from a cube warns in `get_data` instead of silently querying
  the wrong member. With `cube` (code or title), the cube's own sex
  dimension is read from the inventory and its Férfi/Nő codes are returned
  as plain strings; no sex dimension, several sex dimensions, a missing
  Férfi/Nő, or duplicate codes raise `UnknownMemberError`/
  `AmbiguousMemberError`. The inventory is read and validated even when
  `as_names=True`.
- `data_dir`: see conventions.
- `as_names` (`bool`, default `False`): return `["Férfi", "Nő"]` instead
  of codes.

Returns `list[CompiledMember]` (no cube), `list[str]` codes (cube given),
or `list[str]` names (`as_names=True`).

```python
from kshstatinfo import sexes
sexes()                    # ['N101_1', 'N101_2']  (compiled)
sexes(cube="NT5C01")       # ['N101_1', 'N101_2']  (plain, inventory-backed)
sexes(as_names=True)       # ['Férfi', 'Nő']
```

### `districts_of(county, cube=None, data_dir=None)`

District codes below a county, read from the member tree (districts are
not compilable).

Parameters:

- `county` (`str`, required): a county code (`"T03_13"`), a county name
  (`"Pest"`, `"Pest megye"` — mapped to its `T03_` code first, because a
  bare `"Pest"` substring-matches the Közép-Magyarország region name too),
  or another geo member spec the tree resolver accepts. If the cube's geo
  tree uses a different code family, resolution falls back to the original
  spec.
- `cube` (`str | None`, default `None`): cube code or title. Without it,
  the cube is inferred only when exactly one cube in the inventory has the
  county in a geo dimension — with the full 1,052-cube inventory that is
  rarely true and normally raises `AmbiguousMemberError` (candidate list
  capped), so pass `cube=`.
- `data_dir`: see conventions.

Returns `list[str]` of plain district codes in inventory order; an empty
list means the cube's tree records no children for the county. Unknown/
ambiguous specs raise the usual errors.

```python
from kshstatinfo import districts_of
len(districts_of("T03_13", cube="NT5C01"))      # 19
districts_of("Pest", cube="NT5C01")[:2]
# ['T150_122#T03_13', 'T150_123#T03_13']
```

### `settlements_of(district, cube=None, data_dir=None)`

Settlement codes below a district, read from the member tree. Same rules
as `districts_of`: `district` (`str`, required) is a district code or
name (note: a settlement name such as `"Budaörs"` is not a district),
`cube` should normally be given explicitly, `data_dir` as in conventions.
Returns `list[str]` in inventory order; empty means no children recorded.

```python
from kshstatinfo import settlements_of
len(settlements_of("T109_4310#T03_13", cube="NT2B01"))   # 10
```

### `countries(spec=None, data_dir=None)`

Country codes `H54_xxx` from ISO codes or country names, via the bundled
`countries.csv` (279 rows).

Parameters: `spec` (`str | list[str] | tuple[str, ...] | None`, default
`None`); `data_dir` as in conventions (a missing reference table raises
`FileNotFoundError`). Match order per spec: exact `H54_` code → ISO
alpha-2/alpha-3 → folded-exact Hungarian/English name → unambiguous folded
substring. Historical entries map to ISO 3166-3 codes (`"Csehszlovákia"`
→ `CS`/`CSK`); eight entries have no ISO code and resolve by name only.
When one ISO code maps to several site entries (`DE` → "Németország" and
"Német Szövetségi Köztársaság"; likewise `CS`, `TF`, `GE`, `SK`),
`AmbiguousMemberError` is raised — the site really lists them twice;
resolve by Hungarian name instead. Unknown specs raise
`UnknownMemberError`.

Returns: `countries()` → sorted list of all 279 codes; a single spec → a
single plain `str` code; a list/tuple → list of codes in input order
(empty list → `[]`).

```python
from kshstatinfo import countries
countries("HU")              # 'H54_001'
countries(["HU", "FR"])      # ['H54_001', 'H54_083']
countries("Németország")     # 'H54_178'
len(countries())             # 279
# countries("DE") raises AmbiguousMemberError (two site entries)
```

### `teaor(spec, cube=None, dimension=None, version=None, data_dir=None)`

Resolve a TEÁOR number or name to the site's member code, via the bundled
`teaor.csv` (56,088 rows, 149 cubes). Site codes are cube-family-specific
— the same number has a different code in the `Y581` family than in the
`PP16` family — so the lookup is scoped.

Parameters:

- `spec` (`str`, required): a TEÁOR number (`"10"`, `"05-09"`), a section/
  subsection letter (`"C"`), an aggregate, a Hungarian name
  (`"Élelmiszer gyártása"`), or a site code (`"Y581_CNCCC"`).
- `cube` (`str | None`, default `None`): cube code or title to scope to.
- `dimension` (`str | None`, default `None`): literal TEÁOR dimension name
  or `"teaor"`.
- `version` (`str | int | None`, default `None`): `'08'`/`'98'`/`'25'`
  (also `"08"`, `"2008"`, `8`; `'03'`/`2003` mean `'98'`, its 2003
  revision). Anything else raises `ValidationError`.
- `data_dir`: see conventions.

Returns a single plain `str` site code. No match raises
`UnknownMemberError`; several distinct codes raise `AmbiguousMemberError`
listing candidates — narrow with `cube=`/`version=`/`dimension=` or match
by name. Note a cube may only carry an aggregate: `teaor("10",
cube="UAE101")` raises `UnknownMemberError` because that cube has only the
`10-12` aggregate.

```python
from kshstatinfo import teaor
teaor("10", cube="LC501")   # 'Y581_CAAA10=='
teaor("C", cube="LC501")    # 'Y581_CNCCC'
```

### `teaor_matches(spec, cube=None, dimension=None, version=None, level=None, data_dir=None)`

All `teaor.csv` rows matching `spec` within the given scope — the
inspection form of `teaor`.

Parameters: `spec`, `cube`, `dimension`, `version`, `data_dir` as in
`teaor`, plus `level` (`str | None`, default `None`): one of `section`,
`division`, `group`, `class`, `aggregate`, `total`, `unclassified`,
`other` (case/whitespace-insensitive; anything else raises
`ValidationError` instead of silently returning empty).

Returns a DataFrame with columns `cube_code`, `dimension_name`, `family`,
`version`, `teaor_number`, `name_hu`, `level`, `parent_code`, `site_code`;
empty when nothing matches (but an empty spec, unknown cube or bad
version/level still raises).

```python
from kshstatinfo import teaor_matches
df = teaor_matches("10", cube="LC501")
df.shape                    # (1, 9)
df.iloc[0]["site_code"]     # 'Y581_CAAA10=='
```

### `teaor_sections(letter=None, cube=None, dimension=None, version=None, data_dir=None)`

Section codes of the TEÁOR classification.

Parameters: `letter` (`str | None`, default `None` = every section in
scope; otherwise a single letter A–Z, case-insensitive — anything else
raises `ValidationError`), plus `cube`/`dimension`/`version`/`data_dir`
scoping as in `teaor`.

Returns a **sorted list** of distinct plain site codes (a bare letter
usually matches several families, so scope it for a single code); an
unknown section in scope returns `[]`.

```python
from kshstatinfo import teaor_sections
teaor_sections("C", cube="LC501")   # ['Y581_CNCCC']
```

### `teaor_children(code, cube=None, dimension=None, version=None, data_dir=None)`

Child codes of a TEÁOR member, via the table's parent links.

Parameters: `code` (`str`, required) is a **site code only** (not a TEÁOR
number or name), matched case-insensitively; `cube`/`dimension`/`version`/
`data_dir` scope as in `teaor`. An unknown code raises
`UnknownMemberError`.

Returns a sorted list of distinct plain child site codes; `[]` for a leaf
(or no recorded children in scope).

```python
from kshstatinfo import teaor_children
teaor_children("Y581_CNCCC", cube="LC501")
# ['Y581_CABACA', 'Y581_CBBACB', ..., 'Y581_CMBACM']  (13 subsections)
```

## Tree navigation

Pure inventory reads over the `parent_code`/`depth` tree. Common
parameters: `cube` (`str`, required, code or title), `member` (`str`,
required, member code — brackets allowed — or name, resolved exact →
folded-exact → unambiguous folded substring), `dimension` (`str | None`,
default `None`; literal or canonical alias, required when the member spec
is ambiguous across dimensions; an alias matches all its literal
dimensions), `data_dir` (conventions), and where present
`as_dataframe` (`bool`, default `False`): return a DataFrame with the
seven member-inventory columns instead of a list of codes. Unknown/
ambiguous cube/member raise the usual errors. All examples **Offline**.

### `children(cube, member, dimension=None, data_dir=None, as_dataframe=False)`

Direct children of `member`, in inventory order. Returns `list[str]`, or a
DataFrame with `as_dataframe=True`; `[]`/empty frame for a leaf.

```python
from kshstatinfo import children
children("NT5C01", "N101_TOTAL")                    # ['N101_1', 'N101_2']
children("NT5C01", "N101_TOTAL", as_dataframe=True).shape   # (2, 7)
```

### `parent(cube, member, dimension=None, data_dir=None)`

Parent code of `member`, or `None` for a top-level member. Returns
`str | None` (no `as_dataframe`). An orphan parent code recorded in the
inventory is returned as-is; the chain-walking functions raise instead.

```python
from kshstatinfo import parent
parent("NT5C01", "N101_1")       # 'N101_TOTAL'
parent("NT5C01", "N101_TOTAL")   # None
```

### `ancestors(cube, member, dimension=None, data_dir=None, as_dataframe=False)`

Ancestors of `member`, **nearest first** (parent, grandparent, …).
Returns `list[str]` or DataFrame. An orphan parent raises
`UnknownMemberError`; cycles cannot loop forever.

```python
from kshstatinfo import ancestors
ancestors("NT5C01", "T150_123#T03_13")
# ['T03_13', '064_01', 'TERU_T150B_TOTAL']
```

### `descendants(cube, member, dimension=None, data_dir=None, as_dataframe=False)`

All descendants of `member` (excluding itself), breadth-first, inventory
order within each level. Returns `list[str]` or DataFrame; empty for a
leaf.

```python
from kshstatinfo import descendants
descendants("NT5C01", "N101_TOTAL")   # ['N101_1', 'N101_2']
```

### `leaves(cube, member, dimension=None, data_dir=None, as_dataframe=False)`

Descendants of `member` that have no children. Note a leaf member itself
returns `[]` — leaves are drawn from descendants only. Returns
`list[str]` or DataFrame.

```python
from kshstatinfo import leaves
leaves("NT5C01", "N101_TOTAL")   # ['N101_1', 'N101_2']
```

### `siblings(cube, member, dimension=None, data_dir=None, as_dataframe=False)`

Members sharing `member`'s parent, excluding itself, in inventory order.
Top-level members are siblings of each other (shared empty parent).
Returns `list[str]` or DataFrame.

```python
from kshstatinfo import siblings
siblings("NT5C01", "N101_1")   # ['N101_2']
```

### `subtree(cube, member, dimension=None, data_dir=None)`

`member` plus all its descendants, always as a DataFrame (member row
first, then descendants breadth-first) with the seven member-inventory
columns and a reset index. There is no `as_dataframe` parameter.

```python
from kshstatinfo import subtree
subtree("NT5C01", "N101_TOTAL").shape   # (3, 7)
```

## Long form and periods

### `to_long(df, data_dir=None)`

Reshape a wide `get_data` result to long (tidy) form: one row per cell.
Columns: for each row dimension then each column dimension, `{dim}`
(member name) and `{dim}_code` (member code), plus `{dim}_period` after a
time dimension's code column; finally `value`. Rows with a NaN value are
kept. `df.attrs` is carried over with `format="long"` added; the index is
reset.

Parameters: `df` (`pandas.DataFrame`, required) must be a wide `get_data`
result carrying its `df.attrs` metadata (`cube`, `rows`, `columns`,
`row_dimensions`, `column_dimensions`); without it `ValidationError` is
raised. `data_dir` (conventions) selects the inventory used for name/code
lookup. Value columns are mapped **positionally** from
`df.attrs["columns"]` (CrossJoin product order) — headers are never
parsed; if the wide table lost a value column (all-NaN columns are
dropped), the positional mapping no longer holds and `ScrapingError` is
raised instead of reshaping wrongly. Row-dimension names are mapped by
exact code or folded-exact unique name only; an unmatched name keeps its
name and gets a missing code. Calling `to_long` directly does not
re-validate duplicate dimensions or a dimension named `"value"` — that
pre-validation happens in `get_data(format="long")`.

**Offline** example (synthetic wide frame with `get_data` metadata):

```python
import pandas as pd
from kshstatinfo import to_long

wide = pd.DataFrame({"Időszak": ["2015. év"], "Nem": ["Férfi"],
                     "Népesség száma január 1-jén (fő)": [4687436]})
wide.attrs = {"cube": "NT5C01", "rows": [["2015"], ["N101_1"]],
              "columns": [["NTAC001"]],
              "row_dimensions": [["Időszak"], ["Nem"]],
              "column_dimensions": [["Mutatók"]]}
long = to_long(wide)
list(long.columns)
# ['Időszak', 'Időszak_code', 'Időszak_period', 'Nem', 'Nem_code',
#  'Mutatók', 'Mutatók_code', 'value']
long.iloc[0]["value"]          # 4687436
```

### `period_of(code)`

Proper period for an Időszak code. Parameter: `code` (required; coerced to
a stripped string). Returns: `"2015"` → `2015` (`int` year), `"2020-N3"` →
`"2020Q3"`, `"2020-F1"` → `"2020H1"`, `"2021-05"` → `"2021-05"`,
`"2024-0106"` → `"2024-01:2024-06"`; anything else (including invalid
months such as `"2021-13"`) is returned unchanged. Never raises for
string-like input.

**Offline** example:

```python
from kshstatinfo import period_of
period_of("2020-N3")      # '2020Q3'
period_of("2015")         # 2015
period_of("2024-0106")    # '2024-01:2024-06'
```

## Fingerprinting

A fingerprint is a SHA-256 hash over a cube's **full member tree**: the
sorted dimension names plus the sorted, de-duplicated
`(dimension, member code, member name)` triples for every member at every
depth. It detects a dimension added/removed/renamed and any member added,
removed or renamed at any depth. It does **not** detect a member moved
between parents with the same code and name (the hash is over the flat
member set, not the tree edges), nor data-value changes — run a full
refresh periodically if tree moves matter. Member order does not affect
the hash; per-session control names, form fields and cookies are never
included. The payload carries a version, so a scheme change makes old
fingerprints simply not match (the safe direction: re-enumerate once).
Live stability was verified 2026-12-10 (two live search-view fetches of
NT5C01/Terület, 251 options each, same hash).

### `compute_fingerprint(dimensions, members)`

Hash a member tree to `"sha256:<hex>"`. Parameters: `dimensions`
(iterable of cleaned dimension names, required), `members` (iterable of
`(dimension, code, name)` triples, required — every member at every
depth). Both are sorted and de-duplicated; `None`/NaN values stringify to
`""`. Returns `str`.

**Offline** example:

```python
from kshstatinfo import compute_fingerprint
compute_fingerprint(["Nem"], [("Nem", "N101_1", "Férfi")])
# 'sha256:049c5c03e314eaf5bc128063e23c7ac76d1e606d12983a8f8480c0aaf2676d51'
```

### `fingerprint_from_rows(rows, dimensions=None)`

Fingerprint an enumeration's rows. Parameters: `rows` (required; a list of
member-row dicts in member-inventory shape, or a DataFrame with
`dimension_name`/`member_code`/`member_name` columns; all rows contribute,
at every depth), `dimensions` (`iterable[str] | None`, default `None`):
pin the dimension list explicitly (so a dimension whose member page was
empty still counts); otherwise the distinct dimension names in `rows` are
used. Returns `"sha256:<hex>"`, identical to `compute_fingerprint` over
the same triples.

**Offline** example:

```python
from kshstatinfo import fingerprint_from_rows
fingerprint_from_rows([{"dimension_name": "Nem", "member_code": "N101_1",
                        "member_name": "Férfi"}])
# 'sha256:049c5c03e314eaf5bc128063e23c7ac76d1e606d12983a8f8480c0aaf2676d51'
```

## Search-view enumeration (advanced)

With `search_view=True`, `update_member_inventory` enumerates each
dimension via its Keres (search) view: one POST returns the dimension's
full member list flat, in depth-first preorder, and a rulebook rebuilds
the tree offline. Before any reconstructed tree is used it is verified
(parents exist, precede children, rebuilt DFS order equals the search
view's order exactly); on any failure that dimension falls back to the
expansion walk and the reason is recorded in the summary's `"quirks"`.
The three functions below are exported for advanced use.

### `parse_search_view(html)`

Parse a Keres view page to `[(code, name)]` in page (DFS) order.
Parameter: `html` (`str | bytes`, required). Brackets are stripped from
option values, names are whitespace-normalised, empty-value options are
skipped. Raises `ScrapingError` when the `<select name="searchselect">`
dropdown is missing or empty — a changed layout fails loudly, never as an
empty member list. Pure/offline.

```python
from kshstatinfo import parse_search_view
parse_search_view(
    '<select name="searchselect">'
    '<option value="[N101_1]">Férfi</option></select>')
# [('N101_1', 'Férfi')]
```

### `fetch_search_view(session, member_html, member_url, timeout=120, retries=2, request_fn=None)`

Submit a member page's form with `search=Keres` and return the parsed
`[(code, name)]` list in DFS order. **Live** (advanced): the session state
is per-session, so the POST must come from that session's member page, and
afterwards the session sits on the search view — a caller that then wants
to expand must first return via the Elemek tab (as
`update_member_inventory` does), or the stale form re-serves the search
page.

Parameters: `session` (required, live session), `member_html`
(`str | bytes`, required) and `member_url` (`str`, required) from that
session's member page, `timeout`/`retries` (conventions), `request_fn`
(`callable | None`, default `None`): the request mechanism
`(method, url, **kw)`; when supplied it owns timeout/retries (they are not
forwarded) — callers tracking request statistics pass their own timed
function. Raises `ScrapingError` when the search button/form is missing,
the response is an error page, or the dropdown cannot be parsed.

**Offline** example with a fake `request_fn` (no network):

```python
from kshstatinfo import fetch_search_view

member_html = (
    '<form action="/Statinfo/haDetails.jsp">'
    '<input type="submit" name="search" value="Keres"></form>')
search_html = (
    '<select name="searchselect">'
    '<option value="[N101_1]">Férfi</option></select>')

class Resp:
    url = "https://statinfo.ksh.hu/Statinfo/haDetails.jsp"
    content = search_html.encode()

fetch_search_view(
    session=None, member_html=member_html,
    member_url="https://statinfo.ksh.hu/Statinfo/haDetails.jsp",
    request_fn=lambda method, url, **kw: Resp())
# [('N101_1', 'Férfi')]
```

### `reconstruct_tree(ordered_members, top_level_codes, dimension_name)`

Rebuild a dimension's member tree from its search-view list. Parameters:
`ordered_members` (required; `[(code, name)]` in DFS preorder),
`top_level_codes` (required; the depth-0 code set from the member page,
including the empty-set and Időszak quarter-augmentation special cases),
`dimension_name` (`str`, required; selects the family rules — geography
`#`-codes, `=` digit-group hierarchies, TEÁOR classification numbers,
Időszak months→quarters, age range containment, ITO/SITC and other
families, flat fallback).

Returns a list of `{"member_code", "member_name", "parent_code", "depth"}`
dicts in DFS order (`parent_code=""`, `depth="0"` at the top; depth is a
string). Raises `ReconstructionError` on duplicates, missing top-level
members, any unresolved member, or any verification failure — the caller
must fall back to the expansion walk, never use a partial tree. Known
limit: verification cannot catch a misassignment in the degenerate
last-child case (a node assigned to its grandparent preserves DFS order
but has the wrong depth), so the code rules themselves must be right.

**Offline** example:

```python
from kshstatinfo import reconstruct_tree
reconstruct_tree([("N101_TOTAL", "Mindösszesen"), ("N101_1", "Férfi")],
                 ["N101_TOTAL"], "Nem")
# [{'member_code': 'N101_TOTAL', 'member_name': 'Mindösszesen',
#   'parent_code': '', 'depth': '0'},
#  {'member_code': 'N101_1', 'member_name': 'Férfi',
#   'parent_code': 'N101_TOTAL', 'depth': '1'}]
```

## Errors

Hierarchy (all importable from the top level):

```
KSHStatinfoError
├── ValidationError (also ValueError)      — raised before any HTTP
│   ├── UnknownCubeError
│   ├── UnknownMemberError
│   ├── AmbiguousCubeError
│   └── AmbiguousMemberError
├── ScrapingError (also RuntimeError)      — site/page/export failures
├── ReconstructionError (also RuntimeError) — search-view rulebook failure
└── PartialDataError (also RuntimeError)   — some get_data_many cubes failed
```

Some argument errors are plain `ValueError`, not `ValidationError`:
invalid `workers`/`retries`/adaptive bounds and unknown theme codes in
the update functions. `ValidationError` is a `ValueError` subclass, so
`except ValueError` catches both.

### `KSHStatinfoError`

Base class for all package errors. Catch it for a package-wide handler.

```python
from kshstatinfo import KSHStatinfoError, cube_info
try:
    cube_info("NT5C99")
except KSHStatinfoError as exc:
    print(type(exc).__name__, exc)   # UnknownCubeError ...
```

### `ValidationError`

The query or arguments are malformed; raised **before** any HTTP request.
Subclass of `KSHStatinfoError` and `ValueError`.

```python
from kshstatinfo import ValidationError, years
try:
    years(2024, 2015)
except ValidationError as exc:
    print(exc)   # Reversed year range: 2024 > 2015.
```

### `UnknownCubeError`

The requested cube is not in the cube inventory (subclass of
`ValidationError`). Raised by cube resolution in `get_data`,
`query_member_inventory`, `cube_info`, tree/compiler cube arguments and
`update_member_inventory`; `allow_unknown=True` passes through only
code-like specs where the function offers it.

```python
from kshstatinfo import UnknownCubeError, cube_info
try:
    cube_info("NT5C99")
except UnknownCubeError as exc:
    print(exc)
```

### `UnknownMemberError`

A requested member (or TEÁOR/country/sex/tree spec) is not in the
inventory/table for the cube (subclass of `ValidationError`), including
empty specs.

```python
from kshstatinfo import UnknownMemberError, teaor
try:
    teaor("10", cube="UAE101")   # only the 10-12 aggregate exists there
except UnknownMemberError as exc:
    print(exc)
```

### `AmbiguousCubeError`

A cube title/code matches more than one inventory entry (subclass of
`ValidationError`); the message lists candidates (capped at 10 plus
"and N more"). Never guessed; `allow_unknown` does not suppress it.

```python
from kshstatinfo import AmbiguousCubeError, cube_info
try:
    cube_info("továbbszámított népesség száma járások")
except AmbiguousCubeError as exc:
    print(exc)
```

### `AmbiguousMemberError`

A member name/code, ISO code, TEÁOR spec or shorthand matches more than
one entry (subclass of `ValidationError`); candidates are listed.
Never guessed; `allow_unknown` does not suppress it.

```python
from kshstatinfo import AmbiguousMemberError, countries
try:
    countries("DE")   # two site entries share ISO DE
except AmbiguousMemberError as exc:
    print(exc)
```

### `ScrapingError`

Something failed while talking to statinfo.ksh.hu: site error/denial
page, missing form/button, unparseable export, cell-limit page,
search-view fetch/parse failure, or a `to_long` positional mismatch
(subclass of `KSHStatinfoError` and `RuntimeError`).

```python
from kshstatinfo import ScrapingError, parse_search_view
try:
    parse_search_view("<html></html>")
except ScrapingError as exc:
    print(exc)
```

### `PartialDataError(results, errors)`

Some cubes in `get_data_many` failed (subclass of `KSHStatinfoError` and
`RuntimeError`). Attributes: `.results` (`dict` of successful frames by
resolved cube code), `.errors` (`dict` of exceptions by failed key),
`.failed` (sorted list of failed keys); the message lists the failed
cubes. Users normally catch it, not construct it; the constructor takes
the two dicts.

```python
from kshstatinfo import PartialDataError
err = PartialDataError({"NT5C01": object()}, {"XX": ValueError("boom")})
err.failed   # ['XX']
```

### `ReconstructionError`

The search-view enumerator could not rebuild a dimension's tree
(subclass of `KSHStatinfoError` and `RuntimeError`, *not*
`ValidationError`: in the update path it arises after HTTP). It is not a
user error and not a site failure — the rulebook does not cover that
dimension, and the caller must fall back to the expansion walk.

```python
from kshstatinfo import ReconstructionError, reconstruct_tree
try:
    reconstruct_tree([], [], "Nem")
except ReconstructionError as exc:
    print(exc)
```

### `__version__`

The package version string, e.g. `'0.8.1'` (see
[Installation](#installation)).

## Updating the inventories

Both update functions validate all arguments before touching the
filesystem or the network, write CSVs atomically (tmp + rename), maintain
`inventory_manifest.json`, and return a summary dict. A manifest write
failure is recorded in the summary's `"quirks"`, never raised. A
`KeyboardInterrupt` returns the normal summary with
`"stopped_early": True` (work already saved stays saved) instead of
propagating. Any error page — including "Az adatkör nincs engedélyezve!"
— is a failed, retryable request; there is no denied status and no
`denied.csv`.

**Adaptive concurrency** (both functions): with `adaptive=True`, the live
worker count adjusts from measured request latency and error rate over the
last 60 outcomes — it grows one step per `adaptive_interval` seconds while
median latency is ≤ 8 s with ≤ 2% errors, and shrinks at ≥ 20 s median or
≥ 8% errors (by 2 at ≥ 20% errors). `workers` is the initial count,
clamped into [`workers_min`, `workers_max`]; decreases apply as running
units finish, never by force-killing. Fast error pages count as errors and
drive the count *down*. The summary carries an `"adaptive"` block
(`enabled`, `initial`, `final`, `adjustments`, `range`); with
`adaptive=False` it is `{"enabled": False}`. `workers=1` + `adaptive=True`
is allowed (sequential; target stays 1). Adaptive bounds are validated
only when `adaptive=True`.

### `update_cube_inventory(data_dir=None, themes=None, sleep=2.0, timeout=120, session=None, workers=32, session_factory=None, retries=2, adaptive=False, workers_min=1, workers_max=32, adaptive_interval=30, sync=False)`

Re-crawl the Statinfo theme tree into the cube inventory. For each theme:
POST `ThemeRequestServlet`, re-GET `index.jsp`, parse
`QueryServlet?ha=<CODE>` links (underscore suffixes preserved). **Live;
writes** `cubes.csv`, `progress_cubes.json` and the manifest in the data
directory in use.

Parameters:

- `data_dir`: see conventions (created if needed).
- `themes` (`list[str] | tuple[str, ...] | set[str] | None`, default
  `None`): `None` crawls the bundled 99-theme list (`themes.json`; themes
  are not discovered live) and is resumable — themes recorded done in
  `progress_cubes.json` are skipped. An explicit non-empty collection of
  theme codes always re-crawls those themes. A bare string (`"AAAB"`), a
  generator, an empty collection, or non-string entries raise
  `ValidationError`; unknown theme codes raise `ValueError` — all before
  any write or request. Duplicates are de-duplicated.
- `sleep` (`float`, default `2.0`): politeness pause in seconds, finite
  and ≥ 0. Sequential: between themes. Parallel: each worker sleeps after
  finishing a theme (so it is not a global inter-request gap).
- `timeout`, `session`, `workers`, `retries`: see conventions. A supplied
  `session` requires `workers=1`.
- `session_factory` (`callable | None`, default `None`): returns a fresh
  session per worker (mainly for tests); ignored when `workers=1`. A
  non-callable raises `ValidationError`.
- `adaptive` (`bool`, default `False`), `workers_min` (`int`, default
  `1`), `workers_max` (`int`, default `32`), `adaptive_interval`
  (`float`, default `30`): see adaptive concurrency above. Bounds must be
  positive integers with `workers_min ≤ workers_max`; interval positive
  and finite (validated only when `adaptive=True`).
- `sync` (`bool`, default `False`): with `False` the crawl is append-only
  (new `(theme, cube)` pairs are added; existing rows, including titles,
  are never updated or removed). With `True`, after a *completed* crawl,
  stored cubes of the themes actually crawled that are absent from the
  fresh crawl are dropped, and the summary carries a `sync_report`:
  `{"added": [...], "removed": [...], "unchanged": n,
  "skipped_empty": [...]}` (plain cube-code strings; identity is the
  `(theme, cube)` pair, so a title-only change is neither reported nor
  updated). A crawled theme returning zero cubes is *not* pruned (far more
  likely a parse quirk than a theme losing every cube), is listed in
  `skipped_empty`, is not marked done, and gets no manifest entry. Sync
  pruning never applies to a stopped run.

Returns a summary dict: `themes_done` (themes recorded done, including
earlier runs), `cubes_total`, `cubes_new_this_run`, `output` (CSV path),
`shadows_bundled` (`bool`), `workers`, `quirks` (list of strings),
`stopped_early` (`bool`), `adaptive` (block above), and `sync_report`
when `sync=True` and the run completed. A theme fetch failure (after
retries) propagates as `ScrapingError`/request exception and aborts the
crawl; themes already saved stay saved.

**Live** example (writes inventory — use a scratch `data_dir` first):

```python
from kshstatinfo import update_cube_inventory

summary = update_cube_inventory(
    themes=["AAAB"], workers=1, sleep=2.0, data_dir="scratch-inventory")
summary["themes_done"], summary["cubes_total"], summary["output"]
```

### `update_member_inventory(cube, data_dir=None, timeout=120, session=None, allow_unknown=False, sleep=1.0, expand=False, max_depth=10, max_expands=500, workers=32, session_factory=None, retries=2, adaptive=False, workers_min=1, workers_max=32, adaptive_interval=30, sync=False, skip_unchanged=False, search_view=False)`

Enumerate one cube's members into the member inventory: detail page →
per-dimension "Elemek kiválasztása" POST → member page, parsed with the
`box-<CODE>` id rule (hidden mirror inputs ignored). **Live; writes**
`members.csv` and the manifest. Other cubes' rows are untouched. Rows are
saved after each completed dimension (and after each expand in the
sequential path), replacing the cube's stored rows with the dimensions
completed so far — so if a run fails *after* saving has begun, the stored
rows are the completed dimensions only and the old rows for uncompleted
dimensions are gone. A failure before the first save (e.g. a denial or
database-error detail page) leaves stored rows untouched. Check a cube
first with `cube_reachable` if that matters.

Parameters:

- `cube` (`str`, required): code or title. `allow_unknown` (`bool`,
  default `False`) passes an unknown code-like value through with a
  warning, as in `get_data`.
- `data_dir`, `timeout`, `session`, `workers`, `retries`: see conventions.
  Dimensions are enumerated concurrently, one session per worker (each
  re-fetches the detail page in its own session); expansion stays
  sequential within a dimension. `workers=1` is the sequential path.
- `sleep` (`float`, default `1.0`): politeness pause in seconds, finite
  and ≥ 0, slept at several points (between dimensions/expands; per
  worker in parallel runs).
- `expand` (`bool`, default `False`): `False` records only top-level
  members (`parent_code=""`, `depth="0"`). `True` walks each collapsed
  node breadth-first (one POST per node) recording children with
  `parent_code`/`depth`. A node whose expand fails (after per-request
  retries) is recorded in `quirks` and skipped.
- `max_depth` (`int`, default `10`), `max_expands` (`int`, default `500`):
  caps on walk depth and expand POSTs per dimension; non-negative
  integers. Hitting the expand budget is recorded in `quirks`.
- `session_factory`, `adaptive`, `workers_min`, `workers_max`,
  `adaptive_interval`: as in `update_cube_inventory`.
- `sync` (`bool`, default `False`): adds a `sync_report` diffing stored
  rows before/after, scoped to dimensions actually enumerated:
  `{"added": [...], "removed": [...], "unchanged": n, "partial": bool,
  "dimensions": [...]}` (plain member-code strings; `unchanged` counts
  `(dimension, code)` pairs). With `sync=True` a failed/stopped
  enumeration *returns* a summary (`status="failed"`/`"stopped"`, partial
  report) instead of raising; with `sync=False` failures raise.
- `skip_unchanged` (`bool`, default `False`): first compute the cube's
  full-tree fingerprint from the search views and compare with the
  manifest. Skip (summary `status="skipped_unchanged"`,
  `"skipped_unchanged": True`, carried-over member count, CSV untouched)
  only when it matches, the last manifest status was `"ok"`, and stored
  rows exist. Any fetch/parse failure, changed fingerprint, or missing
  stored fingerprint enumerates normally — never skipped on uncertain
  evidence. Cost: detail page plus two POSTs per dimension (member page +
  search view). A stored fingerprint only matches when the enumeration
  that stored it captured the full tree (`expand=True` or
  `search_view=True`); after a top-level-only run the first skip check
  re-enumerates (for all-flat dimensions the hashes coincide and the skip
  works after any run). Failed/stopped runs preserve the stored
  fingerprint.
- `search_view` (`bool`, default `False`): enumerate each dimension via
  its Keres search view (member-page POST + search-view POST per
  dimension, plus setup/detail fetches; fallback dimensions may add
  expansion POSTs) instead of the expansion walk. The `expand` flag is
  moot for dimensions the search view covers and still governs the
  fallback path. See [Search-view enumeration](#search-view-enumeration-advanced).

Returns a summary dict: `cube`, `status` (`"ok"`, `"failed"`, `"stopped"`
or `"skipped_unchanged"`), `dims`, `members`, `seconds`, `quirks`,
`output`, `shadows_bundled`, `expand`, `expands`, `expanded_members`,
`expansions_by_dimension`, `max_depth_reached`, `workers`,
`dimensions_completed` (dimension names in dimension order),
`stopped_early`, `adaptive`, plus `fingerprint` on success/skip,
`skipped_unchanged` on skip, `sync_report` when `sync=True`, and `error`
on failure. The manifest records the cube with `checked_at`, `status`
(`"ok"` for ok/skipped, `"failed"` otherwise — including stopped runs),
`members`, `dims`, `seconds`, `fingerprint`, `skipped_unchanged`.

**Live** example (writes inventory — scratch directory shown):

```python
from kshstatinfo import update_member_inventory

summary = update_member_inventory(
    "NT5C01", search_view=True, workers=1, data_dir="scratch-inventory")
summary["status"], summary["members"]     # ('ok', 282)
```

Calibration note: NT5C01's Terület tree (TOTAL → 9 regions → 22 counties →
219 districts; 251 members, 282 rows for the cube) took 38 expand POSTs
with the walk; the search view needs 2 POSTs for that dimension.

## Dimension aliases

`data/dimensions.json` maps canonical concepts to the literal dimension
names the site uses (evidence-based, from the swept inventory). It is
always loaded from the bundle — `data_dir` and user shadows do not affect
it.

| Canonical | Literal names |
|---|---|
| `time` | `Időszak` |
| `geo` | `Terület`, `Terület kistérséggel'08`, `Szolgáltatás helye` |
| `sex` | `Nem`, `Nemek` |
| `country` | `Ország` |
| `teaor` | 27 TEÁOR dimension names (incl. `TEÁOR'08 és összevont szakágazatok`, `TEÁOR'98 ('03) és összevont szakágazatok`, `TEÁOR'25 és összevont szakágazatok`, `TEÁOR'03`, `TEÁOR08`, `TEÁOR25`, the input-output `XUSE`/`YUSE`/`XSUPPLY`/`YSUPPLY` tables, `Nemzetgazdasági ágazatok (UAE - Légszennyezés)`, …) |
| `indicator` | `Mutatók` |
| `age` | `Korcsoport`, `Korcsoportok`, `Összevont korcsoportok`, `Korév`, `Korév, korcsoport`, `Életkor` |

Canonical names work wherever a `dimension=` parameter exists
(`query_member_inventory`, tree functions, `teaor*`) and in `sexes(cube=…)`
dimension lookup. They do **not** pin `get_data` levels — `get_data` has
no `dimension=` parameter; its levels are pinned by their members. If
several listed literals are present in one cube, an alias matches all of
them (in `query_member_inventory`/`teaor*`/tree filtering); only
`sexes(cube=…)` raises on multiple sex dimensions. 16 further TEÁOR-like
dimension names found in the sweep are deliberately not in the registry
(listed as `unregistered_teaor_like` in `reference_tables_meta.json`), so
`dimension="teaor"` does not cover every TEÁOR-flavoured dimension — use
the literal name for those. Residence/migration dimensions ("Anya
tényleges lakóhelye", …) are not under `geo`, and "Az anya korcsoportja"
etc. are not under `age`: whose geography/age it is matters.

## Where the inventories live

Bundled under `src/kshstatinfo/data/` and loaded via `importlib.resources`
— the package works out of the box with no external files:

- `cubes.csv` — full catalog: 1,052 cubes, 99 themes
  (`theme_code`, `theme_name`, `cube_code`, `cube_title`).
- `members.csv` — full repaired member inventory: 721,463 rows
  (71,229 top-level + 650,234 expanded) across all 1,052 cubes
  (`cube_code`, `dimension_name`, `dimension_code`, `member_code`,
  `member_name`, `parent_code`, `depth`; `dimension_code` is blank — the
  site exposes no dimension codes). Files written before the
  `parent_code`/`depth` columns existed still load, with `parent_code=""`
  and `depth="0"`.
- `themes.json` — the 99 theme codes/names `update_cube_inventory` crawls.
- `countries.csv`, `teaor.csv`, `dimensions.json`,
  `reference_tables_meta.json` — see below.

**Shadowing rule.** If a file with the same name exists in the user data
directory (`$KSHSTATINFO_DATA_DIR` when set, else
`~/.local/share/kshstatinfo`) it shadows the bundled copy on reads.
Updates write to the copy reads are using: an existing user shadow if
there is one, otherwise the bundled file when it is writable (e.g. an
editable install), otherwise a new user shadow. An explicit `data_dir=`
overrides both. `inventory_locations("cubes.csv")` reports the effective
read/write paths without creating anything. Exceptions:
`dimensions.json` and `themes.json` are always read from the bundle.

**Manifest.** `inventory_manifest.json` lives next to the CSVs in the data
directory in use (same shadowing rules; its read path can differ from the
write path) and records, per cube, `checked_at` (UTC ISO), `status`
(`"ok"`/`"failed"`), `members`, `dims`, `seconds`, `fingerprint`
(`"sha256:<hex>"` full-tree hash, or `null` until a member update computes
one; preserved across failed/stopped runs) and `skipped_unchanged`; per
theme, `checked_at` and `cubes`. Cube updates record no fingerprint (they
never fetch a detail page). CSVs are written first, then the manifest,
atomically; a manifest failure is recorded in the summary's `"quirks"`,
never raised. `inventory_status()` reads it back.

### Reference tables (`countries.csv`, `teaor.csv`, `dimensions.json`, `reference_tables_meta.json`)

- **`countries.csv`** — one row per `H54_` country code: Hungarian name,
  English name, ISO alpha-2/alpha-3, note. 279 rows, built from the swept
  Ország dimensions. The five ISO codes mapping to several site entries
  (`DE`, `CS`, `TF`, `GE`, `SK`) are genuine site/ISO facts (e.g. `CS`
  reused across eras) and `countries()` raises ambiguity for them; every
  Hungarian name resolves singly. Eight entries have no ISO code (four US
  Pacific islands, Dronning Maud Land, pre-1948 Palestine, Szomálipart,
  generic "Korea", stateless) and resolve by name only; generic "Korea"
  (`H54_275`) coexists with Dél-Korea and Észak-Korea in cube `HC1008`
  and cannot be attributed to either.
- **`teaor.csv`** — one row per TEÁOR member, cube-scoped: cube,
  dimension, code family, TEÁOR version (`'08`/`'98`/`'25'`; TEÁOR'03
  counts as `'98`), TEÁOR number parsed from the member name, Hungarian
  name, level, parent code, site code. 56,088 rows across 149 cubes /
  27 dimensions, every row with a version, built from the full inventory
  (`cubes_covered: 1052` in the metadata).
- **`dimensions.json`** — the canonical dimension registry (above).
- **`reference_tables_meta.json`** — provenance: build time, source row
  counts, cubes covered, country matching counts, no-ISO/duplicate-ISO
  lists, TEÁOR counts, and the registry verification result.

Member names are truncated server-side (~50 chars, `...`) on some cubes,
so some `name_hu` values are truncated; TEÁOR numbers and site codes are
intact and authoritative. Rebuilding (maintainers):

```bash
python scripts/build_reference_tables.py
# --members-all / --members-expanded / --members-bundled / --iso /
# --out-dir all take paths; defaults point at the workspace sweep
# files and the package data dir.
```

The ISO matching reads the frozen `scripts/iso_countries.json` (neither
babel nor pycountry is a runtime/build dependency); names the automatic
match misses are covered by a hand-maintained override table in the
script, never by a guessed code.

## Honest limitations

- **Known site-side failure: `RD1A01`.** Cube `RD1A01` (Lakásállomány,
  theme AGBA) currently returns an error page ("Nem sikerült csatlakozni
  az adatbázishoz.") from KSH's side, while sibling `RD1A02` works. Its
  previously swept rows (29 top-level + 107 expanded) are retained in the
  bundled inventory; `cube_reachable("RD1A01")` reports
  `status="database_error"`, and `update_member_inventory("RD1A01")` will
  fail until KSH fixes the backend. 1,051/1,052 cubes re-verified ok.
- **Denial pages are not a stable property.** "Az adatkör nincs
  engedélyezve!" is served ad-hoc (including while the database backend
  is down, and for truncated cube codes missing their `_W`/`_G`/`_T`
  suffix). The package treats it as a failed, retryable request
  everywhere; `cube_reachable` classifies it as `status="denied"` for
  diagnosis.
- **Bundled trees are complete; fresh top-level updates are not.** The
  bundled `members.csv` contains expanded trees for all 1,052 cubes. But
  `update_member_inventory(cube)` with defaults (`expand=False`,
  `search_view=False`) records only top-level members and *replaces* the
  cube's rows with them — use `expand=True` or `search_view=True` to keep
  the full tree. A failed run after saving has begun likewise leaves only
  the completed dimensions stored (see `update_member_inventory`).
- **Search-view reconstruction is verified, not universal.** Offline, the
  rulebook reconstructs most swept dimensions exactly; the rest fall back
  to the expansion walk per dimension, recorded in `quirks`. Verification
  cannot catch the degenerate last-child misassignment (wrong parent,
  right DFS order). A few swept trees contain geographically implausible
  parents, which the rulebook refuses and falls back on.
- **Fingerprints don't see parent moves** (same code+name under a new
  parent) or data-value changes. Refresh fully, periodically.
- **Member names are truncated** server-side on some cubes (~50 chars);
  codes are intact and authoritative. **No dimension codes exist** in the
  UI — dimensions are identified by name.
- **40,000 rendered cells per query.** Larger queries must be split; the
  package rejects them locally before HTTP.
- **The server is slow** and needs a session with cookies + Referer;
  database outages return HTTP 200 error pages ("Adatbázis hiba" /
  error.jsp), and the index can load while detail/member queries fail.
  Lower `workers` (or use `workers=1`) if it slows or errors, and check
  with `cube_reachable` before blaming a cube.
- **`print_type=2`** (.xlsx) appends methodology footnote rows;
  `print_type=0` (CSV, default) does not.

## Changelog (versions prior to 0.8.1 are not released to pypi)

### 0.8.3 (unreleased)

- **`raw_export`:** `get_data` and `get_data_many` accept
  `raw_export=<directory or filename>`; the raw Statinfo export file
  (`.csv`, or `.xlsx` with `print_type=2`, bytes exactly as received)
  and the `.ssq` saved query that produced it are saved under one
  shared stem, and the parsed DataFrame is still returned (saved
  paths in `df.attrs["raw_export"]` / `df.attrs["ssq_path"]`). With a
  directory the stem is generated unique per query,
  `<CUBE>_<YYYYMMDD-HHMMSS>_<uuid>` (local time, full UUID4), so
  repeat queries never overwrite; with a `.csv`/`.xlsx` filename that
  exact stem is used for both files (single cube only in
  `get_data_many`).

### 0.8.2 (2026-12-12)

- **KN (CN) product tree enumerated:** the search-view rulebook now
  reconstructs the `K132_` section / `K921_` chapter-heading-CN8 tree
  of the foreign-trade cubes KA0100/KA0110/KA0120/KA0130
  (`Termék (KN 1-8. poz. szerint)`). Previously reconstruction failed
  and the expansion walk silently returned only the 23 top-level
  sections, so the bundled inventory missed the entire KN2–KN8
  breakdown. Bundled `members.csv` now carries the full trees
  (KA0130/KA0120: 20,128 members each; KA0110: 18,016; KA0100:
  19,509; inventory total 721,463 rows).
- **Print-export parse fix:** multi-level column queries (e.g. flow x
  indicator) carry extra column-header rows in the export; the parser
  now detects the header row instead of assuming a fixed offset,
  which previously died with a pandas `ParserError`
  ("Expected 3 fields in line 9, saw 5").

### 0.8.1 (2026-12-12)

- **Wide-format malformed-query rejection:** `get_data`/`get_data_many`
  now raise `ValidationError` locally, before any HTTP, when a dimension
  is used by more than one axis level (within rows, within columns, or
  split across them) and when a member is duplicated anywhere in the
  query — in wide format too, not only long. Long-only reshape limits
  (unknown-dimension level, dimension named `"value"`) are unchanged.
- **New `cube_reachable` utility** (+ `CubeReachability` result):
  classified detail-page probe — reachable / denied / database error /
  connection error / HTTP error / unknown cube — one detail fetch, no
  enumeration.
- **README rewritten** as a complete API reference: every exported name
  documented with parameters, returns and verified offline/live examples;
  stale pre-sweep statements corrected.
- **Audit fixes:** default `pytest` run is offline again (live tests
  deselected unless `-m live`); stray backup CSV removed from the bundled
  data; `districts_of("Pest", cube=…)` resolves via the county code and
  no-cube geo inference no longer re-scans the full inventory per cube
  (capped ambiguity report); `teaor_matches(level=…)` validates the
  level; `update_cube_inventory(themes=…)` rejects bare strings/
  generators instead of silently crawling nothing; update/query argument
  validation (sleep/timeout/flags/session/base, empty filters) happens
  before any filesystem write or HTTP; query matching folds diacritics
  consistently; `inventory_locations` validates the filename and creates
  nothing; bracket-containing inventory codes (`TERU_EB1]@[064_01`
  family) resolve in `get_data`; TEÁOR total-level detection fixed
  (63 `teaor.csv` rows relevelled `other` → `total`); error-page
  charset mojibake fixed so database-error/denial classification and
  `get_data` error messages carry the server's Hungarian text;
  parallel enumeration no longer falls back to position when a
  dimension name is absent; adaptive controller decides from its
  target, not the live count; ambiguity messages capped everywhere;
  tree resolution consistent with `resolve_member` (case-insensitive
  codes, parent-cycle detection); `to_long` validates its metadata
  and prefers exact-name mapping; corrupt inventory CSVs/manifests
  degrade to package errors instead of silent data loss.

### 0.8.0 (full inventory, 2026-12-11)

- Bundled `members.csv` is the full repaired member inventory: 643,774
  rows across all 1,052 cubes (71,229 top-level + 572,545 expanded),
  replacing the 5-cube pilot subset. Reference tables rebuilt from the
  full inventory (teaor.csv 56,088 rows / 149 cubes; countries.csv 279
  rows; `cubes_covered: 1052`).
- Cube-code truncation fix: 117 codes carry `_W`/`_G`/`_T` suffixes the
  theme-listing parser truncated, producing non-public codes that return
  the denial page and collapsing sibling cubes. The true catalog has
  1,052 cubes, not 1,043; bundled `cubes.csv` carries the true codes.
- Search-view fallback fix: after a Keres POST the session sits on the
  search view; expansion fallback returns via the Elemek tab first
  (previously it re-served the search page and silently lost whole trees).
  Empty-member-page dimensions (Mutatók) and augmented Időszak quarter
  roots are handled.
- Reconstruction rulebook extended: ITO product trees, SITC,
  Országok/Országcsoport, vehicle makes, shop types, districts,
  TEÁOR families, K+F county geography; TEÁOR `section_total` parents and
  verification hardening; Időszak per-year quarter augmentation;
  digit-group families.
- Known issue: `RD1A01` site-side database failure (see limitations).
- Edge-case audit with regression tests (TOTAL detection,
  `get_data_many` duplicate rejection, long-format pre-validation,
  shorthand/case/bracket validation, corrupt inventory handling,
  denial-page guards, compiler validation, …).

### Earlier releases

- **0.7.0** (2026-12-10): hybrid search-view enumeration
  (`search_view=True`, rulebook + verification + per-dimension fallback;
  `fetch_search_view`/`parse_search_view`/`reconstruct_tree`/
  `ReconstructionError` exported) and full-tree fingerprint (hashes every
  member at every depth; versioned payload, so old fingerprints never
  match and each cube re-enumerates once). Offline rulebook validation at
  the time: 2,720 dimensions, 94.0% reconstructed exactly; the rest fell
  back. Defaults unchanged.
- **0.6.0** (2026-12-10): fingerprinting + `skip_unchanged` (top-level
  hash at the time), `get_data_many` with `PartialDataError`, country
  duplicate-ISO/no-ISO verification.
- **0.5.0** (2026-12-10): code compilers, tree navigation, long output,
  `"total"`/`"all"` shorthands, dimension aliases, `cube_info`,
  countries/TEÁOR reference tables (partial coverage at the time).
- **0.4.0** (2026-12-10): adaptive concurrency, sync mode, manifest +
  `inventory_status`, clean stop.
- **0.3.0** (2026-12-09): parallel workers (default 32), retries as a
  parameter, denied status removed.
- **0.2.0** (2026-12-09): tree expansion (`expand=True`,
  `parent_code`/`depth`).
- **0.1.0** (2026-12-09): first release — bundled inventories, `get_data`,
  cube/member updates, name resolution, validation before any request.

## Development and tests

```bash
uv sync --extra dev
uv run pytest -q            # offline suite (mocked HTTP, fixtures)
uv run pytest -q -m live    # live integration tests (real site, polite)
```

The default run deselects the `live` marker (`addopts` in
`pyproject.toml`); `-m live` replaces it and runs only the live tests
(NT5C01 example values, search-view enumeration, fingerprint stability).
Offline tests reuse captured live pages in `tests/fixtures/` and a guard
blocks real HTTP in non-live tests.

## How the scraper works (short version)

`get_data` builds a Statinfo Saved Query (`.ssq`) with an MDX `SELECT`,
opens `QueryServlet?ha=<cube>`, submits `tab.show.button`, posts
`toolbar01.loadButton` to `haViewer.jsp`, uploads the `.ssq`, checks the
result page (Statinfo error cell; rendered-cell count `N / 40000`), then
downloads `Print?cube=01&type=<print_type>` — `type=0` is `;`-separated
cp1250 CSV, `type=2` is .xlsx with methodology footnotes — and parses it.
Member enumeration uses the detail page's per-dimension member forms
(`box-<CODE>` ids), expand POSTs for the tree walk, and the Keres search
view for the flat full-tree list. There is no usable PxWeb/XMLA API for
the full catalog (`/Statinfo/xmla` returns HTTP 500 on a valid Discover
POST with a healthy database), so `.ssq` + Print is the programmatic
route.
