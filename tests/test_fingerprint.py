"""Fingerprinting + skip_unchanged (v0.7.0: full-tree fingerprint).

Fingerprint tests use the captured NT5C01 detail page and member
pages (no live requests). The skip tests run update_member_inventory
against a mocked session, twice: once to populate the manifest
fingerprint, once with skip_unchanged=True.

Since 0.7.0 the fingerprint hashes the FULL member tree (every
member at every depth, from the Keres search view), not just the
top level. The mocked sessions therefore serve a search view per
dimension alongside the member page: the search view lists the
dimension's full tree (for Nem: TOTAL + the two children from the
captured expanded page; for the flat canned dimensions: the same
members as the member page). A stored fingerprint only matches the
search-view hash when the enumeration that stored it captured the
full tree (``expand=True`` or ``search_view=True``); after a
top-level-only run the check re-enumerates (see
``test_skip_unchanged_top_level_only_reenumerates``).
"""
import json

import pandas as pd
import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo.enumerate import parse_search_view
from kshstatinfo.errors import ScrapingError
from kshstatinfo.fingerprint import (
    compute_fingerprint,
    fingerprint_from_rows,
)
from kshstatinfo.inventory import (
    _fingerprint_skip_check,
    _load_manifest,
    inventory_status,
    load_member_inventory,
    parse_detail_page,
    parse_member_page,
    update_member_inventory,
)

BASE = "https://statinfo.ksh.hu/Statinfo"
DETAIL_URL = f"{BASE}/haDetails.jsp?query=kshquery&lang=hu"


def _search_view_html(members):
    """A Keres search-view page listing ``members`` in DFS order.

    ``members`` is ``[(code, name)]``; the page carries a single
    ``<select name="searchselect">`` with one bracketed option per
    member — the shape :func:`parse_search_view` reads.
    """
    options = "".join(
        f'<option value="[{code}]">{name}</option>'
        for code, name in members)
    return (f"<html><body><form><select name=\"searchselect\">"
            f"{options}</select></form></body></html>").encode("utf-8")


def _search_view_members(dim):
    """Full-tree members the mocked search view serves for ``dim``.

    Nem is hierarchical: the search view lists TOTAL plus the two
    children from the captured expanded page. The other canned
    dimensions are flat: the search view lists the member page's
    members.
    """
    if dim == "Nem":
        members, _ = parse_member_page(
            fixture_bytes("nem_expanded_page.html"))
    else:
        members, _ = parse_member_page(fixture_bytes("member_select.html"))
    return [(c, n) for c, n, _t, _k in members]


class QueueSession(FakeSession):
    """FakeSession with one-shot routes consumed in order (see
    test_expand.py). Routes are (method, url_substring, response,
    once, data_key): ``data_key="search"`` matches only POSTs whose
    data carries a ``search`` key (the Keres search-view POST);
    ``data_key="!search"`` matches only POSTs without it (the member
    POST); ``data_key=None`` matches any data. A route with
    once=True is removed after its first match.
    """

    def __init__(self, routes):
        super().__init__([])
        self.queue = list(routes)

    def request(self, method, url, timeout=None, **kw):
        return self._match(method.lower(), url, kw.get("data"))

    def _match(self, method, url, data=None):
        self.calls.append((method, url))
        for i, route in enumerate(self.queue):
            m, sub, resp, once = route[:4]
            data_key = route[4] if len(route) > 4 else None
            if m == method and sub in url:
                if data_key == "search" and "search" not in (data or {}):
                    continue
                if data_key == "!search" and "search" in (data or {}):
                    continue
                if once:
                    self.queue.pop(i)
                return resp
        raise AssertionError(f"QueueSession: no route for {method} {url}")


def _routes(expand=False, member_rounds=1):
    """Mocked NT5C01 enumeration routes (cf. test_expand._nt5_routes).

    Detail-page dimension order: Mutatók, Időszak, Nem, Korcsoport,
    Terület. The member POST serves the generic member page for every
    dimension except Nem (captured page); with expand=True the Nem
    expand POST serves the captured expanded page. Each member POST
    is followed by a search-view POST route for the same dimension
    (the Keres POST, distinguished by the ``search`` data key) that
    serves the dimension's full tree — the skip check consumes both,
    a plain enumeration consumes only the member POSTs.
    ``member_rounds`` repeats the member-POST block (a skip check
    that finds a changed fingerprint consumes one round, the
    enumeration that follows consumes another).
    """
    routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp"), False),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                      DETAIL_URL), False),
    ]
    member = FakeResponse(fixture_bytes("member_select.html"), 200,
                          f"{BASE}/haDetails.jsp")
    nem = FakeResponse(fixture_bytes("nem_member_page.html"), 200,
                       f"{BASE}/haDetails.jsp")
    nem_exp = FakeResponse(fixture_bytes("nem_expanded_page.html"), 200,
                           f"{BASE}/haDetails.jsp")

    def _sv(dim):
        return FakeResponse(
            _search_view_html(_search_view_members(dim)), 200,
            f"{BASE}/haDetails.jsp")

    for _ in range(member_rounds):
        routes.append(("post", "haDetails.jsp", member, True, "!search"))
        routes.append(("post", "haDetails.jsp", _sv("Mutatók"), True,
                       "search"))
        routes.append(("post", "haDetails.jsp", member, True, "!search"))
        routes.append(("post", "haDetails.jsp", _sv("Időszak"), True,
                       "search"))
        routes.append(("post", "haDetails.jsp", nem, True, "!search"))
        routes.append(("post", "haDetails.jsp", _sv("Nem"), True, "search"))
        if expand:
            routes.append(("post", "haDetails.jsp", nem_exp, True,
                           "!search"))
        routes.append(("post", "haDetails.jsp", member, True, "!search"))
        routes.append(("post", "haDetails.jsp", _sv("Korcsoport"), True,
                       "search"))
        routes.append(("post", "haDetails.jsp", member, True, "!search"))
        routes.append(("post", "haDetails.jsp", _sv("Terület"), True,
                       "search"))
    return routes


def _dims():
    return parse_detail_page(
        fixture_bytes("step1a_queryservlet.html"), DETAIL_URL)


def _mocked_triples():
    """(dimension, code, name) triples the mocked search views serve.

    The skip check hashes the full tree from the search views, so
    these are the search-view triples (Nem: TOTAL + two children),
    not the top-level member-page triples.
    """
    dims = [d[0] for d in _dims()]
    triples = []
    for dim in dims:
        triples.extend((dim, c, n) for c, n in _search_view_members(dim))
    return dims, triples


def _write_manifest(tmp_path, code, fingerprint, status="ok"):
    manifest = {"cubes": {code: {
        "checked_at": "2026-12-10T10:00:00+00:00", "status": status,
        "members": 9, "dims": 5, "seconds": 1.0,
        "fingerprint": fingerprint, "skipped_unchanged": False}},
        "themes": {}}
    (tmp_path / "inventory_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    return manifest


# --- compute_fingerprint: pure hash -------------------------------------------

def test_fingerprint_format_and_determinism():
    fp = compute_fingerprint(["Nem", "Időszak"],
                             [("Nem", "N101_1", "Férfi")])
    assert fp.startswith("sha256:")
    assert len(fp) == len("sha256:") + 64
    assert compute_fingerprint(["Nem", "Időszak"],
                               [("Nem", "N101_1", "Férfi")]) == fp


def test_fingerprint_changes_on_member_add_remove_rename():
    base = [("Nem", "N101_1", "Férfi"), ("Nem", "N101_2", "Nő")]
    dims = ["Nem"]
    fp = compute_fingerprint(dims, base)
    assert compute_fingerprint(
        dims, base + [("Nem", "N101_3", "Ismeretlen")]) != fp
    assert compute_fingerprint(dims, base[:1]) != fp
    assert compute_fingerprint(
        dims, [("Nem", "N101_1", "Férfi (átnevezve)"),
               ("Nem", "N101_2", "Nő")]) != fp


def test_fingerprint_changes_on_dimension_change():
    triples = [("Nem", "N101_1", "Férfi")]
    fp = compute_fingerprint(["Nem"], triples)
    assert compute_fingerprint(["Nem", "Terület"], triples) != fp
    assert compute_fingerprint([], triples) != fp


def test_fingerprint_ignores_order_and_duplicates():
    triples = [("Nem", "N101_1", "Férfi"), ("Nem", "N101_2", "Nő"),
               ("Időszak", "2015", "2015. év")]
    a = compute_fingerprint(["Nem", "Időszak"], triples)
    b = compute_fingerprint(["Időszak", "Nem"], list(reversed(triples)))
    assert a == b
    c = compute_fingerprint(["Nem", "Időszak"], triples + triples)
    assert c == a  # duplicate triples do not change the hash


def test_fingerprint_from_pages_sensitive_to_page_content():
    # The captured Nem page (TOTAL only) vs the expanded page (TOTAL +
    # two children) hash differently: the hash sees member content.
    dims = ["Nem"]
    top, _ = parse_member_page(fixture_bytes("nem_member_page.html"))
    exp, _ = parse_member_page(fixture_bytes("nem_expanded_page.html"))
    fp_top = compute_fingerprint(
        dims, [("Nem", c, n) for c, n, _t, _k in top])
    fp_exp = compute_fingerprint(
        dims, [("Nem", c, n) for c, n, _t, _k in exp])
    assert fp_top != fp_exp


def test_fingerprint_from_rows_hashes_full_tree():
    # 0.7.0: every row contributes, at every depth — the old
    # top-level-only semantics are gone.
    rows = [
        {"cube_code": "X", "dimension_name": "Nem", "dimension_code": "",
         "member_code": "N101_TOTAL", "member_name": "Mindösszesen Nem",
         "parent_code": "", "depth": "0"},
        {"cube_code": "X", "dimension_name": "Nem", "dimension_code": "",
         "member_code": "N101_1", "member_name": "Férfi",
         "parent_code": "N101_TOTAL", "depth": "1"},
    ]
    fp = fingerprint_from_rows(rows)
    assert fp == compute_fingerprint(
        ["Nem"], [("Nem", "N101_TOTAL", "Mindösszesen Nem"),
                  ("Nem", "N101_1", "Férfi")])
    # The same rows as a DataFrame hash identically.
    assert fingerprint_from_rows(pd.DataFrame(rows)) == fp
    # An explicit dimension list covers a dimension with no rows.
    assert fingerprint_from_rows(rows, ["Nem", "Terület"]) != fp


def test_fingerprint_changes_on_deep_only_change():
    # A new district under an existing county (top level untouched)
    # changes the hash — the case the v0.6.0 top-level-only hash
    # missed entirely.
    base = [
        {"cube_code": "X", "dimension_name": "Terület",
         "dimension_code": "", "member_code": "TERU_T150B_TOTAL",
         "member_name": "Mindösszesen", "parent_code": "", "depth": "0"},
        {"cube_code": "X", "dimension_name": "Terület",
         "dimension_code": "", "member_code": "064_01",
         "member_name": "Közép-Magyarország",
         "parent_code": "TERU_T150B_TOTAL", "depth": "1"},
        {"cube_code": "X", "dimension_name": "Terület",
         "dimension_code": "", "member_code": "T03_01",
         "member_name": "Budapest", "parent_code": "064_01",
         "depth": "2"},
    ]
    fp = fingerprint_from_rows(base)
    deeper = base + [
        {"cube_code": "X", "dimension_name": "Terület",
         "dimension_code": "", "member_code": "T150_001#T03_01",
         "member_name": "I. kerület", "parent_code": "T03_01",
         "depth": "3"},
    ]
    assert fingerprint_from_rows(deeper) != fp
    # And a new TEÁOR class under an existing group likewise.
    teaor = [
        {"cube_code": "X", "dimension_name": "TEÁOR08",
         "dimension_code": "", "member_code": "0581_TOTAL",
         "member_name": "Mindösszesen", "parent_code": "", "depth": "0"},
        {"cube_code": "X", "dimension_name": "TEÁOR08",
         "dimension_code": "", "member_code": "0581_01==",
         "member_name": "01== Növénytermesztés",
         "parent_code": "0581_TOTAL", "depth": "1"},
        {"cube_code": "X", "dimension_name": "TEÁOR08",
         "dimension_code": "", "member_code": "0581_011=",
         "member_name": "011= Nem évelő növény termesztése",
         "parent_code": "0581_01==", "depth": "2"},
    ]
    fp_teaor = fingerprint_from_rows(teaor)
    assert fingerprint_from_rows(teaor + [
        {"cube_code": "X", "dimension_name": "TEÁOR08",
         "dimension_code": "", "member_code": "0581_0111",
         "member_name": "0111 Gabonaféle termesztése",
         "parent_code": "0581_011=", "depth": "3"},
    ]) != fp_teaor
    # But a pure parent move (same code+name, different parent)
    # does NOT change the hash: it hashes the member set, not edges.
    moved = [dict(r, parent_code="0581_TOTAL")
             if r["member_code"] == "0581_011=" else r for r in teaor]
    assert fingerprint_from_rows(moved) == fp_teaor


def test_old_top_level_fingerprint_never_matches():
    # A v0.6.0 top-level-only hash (FINGERPRINT_VERSION=1 payload)
    # can never equal a v0.7.0 full-tree hash of the same members:
    # the version is embedded in the payload, so the upgrade cannot
    # wrongly skip a cube — it re-enumerates once.
    import hashlib
    import json as _json

    triples = [("Nem", "N101_TOTAL", "Mindösszesen Nem"),
               ("Nem", "N101_1", "Férfi")]
    old = "sha256:" + hashlib.sha256(_json.dumps(
        {"version": 1, "dimensions": ["Nem"],
         "members": [list(t) for t in sorted(set(triples))]},
        ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    assert old != compute_fingerprint(["Nem"], triples)


# --- _fingerprint_skip_check: direct helper tests ------------------------------

def test_skip_check_matches(tmp_data_dir):
    dims, triples = _mocked_triples()
    fp = compute_fingerprint(dims, triples)
    _write_manifest(tmp_data_dir, "NT5C01", fp)
    session = QueueSession(_routes())
    do_skip, info = _fingerprint_skip_check(
        "NT5C01", tmp_data_dir, session, DETAIL_URL, _dims(),
        timeout=120, retries=0, sleep=0)
    assert do_skip is True
    assert info["fingerprint"] == fp
    # Stored NT5C01 rows in the fixture members.csv are carried over.
    assert info["members"] == len(
        load_member_inventory(tmp_data_dir).query("cube_code == 'NT5C01'"))
    assert info["dims"] == dims
    # Only the check's requests were made: 5 member POSTs + 5
    # search-view POSTs (2 per dimension), no re-fetch.
    posts = [c for c in session.calls if c[0] == "post"]
    assert len(posts) == 10


def test_skip_check_no_manifest_entry(tmp_data_dir):
    session = QueueSession(_routes())
    do_skip, info = _fingerprint_skip_check(
        "NT5C01", tmp_data_dir, session, DETAIL_URL, _dims(),
        timeout=120, retries=0, sleep=0)
    assert do_skip is False
    assert "no stored fingerprint" in info["note"]
    assert session.calls == []  # decided before any fetch


def test_skip_check_failed_status(tmp_data_dir):
    dims, triples = _mocked_triples()
    _write_manifest(tmp_data_dir, "NT5C01",
                    compute_fingerprint(dims, triples), status="failed")
    session = QueueSession(_routes())
    do_skip, info = _fingerprint_skip_check(
        "NT5C01", tmp_data_dir, session, DETAIL_URL, _dims(),
        timeout=120, retries=0, sleep=0)
    assert do_skip is False
    assert "not 'ok'" in info["note"]
    assert session.calls == []


def test_skip_check_fingerprint_changed(tmp_data_dir):
    dims, triples = _mocked_triples()
    _write_manifest(tmp_data_dir, "NT5C01", "sha256:" + "0" * 64)
    session = QueueSession(_routes())
    do_skip, info = _fingerprint_skip_check(
        "NT5C01", tmp_data_dir, session, DETAIL_URL, _dims(),
        timeout=120, retries=0, sleep=0)
    assert do_skip is False
    assert "fingerprint changed" in info["note"]
    assert info["fingerprint"] == compute_fingerprint(dims, triples)


def test_skip_check_fetch_failure_means_enumerate(tmp_data_dir):
    dims, triples = _mocked_triples()
    _write_manifest(tmp_data_dir, "NT5C01",
                    compute_fingerprint(dims, triples))
    routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp"), False),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                      DETAIL_URL), False),
        ("post", "haDetails.jsp",
         FakeResponse(b"error", 500, f"{BASE}/haDetails.jsp"), True),
    ]
    session = QueueSession(routes)
    do_skip, info = _fingerprint_skip_check(
        "NT5C01", tmp_data_dir, session, DETAIL_URL, _dims(),
        timeout=120, retries=0, sleep=0)
    assert do_skip is False
    assert "skip check failed" in info["note"]


# --- update_member_inventory end-to-end ----------------------------------------

def _first_run(tmp_data_dir, **kw):
    expand = kw.get("expand", False)
    return update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir,
        session=QueueSession(_routes(expand)),
        sleep=0, workers=1, **kw)


def test_skip_unchanged_second_run(tmp_data_dir):
    # The first run must capture the full tree (expand=True) for the
    # skip to work: the stored fingerprint is the full-tree hash,
    # and the check compares it against the search-view full-tree
    # hash.
    first = _first_run(tmp_data_dir, expand=True)
    assert first["status"] == "ok"
    assert first["fingerprint"]
    assert first["fingerprint"].startswith("sha256:")
    before = (tmp_data_dir / "members.csv").read_bytes()
    # Second run: the check's 5 member POSTs + 5 search-view POSTs
    # are the only requests.
    second = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir,
        session=QueueSession(_routes()), sleep=0, workers=1,
        skip_unchanged=True)
    assert second["status"] == "skipped_unchanged"
    assert second["skipped_unchanged"] is True
    assert second["members"] == first["members"]
    assert second["fingerprint"] == first["fingerprint"]
    assert second["expands"] == 0
    # The rows were not re-written.
    assert (tmp_data_dir / "members.csv").read_bytes() == before
    entry = _load_manifest(
        tmp_data_dir / "inventory_manifest.json")["cubes"]["NT5C01"]
    assert entry["skipped_unchanged"] is True
    assert entry["status"] == "ok"
    assert entry["fingerprint"] == first["fingerprint"]
    assert inventory_status(tmp_data_dir)["skipped_unchanged"] == ["NT5C01"]


def test_skip_unchanged_top_level_only_reenumerates(tmp_data_dir):
    # After a top-level-only run (expand=False) the stored
    # fingerprint covers only the top level, while the check hashes
    # the search-view full tree (Nem's children included) — they
    # cannot match, so the cube is re-enumerated rather than
    # wrongly skipped. (For a cube with only flat dimensions the
    # two hashes coincide and the skip works.)
    first = _first_run(tmp_data_dir, expand=False)
    assert first["status"] == "ok"
    second = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir,
        session=QueueSession(_routes(member_rounds=2)), sleep=0,
        workers=1, skip_unchanged=True)
    assert second["status"] == "ok"
    assert second.get("skipped_unchanged") is not True
    assert second["members"] == first["members"]


def test_skip_unchanged_mismatch_enumerates(tmp_data_dir):
    first = _first_run(tmp_data_dir, expand=False)
    manifest_path = tmp_data_dir / "inventory_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["cubes"]["NT5C01"]["fingerprint"] = "sha256:" + "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    # The check consumes one round of member POSTs, the enumeration
    # that follows consumes a second round.
    second = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir,
        session=QueueSession(_routes(member_rounds=2)), sleep=0,
        workers=1, skip_unchanged=True)
    assert second["status"] == "ok"
    assert second["fingerprint"] == first["fingerprint"]
    entry = _load_manifest(manifest_path)["cubes"]["NT5C01"]
    assert entry["skipped_unchanged"] is False
    assert inventory_status(tmp_data_dir)["skipped_unchanged"] == []


def test_skip_unchanged_no_manifest_enumerates(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir,
        session=QueueSession(_routes()), sleep=0, workers=1,
        skip_unchanged=True)
    assert summary["status"] == "ok"
    assert summary.get("skipped_unchanged") is not True
    assert summary["fingerprint"].startswith("sha256:")


def test_skip_unchanged_with_expand_skips_expansion(tmp_data_dir):
    first = _first_run(tmp_data_dir, expand=True)
    assert first["status"] == "ok"
    assert first["expanded_members"] == 2
    # The second run serves NO expand routes: if it tried to expand,
    # the QueueSession would raise. The check's member POSTs suffice.
    second = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir,
        session=QueueSession(_routes()), sleep=0, workers=1,
        expand=True, skip_unchanged=True)
    assert second["status"] == "skipped_unchanged"
    assert second["members"] == first["members"]
    assert second["expand"] is True


def test_skip_unchanged_parallel_path(tmp_data_dir):
    # Dimension-agnostic routes (cf. test_parallel._member_routes):
    # every member POST serves the same two canned members, and
    # every search-view POST (distinguished by the ``search`` data
    # key) serves the same two members as a search view — so the
    # parallel enumeration and the skip check (which posts in
    # dimension order from one session) see the same triples. A
    # QueueSession with one-shot routes would NOT work here: each
    # parallel worker gets a fresh session, so route order cannot
    # map pages to dimensions.
    sv_members, _ = parse_member_page(fixture_bytes("member_select.html"))
    sv_members = [(c, n) for c, n, _t, _k in sv_members]

    class SearchAwareSession(FakeSession):
        def request(self, method, url, timeout=None, **kw):
            data = kw.get("data") or {}
            if method.lower() == "post" and "search" in data:
                self.calls.append((method.lower(), url))
                return FakeResponse(
                    _search_view_html(sv_members), 200,
                    f"{BASE}/haDetails.jsp")
            return super().request(method, url, timeout=timeout, **kw)

    def factory():
        routes = [
            ("get", "index.jsp",
             FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
            ("get", "QueryServlet?ha=NT5C01",
             FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                          DETAIL_URL)),
            ("post", "haDetails.jsp",
             FakeResponse(fixture_bytes("member_select.html"), 200,
                          f"{BASE}/haDetails.jsp")),
        ]
        return SearchAwareSession(routes)
    first = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session_factory=factory,
        sleep=0, workers=2, expand=False)
    assert first["status"] == "ok"
    assert first["members"] == 10  # 5 dimensions x 2 canned members
    assert first["fingerprint"]
    second = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session_factory=factory,
        sleep=0, workers=2, expand=False, skip_unchanged=True)
    assert second["status"] == "skipped_unchanged"
    assert second["fingerprint"] == first["fingerprint"]


def test_fingerprint_preserved_across_failed_run(tmp_data_dir):
    first = _first_run(tmp_data_dir, expand=False)
    fp = first["fingerprint"]
    error_routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp"), False),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(b"error", 200, f"{BASE}/error.jsp"), False),
    ]
    with pytest.raises(ScrapingError):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir,
            session=QueueSession(error_routes), sleep=0, workers=1)
    entry = _load_manifest(
        tmp_data_dir / "inventory_manifest.json")["cubes"]["NT5C01"]
    assert entry["status"] == "failed"
    assert entry["fingerprint"] == fp  # not wiped by the failed run
    assert entry["skipped_unchanged"] is False


def test_skip_unchanged_must_be_bool(tmp_data_dir):
    with pytest.raises(ValueError, match="skip_unchanged must be True or False"):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir,
            session=QueueSession(_routes()), sleep=0, workers=1,
            skip_unchanged="yes")


def test_inventory_status_skipped_unchanged_empty(tmp_data_dir):
    status = inventory_status(tmp_data_dir)
    assert status["skipped_unchanged"] == []
    assert "skipped_unchanged" in status


def test_fingerprint_input_validation():
    import pytest as _pytest
    from kshstatinfo import compute_fingerprint, fingerprint_from_rows
    from kshstatinfo.errors import ValidationError as _VE
    with _pytest.raises(_VE):
        compute_fingerprint("Terület", [("Terület", "X", "Y")])
    with _pytest.raises(_VE):
        fingerprint_from_rows([{}])
    with _pytest.raises(_VE):
        fingerprint_from_rows([{"dimension_name": "Nem"}])
