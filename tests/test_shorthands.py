"""total / all shorthands and allow_compiled in get_data()."""
import warnings

import pandas as pd
import pytest

import kshstatinfo.api as api_mod
from conftest import FakeSession
from kshstatinfo import get_data
from kshstatinfo.codes import years
from kshstatinfo.errors import (
    AmbiguousMemberError,
    UnknownMemberError,
    ValidationError,
)


@pytest.fixture()
def fake_scrape(monkeypatch):
    calls = []

    def _fake(code, column, row, base=None, timeout=None, session=None,
              print_type=None, retries=None):
        calls.append({"code": code, "column": column, "row": row})
        return pd.DataFrame({"a": [1]})

    monkeypatch.setattr(api_mod, "scrape", _fake)
    return calls


def _get(tmp_data_dir, fake_scrape, **kw):
    kw.setdefault("session", FakeSession([]))
    kw.setdefault("data_dir", tmp_data_dir)
    return get_data(**kw)


# ------------------------------------------------------------------ total

def test_total_pinned_by_sibling(tmp_data_dir, fake_scrape):
    _get(tmp_data_dir, fake_scrape, cube="NT5C01",
         rows=["N101_1", "total"], columns="NTAC001")
    assert fake_scrape[0]["row"] == [["[N101_1]", "[N101_TOTAL]"]]
    # Case-insensitive.
    _get(tmp_data_dir, fake_scrape, cube="NT5C01",
         rows=["N101_1", "TOTAL"], columns="NTAC001")
    assert fake_scrape[1]["row"] == [["[N101_1]", "[N101_TOTAL]"]]


def test_total_bare_single_total_dimension(tmp_data_dir, fake_scrape):
    # YE1A02 has exactly one TOTAL-bearing dimension (its TEÁOR one).
    _get(tmp_data_dir, fake_scrape, cube="YE1A02",
         rows="total", columns="YEAA001")
    assert fake_scrape[0]["row"] == [["[Y059M_TOTAL]"]]


def test_total_bare_ambiguous(tmp_data_dir, fake_scrape):
    # NT5C01 has three TOTAL-bearing dimensions (Nem, Korcsoport, Terület).
    with pytest.raises(AmbiguousMemberError, match="TOTAL members"):
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows="total", columns="NTAC001")
    assert fake_scrape == []


def test_total_dimension_without_total(tmp_data_dir, fake_scrape):
    # Időszak has no TOTAL member.
    with pytest.raises(UnknownMemberError, match="has no TOTAL member"):
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows=["2015", "total"], columns="NTAC001")
    assert fake_scrape == []


def test_total_cube_without_any_total(tmp_data_dir, fake_scrape):
    # UAE101 has no TOTAL member in any dimension (its NG== row is
    # an aggregate label, not a TOTAL member).
    with pytest.raises(UnknownMemberError, match="No dimension"):
        _get(tmp_data_dir, fake_scrape, cube="UAE101",
             rows="total", columns="UAEE101")
    assert fake_scrape == []


def test_total_mixed_dimensions_in_level(tmp_data_dir, fake_scrape):
    with pytest.raises(AmbiguousMemberError, match="mixes members"):
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows=["2015", "N101_1", "total"], columns="NTAC001")
    assert fake_scrape == []


# -------------------------------------------------------------------- all

def test_all_expands_top_level(tmp_data_dir, fake_scrape):
    _get(tmp_data_dir, fake_scrape, cube="NT5C01",
         rows=["2015", "all"], columns="NTAC001")
    # All top-level Időszak members, in inventory order.
    assert fake_scrape[0]["row"] == [["[2015]", "[2016]", "[2017]"]]


def test_all_excludes_already_listed(tmp_data_dir, fake_scrape):
    _get(tmp_data_dir, fake_scrape, cube="NT5C01",
         rows=["2015", "2016", "all"], columns="NTAC001")
    assert fake_scrape[0]["row"] == [["[2015]", "[2016]", "[2017]"]]


def test_all_case_insensitive(tmp_data_dir, fake_scrape):
    _get(tmp_data_dir, fake_scrape, cube="NT5C01",
         rows=["2015", "ALL"], columns="NTAC001")
    assert fake_scrape[0]["row"] == [["[2015]", "[2016]", "[2017]"]]


def test_all_bare_needs_one_dimension(tmp_data_dir, fake_scrape):
    with pytest.raises(AmbiguousMemberError, match="'all' needs a dimension"):
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows="all", columns="NTAC001")
    assert fake_scrape == []


def test_all_only_top_level(tmp_data_dir, fake_scrape):
    # LD1A01's Nemek has a TOTAL + Férfi/Nő at depth 0; "all" takes
    # all three top-level members (the total included — it is a
    # top-level member like any other).
    _get(tmp_data_dir, fake_scrape, cube="LD1A01",
         rows=["L176_1", "all"], columns="LDBA001")
    assert fake_scrape[0]["row"] == [
        ["[L176_1]", "[L176A_TOTAL]", "[L176_2]"]]


# --------------------------------------------------------- allow_compiled

def test_compiled_years_warn_and_proceed(tmp_data_dir, fake_scrape):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows=years(2018, 2019), columns="NTAC001")
    assert fake_scrape[0]["row"] == [["[2018]", "[2019]"]]
    assert any("Compiled member code" in str(w.message) for w in caught)


def test_compiled_years_strict(tmp_data_dir, fake_scrape):
    with pytest.raises(UnknownMemberError, match="allow_compiled=True"):
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows=years(2018, 2019), columns="NTAC001",
             allow_compiled=False)
    assert fake_scrape == []


def test_compiled_years_in_inventory_no_warning(tmp_data_dir, fake_scrape):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows=years(2015, 2016), columns="NTAC001")
    assert fake_scrape[0]["row"] == [["[2015]", "[2016]"]]


def test_allow_unknown_does_not_force_compiled_strict(tmp_data_dir,
                                                      fake_scrape):
    # allow_compiled=False still raises even with allow_unknown=True.
    with pytest.raises(UnknownMemberError):
        _get(tmp_data_dir, fake_scrape, cube="NT5C01",
             rows=years(2018, 2019), columns="NTAC001",
             allow_unknown=True, allow_compiled=False)
    assert fake_scrape == []
