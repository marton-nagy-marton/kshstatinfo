"""get_data(): resolution + validation happen before any HTTP request.

The scraper is monkeypatched out, and a session that raises on any
request is passed in — so if validation failed to catch a malformed
query, the test would fail with an AssertionError from the fake
session instead of the expected ValidationError.
"""
import pandas as pd
import pytest

import kshstatinfo.api as api_mod
from conftest import FakeSession
from kshstatinfo import get_data
from kshstatinfo.errors import UnknownCubeError, UnknownMemberError, ValidationError


@pytest.fixture()
def no_http_session():
    return FakeSession([])  # raises AssertionError on any request


@pytest.fixture()
def fake_scrape(monkeypatch):
    calls = []

    def _fake(code, column, row, base=None, timeout=None, session=None,
              print_type=None, retries=None):
        calls.append({"code": code, "column": column, "row": row,
                      "retries": retries})
        return pd.DataFrame({"a": [1, 2], "b": [3, 4]})

    monkeypatch.setattr(api_mod, "scrape", _fake)
    return calls


def test_get_data_by_codes(tmp_data_dir, fake_scrape, no_http_session):
    df = get_data(
        "NT5C01", [["2015", "2016"], ["N101_1", "N101_2"]], "[NTAC001]",
        data_dir=tmp_data_dir, session=no_http_session,
    )
    assert len(fake_scrape) == 1
    call = fake_scrape[0]
    assert call["code"] == "NT5C01"
    assert call["retries"] == 2  # get_data forwards the default retries
    assert call["column"] == [["[NTAC001]"]]
    assert call["row"] == [["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]]
    assert df.attrs["cube"] == "NT5C01"
    assert df.attrs["rows"] == [["2015", "2016"], ["N101_1", "N101_2"]]
    assert df.attrs["columns"] == [["NTAC001"]]
    assert df.attrs["cells"] == 4


def test_get_data_by_names(tmp_data_dir, fake_scrape, no_http_session):
    df = get_data(
        "NT5C01",
        rows=[["2015", "2016"], ["Férfi", "Nő"]],
        columns="Népesség száma január 1-jén (fő)",
        data_dir=tmp_data_dir, session=no_http_session,
    )
    assert len(fake_scrape) == 1
    assert fake_scrape[0]["row"] == [["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]]
    assert fake_scrape[0]["column"] == [["[NTAC001]"]]


def test_get_data_by_cube_title(tmp_data_dir, fake_scrape, no_http_session):
    get_data(
        "A továbbszámított népesség száma járások szerint 2015-től",
        rows="2015", columns="NTAC001",
        data_dir=tmp_data_dir, session=no_http_session,
    )
    assert fake_scrape[0]["code"] == "NT5C01"


def test_get_data_single_member_strings(tmp_data_dir, fake_scrape, no_http_session):
    get_data("NT5C01", rows="2015", columns="NTAC001",
             data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape[0]["row"] == [["[2015]"]]
    assert fake_scrape[0]["column"] == [["[NTAC001]"]]


@pytest.mark.parametrize("bad_rows,bad_cols", [
    ("", "[NTAC001]"),
    ([], "[NTAC001]"),
    ("2015", ""),
    (None, "[NTAC001]"),
    (2015, "[NTAC001]"),
    ({"year": 2015}, "[NTAC001]"),
    (["2015", ["N101_1"]], "[NTAC001]"),
    ([[2015]], "[NTAC001]"),
])
def test_malformed_queries_raise_before_http(tmp_data_dir, fake_scrape,
                                            no_http_session, bad_rows, bad_cols):
    with pytest.raises(ValidationError):
        get_data("NT5C01", rows=bad_rows, columns=bad_cols,
                 data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []
    assert no_http_session.calls == []


def test_duplicate_member_raises_before_http(tmp_data_dir, fake_scrape, no_http_session):
    with pytest.raises(ValidationError, match="Duplicate member"):
        get_data("NT5C01", rows=["2015", "2015"], columns="NTAC001",
                 data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []


@pytest.mark.parametrize("format", ["wide", "long"])
def test_same_dimension_rows_columns_raises_before_http(
        tmp_data_dir, fake_scrape, no_http_session, format):
    with pytest.raises(ValidationError, match="multiple axis levels"):
        get_data("NT5C01", rows=["2015", "2016"], columns="2017",
                 data_dir=tmp_data_dir, session=no_http_session,
                 format=format)
    assert fake_scrape == []
    assert no_http_session.calls == []


def test_mixed_dimensions_in_level_raises_before_http(tmp_data_dir, fake_scrape, no_http_session):
    with pytest.raises(ValidationError, match="mixes members"):
        get_data("NT5C01", rows=["2015", "N101_1"], columns="NTAC001",
                 data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []


def test_cell_limit_raises_before_http(tmp_data_dir, fake_scrape, no_http_session):
    # Synthetic 201 x 200 dimensions = 40,200 cells, without using
    # any dimension twice (which is now rejected separately).
    with open(tmp_data_dir / "members.csv", "a", encoding="utf-8") as f:
        for i in range(201):
            f.write(f"NT5C01,BigA,,A{i},A {i},,0\n")
        for i in range(200):
            f.write(f"NT5C01,BigB,,B{i},B {i},,0\n")
    with pytest.raises(ValidationError, match="exceed the Statinfo limit"):
        get_data("NT5C01", rows=[f"A{i}" for i in range(201)],
                 columns=[f"B{i}" for i in range(200)],
                 data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []


def test_unknown_member_raises_before_http(tmp_data_dir, fake_scrape, no_http_session):
    with pytest.raises(UnknownMemberError, match="not in the member inventory"):
        get_data("NT5C01", rows="NTAC999", columns="NTAC001",
                 data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []


def test_unknown_member_allow_unknown_warns_and_proceeds(tmp_data_dir, fake_scrape, no_http_session):
    with pytest.warns(UserWarning, match="not in the inventory"):
        get_data("NT5C01", rows="NTAC999", columns="NTAC001",
                 data_dir=tmp_data_dir, session=no_http_session, allow_unknown=True)
    assert len(fake_scrape) == 1
    assert fake_scrape[0]["row"] == [["[NTAC999]"]]


def test_unknown_cube_raises(tmp_data_dir, fake_scrape, no_http_session):
    with pytest.raises(UnknownCubeError):
        get_data("NT5C99", rows="2015", columns="NTAC001",
                 data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []


def test_cube_without_member_inventory_raises(tmp_data_dir, fake_scrape, no_http_session):
    # WB1A02 is in the cube fixture but has no member rows.
    with pytest.raises(UnknownMemberError, match="has no members"):
        get_data("WB1A02", rows="2015", columns="X",
                 data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []
