"""Hybrid search-view member enumeration (v0.7.0).

The member page of a dimension shows only its top-level members; the
full tree normally costs one expand POST per collapsed node (32 for
NT5C01/Terület). The member page also has a ``Keres`` (search) tab:
submitting the member-page form with ``search=Keres`` returns a
``<select name="searchselect">`` whose options are the dimension's
ENTIRE member tree, flat, in strict depth-first preorder — one POST
per dimension, verified live on NT5C01/Terület (251 options = TOTAL +
9 regions + 22 counties + 219 districts, zero missing, zero extras;
see ``notes/probe_levels_search.md``).

The dropdown carries no depth info (bare ``<option>`` tags, no
indentation, no counts), and preorder alone does not determine a
tree. So the tree is rebuilt from the flat list with a small
**rulebook** (one parent rule per code family), and then **verified**
against the preorder before anything is trusted:

* ``#``-rule (geography): parent = code minus the first ``#``-segment
  (after stripping trailing ``#NEV_*`` segments); the result must be
  in the member set, else unresolved.
* ``=``-rule (digit-group hierarchies — GFO, Halálok): parent = the
  nearest preceding member exactly one digit-group above in DFS
  order (levels are trailing digit-run lengths, differing by the
  family group size — this finds the true parent where the longest
  match only finds a grandparent, e.g. ``0472_2151`` →
  ``0472_212=``), else the longest match with a gap check (the
  candidate must be exactly one group below the member); a
  first-level code of a non-TEÁOR family has the dimension's TOTAL
  as its parent. A tens-code sibling (``FO07_41`` next to
  ``FO07_40``) is ambiguous and is left unresolved.
* TEÁOR rule: tried **before** the ``=``-level rule in TEÁOR
  dimensions (the digit-run level there is the TEÁOR number length,
  and the nearest preceding member at that level is often a
  different branch). Parent from the TEÁOR number — in the name, or
  in the code when the name carries none — class → group →
  division → section, by number (a class ``"2735"`` belongs under
  group ``"273"``; a group ``"011"`` under division ``"01"``; a
  member whose parent number is absent from the dimension is a
  top-level aggregate, not a child of the nearest preceding member
  at that level). Aggregates (``"B+C+D+E+F"``, ``"G-U"``,
  ``"S+T+U"``) sit above the sections they list: a section's parent
  is the *last* preceding aggregate listing it (the innermost
  container), and an aggregate's parent is the last preceding
  aggregate strictly containing its section set *whose block is
  already open* (it has an assigned child before this member) —
  otherwise it is a top-level aggregate. Sub-section-list
  aggregates (``"CD+CE+CF"``) belong under their letter's section;
  division-range aggregates (``"10-12"``, ``"011-013"``) are
  top-level. The ``Y691`` section-total codes (``Y691_A=``) are
  parents of their plain section / sub-section codes. An
  ``"Ismeretlen"`` / ``"Nincs besorolva"`` bucket is a top-level
  member, never a division under the nearest preceding section.
* Időszak rule: single month ``YYYY-MM`` → parent quarter
  ``YYYY-Nq`` (or the year, if no quarter is listed).
* Age rule: parent = the smallest age range strictly containing the
  member's range (``"0-4"`` inside ``"0-14"``), among containers
  that precede the member in DFS order.
* Geography rule: region ``064_xx`` → the nearest preceding
  ``T155_`` macro-region when the dimension has one, else TOTAL;
  sub-region ``T50_x``/``T501_xx`` → nearest preceding ``T155_x``;
  county ``T03_xx``/``005_xx`` → the nearest preceding region;
  settlement type ``T75_CCx`` → county ``T03_CC``; residence codes
  ``N047_``/``N048_``/``N050_`` → TOTAL / nearest preceding
  ``N047_`` / nearest preceding ``N048_``; NUTS codes by longest
  proper prefix.

A rule that cannot determine a parent cleanly returns "unresolved"
— never a guess. Any unresolved member, or any verification failure,
raises :class:`ReconstructionError` and the caller falls back to the
expansion walk for that dimension (see
:func:`kshstatinfo.inventory.update_member_inventory` with
``search_view=True``). A wrong reconstruction is detected, never
silently shipped.

Verification (in :func:`reconstruct_tree`, before anything is
returned):

* every non-root parent exists in the member set;
* every parent precedes its children in DFS order;
* the DFS preorder rebuilt from the assigned parents (children in
  input order) equals the input order — a node assigned to a parent
  in a different DFS block fails this check;
* the depth-0 set equals the top-level set from the member page;
* (v0.7.1) TEÁOR level consistency: no division is parented to the
  TOTAL while a section precedes it, and a division/group/class
  sits exactly one classification step below its parent — the
  DFS-order check alone cannot see a subtree flattened by one
  level (LG3001 TEÁOR'25 passed it with 204 classes at group
  depth).

Known limits (honest): DFS order has been verified live only on
NT5C01/Terület (251 options, reproduced exactly an hour apart, and
two live fetches produce the same fingerprint hash — live stability
of the Terület search view is verified); the search view on a large
TEÁOR dimension and on a flat dimension still needs the deferred
live checks. The rulebook was validated offline
against the swept inventory (2,720 dimensions): 94.0% reconstructed
exactly (Age 96.3%, Időszak 99.8%, Other 92.9%, Terület 94.5%,
TEÁOR 81.1%); dimensions the rulebook cannot reconstruct fall back
to the expansion walk, which always works. Weak spots: some TEÁOR
dimensions with sub-section/division-range aggregates, residence-
geography codes (``N608_``, ``N089_``), and a few flat count/month
dimensions whose parent is a classification convention the rulebook
does not know. Verification cannot catch a misassignment in the
degenerate last-child case (a node assigned to its grandparent when
it is the only/last child preserves DFS order but has the wrong
depth). The swept inventories also contain a few geographically
implausible parents (FM1A01, FO1C01, FU2B10 Terület variants),
which the rulebook correctly refuses and falls back on.
"""
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .codes import parse_teaor_number, teaor_level
from .errors import ReconstructionError, ScrapingError
from .naming import fold
from .scraper import _collect_form_data, _request_with_retry, _soup

__all__ = [
    "parse_search_view",
    "fetch_search_view",
    "reconstruct_tree",
]


# ---------------------------------------------------------------- search view

def parse_search_view(html):
    """Parse a Keres (search) view page to ``[(code, name)]`` in order.

    The page carries ``<select name="searchselect">`` whose options
    are the dimension's members in depth-first preorder; option
    values are bracketed codes (``"[T03_01]"``), option texts are the
    member names. Raises :class:`ScrapingError` when the dropdown is
    missing or empty — a changed page layout must fail loudly, never
    yield an empty member list.
    """
    soup = _soup(html)
    sel = soup.find("select", {"name": "searchselect"})
    if sel is None:
        raise ScrapingError(
            "no <select name=\"searchselect\"> on the search view "
            "(page layout changed?)")
    out = []
    for opt in sel.find_all("option"):
        value = (opt.get("value") or "").strip()
        if value.startswith("[") and value.endswith("]"):
            value = value[1:-1]
        name = re.sub(r"\s+", " ", opt.get_text(" ", strip=True)).strip()
        if not value:
            continue
        out.append((value, name))
    if not out:
        raise ScrapingError("empty <select name=\"searchselect\"> "
                            "on the search view")
    return out


def fetch_search_view(session, member_html, member_url, timeout=120,
                      retries=2, request_fn=None):
    """Submit the member page's form with ``search=Keres``.

    ``member_html``/``member_url`` are the dimension's first member
    page (the form state is per-session, so the search POST must come
    from that page). Returns the parsed ``[(code, name)]`` list in
    the page's (DFS) order. ``request_fn`` is the request mechanism
    — ``(method, url, **kw)`` — defaulting to
    :func:`kshstatinfo.scraper._request_with_retry` on this session;
    callers that track request statistics (the adaptive controller)
    pass their own timed request function instead. Raises
    :class:`ScrapingError` when the search button is missing, the
    response is an error page, or the dropdown cannot be parsed.
    """
    ordered, _resp = _fetch_search_view_page(
        session, member_html, member_url, timeout=timeout,
        retries=retries, request_fn=request_fn)
    return ordered


def _default_request_fn(session, timeout, retries, request_fn):
    if request_fn is not None:
        return request_fn

    def _request(method, url, **kw):
        return _request_with_retry(session, method, url, timeout,
                                   retries, **kw)
    return _request


def _fetch_search_view_page(session, member_html, member_url,
                            timeout=120, retries=2, request_fn=None):
    """Like :func:`fetch_search_view`, but also return the response.

    The response page is needed by callers that may have to navigate
    back to the member list (see :func:`return_to_elements`): the
    Keres POST moves the server-side session state to the search
    view, so the original member-page form is stale afterwards.
    """
    soup = _soup(member_html)
    btn = soup.find("input", {"name": "search"})
    if btn is None:
        raise ScrapingError(
            "no search (Keres) button on the member page")
    form = btn.find_parent("form")
    if form is None:
        raise ScrapingError(
            "search (Keres) button has no enclosing form")
    data = _collect_form_data(form)
    data["search"] = btn.get("value", "")
    action = urljoin(member_url, form.get("action") or member_url)
    request_fn = _default_request_fn(session, timeout, retries,
                                     request_fn)
    resp = request_fn("post", action, data=data,
                      headers={"Referer": member_url})
    if "error.jsp" in getattr(resp, "url", ""):
        raise ScrapingError(
            "Statinfo error page on the search-view POST "
            f"({resp.url})")
    return parse_search_view(resp.content), resp


def return_to_elements(session, search_html, search_url, timeout=120,
                       retries=2, request_fn=None):
    """Submit ``Elemek`` on a search-view page; return the response.

    The Keres POST moves the server session to the search view.
    Expanding from the stale member-page form afterwards just
    re-serves the search page (verified live 2026-12-11 on EG1A02:
    expand after Keres returned the search page with zero member
    checkboxes, silently losing the tree). Submitting the
    ``elements`` (Elemek) tab first restores the member list, and
    expansion then works from the restored page. Raises
    :class:`ScrapingError` when the button is missing or the
    response is an error page.
    """
    soup = _soup(search_html)
    btn = soup.find("input", {"name": "elements"})
    if btn is None:
        raise ScrapingError(
            "no elements (Elemek) button on the search view")
    form = btn.find_parent("form")
    if form is None:
        raise ScrapingError(
            "elements (Elemek) button has no enclosing form")
    data = _collect_form_data(form)
    data["elements"] = btn.get("value", "")
    action = urljoin(search_url, form.get("action") or search_url)
    request_fn = _default_request_fn(session, timeout, retries,
                                     request_fn)
    resp = request_fn("post", action, data=data,
                      headers={"Referer": search_url})
    if "error.jsp" in getattr(resp, "url", ""):
        raise ScrapingError(
            "Statinfo error page on the Elemek POST "
            f"({resp.url})")
    return resp


# ---------------------------------------------------------------- rulebook

_NEV_RE = re.compile(r"^NEV_")

# Geography code families whose parent is the nearest preceding member
# with the given prefix (residence / migration dimensions). The plain
# Terület families (064_ regions, T03_ counties) are handled inline.
_GEO_PARENT_PREFIX = {
    "N048_": "N047_",
    "N050_": "N048_",
}

# Age-range name patterns: "0-14", "15-29", "85-", "0", "1",
# "0-14 éves", "85 éves és annál idősebb". En/em dashes normalised.
_AGE_RANGE_RE = re.compile(
    r"^\s*(\d+)\s*(?:[-–—]\s*(\d+)?)?\s*(?:éves|év)?\s*(.*)$")
_AGE_OPEN_WORDS = ("idősebb", "annál", "felett", "és több", "vagy több")


def _fold_name(name):
    return fold(str(name or ""))


def _is_teaor_dimension(dimension_name):
    return "teaor" in _fold_name(dimension_name)


# TEÁOR code families: Y-prefixed section codes (Y581, Y691, Y693,
# Y059, Y020, ...) and the 058x numeric codes (0581, 0583, ...).
# A dimension whose *name* does not mention TEÁOR can still carry
# TEÁOR codes (e.g. 'Nemzetgazdasági ágak, ágak, képzett
# összesenek'), and the TEÁOR rule must apply to it.
_TEAOR_CODE_RE = re.compile(r"^(?:Y\d{3}_|058\d_)")


def _has_teaor_codes(ordered):
    return any(_TEAOR_CODE_RE.match(code) for code, _name in ordered)


def _is_ito_dimension(dimension_name, ordered):
    """ITO industrial product classification (IA cubes): TEÁOR-shaped
    section/division/group/class codes (I71_) plus product codes
    below the class (``I71_051010 00 0 055``)."""
    return ("ito" in _fold_name(dimension_name)
            or any(re.match(r"I7\d_",code) for code, _n in ordered))


def _ito_dash_level(code, name):
    """Dash depth of an ITO product name: '- x' = 1, '- - x' = 2..."""
    rest = name[len(code[4:]):].strip() if name.startswith(code[4:]) else name
    depth = 0
    while rest.startswith("- "):
        depth += 1
        rest = rest[2:]
    return depth


def _ito_product_parent(code, name, index, ordered, member_set):
    """Parent of an ITO product code (below TEÁOR class level).

    ``I71_051000 00 ...`` (class-total product, no dash) sits under
    its class ``I71_0510``; dashed products nest by dash depth:
    parent is the nearest preceding product of the same class with
    one fewer dash (DFS order makes that the open subtree root).
    """
    m = re.match(r"^(I7\d)_(\d{4})[0-9A-Z]{2} ", code)
    if not m:
        return None
    depth = _ito_dash_level(code, name)
    if depth == 0:
        parent = f"{m.group(1)}_{m.group(2)}"
        return parent if parent in member_set else None
    # Nearest preceding product of the same class with a smaller
    # dash depth is the open subtree root (dash depth can jump by
    # more than one, e.g. 222130 00 dash-1 -> 222130 10 dash-3).
    for other_code, other_name in reversed(ordered[:index]):
        if (other_code.startswith(f"{m.group(1)}_{m.group(2)[:3]}")
                and " " in other_code
                and _ito_dash_level(other_code, other_name) < depth):
            # A smaller-dash product of a *different* class is not
            # the parent when this product's own class is listed
            # (ITO'16 310110 dash-2 under class 3101, no dash-1
            # product in between).
            if not other_code.startswith(f"{m.group(1)}_{m.group(2)}"):
                parent = f"{m.group(1)}_{m.group(2)}"
                if parent in member_set:
                    return parent
            return other_code
    parent = f"{m.group(1)}_{m.group(2)}"
    return parent if parent in member_set else None


def _is_time_dimension(dimension_name):
    return _fold_name(dimension_name).startswith("idoszak")


def _is_age_dimension(dimension_name):
    return "kor" in _fold_name(dimension_name)


def _is_geo_dimension(dimension_name):
    folded = _fold_name(dimension_name)
    return any(word in folded for word in (
        "terulet", "lakohely", "szolgaltatas helye", "vandorlas",
        "nuts", "regio", "megye", "kerulet", "fovaros"))


def _total_code(top_level_codes):
    """The dimension's TOTAL code: the top-level code carrying
    "TOTAL", else the single top-level code, else None."""
    tops = list(top_level_codes)
    for code in tops:
        if "TOTAL" in str(code).upper():
            return code
    if len(tops) == 1:
        return tops[0]
    return None


def _nearest_preceding(index, ordered, predicate):
    """Nearest member before ``index`` in DFS order matching
    ``predicate(code, name)``, or None."""
    for j in range(index - 1, -1, -1):
        code, name = ordered[j]
        if predicate(code, name):
            return code
    return None


# --- `#`-rule (geography) -------------------------------------------------

def _hash_parent(code, member_set):
    """Parent of a ``#``-joined code: strip trailing ``#NEV_*``
    segments, then drop the first ``#``-segment. Returns the parent
    code when it is in the member set, else None."""
    if "#" not in code:
        return None
    parts = code.split("#")
    while len(parts) > 1 and _NEV_RE.match(parts[-1]):
        parts = parts[:-1]
    if len(parts) < 2:
        return None
    parent = "#".join(parts[1:])
    return parent if parent in member_set else None


# --- `=`-rule (digit-group hierarchies) -------------------------------------

def _split_sig(code):
    """(family prefix, significant part) of a code.

    The family prefix is everything up to and including the last
    ``_`` (``"0472_"``, ``"Y581_"``); the significant part is the
    rest with ``=`` padding stripped (``"1111"``, ``"AAAA011"``).
    Codes without ``_`` have an empty prefix.
    """
    stripped = str(code).rstrip("=")
    if "_" in stripped:
        prefix, sig = stripped.rsplit("_", 1)
        return prefix + "_", sig
    return "", stripped


def _run_len(code):
    """Length of the trailing digit run of a code's significant
    part, or None when it ends in a letter / ``_`` / nothing.

    ``"0472_1111"`` -> 4; ``"N033_090301"`` -> 6; ``"Y581_AAAA0111"``
    -> 4; ``"Y691_A"`` -> None; ``"FO07_=="`` -> None.
    """
    _prefix, sig = _split_sig(code)
    m = re.search(r"(\d+)$", sig)
    return len(m.group(1)) if m else None


def _eq_group_size(ordered):
    """Digit-group size of the dimension's ``=`` families.

    The ``=`` convention pads each level to a fixed width, so the
    trailing digit-run lengths of a family's codes differ by
    multiples of the group size: GFO (1,2,3,4 digits) -> 1; Halálok
    (2,4,6 digits) -> 2. Returns the gcd of the positive
    differences between distinct run lengths (1 when fewer than two
    distinct lengths). Used by the gap check and the level rule.
    """
    import math
    lengths = sorted({n for code, _name in ordered
                      if (n := _run_len(code)) is not None})
    if len(lengths) < 2:
        return 1
    g = 0
    for a, b in zip(lengths, lengths[1:]):
        g = math.gcd(g, b - a)
    return g or 1


def _eq_longest_match(code, member_set):
    """Longest-match ``=``-parent: the member obtained by replacing
    the last 1..n digits of the trailing digit run with ``=``.

    ``0472_1111`` -> ``0472_111=``; ``N033_090301`` ->
    ``N033_0903==``; ``0581_0111`` -> ``0581_011=``. Codes that
    already carry ``=`` are handled the same way (the padding is
    stripped first, then re-added). Codes whose significant part
    ends in a letter (``Y691_A``, ``Y581_ABAAA``) have no trailing
    digit run and return None. This is the *ancestor* candidate —
    the caller must check the gap (it may be a grandparent, e.g.
    ``0472_2151`` -> ``0472_21==``) before accepting it as the
    parent.
    """
    sig = str(code).rstrip("=")
    pad = len(code) - len(sig)
    m = re.search(r"(\d+)$", sig)
    if not m:
        return None
    run = m.group(1)
    for k in range(1, len(run) + 1):
        cand = sig[:-k] + "=" * (k + pad)
        if cand in member_set:
            return cand
    return None


def _tens_code(code):
    """The code with its last digit replaced by ``"0"``, or None.

    ``FO07_41`` -> ``FO07_40``; ``0472_1111`` -> ``0472_1110``.
    Only when the code ends in a non-zero digit AND the trailing
    digit run has at least 2 digits: a single-digit code's "tens"
    (``D45_1`` -> ``D45_0``) is a sibling category, not a tens
    group, and must not block the flat fallback (v0.7.1 — DE1A02
    'Üzembentartó típusa' lost its whole tree because ``D45_0``
    blocked ``D45_1``).
    """
    s = str(code)
    m = re.search(r"(\d+)$", s)
    if not m or len(m.group(1)) < 2:
        return None
    if s[-1] != "0":
        return s[:-1] + "0"
    return None


def _tens_blocks(code, candidate, member_set, has_eq=True):
    """True when a tens-code member exists that is not the candidate.

    A member ``FO07_41`` next to a member ``FO07_40`` may be a child
    of ``FO07_40`` (tens grouping: 41-43 under the 40s group) or a
    sibling — the code alone cannot tell, and the DFS order cannot
    either (both layouts list 40 before 41). Any rule about to
    assign a *different* parent must not guess; the dimension falls
    back to the expansion walk instead. The guard only applies when
    the dimension uses ``=``-padding (``has_eq``): flat count/month
    dimensions (``N068_00`` "0" next to ``N068_01`` "1", ``N034_10``
    "October" next to ``N034_11`` "November") list siblings, not
    tens groups, and must not be blocked.
    """
    if not has_eq:
        return False
    tens = _tens_code(code)
    return tens is not None and tens in member_set and tens != candidate


def _eq_level_parent(code, index, ordered, run_lens, g, member_set):
    """Parent via DFS order: the nearest preceding member one level up.

    In depth-first preorder a node's parent is the nearest preceding
    node exactly one level above it. For ``=``-family codes the
    level is the trailing digit-run length (levels differ by the
    group size ``g``): the parent of ``0472_2151`` (run 4) is the
    nearest preceding ``0472_`` code with run 3 — ``0472_212=``,
    *not* the longest-match ``0472_21==`` (its grandparent; the
    ``215`` group has no ``215=`` node). The candidate must be a
    ``=``-padded code — a plain section like ``Y581_ABAAA`` is
    found by the TEÁOR rule instead. (No tens guard here: in a
    ``=``-family the level rule already picks the parent by DFS
    order, and a tens-code sibling such as ``0472_4560`` next to
    ``0472_4561`` must not block it — the tens guard lives in the
    flat fallback, where there is no structural rule to guide the
    assignment.) Returns the parent code or None.
    """
    my_len = run_lens.get(code)
    if my_len is None:
        return None
    target = my_len - g
    if target < 0:
        return None
    prefix, _sig = _split_sig(code)
    for j in range(index - 1, -1, -1):
        cand, _name = ordered[j]
        if (run_lens.get(cand) == target
                and _split_sig(cand)[0] == prefix
                and "=" in cand):
            return cand
    return None


# Code families with positive evidence of a digit-group
# hierarchy without "=" padding (parent = nearest preceding member
# whose significant part prefixes the member's, one group shorter).
# D45_ (DE1A02 'Üzembentartó típusa'), K66_ (KK1A04 'Üzlettípus'),
# G42_ (GA1D01 'Határátkelő') from the live sweep quirks; 0491_
# (UE106 'GFO') from the offline validation harness. The rule is
# NOT general: other families' sig prefixes are often coincidental
# (H20_11 under H20_1, L175_10 under L175_1, YN17_10 under YN17_1)
# and the DFS verification cannot catch those, because a flat and a
# nested tree share the same preorder. Extend this set only with
# per-family evidence (a sibling with full data, or a live
# search-view list).
_DIGIT_GROUP_FAMILIES = frozenset({"D45", "K66", "G42", "0491"})


def _digit_group_parent(code, index, ordered, run_lens, g,
                          member_set):
    """Parent via DFS order for digit-group codes WITHOUT ``=``
    padding, for families in :data:`_DIGIT_GROUP_FAMILIES`.

    The ``=`` level rule cannot see these codes (no ``=`` in them)
    and the flat fallback cannot nest them, so whole dimensions
    failed with "no rule determines a parent" (DE1A02
    'Üzembentartó típusa', KK1A04 'Üzlettípus', GA1D01
    'Határátkelő'). The parent is the nearest preceding member
    whose significant part is a strict prefix of the member's and
    whose trailing digit run is exactly one group shorter
    (``D45_11`` under ``D45_1``; ``K66_0113`` under ``K66_011``
    under ``K66_01``). The strict-prefix requirement keeps flat
    fixed-width dimensions out: a shorter code is a parent only
    when it prefixes the member. Returns the parent code or None.
    """
    if "=" in str(code):
        return None
    _prefix, _sig = _split_sig(code)
    if _prefix[:-1] not in _DIGIT_GROUP_FAMILIES:
        return None
    my_len = run_lens.get(code)
    if my_len is None:
        return None
    target = my_len - g
    if target < 1:
        return None
    prefix, sig = _split_sig(code)
    for j in range(index - 1, -1, -1):
        cand, _name = ordered[j]
        if run_lens.get(cand) != target:
            continue
        c_prefix, c_sig = _split_sig(cand)
        if c_prefix != prefix:
            continue
        if c_sig and sig.startswith(c_sig) and c_sig != sig:
            return cand
    return None


def _digit_group_has_child(code, index, ordered, run_lens, g):
    """True when a later member in DFS order is a digit-group child
    of ``code`` (same family, significant part prefixed by ``code``'s,
    trailing digit run exactly one group longer). Only for families
    in :data:`_DIGIT_GROUP_FAMILIES`.
    """
    if "=" in str(code):
        return False
    _prefix, sig = _split_sig(code)
    if _prefix[:-1] not in _DIGIT_GROUP_FAMILIES:
        return False
    my_len = run_lens.get(code)
    if my_len is None:
        return False
    for cand, _name in ordered[index + 1:]:
        if run_lens.get(cand) != my_len + g:
            continue
        c_prefix, c_sig = _split_sig(cand)
        if c_prefix != _prefix:
            continue
        if c_sig and sig and c_sig.startswith(sig) and c_sig != sig:
            return True
    return False


def _eq_first_level_parent(code, member_set, top_level_codes):
    """Parent of a first-level ``=``-padded code in a non-TEÁOR
    dimension: the dimension's TOTAL.

    A code is first-level when its significant part (after the last
    ``_``) is as short as any code sharing its family prefix — e.g.
    ``0472_1===`` (significant ``"1"``) and ``N033_01====``
    (significant ``"01"``) are first-level, while ``0472_11==``
    and ``N033_0101==`` are not. Codes that are only ``=`` padding
    (``FO07_==``) are excluded from the minimum — they are the
    aggregate, not a level. The tens guard applies: a code ending
    in a non-zero digit next to its tens-code (``FO07_41`` next to
    ``FO07_40``) is not claimed as first-level. Returns the TOTAL
    code when the dimension has exactly one top-level code, else
    None. Only used for non-TEÁOR dimensions: in TEÁOR dimensions
    a first-level ``0581``/``Y581`` code belongs under a section,
    which the TEÁOR rule determines.
    """
    if "=" not in code:
        return None
    sig = code.rstrip("=")
    if "_" not in sig:
        return None
    prefix, significant = sig.rsplit("_", 1)
    if not significant:
        return None
    if _tens_blocks(code, None, member_set):
        return None
    others = [c.rstrip("=") for c in member_set
              if c.startswith(prefix + "_")]
    sigs = [o.rsplit("_", 1)[-1] for o in others]
    sigs = [s for s in sigs if s]
    if not sigs:
        return None
    min_len = min(len(s) for s in sigs)
    if len(significant) != min_len:
        return None
    total = _total_code(top_level_codes)
    return total


# --- flat fallback (flat categorical dimensions) ----------------------------

def _norm_digits(code):
    """Strip leading zeros from each maximal digit run.

    ``"W023"`` -> ``"W23"``; ``"005"`` -> ``"5"``; ``"N101"`` ->
    ``"N101"``. The TOTAL code sometimes drops a zero the members
    keep (``W023_1`` under ``W23_TOTAL``).
    """
    return re.sub(r"\d+", lambda m: m.group(0).lstrip("0") or "0",
                  str(code))


def _code_stem(code):
    """The part of a code before the last ``_`` (``"N101_1"`` ->
    ``"N101"``; ``"YN01_F"`` -> ``"YN01"``)."""
    s = str(code)
    return s.rsplit("_", 1)[0] if "_" in s else s


def _total_stem(total_code):
    """A TOTAL code without a trailing ``_TOTAL`` (``"N101_TOTAL"``
    -> ``"N101"``; ``"FO07_=="`` -> ``"FO07_=="``)."""
    s = str(total_code)
    return s[:-len("_TOTAL")] if s.upper().endswith("_TOTAL") else s


def _flat_parent(code, index, ordered, top_level_codes, member_set,
                 eq_ancestor, has_eq):
    """Parent of a member of a flat dimension.

    The parent is the nearest preceding top-level code (in DFS
    order) whose stem matches the member's stem (normalised, equal
    or one a prefix of the other). A dimension may have several
    top-level codes (``F271_010`` and ``F271_125`` in
    'Szakmafőcsoportok'); the nearest preceding matching one is the
    member's root — in DFS order a member's root is always the
    nearest preceding top-level code. Blocked when the member has a
    ``=``-ancestor other than that top itself (a ``=``-family member
    whose intermediate level is invisible, e.g. ``0472_2151`` under
    ``0472_212=``, must fall back to the expansion walk, not be
    guessed flat — but a first-level member whose ``=``-ancestor
    *is* the top, e.g. ``FO07_10`` under ``FO07_==``, is fine), and
    by the tens guard (when the dimension uses ``=``-padding).
    Flat categorical dimensions (``Nem``, ``Iskolai végzettség``,
    ``Foglalkozási viszony``, ...) list every member as a direct
    child of the TOTAL, and no structural rule places them — this
    is the rule that does. Returns the parent top-level code or None.
    """
    member_stem = _norm_digits(_code_stem(code))
    if not member_stem:
        return None
    total = None
    for j in range(index - 1, -1, -1):
        cand, _name = ordered[j]
        if cand not in top_level_codes:
            continue
        cand_stem = _norm_digits(_total_stem(cand))
        if (cand_stem and (member_stem == cand_stem
                           or cand_stem.startswith(member_stem)
                           or member_stem.startswith(cand_stem))):
            total = cand
            break
    if total is None:
        # No stem match. (A single-top fallback was tried here in
        # v0.7.1 — "exactly one top-level code must be the root" —
        # but it converts safe failures into wrong flat trees for
        # geo dimensions whose TOTAL belongs to a different code
        # family than the members, e.g. N073_01 under N088_TOTAL
        # instead of under N088_01. Reverted; a stem miss still
        # returns None and the dimension falls back to the
        # expansion walk.)
        return None
    if eq_ancestor is not None and eq_ancestor != total:
        return None
    if _tens_blocks(code, total, member_set, has_eq):
        return None
    return total


# --- TEÁOR rule --------------------------------------------------------------

_SECTION_LIST_RE = re.compile(r"^([A-Z](?:\+[A-Z])+)$")
_SECTION_RANGE_RE = re.compile(r"^([A-Z])-([A-Z])$")
_DIVISION_RANGE_RE = re.compile(r"^(\d{2})\s*-\s*(\d{2})$")
_DIVISION_PLUS_RE = re.compile(r"^(\d{2})\s*\+\s*(\d{2})$")


def _teaor_section_set(number):
    """Section letters of a section-listing aggregate number, or None.

    ``"B+C+D+E+F"`` -> {B, C, D, E, F}; ``"G-U"`` -> {G..U};
    ``"S+T+U"`` -> {S, T, U}. Anything else (a plain section, a
    division, a division range) is not a section listing.
    """
    if not number:
        return None
    m = _SECTION_LIST_RE.match(number)
    if m:
        return set(number.split("+"))
    m = _SECTION_RANGE_RE.match(number)
    if m:
        lo, hi = ord(m.group(1)), ord(m.group(2))
        if lo <= hi:
            return {chr(c) for c in range(lo, hi + 1)}
    return None


def _teaor_subsection_letter(number):
    """Section letter of a sub-section-list aggregate, or None.

    ``"CD+CE+CF"`` -> "C"; ``"CI+CJ+CK"`` -> "C". A "+"-joined
    list of two-letter sub-sections whose first letters all agree
    is an aggregate *inside* that section; anything else is not.
    """
    if not number or "+" not in number:
        return None
    parts = number.split("+")
    if not all(re.fullmatch(r"[A-Z]{2}", part) for part in parts):
        return None
    first_letters = {part[0] for part in parts}
    if len(first_letters) == 1:
        return parts[0][0]
    return None


def _teaor_code_level(code):
    """Classification level from a TEÁOR site code alone, or None.

    Used when the member name carries no parseable TEÁOR number
    (e.g. ``0581_011=`` "Nem évelő növény termesztése" — the group
    number lives in the code, not the name). Returns one of
    ``"section"``, ``"section_total"``, ``"subsection"``,
    ``"division"``, ``"group"``, ``"class"``.
    """
    if not code:
        return None
    m = re.fullmatch(r"Y\d{3}_([A-Z])=", code)
    if m:
        return "section_total"
    m = re.fullmatch(r"Y\d{3}_([A-Z])", code)
    if m:
        return "section"
    m = re.fullmatch(r"Y\d{3}_([A-Z]{2})", code)
    if m:
        return "subsection"
    m = re.fullmatch(r"0\d{2,3}_(\d+)=*", code)
    if m:
        digits = len(m.group(1))
        return {2: "division", 3: "group", 4: "class"}.get(digits)
    m = re.fullmatch(r"069_([A-Z])=", code)
    if m:
        return "section_total"
    m = re.fullmatch(r"069_([A-Z])", code)
    if m:
        return "section"
    m = re.fullmatch(r"069_([A-Z]{2})", code)
    if m:
        return "subsection"
    m = re.fullmatch(r"K91_(\d+)=*", code)
    if m:
        digits = len(m.group(1))
        return {2: "division", 3: "group", 4: "class"}.get(digits)
    m = re.fullmatch(r"069_([A-Z])=", code)
    if m:
        return "section_total"
    m = re.fullmatch(r"069_([A-Z])", code)
    if m:
        return "section"
    m = re.fullmatch(r"069_([A-Z]{2})", code)
    if m:
        return "subsection"
    m = re.fullmatch(r"K91_(\d+)=*", code)
    if m:
        digits = len(m.group(1))
        return {2: "division", 3: "group", 4: "class"}.get(digits)
    m = re.fullmatch(r"0693_([A-Z])", code)
    if m:
        return "section"
    m = re.fullmatch(r"0693_([A-Z]{2})", code)
    if m:
        return "subsection"
    m = re.fullmatch(r"Y581_([A-Z]{5})", code)
    if m:
        return "section"
    m = re.fullmatch(r"Y581_.{4}(\d+)=*", code)
    if m:
        digits = len(m.group(1))
        return {2: "division", 3: "group", 4: "class"}.get(digits)
    return None


def _teaor_code_number(code):
    """TEÁOR number carried in a site code, or None.

    ``"0581_0111"`` -> ``"0111"``; ``"Y581_AAAA011="`` -> ``"011"``;
    ``"Y059_AMDA2735"`` -> ``"2735"``; ``"Y581_GGAA47=="`` -> ``"47"``.
    A code ending in letters (a section) has no number.
    """
    if not code:
        return None
    m = re.search(r"(\d+)=*$", str(code))
    if m:
        return m.group(1)
    return None


def _teaor_member_level(code, name):
    """Classification level of a TEÁOR member from its name, falling
    back to its code. Returns one of ``"total"``, ``"aggregate"``,
    ``"section"``, ``"section_total"``, ``"subsection"``,
    ``"division"``, ``"group"``, ``"class"``, ``"unclassified"``,
    or None when neither name nor code says.
    """
    number = parse_teaor_number(name)
    level = teaor_level(number, name, code) if number is not None else None
    if level == "total":
        return "total"
    if level == "aggregate":
        return "aggregate"
    if level == "section":
        return "section_total" if str(code).endswith("=") else "section"
    if level == "division":
        # Two-letter number (CA) is a sub-section; two digits a division.
        if number is not None and re.fullmatch(r"[A-Z]{2}", number):
            return "subsection"
        return "division"
    if level == "group":
        return "group"
    if level == "class":
        return "class"
    if level == "unclassified":
        # "000= Nincs besorolva" classifies as "unclassified" from
        # its name, but the code carries a structural level
        # (Y581_UUAA000= -> "group", 0581_000= -> "group") and the
        # member nests under its division (Y581_UUAA00==). Let the
        # code level win; a member with no code level either stays
        # "unclassified". (v0.7.1 — LC504/LC506/PI205/PI206.)
        code_level = _teaor_code_level(code)
        if code_level is not None:
            return code_level
        # General digit-structure fallback: _teaor_code_level only
        # knows Y\d{3}_ and 0\d{3}_ shapes, so other TEÁOR
        # families' "000=" groups (K911_000=, KA0320/KAB260/KAB360)
        # still fell through. When the significant part is all
        # digits, its length is the level (2->division, 3->group,
        # 4->class), the same rule the known families use.
        _prefix, sig = _split_sig(code)
        if sig and sig.isdigit():
            by_len = {2: "division", 3: "group", 4: "class"}
            if len(sig) in by_len:
                return by_len[len(sig)]
        return "unclassified"
    code_level = _teaor_code_level(code)
    if code_level is not None:
        return code_level
    return None


def _teaor_parent(code, name, index, ordered, member_set,
                  top_level_codes, levels, parents=None):
    """Parent of one member of a TEÁOR dimension, or None.

    ``levels`` maps code -> classification level (see
    :func:`_teaor_member_level`); ``ordered`` is the full
    ``[(code, name)]`` DFS list; ``parents`` maps already-assigned
    codes -> parents for the members before ``index`` (used by the
    aggregate block-open check). The parent is found from the
    classification structure, never guessed: sections under the
    last preceding aggregate listing them (else the ``Y691``
    section-total code, else TOTAL); divisions under the nearest
    preceding section/sub-section in DFS order; groups/classes via
    the number-based parent lookup (class "2735" under group "273").
    """
    level = levels.get(code)
    if level in (None, "total", "unclassified"):
        return None
    number = parse_teaor_number(name)
    total = _total_code(top_level_codes)

    # "Ismeretlen" / "Nincs besorolva" buckets (e.g. Y581_UUBB99==)
    # are unclassified top-level members, not a real division or
    # section — their parent is the TOTAL, never the nearest
    # preceding section.
    if (_fold_name(name).strip() in ("ismeretlen", "nincs besorolva",
                                     "nem besorolt", "unknown")
            and level not in ("group", "class")
            and not code.startswith("058_")):
        # Group/class "000=/0000 Nincs besorolva" nest under their
        # division/group by number (VB TEÁOR08 tail: 00== -> 000=
        # -> 0000, before 99==); only division-level buckets are
        # top-level.
        return total

    # Aggregates that list sections: parent is the *last* aggregate
    # strictly containing their section set that precedes the member
    # in DFS order (the innermost container — a "képzett összesen"
    # such as "B+C" listed earlier is a leaf sibling, not the
    # parent), else TOTAL. Only aggregates that PRECEDE the member
    # can be its parent — a containing aggregate listed *after* the
    # member (e.g. "C-E Ipar összesen" after "D - 15 ...") is a
    # sibling, not a parent. And the containing aggregate's block
    # must already be open (it must have an assigned child before
    # this member): an aggregate listed immediately after a
    # containing aggregate with no child between them is that
    # aggregate's next sibling, not its first child — the DFS order
    # cannot tell those apart, so the block-open check is the
    # arbiter (a genuine first-child aggregate is the one case
    # this rule gets wrong, and it falls back via verification).
    sections = _teaor_section_set(number) if number else None
    if level == "aggregate" and sections is not None:
        best = None
        for other_code, other_name in ordered[:index]:
            other_number = parse_teaor_number(other_name)
            other_sections = _teaor_section_set(other_number)
            if (other_sections is not None
                    and sections < other_sections):
                best = other_code
        if best is not None and parents is not None:
            if not any(p == best for p in parents.values()):
                best = None
        if best is not None:
            return best
        return total

    # Sub-section-list aggregates ("CD+CE+CF ...", "CI+CJ+CK ..."):
    # all sub-sections share one first letter, and the parent is
    # that letter's section (nearest preceding section with that
    # letter, else TOTAL).
    if level == "aggregate" and sections is None and number:
        sub_letter = _teaor_subsection_letter(number)
        if sub_letter is not None:
            parent = _nearest_preceding(
                index, ordered,
                lambda c, _n, letter=sub_letter:
                parse_teaor_number(_n) == letter
                and levels.get(c) in ("section", "section_total"))
            return parent if parent is not None else total

    # Division-range aggregates ("10-12", "011-013", "69+70") are
    # top-level groupings in the observed dimensions, not children
    # of a section: parent TOTAL.
    if level == "aggregate":
        return total

    if level in ("section", "section_total"):
        letter = number if number and len(number) == 1 else None
        if letter is None:
            m = re.fullmatch(r"0693?_([A-Z])=?", code)
            letter = m.group(1) if m else None
        if letter:
            best = None
            for other_code, other_name in ordered[:index]:
                other_number = parse_teaor_number(other_name)
                other_sections = _teaor_section_set(other_number)
                if (other_sections is not None
                        and letter in other_sections):
                    best = other_code
            if best is not None:
                return best
        if level == "section":
            twin = code + "="
            if twin in member_set:
                return twin
        return total

    if level == "subsection":
        letter = number[0] if number else None
        if letter is None:
            m = re.fullmatch(r"0693_([A-Z])[A-Z]", code)
            letter = m.group(1) if m else None
        if letter:
            prefix = code.rsplit("_", 1)[0] if "_" in code else ""
            # The section-total twin is the letter followed by "="
            # padding of the family's width (Y691_C=, 0581_C===):
            # accept any run of "=".
            for cand in member_set:
                if re.fullmatch(re.escape(f"{prefix}_{letter}") + r"=+",
                                cand):
                    return cand
            parent = _nearest_preceding(
                index, ordered,
                lambda c, _n: parse_teaor_number(_n) == letter
                and levels.get(c) in ("section", "section_total"))
            if parent is not None:
                return parent
        return total

    if level == "division":
        # Sections of the 058x families classify as "section_total"
        # (their code ends in "="), e.g. LG3001's 0583_H===; a
        # division's parent is the nearest preceding section of any
        # flavour. Without "section_total" here the division fell
        # through to the flat fallback (parent TOTAL) and the whole
        # subtree flattened one level (LG3001 TEÁOR'25, 2026-12-10).
        parent = _nearest_preceding(
            index, ordered,
            lambda c, _n: levels.get(c) in (
                "section", "section_total", "subsection"))
        return parent

    if level in ("group", "class"):
        # Parent by number, not by nearest preceding member: a class
        # "2735" belongs under group "273", a group "011" under
        # division "01". The nearest preceding member at that level
        # is wrong when the true parent is absent from the dimension
        # (Y059 "összevont szakágazatok" list classes/groups as
        # top-level aggregates, e.g. "2735 ..." under TOTAL). If the
        # parent number is not in the member set, the member is a
        # top-level aggregate: parent TOTAL. If the member carries
        # no number at all, this rule cannot determine the parent.
        below = "division" if level == "group" else "group"
        digits = 2 if level == "group" else 3
        number = (parse_teaor_number(name)
                  or _teaor_code_number(code))
        if number is None or len(number) < digits + 1:
            return None
        parent_number = number[:digits]
        parent = _nearest_preceding(
            index, ordered,
            lambda c, _n, pn=parent_number, lv=below:
            (parse_teaor_number(_n) or _teaor_code_number(c)) == pn
            and levels.get(c) == lv)
        return parent if parent is not None else total

    return None


# --- Időszak rule --------------------------------------------------------------

_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


def _idoszak_parent(code, member_set):
    """Parent of a single-month Időszak member: its quarter
    ``YYYY-Nq`` when listed, else its year ``YYYY`` when listed,
    else None. Years, quarters, half-years and cumulative months are
    top-level and never reach this rule.
    """
    m = _MONTH_RE.match(str(code))
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12:
        return None
    quarter = f"{year}-N{(month - 1) // 3 + 1}"
    if quarter in member_set:
        return quarter
    if str(year) in member_set:
        return str(year)
    return None


# --- Age rule ------------------------------------------------------------------

def _parse_age_range(name):
    """Age range of a member name -> ``(low, high)`` (``high=None``
    means open-ended), or None when the name is not an age range.

    ``"0-14"`` -> (0, 14); ``"85-"`` -> (85, None); ``"0"`` ->
    (0, 0); ``"85 éves és annál idősebb"`` -> (85, None). En/em
    dashes are normalised to ``-``.
    """
    s = re.sub(r"[–—]", "-", str(name or "")).strip()
    m = _AGE_RANGE_RE.match(s)
    if not m:
        return None
    try:
        low = int(m.group(1))
    except (TypeError, ValueError):
        return None
    hi, rest = m.group(2), (m.group(3) or "").strip()
    if hi is not None:
        try:
            high = int(hi)
        except ValueError:
            return None
        if high < low:
            return None
        if rest and not re.search(r"éves|év", rest):
            return None
        return (low, high)
    # No upper bound in the text: a bare year ("0", "1") is a single
    # year; "85-" or "85 éves és annál idősebb" is open-ended. The
    # open-ended marker is sometimes the letter "x" ("50 - x").
    if rest == "":
        # "85-" (dash present) vs "85" (no dash): the regex cannot
        # tell them apart from groups alone, so re-check the raw text.
        if re.match(r"^\s*\d+\s*-\s*$", s):
            return (low, None)
        return (low, low)
    folded_rest = fold(rest)
    if any(fold(word) in folded_rest for word in _AGE_OPEN_WORDS):
        return (low, None)
    if folded_rest.strip() in ("x", "x eves"):
        return (low, None)
    if re.search(r"éves|év", folded_rest):
        return (low, low)
    return None


def _age_containers(code, name, ordered, before=None):
    """Members whose age range strictly contains this member's range.

    Only members at positions ``< before`` in DFS order are
    considered: a container that comes *after* the member in
    depth-first preorder cannot be its parent (in a flat "merged
    age groups" dimension the bands are siblings, not nested — the
    containing band is listed after the contained one). Returns
    ``[(code, span)]``; empty when the name is not an age range or
    no member contains it.
    """
    own = _parse_age_range(name)
    if own is None:
        return []
    low, high = own
    hi = float("inf") if high is None else high
    out = []
    for j, (other_code, other_name) in enumerate(ordered):
        if before is not None and j >= before:
            break
        if other_code == code:
            continue
        other = _parse_age_range(other_name)
        if other is None:
            continue
        o_low, o_high = other
        o_hi = float("inf") if o_high is None else o_high
        if o_low <= low and o_hi >= hi and (o_low, o_hi) != (low, hi):
            out.append((other_code, o_hi - o_low))
    return out


def _age_parent(code, name, ordered, member_set, index):
    """Parent of an age-group member: the member whose range strictly
    contains this range, precedes it in DFS order, and is minimal
    (smallest span). Returns None when the name is not an age range,
    when no preceding member contains it (a maximal band — the
    caller falls back to the TOTAL), or when several preceding
    members contain it with the same minimal span (ambiguous — the
    caller must NOT fall back to the TOTAL).
    """
    containers = _age_containers(code, name, ordered, before=index)
    if not containers:
        return None
    best_span = min(span for _c, span in containers)
    best = [c for c, span in containers if span == best_span]
    if len(best) != 1:
        return None
    return best[0]


# --- Geography rule --------------------------------------------------------------

# Geography code families, coarsest to finest. A region code's parent
# is the TOTAL; a sub-region's parent is the nearest preceding
# macro-region; a county's parent is the nearest preceding region of
# any family (DFS order makes "nearest preceding" correct). Note the
# same region code sits at different depths in different cube
# families: ``T501_11`` is depth 1 under ``T501_TOTAL`` where no
# ``T155_`` macro-region exists, but depth 2 under ``T155_1`` where
# one does — so ``T501_``/``T50_`` always look for a preceding
# ``T155_`` first and only fall back to the TOTAL.
_GEO_REGION_RE = re.compile(r"^(?:064_\d+|T155_\d+|T38_\d+|N616_\d+)$")
_GEO_SUBREGION_RE = re.compile(r"^(?:T50_\d+|T501_\d+)$")
# County codes: ``T03_xx`` and ``005_xx`` (``005_01`` Budapest is a
# county under a ``064_`` region where one precedes, and a direct
# child of the TOTAL where none does — so it takes the county path,
# not the region path).
_GEO_COUNTY_RE = re.compile(r"^(?:T03_\d+|005_\d+)$")
# Settlement-type codes: ``T75_CCx`` belongs to county ``T03_CC``
# (``T75_011`` Budapest Főváros -> ``T03_01``; ``T75_022`` ->
# ``T03_02``; the last digit is the settlement type).
_GEO_T75_RE = re.compile(r"^T75_(\d{2})\d$")


def _geo_parent(code, index, ordered, member_set, top_level_codes):
    """Parent of a non-``#`` geography code, or None.

    Region ``064_xx`` / ``T155_x`` / ``T38_x`` / ``N616_x`` -> TOTAL;
    sub-region ``T50_x`` / ``T501_xx`` -> the nearest preceding
    ``T155_x`` (else TOTAL); county ``T03_xx`` / ``005_xx`` -> the
    nearest preceding region (``064_`` / ``T501_`` / ``T155_`` /
    ``T50_``; a ``005_`` code with no preceding region is a direct
    child of the TOTAL); settlement type ``T75_CCx`` -> county
    ``T03_CC``; residence codes ``N047_`` -> TOTAL, ``N048_`` ->
    nearest preceding ``N047_``, ``N050_`` -> nearest preceding
    ``N048_``. Last resort (NUTS codes ``T531_HU1`` -> ``T531_HU``,
    ``T531_HU10`` -> ``T531_HU1``): the longest member code that is
    a proper prefix of this code. Anything else is unresolved
    (variant-specific code families fall back to the expansion walk).
    """
    total = _total_code(top_level_codes)
    if _GEO_REGION_RE.match(code):
        # 064_ regions sit under a T155_ macro-region when the
        # dimension has one (some cubes nest them there); the other
        # region families are top-level.
        if code.startswith("064_"):
            macro = _nearest_preceding(
                index, ordered, lambda c, _n: c.startswith("T155_"))
            return macro if macro is not None else total
        return total
    if _GEO_SUBREGION_RE.match(code):
        parent = _nearest_preceding(
            index, ordered,
            lambda c, _n: re.fullmatch(r"T155_\d+", c) is not None)
        return parent if parent is not None else total
    if _GEO_COUNTY_RE.match(code):
        parent = _nearest_preceding(
            index, ordered,
            lambda c, _n: _GEO_REGION_RE.match(c) is not None
            or _GEO_SUBREGION_RE.match(c) is not None)
        return parent if parent is not None else total
    m = _GEO_T75_RE.match(code)
    if m:
        county = f"T03_{m.group(1)}"
        if county in member_set:
            return county
        return None
    for prefix, parent_prefix in _GEO_PARENT_PREFIX.items():
        if code.startswith(prefix):
            if parent_prefix is None:
                return total
            parent = _nearest_preceding(
                index, ordered,
                lambda c, _n, pp=parent_prefix: c.startswith(pp))
            return parent
    if code.startswith("N047_"):
        return total
    # Longest proper prefix in the member set (NUTS hierarchy).
    for k in range(len(code) - 1, 0, -1):
        if code[:k] in member_set:
            return code[:k]
    return None


def _cross_family_parent(code, index, ordered, member_set, tops):
    """Parent rules for cross-family code shapes (2026-12-11 repair).

    Several dimensions mix code families where the parent lives in
    another family: SITC (K43_ aggregates over K39_ sections),
    Országok (G124_ countries under G123_ groups), Országcsoport
    (K90_ groups under TOTAL, countries hash-parented), vehicle
    makes (D52_ under D34_), shop types (K68_/K88_/K66_/K676_
    chain), districts (T46_...CC under county T03_CC).
    """
    total = _total_code(tops)
    # KN (CN) product tree (KA0100/KA0110/KA0120/KA0130 'Termék
    # (KN 1-8. poz. szerint)', live search view 2026-12-12: 20,128
    # options): K132_ sections are top-level beside the TOTAL;
    # K921_ chapters (2 digits) nest under the preceding section,
    # 4/6-digit headings under their digit prefix, and 8-digit CN8
    # codes — which carry a supplementary-unit suffix (PCE, KGM,
    # MTK, ...) — under their 6-digit parent. Without this rule
    # reconstruction failed and the expansion walk silently
    # returned only the 23 top-level sections.
    if re.fullmatch(r"K921_\d{2}", code):
        return _nearest_preceding(
            index, ordered,
            lambda c, _n: bool(re.fullmatch(r"K132_\d{2}", c)))
    m = re.fullmatch(r"K921_(\d{2})\d{2}", code)
    if m:
        parent = f"K921_{m.group(1)}"
        return parent if parent in member_set else None
    m = re.fullmatch(r"K921_(\d{4})\d{2}", code)
    if m:
        parent = f"K921_{m.group(1)}"
        return parent if parent in member_set else None
    m = re.fullmatch(r"K921_(\d{6})\d{2}[A-Z]{3}", code)
    if m:
        parent = f"K921_{m.group(1)}"
        return parent if parent in member_set else None
    m = re.fullmatch(r"K43_\d", code)
    if m:
        return total
    if re.fullmatch(r"K39_\d====", code):
        return _nearest_preceding(
            index, ordered, lambda c, _n: re.fullmatch(r"K43_\d", c))
    m = re.fullmatch(r"K39_(\d)\d===", code)
    if m:
        parent = f"K39_{m.group(1)}===="
        return parent if parent in member_set else None
    m = re.fullmatch(r"G124_(\d{3})\d{3}", code)
    if m:
        parent = f"G123_{m.group(1)}"
        return parent if parent in member_set else None
    if re.fullmatch(r"K90_\d{2}", code):
        return total
    m = re.fullmatch(r"D52_(\d{3})\d{3}", code)
    if m:
        parent = f"D34_{m.group(1)}"
        return parent if parent in member_set else None
    m = re.fullmatch(r"K68_(\d{2})\d{2}", code)
    if m:
        parent = f"K68_{m.group(1)}=="
        return parent if parent in member_set else None
    if re.fullmatch(r"K88_\d{4}", code):
        return _nearest_preceding(
            index, ordered, lambda c, _n: c.startswith("K68_"))
    if re.fullmatch(r"K66_\d{4}", code):
        return _nearest_preceding(
            index, ordered,
            lambda c, _n: c.startswith(("K88_", "K68_")))
    if re.fullmatch(r"K676_\d{8}", code):
        return _nearest_preceding(
            index, ordered, lambda c, _n: c.startswith("K66_"))
    m = re.fullmatch(r"T46_\d{4}(\d{2})", code)
    if m:
        parent = f"T03_{m.group(1)}"
        return parent if parent in member_set else None
    m = re.fullmatch(r"KK01_(\d)\d\d", code)
    if m:
        parent = f"KK01_{m.group(1)}=="
        return parent if parent in member_set else None
    if re.fullmatch(r"KK02_\d{3}=", code):
        return _nearest_preceding(
            index, ordered,
            lambda c, _n: c.startswith("KK01_") and "=" not in c)
    m = re.fullmatch(r"KK02_(\d{3})\d", code)
    if m:
        parent = f"KK02_{m.group(1)}="
        if parent in member_set:
            return parent
        return _nearest_preceding(
            index, ordered,
            lambda c, _n: bool(re.fullmatch(r"KK02_\d{3}=", c)))
    if re.fullmatch(r"KK03_\d{4}", code):
        return _nearest_preceding(
            index, ordered,
            lambda c, _n: c.startswith("KK02_") and "=" not in c)
    if re.fullmatch(r"H12_\d{2}", code):
        return _nearest_preceding(
            index, ordered,
            lambda c, _n: bool(re.fullmatch(r"064_\d{2}", c)))
    if code == "069_00":
        return total
    if re.fullmatch(r"KK04_\d{8}", code):
        return _nearest_preceding(
            index, ordered, lambda c, _n: c.startswith("KK03_"))
    m = re.fullmatch(r"(I7\d)_(\d{2})(\d)\d", code)
    if m:
        group = f"{m.group(1)}_{m.group(2)}{m.group(3)}="
        division = f"{m.group(1)}_{m.group(2)}=="
        if group not in member_set and division in member_set:
            return division
    return None


# ---------------------------------------------------------------- reconstruction

def reconstruct_tree(ordered_members, top_level_codes, dimension_name):
    """Rebuild a dimension's member tree from its search-view list.

    ``ordered_members`` is ``[(code, name)]`` in the search view's
    depth-first preorder; ``top_level_codes`` is the depth-0 set from
    the dimension's member page; ``dimension_name`` selects the
    family rules. Returns a list of ``{"member_code",
    "member_name", "parent_code", "depth"}`` dicts (``parent_code``
    empty and ``depth`` ``"0"`` for top-level members), in DFS order.

    Raises :class:`ReconstructionError` on any unresolved member or
    any verification failure — the caller must fall back to the
    expansion walk for the dimension, never use a partial or
    unverified tree.
    """
    try:
        if isinstance(ordered_members, (str, bytes, dict)):
            raise TypeError("ordered_members must be (code, name) pairs")
        ordered = [(str(c), str(n)) for c, n in ordered_members]
        if isinstance(top_level_codes, (str, bytes, dict)):
            raise TypeError("top_level_codes must be an iterable of codes")
        tops = {str(c) for c in top_level_codes}
    except (TypeError, ValueError) as exc:
        raise ReconstructionError(
            f"{dimension_name!r}: malformed input: {exc}") from exc
    # Időszak (v0.7.1): a flat year (ID421-like) lists its
    # half-years and cumulative months as top-level members on the
    # member page but NOT its quarters — the search view adds the 4
    # quarters as flat depth-0 members (ID421: 336 members on the
    # member page, zero quarters; the search view lists them after
    # the cumulative months). A top-level set taken from the member
    # page therefore lacks those quarters, and the reconstruction
    # parented them under the year, breaking the DFS order
    # ("rebuilt '2000-N1' vs listed '2000-F1'"). Augment the top
    # set with the quarters of a year ONLY when that year itself
    # shows flat evidence (its F1 or a cumulative month is
    # top-level). A nested year (DJ1B01, KA0100, ...) lists only the
    # year itself and nests its quarters, half-years and cumulative
    # months under it — augmenting those would flatten a real
    # hierarchy. A partial current year (DJ1B01's 2026) lists its
    # quarters and months as top-level already, so augmenting it is
    # a no-op. Single months (YYYY-MM) are never augmented — they
    # go through _idoszak_parent (quarter, else year). For
    # dimensions whose member page already lists the quarters
    # (e.g. LC314) this is a no-op.
    if _is_time_dimension(dimension_name):
        _flat_years = {c[:4] for c in tops
                       if re.match(r"^\d{4}-(?:F[12]|01\d{2})$", c)}
        _quarter_re = re.compile(r"^(\d{4})-N[1-4]$")
        tops |= {c for c, _n in ordered
                 if (m := _quarter_re.match(c))
                 and m.group(1) in _flat_years}
    if not ordered:
        raise ReconstructionError(
            f"{dimension_name!r}: empty search-view member list")
    codes = [c for c, _n in ordered]
    if len(set(codes)) != len(codes):
        dupes = sorted({c for c in codes if codes.count(c) > 1})
        raise ReconstructionError(
            f"{dimension_name!r}: duplicate codes in search view: "
            f"{dupes[:5]}")
    member_set = set(codes)
    missing_tops = sorted(tops - member_set)
    if missing_tops:
        raise ReconstructionError(
            f"{dimension_name!r}: top-level members missing from the "
            f"search view: {missing_tops[:5]}")
    if not tops:
        # Empty member page (v0.8.0): some dimensions render no
        # members at all on their member page — Mutatók on many
        # cubes (indicators hidden as mirrors) and some categorical
        # dimensions — while the search view lists the full tree.
        # Mutatók indicators are flat depth-0 members; for other
        # dimensions a leading TOTAL-like member is the single root
        # and the rulebook parents the rest under it. Anything else
        # stays unresolved (expansion fallback).
        if _fold_name(dimension_name) == "mutatok":
            tops = set(codes)
        elif ("TOTAL" in codes[0].upper()
                or _fold_name(ordered[0][1]).startswith(
                    ("mindosszesen", "osszesen"))):
            tops = {codes[0]}
        else:
            raise ReconstructionError(
                f"{dimension_name!r}: no top-level members given")

    is_ito = _is_ito_dimension(dimension_name, ordered)
    is_teaor = (_is_teaor_dimension(dimension_name)
                or _has_teaor_codes(ordered) or is_ito)
    is_time = _is_time_dimension(dimension_name)
    is_age = _is_age_dimension(dimension_name)
    is_geo = _is_geo_dimension(dimension_name)

    # Whether the dimension uses `=`-padding at all (gates the
    # tens guard: flat count/month dimensions have no `=`-codes).
    has_eq = any("=" in code for code, _name in ordered)

    # Classification levels for the TEÁOR rule, computed once.
    levels = {}
    if is_teaor:
        for code, name in ordered:
            levels[code] = _teaor_member_level(code, name)

    # Digit-run lengths and group size for the `=`-family rules,
    # computed once.
    run_lens = {code: _run_len(code) for code, _name in ordered}
    group_size = _eq_group_size(ordered)

    parents = {}
    for index, (code, name) in enumerate(ordered):
        if code in tops:
            parents[code] = None
            continue
        parent = None
        # The longest-match `=`-ancestor, if any — used by the flat
        # fallback (a `=`-family member with a missing intermediate
        # level must not be guessed flat, unless the ancestor is
        # the top itself).
        eq_ancestor = _eq_longest_match(code, member_set)
        if "#" in code:
            parent = _hash_parent(code, member_set)
        if parent is None:
            parent = _cross_family_parent(
                code, index, ordered, member_set, tops)
        if parent is None and is_teaor:
            # TEÁOR dimensions first: the digit-run level is the
            # TEÁOR number length, and the number-based parent
            # lookup is precise (a class "2735" belongs under group
            # "273", a group "011" under division "01"). The
            # generic `=`-level rule below would misfire here — it
            # assigns the nearest preceding member one run-length
            # up regardless of number, e.g. Y059_AMDA2735 "2735"
            # -> ABCA050= "050" (a different branch).
            if is_ito and " " in code:
                parent = _ito_product_parent(
                    code, name, index, ordered, member_set)
            if parent is None:
                parent = _teaor_parent(
                    code, name, index, ordered, member_set, tops,
                    levels, parents=parents)
        if parent is None:
            # `=`-family: DFS-order level rule first (it finds the
            # true parent where the longest match only finds a
            # grandparent, e.g. 0472_2151 -> 0472_212=), then the
            # longest match with the gap check (the candidate must
            # be exactly one group below the member). The level
            # rule is skipped for TEÁOR dimensions (see above);
            # the longest match is safe there because it requires
            # the parent code to be a prefix-with-`=` of the child.
            if not is_teaor:
                parent = _eq_level_parent(code, index, ordered,
                                          run_lens, group_size,
                                          member_set)
            # Digit-group families without `=` padding (D45_, K66_,
            # G42_, ...): same DFS-order level logic, but the parent
            # must prefix the member (no `=` padding to encode the
            # level). Gated to plain categorical dimensions only:
            # the ungated rule pre-empted the age rule (M441_13
            # under M441_1) and the geo rule, and nested flat
            # fixed-width categories. Age/time/geo dimensions keep
            # their own rules.
            if (parent is None and not is_teaor and not is_time
                    and not is_age and not is_geo
                    and "=" not in code):
                parent = _digit_group_parent(code, index, ordered,
                                             run_lens, group_size,
                                             member_set)
                if (parent is None
                        and _digit_group_has_child(
                            code, index, ordered, run_lens,
                            group_size)):
                    parent = _total_code(tops)
                if parent is None and len(tops) == 1:
                    # Childless first-level member of a whitelisted
                    # digit-group family (K66_02): no digit-group
                    # children to prove it a subtree root, no
                    # digit-group parent, no "=" ancestor, and a
                    # cross-family TOTAL the stem check cannot match.
                    # With a single top-level code it is first-level
                    # and its parent is the TOTAL. Other families
                    # do not reach this branch.
                    _prefix, _sig = _split_sig(code)
                    if _prefix[:-1] in _DIGIT_GROUP_FAMILIES:
                        parent = _total_code(tops)
            if parent is None and eq_ancestor is not None:
                cand = eq_ancestor
                c_len = run_lens.get(cand)
                m_len = run_lens.get(code)
                if (c_len is not None and m_len is not None
                        and m_len - c_len == group_size):
                    parent = cand
        if parent is None and "=" in code and not is_teaor:
            parent = _eq_first_level_parent(code, member_set, tops)
        if parent is None and is_time:
            parent = _idoszak_parent(code, member_set)
        if parent is None and is_age:
            if _parse_age_range(name) is not None:
                parent = _age_parent(code, name, ordered, member_set,
                                     index)
                if parent is None and not _age_containers(
                        code, name, ordered, before=index):
                    # Maximal band: no preceding member contains it.
                    parent = _total_code(tops)
                # Ambiguous containers: leave unresolved (raise below).
        if parent is None and is_geo:
            parent = _geo_parent(code, index, ordered, member_set, tops)
        if parent is None:
            # Flat categorical dimension: every member is a direct
            # child of a top-level code.
            parent = _flat_parent(code, index, ordered, tops,
                                  member_set, eq_ancestor, has_eq)
        if parent is None:
            raise ReconstructionError(
                f"{dimension_name!r}: no rule determines a parent for "
                f"member {code!r} ({name!r})")
        if parent not in member_set:
            raise ReconstructionError(
                f"{dimension_name!r}: parent {parent!r} of member "
                f"{code!r} is not in the member set")
        parents[code] = parent

    # Depths: parents always precede children in DFS order, so one
    # pass in order suffices; a parent at a later index is a bug.
    pos = {code: i for i, code in enumerate(codes)}
    depths = {}
    for index, (code, _name) in enumerate(ordered):
        parent = parents[code]
        if parent is None:
            depths[code] = 0
        else:
            if pos[parent] >= index:
                raise ReconstructionError(
                    f"{dimension_name!r}: parent {parent!r} of member "
                    f"{code!r} does not precede it in DFS order")
            depths[code] = depths[parent] + 1

    # Verification hardening (v0.7.1): the DFS-order check alone
    # cannot see a subtree flattened by exactly one level (the
    # flattened tree keeps the same preorder — LG3001 TEÁOR'25
    # passed verification with 204 classes at group depth). Two
    # level-consistency checks close that hole, both TEÁOR-only:
    # H1: a division parented to the TOTAL while a section /
    # section-total / sub-section precedes it in DFS order is a
    # flattened division (the division branch must have found that
    # section). "Ismeretlen" buckets are exempt — they are top-level
    # by rule, never divisions under a section. Sub-sections are
    # deliberately NOT covered: Y059/Y581 "képzett" dimensions list
    # sub-sections as top-level aggregates after sections (e.g.
    # Y581_EVBVIA==), and Y708_ geography codes classify as
    # sub-sections — H1 on them false-positives.
    # H3: a division/group/class whose parent is not the TOTAL must
    # sit exactly one classification step below its parent
    # (division under section/section-total/sub-section, group under
    # division, class under group); a skipped level means the parent
    # lookup missed the true parent. Sub-sections are not covered,
    # for the same reason as H1.
    if is_teaor:
        total = _total_code(tops)
        for index, (code, name) in enumerate(ordered):
            level = levels.get(code)
            parent = parents[code]
            if (level == "division" and total is not None
                    and parent == total
                    and _fold_name(name).strip() not in (
                        "ismeretlen", "nincs besorolva",
                        "nem besorolt", "unknown")
                    and any(levels.get(c) in (
                        "section", "section_total", "subsection")
                        for c, _n in ordered[:index])):
                raise ReconstructionError(
                    f"{dimension_name!r}: division {code!r} is parented "
                    f"to the TOTAL although a section precedes it "
                    f"(flattened subtree)")
            if (level in ("division", "group", "class")
                    and parent is not None and parent != total):
                want = {"division": ("section", "section_total",
                                     "subsection"),
                        "group": ("division",),
                        "class": ("group", "division")}[level]
                if levels.get(parent) not in want:
                    raise ReconstructionError(
                        f"{dimension_name!r}: {level} {code!r} has parent "
                        f"{parent!r} (level {levels.get(parent)!r}), "
                        f"expected one of {want}")

    # Verification: the DFS preorder rebuilt from the assigned
    # parents (children in input order) must equal the input order.
    # A node assigned to a parent in a different DFS block fails
    # here — the classic misassignment the rulebook must not ship.
    children = {code: [] for code in codes}
    roots = []
    for code, _name in ordered:
        parent = parents[code]
        if parent is None:
            roots.append(code)
        else:
            children[parent].append(code)
    rebuilt = []

    def _walk(node):
        rebuilt.append(node)
        for child in children[node]:
            _walk(child)

    for root in roots:
        _walk(root)
    if rebuilt != codes:
        first = next(
            (i for i, (a, b) in enumerate(zip(rebuilt, codes)) if a != b),
            min(len(rebuilt), len(codes)))
        raise ReconstructionError(
            f"{dimension_name!r}: rebuilt DFS order differs from the "
            f"search-view order at position {first} "
            f"(rebuilt {rebuilt[first] if first < len(rebuilt) else '—'!r} "
            f"vs listed {codes[first] if first < len(codes) else '—'!r})")

    # The depth-0 set must be exactly the top-level set.
    roots_set = {c for c in codes if depths[c] == 0}
    if roots_set != tops:
        raise ReconstructionError(
            f"{dimension_name!r}: depth-0 set {sorted(roots_set)[:5]} "
            f"!= top-level set {sorted(tops)[:5]}")

    return [
        {"member_code": code, "member_name": name,
         "parent_code": parents[code] or "",
         "depth": str(depths[code])}
        for code, name in ordered
    ]
