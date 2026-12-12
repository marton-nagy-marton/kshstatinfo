"""_parse_axis (MDX axis builder) and build_ssq."""
from kshstatinfo.scraper import _parse_axis, build_ssq


def test_single_member_string():
    assert _parse_axis("[NTAC001]") == "{[NTAC001]}"


def test_single_level_list():
    # Note: the original port joins single-level members with "," (no space).
    assert _parse_axis([["[2015]", "[2016]"]]) == "{[2015],[2016]}"


def test_two_levels_crossjoin():
    assert _parse_axis([["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]]) == (
        "CrossJoin({[2015], [2016]}, {[N101_1], [N101_2]})"
    )


def test_three_levels_nested_crossjoin():
    out = _parse_axis([["[A]"], ["[B]"], ["[C]"]])
    assert out == "CrossJoin({[A]}, CrossJoin({[B]}, {[C]}))"


def test_four_levels():
    out = _parse_axis([["[A]"], ["[B]"], ["[C]"], ["[D]"]])
    assert out == "CrossJoin({[A]}, CrossJoin({[B]}, CrossJoin({[C]}, {[D]})))"
    assert out.count("CrossJoin") == 3


def test_build_ssq_contains_cube_and_mdx():
    ssq = build_ssq(
        "NT5C01", "[NTAC001]",
        [["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]],
    )
    assert ssq.startswith("## Statinfo Saved Query ##\n")
    assert "Cube: NT5C01\n" in ssq
    assert (
        "MDX: SELECT {[NTAC001]} ON COLUMNS, "
        "CrossJoin({[2015], [2016]}, {[N101_1], [N101_2]}) ON ROWS" in ssq
    )
    assert "Language: hu\n" in ssq
