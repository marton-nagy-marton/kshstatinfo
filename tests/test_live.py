"""Live integration tests — run only with ``pytest -m live``.

Polite queries against the real site: the NT5C01 example from the
original port (exact values), the search-view enumeration of NT5C01
(282 rows, Terület 251), and the full-tree fingerprint
live-stability check (two search-view fetches of NT5C01/Terület
producing the same hash — verified 2026-12-10). The site is slow
and flaky (the full sweep runs against it), so these are deselected
by default and a failure here is a site problem until proven
otherwise — do not treat a live failure as a package regression
without checking the site first.
"""
import pytest

from kshstatinfo import get_data
from kshstatinfo.enumerate import fetch_search_view, parse_search_view
from kshstatinfo.fingerprint import compute_fingerprint
from kshstatinfo.inventory import (
    _new_session,
    parse_detail_page,
    update_member_inventory,
)
from kshstatinfo.scraper import BASE

pytestmark = pytest.mark.live


def test_nt5c01_live():
    df = get_data(
        "NT5C01",
        rows=[["2015", "2016"], ["N101_1", "N101_2"]],
        columns="[NTAC001]",
    )
    assert df.shape == (4, 3)
    assert list(df.iloc[:, 2]) == [4687436, 5128422, 4678478, 5101174]
    assert df.attrs["cube"] == "NT5C01"
    assert df.attrs["cells"] == 4


def test_nt5c01_search_view_live(tmp_data_dir):
    """Search-view enumeration of NT5C01 against a throwaway dir.

    Expects the swept inventory: 282 rows total, Terület 251
    (TOTAL + 9 regions + 22 counties + 219 districts). Dimensions
    the rulebook cannot reconstruct fall back to the expansion walk
    (recorded in the quirks) — the row count is what is asserted,
    not a zero-quirk run.
    """
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, sleep=1.0, workers=1,
        search_view=True)
    assert summary["status"] == "ok"
    assert summary["members"] == 282
    from kshstatinfo.inventory import query_member_inventory
    rows = query_member_inventory("NT5C01", data_dir=tmp_data_dir)
    terulet = rows[rows["dimension_name"] == "Terület"]
    assert len(terulet) == 251


def test_fingerprint_live_stability(tmp_path):
    """Two live search-view fetches of NT5C01/Terület -> same hash.

    Full-tree fingerprint live-stability check: fetches the Terület
    search view twice (in two fresh sessions) and asserts the
    computed hash is identical. Verified 2026-12-10. If the site is
    down or flaky when this runs, the test fails on the fetch, not
    on the hash — that leaves live stability unverified for that
    run, not disproved.
    """
    from kshstatinfo.scraper import _collect_form_data

    hashes = []
    for _ in range(2):
        session = _new_session(member=True)
        try:
            session.get(f"{BASE}/index.jsp", timeout=120)
            resp = session.get(f"{BASE}/QueryServlet?ha=NT5C01",
                               timeout=120)
            detail_url = resp.url
            dims = parse_detail_page(resp.content, detail_url)
            name, btn_name, form, action = next(
                d for d in dims if d[0] == "Terület")
            data = _collect_form_data(form)
            btn = form.find("input", {"name": btn_name})
            data[btn_name] = btn.get("value", "") if btn is not None else ""
            resp_m = session.post(action, data=data,
                                  headers={"Referer": detail_url},
                                  timeout=120)
            ordered = fetch_search_view(session, resp_m.content,
                                        resp_m.url, timeout=120)
            assert len(ordered) == 251
            hashes.append(compute_fingerprint(
                ["Terület"],
                [("Terület", c, n) for c, n in ordered]))
        finally:
            session.close()
    assert hashes[0] == hashes[1]

