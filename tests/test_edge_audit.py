"""Edge-case audit regressions (v0.8.0)."""
import json
import math

import pandas as pd
import pytest

import kshstatinfo.api as api_mod
from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo import get_data, get_data_many
from kshstatinfo.api import _is_total_member
from kshstatinfo.codes import years
from kshstatinfo.errors import (
    AmbiguousMemberError,
    ScrapingError,
    UnknownMemberError,
    ValidationError,
)
from kshstatinfo.inventory import (
    _validate_adaptive,
    inventory_status,
    load_cube_inventory,
    query_cube_inventory,
    update_member_inventory,
)
from kshstatinfo.longform import period_of, to_long
from kshstatinfo.resolve import resolve_cube, resolve_member
from kshstatinfo.scraper import BASE


@pytest.fixture()
def fake_scrape(monkeypatch):
    calls = []

    def _fake(code, column, row, **kw):
        calls.append({"code": code, "column": column, "row": row})
        return pd.DataFrame({"a": [1]})

    monkeypatch.setattr(api_mod, "scrape", _fake)
    return calls


def test_total_member_name_detection():
    assert _is_total_member("L166_6", "Mindösszesen Korcsoport")
    assert _is_total_member("S9", "Összesen")
    assert not _is_total_member("S9", "Részösszesen")


def test_get_data_many_duplicate_resolved_cube(tmp_data_dir, fake_scrape):
    with pytest.raises(ValidationError, match="Duplicate"):
        get_data_many(
            ["NT5C01",
             "A továbbszámított népesség száma járások szerint 2015-től"],
            rows="2015", columns="NTAC001", data_dir=tmp_data_dir,
            session=FakeSession([]))
    assert fake_scrape == []


def test_long_same_dimension_both_axes_raises_before_http(
        tmp_data_dir, fake_scrape):
    with pytest.raises(ValidationError, match="multiple axis levels"):
        get_data("NT5C01", rows="2015", columns="2016", format="long",
                 data_dir=tmp_data_dir, session=FakeSession([]))
    assert fake_scrape == []


def test_long_unknown_dimension_raises_before_http(tmp_data_dir, fake_scrape):
    with pytest.warns(UserWarning):
        with pytest.raises(ValidationError, match="long"):
            get_data("NT5C01", rows=years(2018), columns="NTAC001",
                     format="long", data_dir=tmp_data_dir,
                     session=FakeSession([]))
    assert fake_scrape == []


def test_shorthand_unknown_sibling_does_not_pin(tmp_data_dir, fake_scrape):
    with pytest.raises(AmbiguousMemberError):
        get_data("YE1A02", rows=[years(2018)[0], "total"],
                 columns="YEAA001", data_dir=tmp_data_dir,
                 session=FakeSession([]))
    assert fake_scrape == []


def test_case_canonicalisation(tmp_data_dir, fake_scrape):
    get_data("nt5c01", rows="2015", columns="[ntac001]",
             data_dir=tmp_data_dir, session=FakeSession([]))
    assert fake_scrape[0]["code"] == "NT5C01"
    assert fake_scrape[0]["column"] == [["[NTAC001]"]]


def test_empty_bracket_spec_raises(tmp_data_dir, fake_scrape):
    with pytest.raises(ValidationError):
        get_data("NT5C01", rows="[]", columns="NTAC001",
                 allow_unknown=True, data_dir=tmp_data_dir,
                 session=FakeSession([]))
    assert fake_scrape == []


def test_ambiguity_message_capped_and_fold_empty(members_df):
    nt5 = members_df[members_df["cube_code"] == "NT5C01"]
    with pytest.raises(UnknownMemberError):
        resolve_member("´", nt5)
    big = pd.DataFrame({
        "cube_code": ["AA100"] * 100,
        "dimension_name": ["Dim"] * 100,
        "dimension_code": [""] * 100,
        "member_code": [f"A{i}" for i in range(100)],
        "member_name": [f"Alpha {i}" for i in range(100)],
    })
    with pytest.raises(AmbiguousMemberError) as exc:
        resolve_member("alpha", big)
    assert "more" in str(exc.value)
    assert len(str(exc.value)) < 2000


def test_duplicate_inventory_rows_resolution():
    members = pd.DataFrame({
        "cube_code": ["AA100", "AA100"],
        "dimension_name": ["DimA", "DimB"],
        "dimension_code": ["", ""],
        "member_code": ["DUP1", "DUP1"],
        "member_name": ["Same", "Same"],
    })
    with pytest.raises(AmbiguousMemberError):
        resolve_member("DUP1", members)
    same = members.iloc[[0, 0]]
    assert resolve_member("Same", same) == ("DUP1", "DimA")
    cubes = pd.DataFrame({
        "theme_code": ["AAAA", "AAAA"], "theme_name": ["T", "T"],
        "cube_code": ["AA100", "AA100"],
        "cube_title": ["Same Title", "Same Title"],
    })
    assert resolve_cube("Same Title", cubes) == "AA100"


def test_get_data_argument_validation(tmp_data_dir, fake_scrape):
    for kw in (dict(timeout=0), dict(timeout=-5), dict(timeout="x"),
               dict(print_type=1), dict(print_type="0"),
               dict(allow_unknown="false"), dict(allow_compiled=None)):
        with pytest.raises(ValidationError):
            get_data("NT5C01", rows="2015", columns="NTAC001",
                     data_dir=tmp_data_dir, session=FakeSession([]), **kw)
    assert fake_scrape == []


def test_period_of_invalid_months():
    assert period_of("2021-13") == "2021-13"
    assert period_of("2024-0113") == "2024-0113"
    assert period_of("2021-12") == "2021-12"


def test_to_long_empty_and_duplicate_value_columns(tmp_data_dir):
    wide = pd.DataFrame({"Időszak": [], "v": []})
    wide.attrs = {"cube": "NT5C01", "rows": [["2015"]],
                  "columns": [["NTAC001"]],
                  "row_dimensions": [["Időszak"]],
                  "column_dimensions": [["Mutatók"]]}
    out = to_long(wide, data_dir=tmp_data_dir)
    assert list(out.columns) == ["Időszak", "Időszak_code",
                                 "Időszak_period", "Mutatók",
                                 "Mutatók_code", "value"]
    wide2 = pd.DataFrame([["2015", 1, 2]], columns=["Időszak", "v", "v"])
    wide2.attrs = {"cube": "NT5C01", "rows": [["2015"]],
                   "columns": [["NTAC001", "NTAC003"]],
                   "row_dimensions": [["Időszak"]],
                   "column_dimensions": [["Mutatók"]]}
    out2 = to_long(wide2, data_dir=tmp_data_dir)
    assert list(out2["value"]) == [1, 2]


def test_adaptive_interval_finite():
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            _validate_adaptive(1, 8, bad)


def test_corrupt_inventory_files(tmp_path):
    (tmp_path / "cubes.csv").write_bytes(b"")
    assert load_cube_inventory(tmp_path).empty
    (tmp_path / "cubes.csv").write_text("foo,bar\n1,2\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="cubes.csv"):
        load_cube_inventory(tmp_path)
    (tmp_path / "cubes.csv").unlink()
    (tmp_path / "inventory_manifest.json").write_text(
        json.dumps({"cubes": [], "themes": {"AAAB": "oops"}}),
        encoding="utf-8")
    status = inventory_status(tmp_path)
    assert status["cubes"] == 0


def test_query_invalid_regex(tmp_data_dir):
    with pytest.raises(ValidationError, match="regex"):
        query_cube_inventory(title="[", regex=True, data_dir=tmp_data_dir)


def test_member_page_denial_raises_and_preserves_rows(tmp_data_dir):
    routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                      f"{BASE}/haDetails.jsp")),
        ("post", "haDetails.jsp",
         FakeResponse(
             "<html><body>Az adatkör nincs engedélyezve!</body></html>"
             .encode(), 200, f"{BASE}/error.jsp")),
    ]
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, session=FakeSession(routes),
        sleep=0, workers=1, sync=True)
    assert summary["status"] != "ok"
    from kshstatinfo.inventory import load_member_inventory
    df = load_member_inventory(tmp_data_dir)
    assert len(df[df["cube_code"] == "NT5C01"]) == 10


def test_get_data_base_and_session_validation(tmp_data_dir, fake_scrape):
    for kw in (dict(base=""), dict(base=None), dict(base=123),
               dict(session=object())):
        with pytest.raises(ValidationError):
            get_data("NT5C01", rows="2015", columns="NTAC001",
                     data_dir=tmp_data_dir, **kw)
    assert fake_scrape == []
