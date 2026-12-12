"""Tree navigation (kshstatinfo.tree): pure inventory reads."""
import shutil

import pandas as pd
import pytest

from kshstatinfo.errors import (
    AmbiguousMemberError,
    UnknownCubeError,
    UnknownMemberError,
)
from kshstatinfo.tree import (
    ancestors,
    children,
    descendants,
    leaves,
    parent,
    siblings,
    subtree,
)


def test_nt5_nem_tree(tmp_data_dir):
    assert children("NT5C01", "N101_TOTAL", data_dir=tmp_data_dir) == [
        "N101_1", "N101_2"]
    # By name, and with the canonical dimension alias.
    assert children("NT5C01", "Mindösszesen Nem",
                    data_dir=tmp_data_dir) == ["N101_1", "N101_2"]
    assert children("NT5C01", "N101_TOTAL", dimension="sex",
                    data_dir=tmp_data_dir) == ["N101_1", "N101_2"]
    assert parent("NT5C01", "N101_1", data_dir=tmp_data_dir) == "N101_TOTAL"
    assert parent("NT5C01", "N101_TOTAL", data_dir=tmp_data_dir) is None
    assert ancestors("NT5C01", "N101_2",
                     data_dir=tmp_data_dir) == ["N101_TOTAL"]
    assert descendants("NT5C01", "N101_TOTAL",
                       data_dir=tmp_data_dir) == ["N101_1", "N101_2"]
    assert leaves("NT5C01", "N101_TOTAL",
                  data_dir=tmp_data_dir) == ["N101_1", "N101_2"]
    assert siblings("NT5C01", "N101_1", data_dir=tmp_data_dir) == ["N101_2"]
    assert siblings("NT5C01", "N101_TOTAL", data_dir=tmp_data_dir) == []


def test_tree_as_dataframe(tmp_data_dir):
    df = children("NT5C01", "N101_TOTAL", data_dir=tmp_data_dir,
                  as_dataframe=True)
    assert list(df["member_code"]) == ["N101_1", "N101_2"]
    assert list(df["member_name"]) == ["Férfi", "Nő"]
    sub = subtree("NT5C01", "N101_TOTAL", data_dir=tmp_data_dir)
    assert list(sub["member_code"]) == ["N101_TOTAL", "N101_1", "N101_2"]
    assert list(sub["depth"]) == ["0", "1", "1"]


def test_tree_unknown_and_ambiguous(tmp_data_dir):
    with pytest.raises(UnknownMemberError):
        children("NT5C01", "N999_9", data_dir=tmp_data_dir)
    # "Mindösszesen" is a substring of three different totals.
    with pytest.raises(AmbiguousMemberError, match="matches 3 members"):
        children("NT5C01", "Mindösszesen", data_dir=tmp_data_dir)
    with pytest.raises(UnknownCubeError):
        children("NT5C99", "N101_TOTAL", data_dir=tmp_data_dir)


@pytest.fixture()
def deep_tree_dir(tmp_path):
    """A synthetic 3-level Terület tree + a flat Időszak dimension."""
    cubes = pd.DataFrame([{
        "theme_code": "ZZZZ", "theme_name": "Teszt",
        "cube_code": "TS1A01", "cube_title": "Teszt kocka"}])
    cubes.to_csv(tmp_path / "cubes.csv", index=False)
    rows = [
        ("TS1A01", "Terület", "T_TOTAL", "Mindösszesen Terület", "", "0"),
        ("TS1A01", "Terület", "064_01",
         "Közép-Magyarország (Budapest, Pest megye)", "T_TOTAL", "1"),
        ("TS1A01", "Terület", "T03_01", "Budapest", "064_01", "2"),
        ("TS1A01", "Terület", "T03_13", "Pest megye", "064_01", "2"),
        ("TS1A01", "Terület", "D_001", "Budapest I. kerület", "T03_01", "3"),
        ("TS1A01", "Terület", "D_002", "Budapest II. kerület", "T03_01", "3"),
        ("TS1A01", "Terület", "D_003", "Budaörs", "T03_13", "3"),
        ("TS1A01", "Időszak", "2020", "2020. év", "", "0"),
        ("TS1A01", "Időszak", "2021", "2021. év", "", "0"),
    ]
    members = pd.DataFrame([{
        "cube_code": c, "dimension_name": d, "dimension_code": "",
        "member_code": m, "member_name": n, "parent_code": p,
        "depth": dep} for c, d, m, n, p, dep in rows])
    members.to_csv(tmp_path / "members.csv", index=False)
    return tmp_path


def test_deep_tree(deep_tree_dir):
    dd = deep_tree_dir
    assert children("TS1A01", "T_TOTAL", data_dir=dd) == ["064_01"]
    assert children("TS1A01", "064_01", data_dir=dd) == ["T03_01", "T03_13"]
    assert children("TS1A01", "T03_01", data_dir=dd) == ["D_001", "D_002"]
    assert children("TS1A01", "D_001", data_dir=dd) == []
    assert parent("TS1A01", "D_003", data_dir=dd) == "T03_13"
    # Breadth-first: region, counties, then districts.
    assert descendants("TS1A01", "T_TOTAL", data_dir=dd) == [
        "064_01", "T03_01", "T03_13", "D_001", "D_002", "D_003"]
    assert ancestors("TS1A01", "D_001", data_dir=dd) == [
        "T03_01", "064_01", "T_TOTAL"]
    assert leaves("TS1A01", "T_TOTAL", data_dir=dd) == [
        "D_001", "D_002", "D_003"]
    assert leaves("TS1A01", "064_01", data_dir=dd) == [
        "D_001", "D_002", "D_003"]
    assert siblings("TS1A01", "T03_13", data_dir=dd) == ["T03_01"]
    assert siblings("TS1A01", "D_002", data_dir=dd) == ["D_001"]
    # A member name resolves, and the geo alias pins the dimension.
    assert children(
        "TS1A01", "Közép-Magyarország (Budapest, Pest megye)",
        dimension="geo", data_dir=dd) == ["T03_01", "T03_13"]
    sub = subtree("TS1A01", "064_01", data_dir=dd)
    assert list(sub["member_code"]) == [
        "064_01", "T03_01", "T03_13", "D_001", "D_002", "D_003"]


def test_districts_of_and_settlements_of(deep_tree_dir):
    from kshstatinfo.codes import districts_of, settlements_of
    dd = deep_tree_dir
    assert districts_of("Pest", cube="TS1A01", data_dir=dd) == ["D_003"]
    assert districts_of("Budapest", cube="TS1A01", data_dir=dd) == [
        "D_001", "D_002"]
    assert settlements_of("D_001", cube="TS1A01", data_dir=dd) == []
    # Cube inference: exactly one cube in the inventory has the county.
    assert districts_of("Pest", data_dir=dd) == ["D_003"]
    with pytest.raises(UnknownMemberError):
        districts_of("Atlantisz", data_dir=dd)


def test_ancestors_orphan_parent_raises(tmp_path):
    pd.DataFrame([{
        "theme_code": "AAAB", "theme_name": "T", "cube_code": "XX1A01",
        "cube_title": "X"}]).to_csv(tmp_path / "cubes.csv", index=False)
    pd.DataFrame([{
        "cube_code": "XX1A01", "dimension_name": "Terület",
        "dimension_code": "", "member_code": "ORPH",
        "member_name": "Orphan", "parent_code": "MISSING_PARENT",
        "depth": "1"}]).to_csv(tmp_path / "members.csv", index=False)
    assert parent("XX1A01", "ORPH", data_dir=tmp_path) == "MISSING_PARENT"
    with pytest.raises(UnknownMemberError, match="MISSING_PARENT"):
        ancestors("XX1A01", "ORPH", data_dir=tmp_path)


def _synthetic_dir(tmp_path, rows):
    cubes = pd.DataFrame([{
        "theme_code": "ZZZZ", "theme_name": "Teszt",
        "cube_code": "TS1A01", "cube_title": "Teszt kocka"}])
    cubes.to_csv(tmp_path / "cubes.csv", index=False)
    pd.DataFrame(rows, columns=[
        "cube_code", "dimension_name", "dimension_code", "member_code",
        "member_name", "parent_code", "depth"]).to_csv(
        tmp_path / "members.csv", index=False)
    return tmp_path


def test_tree_resolution_consistency(tmp_path):
    d = _synthetic_dir(tmp_path, [
        ("TS1A01", "Terület", "", "D", "Dup", "", "0"),
        ("TS1A01", "Terület", "", "D", "Dup", "", "0"),
        ("TS1A01", "Terület", "", "E", "Egyéb", "D", "1"),
    ])
    # Case-insensitive exact code, duplicate identical rows tolerated.
    assert children("TS1A01", "d", data_dir=d) == ["E"]
    # A spec folding to "" is unknown, not "matches everything".
    with pytest.raises(UnknownMemberError):
        children("TS1A01", "´", data_dir=d)
    with pytest.raises(Exception):
        children("TS1A01", "D", data_dir=d, as_dataframe="false")


def test_tree_ancestors_cycle_raises(tmp_path):
    d = _synthetic_dir(tmp_path, [
        ("TS1A01", "Terület", "", "A", "A", "B", "1"),
        ("TS1A01", "Terület", "", "B", "B", "A", "1"),
    ])
    with pytest.raises(UnknownMemberError, match="cycle"):
        ancestors("TS1A01", "A", data_dir=d)


def test_tree_ambiguous_message_capped():
    with pytest.raises(AmbiguousMemberError) as exc:
        children("NT5C01", "a")  # bundled inventory
    assert len(str(exc.value)) < 2000
    assert "and" in str(exc.value) and "more" in str(exc.value)
