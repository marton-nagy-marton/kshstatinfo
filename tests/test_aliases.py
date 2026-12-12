"""Dimension aliases, folded matching, cube_info()."""
import json

import pytest

from kshstatinfo import cube_info, get_data, query_member_inventory
from kshstatinfo.errors import (
    AmbiguousMemberError,
    UnknownCubeError,
    UnknownMemberError,
)
from kshstatinfo.naming import (
    canonical_of,
    dimension_names_for,
    is_canonical,
)
from kshstatinfo.resolve import resolve_member


def test_registry():
    assert dimension_names_for("geo") == [
        "Terület", "Terület kistérséggel'08", "Szolgáltatás helye"]
    assert dimension_names_for("sex") == ["Nem", "Nemek"]
    assert dimension_names_for("time") == ["Időszak"]
    assert dimension_names_for("Terület") == ["Terület"]
    assert is_canonical("GEO") and is_canonical("time")
    assert not is_canonical("Terület")
    assert canonical_of("Terület") == "geo"
    assert canonical_of("Nem") == "sex"
    assert canonical_of("Időszak") == "time"
    assert canonical_of("Mutatók") == "indicator"
    assert canonical_of("Korcsoport") == "age"
    assert canonical_of("Ország") == "country"
    assert canonical_of("Valami más") is None
    assert "TEÁOR'08 és összevont szakágazatok" in dimension_names_for(
        "teaor")


def test_query_member_inventory_canonical_dimension(tmp_data_dir):
    df = query_member_inventory("NT5C01", dimension="geo",
                                data_dir=tmp_data_dir)
    assert list(df["dimension_name"].unique()) == ["Terület"]
    assert list(df["member_code"]) == ["TERU_T150B_TOTAL"]
    # Diacritic-insensitive literal dimension name.
    df2 = query_member_inventory("NT5C01", dimension="Terulet",
                                 data_dir=tmp_data_dir)
    assert df2.equals(df)
    df3 = query_member_inventory("NT5C01", dimension="sex",
                                 data_dir=tmp_data_dir)
    assert set(df3["member_code"]) == {"N101_TOTAL", "N101_1", "N101_2"}
    df4 = query_member_inventory("YE1A02", dimension="teaor",
                                 data_dir=tmp_data_dir)
    assert len(df4) == 1
    assert df4.iloc[0]["member_code"] == "Y059M_TOTAL"
    # Folded query substring.
    df5 = query_member_inventory("NT5C01", query="ferfi",
                                 data_dir=tmp_data_dir)
    assert list(df5["member_code"]) == ["N101_1"]


def test_folded_member_matching(members_df):
    nt5 = members_df[members_df["cube_code"] == "NT5C01"]
    assert resolve_member("ferfi", nt5) == ("N101_1", "Nem")
    assert resolve_member("FÉRFI", nt5) == ("N101_1", "Nem")
    assert resolve_member("nepesseg szama januar 1-jen (fo)", nt5) == (
        "NTAC001", "Mutatók")


def test_folded_cube_title_matching(cubes_df):
    from kshstatinfo.resolve import resolve_cube
    code = resolve_cube(
        "a tovabbszamitott nepesseg szama jarasok szerint 2015-tol",
        cubes_df)
    assert code == "NT5C01"


def test_ambiguity_candidates_carry_canonical_label(members_df):
    nt5 = members_df[members_df["cube_code"] == "NT5C01"]
    with pytest.raises(AmbiguousMemberError) as exc:
        resolve_member("Mindösszesen", nt5)
    msg = str(exc.value)
    assert "[sex]" in msg and "[geo]" in msg and "[age]" in msg
    assert "N101_TOTAL (Nem [sex]: Mindösszesen Nem)" in msg


def test_cube_info_nt5(tmp_data_dir):
    info = cube_info("NT5C01", data_dir=tmp_data_dir)
    assert info["cube"] == "NT5C01"
    assert info["cube_title"].startswith("A továbbszámított")
    assert info["theme_code"] == "AAAB"
    assert info["members"] == 10
    dims = {d["name"]: d for d in info["dimensions"]}
    assert dims["Időszak"]["canonical"] == "time"
    assert dims["Időszak"]["members"] == 3
    assert dims["Időszak"]["top_level"] == 3
    assert dims["Nem"]["canonical"] == "sex"
    assert dims["Nem"]["members"] == 3
    assert dims["Nem"]["max_depth"] == 1
    assert dims["Terület"]["canonical"] == "geo"
    assert dims["Mutatók"]["canonical"] == "indicator"
    assert dims["Korcsoport"]["canonical"] == "age"
    assert info["time"] == {
        "min_year": 2015, "max_year": 2017, "granularity": ["year"]}
    assert info["last_check"] is None


def test_cube_info_ka0010_granularities(tmp_data_dir):
    info = cube_info("KA0010", data_dir=tmp_data_dir)
    assert info["time"]["min_year"] == 1999
    assert info["time"]["max_year"] == 2006
    assert info["time"]["granularity"] == [
        "year", "half-year", "cumulative"]


def test_cube_info_with_manifest(tmp_data_dir):
    manifest = {"cubes": {"NT5C01": {
        "checked_at": "2026-12-10T10:00:00+00:00", "status": "ok",
        "members": 10, "dims": 5, "seconds": 12.5,
        "fingerprint": None}}, "themes": {}}
    (tmp_data_dir / "inventory_manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    info = cube_info("NT5C01", data_dir=tmp_data_dir)
    assert info["last_check"]["status"] == "ok"
    assert info["last_check"]["members"] == 10


def test_cube_info_unknown_cube(tmp_data_dir):
    with pytest.raises(UnknownCubeError):
        cube_info("NT5C99", data_dir=tmp_data_dir)


def test_dimension_registry_returns_deep_copy():
    from kshstatinfo.naming import dimension_registry
    reg = dimension_registry()
    reg["geo"].append("HACKED_DIM")
    assert "HACKED_DIM" not in dimension_names_for("geo")
    assert canonical_of("HACKED_DIM") is None
