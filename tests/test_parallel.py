"""Parallel inventory updates (v0.3.0): the ``workers`` parameter.

Tests use captured pages / fake sessions — no live requests.
"""
import inspect
import shutil

import pandas as pd
import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes, fixture_path
from kshstatinfo.errors import ScrapingError
from kshstatinfo.inventory import (
    load_cube_inventory,
    load_member_inventory,
    parse_cubes,
    update_cube_inventory,
    update_member_inventory,
)

BASE = "https://statinfo.ksh.hu/Statinfo"


# --- the parameter itself ---------------------------------------------------

@pytest.mark.parametrize(
    "fn", [update_cube_inventory, update_member_inventory])
def test_workers_default_is_32(fn):
    assert inspect.signature(fn).parameters["workers"].default == 32


@pytest.mark.parametrize("bad", [0, -1, 1.5, "4", True, None])
def test_workers_invalid_rejected(tmp_data_dir, bad):
    with pytest.raises(ValueError, match="workers"):
        update_cube_inventory(data_dir=tmp_data_dir, themes=["CABA"],
                              workers=bad)
    with pytest.raises(ValueError, match="workers"):
        update_member_inventory("NT5C01", data_dir=tmp_data_dir, workers=bad)


def test_session_with_workers_gt_1_rejected(tmp_data_dir):
    sess = FakeSession([])
    with pytest.raises(ValueError, match="session"):
        update_cube_inventory(data_dir=tmp_data_dir, themes=["CABA"],
                              session=sess, workers=4)
    with pytest.raises(ValueError, match="session"):
        update_member_inventory("NT5C01", data_dir=tmp_data_dir,
                                session=sess, workers=4)


# --- update_cube_inventory, workers=4 ---------------------------------------

def _cube_routes():
    return [
        ("post", "ThemeRequestServlet",
         FakeResponse(b"", 200, f"{BASE}/index.jsp")),
        ("get", "index.jsp",
         FakeResponse(fixture_bytes("theme_AAAB_index.html"), 200,
                      f"{BASE}/index.jsp")),
    ]


def test_update_cube_inventory_workers4_mocked(tmp_data_dir):
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"],
        session_factory=lambda: FakeSession(_cube_routes()), workers=4,
    )
    assert summary["themes_done"] == 1
    assert summary["workers"] == 4
    expected = set(parse_cubes(fixture_bytes("theme_AAAB_index.html")))
    assert len(expected) == 16
    df = load_cube_inventory(tmp_data_dir)
    assert set(df[df["theme_code"] == "AAAB"]["cube_code"]) == expected


# --- update_member_inventory, workers=1 vs workers=4 ------------------------

def _member_routes():
    return [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                      f"{BASE}/haDetails.jsp?query=kshquery&lang=hu")),
        ("post", "haDetails.jsp",
         FakeResponse(fixture_bytes("member_select.html"), 200,
                      f"{BASE}/haDetails.jsp")),
    ]


def _sorted_members(df):
    return df.sort_values(by=list(df.columns)).reset_index(drop=True)


def test_update_member_inventory_workers1_and_4_identical(tmp_path):
    """Same mocked pages, same final inventory, sequential vs parallel."""
    runs = []
    for workers, kwargs in (
        (1, {"session": FakeSession(_member_routes())}),
        (4, {"session_factory": lambda: FakeSession(_member_routes())}),
    ):
        d = tmp_path / f"w{workers}"
        d.mkdir()
        shutil.copy(fixture_path("cubes.csv"), d / "cubes.csv")
        shutil.copy(fixture_path("members.csv"), d / "members.csv")
        summary = update_member_inventory(
            "NT5C01", data_dir=d, sleep=0, workers=workers, **kwargs)
        runs.append((summary, d))
    (s1, d1), (s4, d4) = runs
    assert s1["workers"] == 1
    assert s4["workers"] == 4
    for key in ("status", "cube", "dims", "members"):
        assert s1[key] == s4[key], key
    assert s1["members"] == 10  # 5 dimensions x 2 canned members
    df1 = _sorted_members(load_member_inventory(d1))
    df4 = _sorted_members(load_member_inventory(d4))
    pd.testing.assert_frame_equal(df1, df4)


# --- update_member_inventory, expand=True, workers=4 ------------------------

class RoutingSession(FakeSession):
    """Fake session routing member POSTs by the posted button/control.

    The member POST carries the dimension's select button name; an
    expand POST carries a ``<control>.x`` key. Nem's button is
    ``wcff01ca34c`` (see the step1a fixture): its member page is the
    captured Nem page and its expand POST gets the captured expanded
    page. Every other dimension gets the generic member page.
    """

    def __init__(self):
        super().__init__([])

    def get(self, url, timeout=None, **kw):
        self.calls.append(("get", url))
        if "index.jsp" in url:
            return FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")
        if "QueryServlet" in url:
            return FakeResponse(
                fixture_bytes("step1a_queryservlet.html"), 200,
                f"{BASE}/haDetails.jsp?query=kshquery&lang=hu")
        raise AssertionError(f"RoutingSession: no route for get {url}")

    def post(self, url, timeout=None, **kw):
        self.calls.append(("post", url))
        data = kw.get("data") or {}
        if any(k.endswith(".expand.x") for k in data):
            return FakeResponse(fixture_bytes("nem_expanded_page.html"),
                                200, f"{BASE}/haDetails.jsp")
        if "wcff01ca34c" in data:
            return FakeResponse(fixture_bytes("nem_member_page.html"),
                                200, f"{BASE}/haDetails.jsp")
        return FakeResponse(fixture_bytes("member_select.html"), 200,
                            f"{BASE}/haDetails.jsp")

    def request(self, method, url, timeout=None, **kw):
        if method.lower() == "get":
            return self.get(url, timeout=timeout, **kw)
        return self.post(url, timeout=timeout, **kw)


def test_update_member_inventory_expand_workers4_mocked(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session_factory=RoutingSession,
        sleep=0, expand=True, workers=4,
    )
    assert summary["status"] == "ok"
    assert summary["expand"] is True
    assert summary["workers"] == 4
    assert summary["expansions_by_dimension"]["Nem"] == 1
    assert summary["expanded_members"] == 2
    assert summary["max_depth_reached"] == 1
    # 4 dims x 2 generic members + Nem (1 top + 2 children).
    assert summary["members"] == 11
    df = load_member_inventory(tmp_data_dir)
    nt5 = df[df["cube_code"] == "NT5C01"]
    nem = nt5[nt5["dimension_name"] == "Nem"]
    assert set(nem["member_code"]) == {"N101_TOTAL", "N101_1", "N101_2"}
    kids = nem[nem["member_code"].isin(["N101_1", "N101_2"])]
    assert set(kids["parent_code"]) == {"N101_TOTAL"}
    assert set(kids["depth"]) == {"1"}
    assert set(nem[nem["member_code"] == "N101_TOTAL"]["depth"]) == {"0"}


# --- detail-page classification: every error page is a failure -------------
# A redirect to error.jsp is NOT a special status, and neither is the
# "nincs engedélyezve" text: both are failed (retryable) requests.
# There is no separate denied status and no denied.csv.

DB_ERROR_HTML = (
    "<html><head><title>KSH Statinfo v42 | Témakör választó</title></head>"
    "<body>Adatbázis hiba történt az adatok lekérdezése során.</body>"
    "</html>"
).encode()

DENIED_HTML = (
    "<html><body>Az adatkör nincs engedélyezve!</body></html>"
).encode()


def _detail_routes(detail_body, detail_url):
    return [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(detail_body, 200, detail_url)),
    ]


def test_detail_database_error_raises_not_denied_sequential(tmp_data_dir):
    routes = _detail_routes(DB_ERROR_HTML, f"{BASE}/error.jsp")
    with pytest.raises(ScrapingError, match="Server-side failure"):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir, session=FakeSession(routes),
            sleep=0, workers=1)
    assert not (tmp_data_dir / "denied.csv").exists()


def test_detail_database_error_raises_not_denied_parallel(tmp_data_dir):
    routes = _detail_routes(DB_ERROR_HTML, f"{BASE}/error.jsp")
    with pytest.raises(ScrapingError, match="Server-side failure"):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir,
            session_factory=lambda: FakeSession(routes), sleep=0, workers=4)
    assert not (tmp_data_dir / "denied.csv").exists()


def test_detail_denial_page_raises_parallel(tmp_data_dir):
    routes = _detail_routes(DENIED_HTML, f"{BASE}/error.jsp")
    with pytest.raises(ScrapingError, match="Server-side failure"):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir,
            session_factory=lambda: FakeSession(routes), sleep=0, workers=4)
    assert not (tmp_data_dir / "denied.csv").exists()


def test_parallel_dimension_absent_name_never_positional(tmp_data_dir):
    # Worker detail page lists [Alpha, Gamma] while setup asked for
    # Beta at index 1: positional fallback would save Gamma's members
    # labelled Beta. It must fail instead.
    from kshstatinfo.inventory import _enumerate_dimension
    detail = (
        '<html><body>'
        '<form action="/Statinfo/haDetails.jsp" method="post">'
        '<table class="maintable">'
        '<tr><td>Alpha</td><td><input type="submit" name="btnA" '
        'value="Elemek kiválasztása"></td></tr>'
        '<tr><td>Gamma</td><td><input type="submit" name="btnG" '
        'value="Elemek kiválasztása"></td></tr>'
        '</table></form></body></html>').encode()
    # parse_detail_page needs the real structure; if this synthetic
    # page does not parse to two dims, the test is meaningless.
    from kshstatinfo.inventory import parse_detail_page
    dims = parse_detail_page(detail, f"{BASE}/haDetails.jsp")
    if [d[0] for d in dims] != ["Alpha", "Gamma"]:
        pytest.skip(f"synthetic detail page parsed as {dims!r}")
    routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
        ("get", "QueryServlet?ha=TS1A01",
         FakeResponse(detail, 200, f"{BASE}/haDetails.jsp")),
    ]
    with pytest.raises(ScrapingError, match="Beta"):
        _enumerate_dimension(
            "TS1A01", 1, "Beta", 10, 0, False, None, None,
            session_factory=lambda: FakeSession(routes))
