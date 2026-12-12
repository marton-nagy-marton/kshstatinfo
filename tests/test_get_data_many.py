"""get_data_many(): one table from several cubes (v0.6.0).

The scraper is monkeypatched out and a session that raises on any
request is passed in — so these tests exercise resolution, the
per-cube cell check and partial-failure handling with no HTTP.
"""
import pandas as pd
import pytest

import kshstatinfo.api as api_mod
from conftest import FakeSession
from kshstatinfo import get_data, get_data_many
from kshstatinfo.errors import (
    PartialDataError,
    UnknownCubeError,
    ValidationError,
)


@pytest.fixture()
def no_http_session():
    return FakeSession([])  # raises AssertionError on any request


@pytest.fixture()
def fake_scrape(monkeypatch):
    calls = []

    def _fake(code, column, row, base=None, timeout=None, session=None,
              print_type=None, retries=None):
        calls.append({"code": code, "column": column, "row": row,
                      "retries": retries, "session": session})
        # One row level (Időszak "2015. év") x one value column.
        return pd.DataFrame({"Időszak": ["2015. év"], "v": [42]})

    monkeypatch.setattr(api_mod, "scrape", _fake)
    return calls


def test_get_data_many_two_cubes(tmp_data_dir, fake_scrape, no_http_session):
    out = get_data_many(
        ["NT5C01", "KA0010"], rows="2015", columns="NTAC001",
        data_dir=tmp_data_dir, session=no_http_session,
        allow_unknown=True)
    assert sorted(out) == ["KA0010", "NT5C01"]
    assert {c["code"] for c in fake_scrape} == {"NT5C01", "KA0010"}
    assert out["NT5C01"].attrs["cube"] == "NT5C01"
    assert out["KA0010"].attrs["cube"] == "KA0010"
    # The same (shared) session object was used for both cubes.
    assert fake_scrape[0]["session"] is fake_scrape[1]["session"]


def test_get_data_many_partial_failure(tmp_data_dir, fake_scrape,
                                       no_http_session):
    with pytest.raises(PartialDataError) as excinfo:
        get_data_many(
            ["NT5C01", "NT5C99"], rows="2015", columns="NTAC001",
            data_dir=tmp_data_dir, session=no_http_session)
    err = excinfo.value
    assert err.failed == ["NT5C99"]
    assert sorted(err.results) == ["NT5C01"]
    assert isinstance(err.errors["NT5C99"], UnknownCubeError)
    assert "NT5C99" in str(err)
    assert len(fake_scrape) == 1  # only the good cube was fetched


def test_get_data_many_all_fail(tmp_data_dir, fake_scrape, no_http_session):
    with pytest.raises(PartialDataError) as excinfo:
        get_data_many(
            ["NT5C99", "ZZ9Z99"], rows="2015", columns="NTAC001",
            data_dir=tmp_data_dir, session=no_http_session)
    err = excinfo.value
    assert err.results == {}
    assert sorted(err.failed) == ["NT5C99", "ZZ9Z99"]
    assert fake_scrape == []


def test_get_data_many_cell_limit_is_per_cube(tmp_data_dir, fake_scrape,
                                              no_http_session):
    # Synthetic BigA/BigB dimensions whose "all" expansions differ by
    # cube: UAE101 is 100 x 100 = 10,000 cells (ok), KA0010 is
    # 201 x 200 = 40,200 cells (fails), with no dimension repeated.
    with open(tmp_data_dir / "members.csv", "a", encoding="utf-8") as f:
        for cube, n_a, n_b in (("UAE101", 100, 100),
                               ("KA0010", 201, 200)):
            for i in range(n_a):
                f.write(f"{cube},BigA,,A{i},A {i},,0\n")
            for i in range(n_b):
                f.write(f"{cube},BigB,,B{i},B {i},,0\n")
    with pytest.raises(PartialDataError) as excinfo:
        get_data_many(
            ["UAE101", "KA0010"],
            rows=["A0", "all"],
            columns=["B0", "all"],
            data_dir=tmp_data_dir, session=no_http_session)
    err = excinfo.value
    assert err.failed == ["KA0010"]
    assert sorted(err.results) == ["UAE101"]
    assert isinstance(err.errors["KA0010"], ValidationError)
    assert "exceed the Statinfo limit" in str(err.errors["KA0010"])
    assert len(fake_scrape) == 1
    assert fake_scrape[0]["code"] == "UAE101"


@pytest.mark.parametrize("format", ["wide", "long"])
def test_get_data_many_same_dimension_rejected_before_http(
        tmp_data_dir, fake_scrape, no_http_session, format):
    with pytest.raises(PartialDataError) as excinfo:
        get_data_many(
            ["NT5C01"], rows=["2015", "2016"], columns="2017",
            data_dir=tmp_data_dir, session=no_http_session,
            format=format)
    err = excinfo.value
    assert err.failed == ["NT5C01"]
    assert isinstance(err.errors["NT5C01"], ValidationError)
    assert "multiple axis levels" in str(err.errors["NT5C01"])
    assert fake_scrape == []
    assert no_http_session.calls == []


def test_get_data_many_long_format(tmp_data_dir, fake_scrape,
                                   no_http_session):
    # The fixture inventories share no member code between NT5C01 and
    # KA0010, so give KA0010 the two members the query needs (as a
    # refreshed inventory would) — this keeps the test about format
    # threading, not about inventory overlap.
    members_path = tmp_data_dir / "members.csv"
    with open(members_path, "a", encoding="utf-8") as f:
        f.write("KA0010,Időszak,,2015,2015. év,,0\n")
        f.write("KA0010,Mutatók,,NTAC001,"
                "Népesség száma január 1-jén (fő),,0\n")
    out = get_data_many(
        ["NT5C01", "KA0010"], rows="2015", columns="NTAC001",
        data_dir=tmp_data_dir, session=no_http_session,
        format="long")
    assert out["NT5C01"].attrs["format"] == "long"
    assert len(out["NT5C01"]) == 1
    assert list(out["NT5C01"]["Időszak"]) == ["2015. év"]
    assert list(out["NT5C01"]["Időszak_period"]) == [2015]
    assert list(out["NT5C01"]["value"]) == [42]
    assert out["KA0010"].attrs["format"] == "long"
    assert len(out["KA0010"]) == 1
    assert list(out["KA0010"]["value"]) == [42]


def test_get_data_many_bad_cube_specs_raise_before_http(
        tmp_data_dir, fake_scrape, no_http_session):
    for bad in ([], ["NT5C01", "NT5C01"], "NT5C01", [""], [None]):
        with pytest.raises(ValidationError):
            get_data_many(bad, rows="2015", columns="NTAC001",
                          data_dir=tmp_data_dir,
                          session=no_http_session)
    assert fake_scrape == []
    assert no_http_session.calls == []


def test_get_data_many_malformed_axes_raise_before_http(
        tmp_data_dir, fake_scrape, no_http_session):
    with pytest.raises(ValidationError):
        get_data_many(["NT5C01", "KA0010"], rows="", columns="NTAC001",
                      data_dir=tmp_data_dir, session=no_http_session)
    assert fake_scrape == []


def test_get_data_many_bad_format_raises_before_http(
        tmp_data_dir, fake_scrape, no_http_session):
    with pytest.raises(ValidationError, match="format must be"):
        get_data_many(["NT5C01"], rows="2015", columns="NTAC001",
                      data_dir=tmp_data_dir, session=no_http_session,
                      format="tidy")
    assert fake_scrape == []


def test_get_data_many_exported():
    import kshstatinfo

    assert "get_data_many" in kshstatinfo.__all__
    assert "PartialDataError" in kshstatinfo.__all__
    assert kshstatinfo.get_data_many is get_data_many
    assert kshstatinfo.PartialDataError is PartialDataError
