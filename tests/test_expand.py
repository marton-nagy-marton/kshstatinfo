"""Hierarchical tree expansion in update_member_inventory (v0.2.0).

Tests use captured live pages (Nem / Terület / KA0010 Időszak) and
small synthetic member pages — no live requests.
"""
import shutil

import pandas as pd
import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes, fixture_path
from kshstatinfo.errors import AmbiguousMemberError
from kshstatinfo.inventory import (
    MEMBER_COLUMNS,
    _expand_dimension,
    load_member_inventory,
    parse_expand_controls,
    parse_member_page,
    query_member_inventory,
    update_member_inventory,
)
from kshstatinfo.resolve import resolve_member

BASE = "https://statinfo.ksh.hu/Statinfo"


class QueueSession(FakeSession):
    """FakeSession with one-shot routes consumed in order.

    Routes are ``(method, url_substring, response, once)``; a route
    with ``once=True`` is removed after its first match, so the same
    URL can return different responses on successive calls (member
    POST, then the expand POST to the same action URL).
    """

    def __init__(self, routes):
        super().__init__([])
        self.queue = list(routes)

    def _match(self, method, url):
        self.calls.append((method, url))
        for i, (m, sub, resp, once) in enumerate(self.queue):
            if m == method and sub in url:
                if once:
                    self.queue.pop(i)
                return resp
        raise AssertionError(f"QueueSession: no route for {method} {url}")


def _member_page(rows):
    """Minimal member page. rows: [(code, name, expand_name|None)]."""
    trs = ""
    for code, name, ex in rows:
        ctrl = (f'<td><input type="image" name="{ex}" src="x.gif"></td>'
                if ex else "<td></td>")
        trs += (f'<tr><td><input type="radio" id="box-{code}" name="wcf">'
                f"{name}</td>{ctrl}</tr>")
    return ("<html><body><form action=\"haDetails.jsp\" method=\"post\">"
            f"<table>{trs}</table></form></body></html>").encode()


# --- parse_expand_controls ---------------------------------------------------

def test_parse_expand_controls_nem():
    controls, quirks = parse_expand_controls(
        fixture_bytes("nem_member_page.html"))
    assert controls == [("N101_TOTAL", "wcff89c60da.expand")]
    assert quirks == []


def test_parse_expand_controls_expanded_page_empty():
    controls, _ = parse_expand_controls(
        fixture_bytes("nem_expanded_page.html"))
    assert controls == []  # Nem is only 2 levels deep


def test_parse_expand_controls_terulet():
    controls, _ = parse_expand_controls(
        fixture_bytes("terulet_member_page.html"))
    assert controls == [("TERU_T150B_TOTAL", "wcfa1e7aa26.expand")]


def test_parse_expand_controls_ka0010_idoszak():
    controls, _ = parse_expand_controls(
        fixture_bytes("ka0010_idoszak_page.html"))
    # 16 collapsed half-year nodes; the .collapse controls of the
    # already-expanded year rows are excluded.
    assert len(controls) == 16
    assert all(name.endswith(".expand") for _, name in controls)
    assert controls[0][0] == "1999-F1"
    assert controls[1][0] == "1999-F2"


# --- _expand_dimension: one level (captured pages) -----------------------------

def test_expand_dimension_one_level_nem():
    session = QueueSession([
        ("post", "haDetails.jsp",
         FakeResponse(fixture_bytes("nem_expanded_page.html"), 200,
                      f"{BASE}/haDetails.jsp"), True),
    ])
    seen_rows = []
    child_rows, n_expands, quirks = _expand_dimension(
        session, f"{BASE}/haDetails.jsp",
        fixture_bytes("nem_member_page.html"), "Nem", 120,
        max_depth=10, max_expands=500, sleep=0,
        on_new_rows=seen_rows.extend,
    )
    assert n_expands == 1
    assert {(r["member_code"], r["parent_code"], r["depth"])
            for r in child_rows} == {
        ("N101_1", "N101_TOTAL", "1"),
        ("N101_2", "N101_TOTAL", "1"),
    }
    assert seen_rows == child_rows  # on_new_rows called with the children
    assert session.calls == [("post", f"{BASE}/haDetails.jsp")]


# --- _expand_dimension: nested levels (synthetic pages) ------------------------

def _nested_pages():
    page0 = _member_page([
        ("ROOT", "Total", "wcfA.expand"),
        ("LEAF", "Leaf", None),
    ])
    page1 = _member_page([
        ("ROOT", "Total", "wcfA.collapse"),
        ("LEAF", "Leaf", None),
        ("CHILD1", "Child one", "wcfB.expand"),
        ("CHILD2", "Child two", None),
    ])
    page2 = _member_page([
        ("ROOT", "Total", "wcfA.collapse"),
        ("LEAF", "Leaf", None),
        ("CHILD1", "Child one", "wcfB.collapse"),
        ("CHILD2", "Child two", None),
        ("GRAND1", "Grandchild", None),
    ])
    return page0, page1, page2


def test_expand_dimension_nested_levels():
    page0, page1, page2 = _nested_pages()
    session = QueueSession([
        ("post", "haDetails.jsp",
         FakeResponse(page1, 200, f"{BASE}/haDetails.jsp"), True),
        ("post", "haDetails.jsp",
         FakeResponse(page2, 200, f"{BASE}/haDetails.jsp"), True),
    ])
    child_rows, n_expands, quirks = _expand_dimension(
        session, f"{BASE}/haDetails.jsp", page0, "Dim", 120,
        max_depth=10, max_expands=500, sleep=0, on_new_rows=lambda r: None,
    )
    assert n_expands == 2
    by_code = {r["member_code"]: r for r in child_rows}
    assert set(by_code) == {"CHILD1", "CHILD2", "GRAND1"}
    assert by_code["CHILD1"]["parent_code"] == "ROOT"
    assert by_code["CHILD1"]["depth"] == "1"
    assert by_code["CHILD2"]["parent_code"] == "ROOT"
    assert by_code["GRAND1"]["parent_code"] == "CHILD1"
    assert by_code["GRAND1"]["depth"] == "2"


def test_expand_dimension_max_depth_respected():
    page0, page1, page2 = _nested_pages()
    session = QueueSession([
        ("post", "haDetails.jsp",
         FakeResponse(page1, 200, f"{BASE}/haDetails.jsp"), True),
    ])
    child_rows, n_expands, quirks = _expand_dimension(
        session, f"{BASE}/haDetails.jsp", page0, "Dim", 120,
        max_depth=1, max_expands=500, sleep=0, on_new_rows=lambda r: None,
    )
    assert n_expands == 1
    assert {r["member_code"] for r in child_rows} == {"CHILD1", "CHILD2"}
    assert "GRAND1" not in {r["member_code"] for r in child_rows}
    assert any("max_depth" in q for q in quirks)
    # The second expand POST was never attempted.
    assert len(session.calls) == 1


def test_expand_dimension_max_expands_respected():
    page0, page1, page2 = _nested_pages()
    session = QueueSession([
        ("post", "haDetails.jsp",
         FakeResponse(page1, 200, f"{BASE}/haDetails.jsp"), True),
    ])
    child_rows, n_expands, quirks = _expand_dimension(
        session, f"{BASE}/haDetails.jsp", page0, "Dim", 120,
        max_depth=10, max_expands=1, sleep=0, on_new_rows=lambda r: None,
    )
    assert n_expands == 1
    assert any("expand budget" in q for q in quirks)


def test_expand_dimension_failure_recorded_not_fatal(monkeypatch):
    monkeypatch.setattr("kshstatinfo.inventory.time.sleep", lambda s: None)
    session = QueueSession([
        ("post", "haDetails.jsp",
         FakeResponse(b"error", 500, f"{BASE}/haDetails.jsp"), False),
    ])
    child_rows, n_expands, quirks = _expand_dimension(
        session, f"{BASE}/haDetails.jsp",
        fixture_bytes("nem_member_page.html"), "Nem", 120,
        max_depth=10, max_expands=500, sleep=0,
        on_new_rows=lambda r: None,
    )
    assert n_expands == 0
    assert child_rows == []
    assert any("N101_TOTAL" in q and "failed" in q for q in quirks)


# --- update_member_inventory end-to-end (mocked) -------------------------------

def _nt5_routes(expand):
    routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp"), False),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                      f"{BASE}/haDetails.jsp?query=kshquery&lang=hu"), False),
    ]
    # Detail-page dimension order: Mutatók, Időszak, Nem, Korcsoport,
    # Terület. The Nem member POST serves the real captured page; its
    # expand POST serves the captured expanded page.
    member = FakeResponse(fixture_bytes("member_select.html"), 200,
                          f"{BASE}/haDetails.jsp")
    routes.append(("post", "haDetails.jsp", member, True))  # Mutatók
    routes.append(("post", "haDetails.jsp", member, True))  # Időszak
    routes.append(("post", "haDetails.jsp",
                   FakeResponse(fixture_bytes("nem_member_page.html"), 200,
                                f"{BASE}/haDetails.jsp"), True))  # Nem
    if expand:
        routes.append(("post", "haDetails.jsp",
                       FakeResponse(fixture_bytes("nem_expanded_page.html"),
                                    200, f"{BASE}/haDetails.jsp"), True))
    routes.append(("post", "haDetails.jsp", member, True))  # Korcsoport
    routes.append(("post", "haDetails.jsp", member, True))  # Terület
    return routes


def test_update_member_inventory_expand_true_mocked(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session=QueueSession(_nt5_routes(True)),
        sleep=0, expand=True, workers=1,
    )
    assert summary["status"] == "ok"
    assert summary["expand"] is True
    assert summary["expansions_by_dimension"]["Nem"] == 1
    assert summary["expanded_members"] == 2
    assert summary["max_depth_reached"] == 1
    df = load_member_inventory(tmp_data_dir)
    nt5 = df[df["cube_code"] == "NT5C01"]
    nem = nt5[nt5["dimension_name"] == "Nem"]
    assert set(nem["member_code"]) == {"N101_TOTAL", "N101_1", "N101_2"}
    kids = nem[nem["member_code"].isin(["N101_1", "N101_2"])]
    assert set(kids["parent_code"]) == {"N101_TOTAL"}
    assert set(kids["depth"]) == {"1"}
    assert set(nem[nem["member_code"] == "N101_TOTAL"]["depth"]) == {"0"}


def test_update_member_inventory_expand_false_leaves_children_out(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session=QueueSession(_nt5_routes(False)),
        sleep=0, expand=False, workers=1,
    )
    assert summary["status"] == "ok"
    assert summary["expand"] is False
    assert summary["expanded_members"] == 0
    df = load_member_inventory(tmp_data_dir)
    nt5 = df[df["cube_code"] == "NT5C01"]
    assert "N101_1" not in set(nt5["member_code"])
    assert "N101_2" not in set(nt5["member_code"])
    assert "N101_TOTAL" in set(nt5["member_code"])


# --- schema: new columns + old files ------------------------------------------

def test_bundled_members_have_parent_code_and_depth():
    df = load_member_inventory()
    assert list(df.columns) == MEMBER_COLUMNS
    assert len(df) == 643774
    kids = df[(df["cube_code"] == "NT5C01")
              & df["member_code"].isin(["N101_1", "N101_2"])]
    assert len(kids) == 2
    assert set(kids["parent_code"]) == {"N101_TOTAL"}
    assert set(kids["depth"]) == {"1"}
    assert (df["depth"] == "0").sum() == 71229


def test_old_schema_members_csv_loads(tmp_path):
    """A members.csv without parent_code/depth still loads (depth 0)."""
    shutil.copy(fixture_path("cubes.csv"), tmp_path / "cubes.csv")
    shutil.copy(fixture_path("members_old_schema.csv"),
                tmp_path / "members.csv")
    df = load_member_inventory(tmp_path)
    assert list(df.columns) == MEMBER_COLUMNS
    assert len(df) == 350
    assert set(df["depth"]) == {"0"}
    assert set(df["parent_code"]) == {""}


# --- resolution picks up expanded children --------------------------------------

def test_query_members_finds_expanded_child_by_name(tmp_data_dir):
    df = query_member_inventory("NT5C01", query="Férfi", data_dir=tmp_data_dir)
    assert len(df) == 1
    assert df.iloc[0]["member_code"] == "N101_1"
    assert df.iloc[0]["parent_code"] == "N101_TOTAL"
    assert df.iloc[0]["depth"] == "1"


def test_resolve_child_by_name(nt5_members):
    code, dim = resolve_member("Férfi", nt5_members)
    assert (code, dim) == ("N101_1", "Nem")


def test_resolve_ambiguous_name_across_levels_raises():
    df = pd.DataFrame([
        {"cube_code": "X", "dimension_name": "A", "dimension_code": "",
         "member_code": "TOP", "member_name": "Same", "parent_code": "",
         "depth": "0"},
        {"cube_code": "X", "dimension_name": "B", "dimension_code": "",
         "member_code": "KID", "member_name": "Same", "parent_code": "TOP",
         "depth": "1"},
    ])
    with pytest.raises(AmbiguousMemberError):
        resolve_member("Same", df)
