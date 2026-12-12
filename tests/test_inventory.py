"""Inventory queries and (mocked) inventory updates."""
import pandas as pd
import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo.errors import ScrapingError, UnknownCubeError
from kshstatinfo.inventory import (
    inventory_locations,
    load_cube_inventory,
    load_member_inventory,
    parse_cubes,
    parse_detail_page,
    query_cube_inventory,
    query_member_inventory,
    update_cube_inventory,
    update_member_inventory,
)

BASE = "https://statinfo.ksh.hu/Statinfo"


# --- bundled inventories ---------------------------------------------------

def test_bundled_cube_inventory_complete():
    df = load_cube_inventory()
    # 1,052 true cubes; 117 carry _W/_G/_T underscore suffixes that
    # the original catalog crawl truncated (fixed 2026-12-11).
    assert len(df) == 1052
    assert df["cube_code"].str.contains("_").sum() == 117
    assert list(df.columns) == ["theme_code", "theme_name", "cube_code", "cube_title"]
    assert df["cube_code"].is_unique


def test_parse_cubes_keeps_underscore_suffixes():
    # Regression: cube codes may carry _W/_G/_T suffixes. Truncating
    # them (regex without "_") produced non-public codes that return
    # the "nincs engedélyezve" denial page, and collapsed sibling
    # cubes (FO1B06 vs FO1B06_W) into one catalog entry.
    html = """
    <a href="QueryServlet?ha=FE0A01_W"></a>
    <a href="QueryServlet?ha=FE0A01_W">W cube title</a>
    <a href="QueryServlet?ha=YE308_G">G cube title</a>
    <a href="QueryServlet?ha=YE308_T">T cube title</a>
    <a href="QueryServlet?ha=FO1B06">bare sibling</a>
    <a href="QueryServlet?ha=FO1B06_W">suffixed sibling</a>
    <a href="QueryServlet?ha=NT5C01">plain cube</a>
    """
    cubes = parse_cubes(html)
    assert cubes == {
        "FE0A01_W": "W cube title",
        "YE308_G": "G cube title",
        "YE308_T": "T cube title",
        "FO1B06": "bare sibling",
        "FO1B06_W": "suffixed sibling",
        "NT5C01": "plain cube",
    }


def test_bundled_member_inventory_is_full():
    df = load_member_inventory()
    assert len(df) == 643774
    assert df["cube_code"].nunique() == 1052
    assert "FE0A01_W" in set(df["cube_code"])
    assert not df.duplicated(
        ["cube_code", "dimension_name", "member_code"]).any()


def test_inventory_locations_reports_paths():
    loc = inventory_locations("cubes.csv")
    assert loc["filename"] == "cubes.csv"
    assert loc["read_from"].endswith("cubes.csv")
    assert loc["write_to"].endswith("cubes.csv")
    assert isinstance(loc["write_shadows_bundled"], bool)


# --- query_cube_inventory ---------------------------------------------------

def test_query_cube_by_code(tmp_data_dir):
    df = query_cube_inventory(code="NT5C01", data_dir=tmp_data_dir)
    assert len(df) == 1
    assert df.iloc[0]["cube_title"].startswith("A továbbszámított")


def test_query_cube_by_theme_code(tmp_data_dir):
    df = query_cube_inventory(theme="AAAB", data_dir=tmp_data_dir)
    assert len(df) == 3  # NT5C01, NT1A01, NT6C01 in the fixture slice
    assert set(df["cube_code"]) == {"NT5C01", "NT1A01", "NT6C01"}


def test_query_cube_by_theme_name_substring(tmp_data_dir):
    df = query_cube_inventory(theme="népesség", data_dir=tmp_data_dir)
    assert "NT5C01" in set(df["cube_code"])


def test_query_cube_by_title_substring(tmp_data_dir):
    df = query_cube_inventory(title="járások szerint", data_dir=tmp_data_dir)
    assert set(df["cube_code"]) == {"NT5C01", "NT6C01"}


def test_query_cube_by_title_regex(tmp_data_dir):
    df = query_cube_inventory(title=r"^A továbbszámított.*2015", regex=True,
                              data_dir=tmp_data_dir)
    assert set(df["cube_code"]) == {"NT5C01"}


def test_query_cube_no_match_empty(tmp_data_dir):
    df = query_cube_inventory(code="ZZZZ99", data_dir=tmp_data_dir)
    assert df.empty


# --- query_member_inventory ---------------------------------------------------

def test_query_members_of_cube(tmp_data_dir):
    df = query_member_inventory("NT5C01", data_dir=tmp_data_dir)
    assert len(df) == 10
    assert set(df["dimension_name"]) == {"Mutatók", "Időszak", "Nem", "Korcsoport", "Terület"}


def test_query_members_by_dimension(tmp_data_dir):
    df = query_member_inventory("NT5C01", dimension="Időszak", data_dir=tmp_data_dir)
    assert set(df["member_code"]) == {"2015", "2016", "2017"}


def test_query_members_by_name_substring(tmp_data_dir):
    df = query_member_inventory("NT5C01", query="Férfi", data_dir=tmp_data_dir)
    assert len(df) == 1
    assert df.iloc[0]["member_code"] == "N101_1"


def test_query_members_unknown_cube_raises(tmp_data_dir):
    with pytest.raises(UnknownCubeError):
        query_member_inventory("NT5C99", data_dir=tmp_data_dir)


def test_query_members_unknown_cube_allow_unknown_empty(tmp_data_dir):
    with pytest.warns(UserWarning):
        df = query_member_inventory("NT5C99", data_dir=tmp_data_dir, allow_unknown=True)
    assert df.empty


# --- update_cube_inventory (mocked HTTP) ---------------------------------------

def test_update_cube_inventory_mocked(tmp_data_dir):
    routes = [
        ("post", "ThemeRequestServlet",
         FakeResponse(b"", 200, f"{BASE}/index.jsp")),
        ("get", "index.jsp",
         FakeResponse(fixture_bytes("theme_AAAB_index.html"), 200, f"{BASE}/index.jsp")),
    ]
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], session=FakeSession(routes),
        workers=1,
    )
    assert summary["themes_done"] == 1
    expected = set(parse_cubes(fixture_bytes("theme_AAAB_index.html")))
    assert len(expected) == 16
    df = load_cube_inventory(tmp_data_dir)
    assert expected <= set(df["cube_code"])
    assert set(df[df["theme_code"] == "AAAB"]["cube_code"]) == expected


def test_update_cube_inventory_unknown_theme(tmp_data_dir):
    with pytest.raises(ValueError, match="Unknown theme"):
        update_cube_inventory(data_dir=tmp_data_dir, themes=["ZZZZ"])


# --- update_member_inventory (mocked HTTP) ---------------------------------------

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


def test_update_member_inventory_mocked(tmp_data_dir):
    dims = parse_detail_page(
        fixture_bytes("step1a_queryservlet.html"), f"{BASE}/haDetails.jsp"
    )
    assert len(dims) >= 2
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir,
        session=FakeSession(_member_routes()), sleep=0, workers=1,
    )
    assert summary["status"] == "ok"
    assert summary["cube"] == "NT5C01"
    # The canned member page lists 2 members per dimension.
    assert summary["members"] == 2 * len(dims)
    df = load_member_inventory(tmp_data_dir)
    nt5 = df[df["cube_code"] == "NT5C01"]
    assert len(nt5) == 2 * len(dims)
    assert set(nt5["member_code"]) == {"NTAC001", "NTAC003"}
    # Other cubes' rows are preserved.
    assert "LD1A01" in set(df["cube_code"])


def test_update_member_inventory_denial_page_raises(tmp_data_dir):
    # "nincs engedélyezve" is a failed request like any other error
    # page: it raises ScrapingError and writes no denied.csv.
    routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
        ("get", "QueryServlet?ha=HA0A06",
         FakeResponse(
             "<html><body>Az adatkör nincs engedélyezve!</body></html>".encode(),
             200, f"{BASE}/error.jsp")),
    ]
    with pytest.raises(ScrapingError, match="Server-side failure"):
        update_member_inventory(
            "HA0A06", data_dir=tmp_data_dir, session=FakeSession(routes),
            sleep=0, workers=1,
        )
    assert not (tmp_data_dir / "denied.csv").exists()


def test_query_cube_folded_and_case_insensitive(tmp_data_dir):
    # Consistent with member/cube resolution elsewhere: codes are
    # case-insensitive and name matching folds diacritics.
    assert len(query_cube_inventory(code=" nt5c01 ",
                                    data_dir=tmp_data_dir)) == 1
    assert len(query_cube_inventory(theme="aaab",
                                    data_dir=tmp_data_dir)) == 3
    assert "NT5C01" in set(query_cube_inventory(
        theme="nepesseg", data_dir=tmp_data_dir)["cube_code"])
    assert "NT5C01" in set(query_cube_inventory(
        title="jarasok szerint", data_dir=tmp_data_dir)["cube_code"])


def test_query_empty_filters_and_bad_regex_flag_raise(tmp_data_dir):
    from kshstatinfo.errors import ValidationError

    for kw in (dict(code=""), dict(theme="  "), dict(title=""),
               dict(title="x", regex="yes")):
        with pytest.raises(ValidationError):
            query_cube_inventory(data_dir=tmp_data_dir, **kw)
    for kw in (dict(dimension=""), dict(query="  "),
               dict(query="x", regex=1)):
        with pytest.raises(ValidationError):
            query_member_inventory("NT5C01", data_dir=tmp_data_dir, **kw)


def test_inventory_locations_rejects_paths_and_creates_nothing(
        tmp_path, monkeypatch):
    from kshstatinfo.errors import ValidationError
    import kshstatinfo.inventory as inv

    for bad in ("", "  ", "../cubes.csv", "sub/cubes.csv", None, 123):
        with pytest.raises(ValidationError):
            inventory_locations(bad)
    # Reporting locations must not create the user data directory.
    user_dir = tmp_path / "user-data"
    monkeypatch.setattr(inv, "user_data_dir", lambda: user_dir)
    monkeypatch.setattr(inv, "_is_writable_dir", lambda path: False)
    loc = inventory_locations("cubes.csv")
    assert loc["write_to"] == str(user_dir / "cubes.csv")
    assert loc["write_shadows_bundled"] is True
    assert not user_dir.exists()


def test_update_cube_inventory_themes_validation(tmp_data_dir):
    from kshstatinfo.errors import ValidationError

    session = FakeSession([])
    for bad in ("AAAB", (t for t in ["AAAB"]), [], [""], [123]):
        with pytest.raises(ValidationError, match="themes"):
            update_cube_inventory(data_dir=tmp_data_dir, themes=bad,
                                  session=session, workers=1)
    assert session.calls == []


def test_update_argument_validation_before_http(tmp_data_dir):
    session = FakeSession([])
    bad_cube_calls = [
        dict(sleep=-1), dict(sleep=float("nan")), dict(timeout=0),
        dict(timeout="x"), dict(adaptive="yes"), dict(sync=1),
        dict(session_factory="nope"),
    ]
    for kw in bad_cube_calls:
        with pytest.raises(ValueError):
            update_cube_inventory(data_dir=tmp_data_dir, themes=["AAAB"],
                                  session=session, workers=1, **kw)
    bad_member_calls = [
        dict(sleep=-1), dict(timeout=0), dict(allow_unknown="yes"),
        dict(expand=1), dict(max_depth=-1), dict(max_depth=1.5),
        dict(max_expands=-1), dict(adaptive="yes"), dict(sync=1),
        dict(session_factory="nope"),
    ]
    for kw in bad_member_calls:
        with pytest.raises(ValueError):
            update_member_inventory("NT5C01", data_dir=tmp_data_dir,
                                    session=session, workers=1, **kw)
    assert session.calls == []


def test_inventory_status_nonstring_checked_at(tmp_path):
    import json as _json
    from kshstatinfo import inventory_status
    (tmp_path / "cubes.csv").write_text(
        "theme_code,theme_name,cube_code,cube_title\n"
        "AAAB,T,NT5C01,Title\n")
    (tmp_path / "members.csv").write_text(
        "cube_code,dimension_name,dimension_code,member_code,"
        "member_name,parent_code,depth\n")
    (tmp_path / "inventory_manifest.json").write_text(_json.dumps(
        {"cubes": {"NT5C01": {"checked_at": 123, "status": "ok"}},
         "themes": {"AAAB": {"checked_at": "2026-01-01"}}}))
    st = inventory_status(tmp_path)
    assert st["newest_check"] == "2026-01-01"
    assert st["oldest_check"] == "2026-01-01"


def test_ragged_inventory_csv_rejected(tmp_path):
    from kshstatinfo.errors import ValidationError
    from kshstatinfo.inventory import load_cube_inventory
    (tmp_path / "cubes.csv").write_text(
        "theme_code,theme_name,cube_code,cube_title\n"
        "AAAB,T,NT5C01,Title,EXTRA\n")
    with pytest.raises(ValidationError):
        load_cube_inventory(tmp_path)
