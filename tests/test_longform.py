"""Long (tidy) output (kshstatinfo.longform) and get_data(format=)."""
import pandas as pd
import pytest

import kshstatinfo.api as api_mod
from conftest import FakeSession, fixture_bytes
from kshstatinfo import get_data
from kshstatinfo.errors import ScrapingError, ValidationError
from kshstatinfo.longform import period_of, to_long
from kshstatinfo.scraper import _read_print, clean_result


def test_period_of():
    assert period_of("2015") == 2015
    assert isinstance(period_of("2015"), int)
    assert period_of("2020-N3") == "2020Q3"
    assert period_of("2020-F1") == "2020H1"
    assert period_of("2021-05") == "2021-05"
    assert period_of("2024-0106") == "2024-01:2024-06"
    assert period_of("2024-0112") == "2024-01:2024-12"
    assert period_of("banana") == "banana"


def _nt5_wide(tmp_data_dir):
    """The print_type0 fixture as get_data() would return it (wide)."""
    raw = fixture_bytes("print_type0.raw")
    df = clean_result(_read_print(raw, "text/plain; charset=windows-1250"))
    df.attrs["cube"] = "NT5C01"
    df.attrs["cube_title"] = "A továbbszámított népesség száma járások szerint 2015-től"
    df.attrs["rows"] = [["2015", "2016"], ["N101_1", "N101_2"]]
    df.attrs["columns"] = [["NTAC001"]]
    df.attrs["row_dimensions"] = [["Időszak"], ["Nem"]]
    df.attrs["column_dimensions"] = [["Mutatók"]]
    df.attrs["cells"] = 4
    return df


def test_to_long_nt5_fixture(tmp_data_dir):
    wide = _nt5_wide(tmp_data_dir)
    long = to_long(wide, data_dir=tmp_data_dir)
    # One row per cell: 4 wide rows x 1 value column.
    assert len(long) == 4
    assert list(long.columns) == [
        "Időszak", "Időszak_code", "Időszak_period",
        "Nem", "Nem_code",
        "Mutatók", "Mutatók_code", "value"]
    # Merged-cell NaNs are forward-filled: both 2015 rows say 2015.
    assert list(long["Időszak"]) == [
        "2015. év", "2015. év", "2016. év", "2016. év"]
    assert list(long["Időszak_code"]) == ["2015", "2015", "2016", "2016"]
    assert list(long["Időszak_period"]) == [2015, 2015, 2016, 2016]
    assert list(long["Nem"]) == ["Férfi", "Nő", "Férfi", "Nő"]
    assert list(long["Nem_code"]) == ["N101_1", "N101_2", "N101_1", "N101_2"]
    assert set(long["Mutatók"]) == {
        "Népesség száma január 1-jén (fő)"}
    assert set(long["Mutatók_code"]) == {"NTAC001"}
    assert list(long["value"]) == [4687436, 5128422, 4678478, 5101174]
    # The live test's expected values, one row per cell.
    assert long.attrs["cube"] == "NT5C01"
    assert long.attrs["format"] == "long"
    assert long.attrs["cells"] == 4


def test_to_long_crossjoin_positional(tmp_data_dir):
    """Two column levels: value columns map by product order, not headers."""
    wide = pd.DataFrame({
        "Időszak": ["2015. év"],
        "v1": [1], "v2": [2], "v3": [3], "v4": [4],
    })
    wide.attrs.update({
        "cube": "NT5C01",
        "rows": [["2015"]],
        "columns": [["NTAC001", "NTAC003"], ["N101_1", "N101_2"]],
        "row_dimensions": [["Időszak"]],
        "column_dimensions": [["Mutatók"], ["Nem"]],
        "cells": 4,
    })
    long = to_long(wide, data_dir=tmp_data_dir)
    assert len(long) == 4
    # Product order: (NTAC001, N101_1), (NTAC001, N101_2),
    # (NTAC003, N101_1), (NTAC003, N101_2).
    assert list(long["Mutatók_code"]) == [
        "NTAC001", "NTAC001", "NTAC003", "NTAC003"]
    assert list(long["Nem_code"]) == ["N101_1", "N101_2", "N101_1", "N101_2"]
    assert list(long["Mutatók"]) == [
        "Népesség száma január 1-jén (fő)",
        "Népesség száma január 1-jén (fő)",
        "Évközepi népesség száma (fő)",
        "Évközepi népesség száma (fő)"]
    assert list(long["value"]) == [1, 2, 3, 4]


def test_to_long_keeps_nan_values(tmp_data_dir):
    wide = _nt5_wide(tmp_data_dir)
    wide.iloc[0, 2] = float("nan")
    long = to_long(wide, data_dir=tmp_data_dir)
    assert len(long) == 4
    assert pd.isna(long["value"].iloc[0])


def test_to_long_needs_attrs(tmp_data_dir):
    df = pd.DataFrame({"a": [1]})
    with pytest.raises(ValidationError, match="metadata"):
        to_long(df, data_dir=tmp_data_dir)


def test_to_long_column_count_mismatch(tmp_data_dir):
    wide = _nt5_wide(tmp_data_dir)
    # Drop the only value column: the positional mapping no longer holds.
    wide = wide.drop(columns=["Népesség száma január 1-jén (fő)"])
    with pytest.raises(ScrapingError, match="value columns"):
        to_long(wide, data_dir=tmp_data_dir)


def test_to_long_unknown_row_name_kept(tmp_data_dir):
    wide = _nt5_wide(tmp_data_dir)
    wide.iloc[0, 0] = "2099. év"  # not in the fixture inventory
    long = to_long(wide, data_dir=tmp_data_dir)
    assert long["Időszak"].iloc[0] == "2099. év"
    assert pd.isna(long["Időszak_code"].iloc[0])


# ------------------------------------------------------- get_data(format=)

@pytest.fixture()
def fake_scrape_fixture(monkeypatch, tmp_data_dir):
    def _fake(code, column, row, base=None, timeout=None, session=None,
              print_type=None, retries=None):
        return _nt5_wide(tmp_data_dir)

    monkeypatch.setattr(api_mod, "scrape", _fake)


def test_get_data_long(tmp_data_dir, fake_scrape_fixture):
    df = get_data("NT5C01", rows=[["2015", "2016"], ["N101_1", "N101_2"]],
                  columns="NTAC001", data_dir=tmp_data_dir,
                  session=FakeSession([]), format="long")
    assert len(df) == 4
    assert df.attrs["format"] == "long"
    assert list(df["value"]) == [4687436, 5128422, 4678478, 5101174]
    assert list(df["Időszak_period"]) == [2015, 2015, 2016, 2016]


def test_get_data_wide_is_default(tmp_data_dir, fake_scrape_fixture):
    df = get_data("NT5C01", rows=[["2015", "2016"], ["N101_1", "N101_2"]],
                  columns="NTAC001", data_dir=tmp_data_dir,
                  session=FakeSession([]))
    assert list(df.columns) == [
        "Időszak", "Nem", "Népesség száma január 1-jén (fő)"]
    assert "format" not in df.attrs  # wide output is unchanged from 0.4.0


def test_get_data_bad_format(tmp_data_dir, fake_scrape_fixture):
    with pytest.raises(ValidationError, match="format must be"):
        get_data("NT5C01", rows="2015", columns="NTAC001",
                 data_dir=tmp_data_dir, session=FakeSession([]),
                 format="yearly")


def test_to_long_attrs_shape_validated(tmp_data_dir):
    wide = _nt5_wide(tmp_data_dir)
    wide.attrs["columns"] = "NTAC001"  # string, not list of levels
    with pytest.raises(ValidationError):
        to_long(wide, data_dir=tmp_data_dir)
    wide = _nt5_wide(tmp_data_dir)
    wide.attrs["column_dimensions"] = []
    with pytest.raises(ValidationError):
        to_long(wide, data_dir=tmp_data_dir)
    wide = _nt5_wide(tmp_data_dir)
    wide.attrs["row_dimensions"] = [["Időszak"], ["Időszak"]]
    with pytest.raises(ValidationError):
        to_long(wide, data_dir=tmp_data_dir)
