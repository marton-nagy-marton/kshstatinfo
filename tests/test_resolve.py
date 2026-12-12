"""Name/code resolution: exact, substring, ambiguous, unknown."""
import pytest

from kshstatinfo.errors import (
    AmbiguousCubeError,
    AmbiguousMemberError,
    UnknownCubeError,
    UnknownMemberError,
)
from kshstatinfo.resolve import resolve_cube, resolve_member


# --- cubes ---------------------------------------------------------------

def test_resolve_cube_exact_code(cubes_df):
    assert resolve_cube("NT5C01", cubes_df) == "NT5C01"


def test_resolve_cube_exact_title(cubes_df):
    title = "A továbbszámított népesség száma járások szerint 2015-től"
    assert resolve_cube(title, cubes_df) == "NT5C01"


def test_resolve_cube_unambiguous_substring_title(cubes_df):
    assert resolve_cube("járások szerint 2015-től", cubes_df) == "NT5C01"


def test_resolve_cube_ambiguous_title_raises(cubes_df):
    # Both NT5C01 and NT6C01 carry "járások szerint" in the title.
    with pytest.raises(AmbiguousCubeError, match="matches 2 cubes"):
        resolve_cube("járások szerint", cubes_df)


def test_resolve_cube_unknown_code_raises_with_closest(cubes_df):
    with pytest.raises(UnknownCubeError, match="not in the cube inventory"):
        resolve_cube("NT5C99", cubes_df)


def test_resolve_cube_unknown_code_allow_unknown_warns(cubes_df):
    with pytest.warns(UserWarning, match="not in the inventory"):
        assert resolve_cube("NT5C99", cubes_df, allow_unknown=True) == "NT5C99"


def test_resolve_cube_unknown_name_raises(cubes_df):
    with pytest.raises(UnknownCubeError):
        resolve_cube("nonsense cube that does not exist", cubes_df)


@pytest.mark.parametrize("code", [
    "FE0A01_W", "YE308_G", "YE4011_T",  # underscore-suffixed codes
    "LA101", "TA2025", "LG2001TT", "GPEC071",  # other observed shapes
])
def test_resolve_cube_unknown_suffixed_code_allow_unknown(cubes_df, code):
    # Regression: these shapes must be recognised as cube codes so
    # allow_unknown passes them through instead of raising.
    with pytest.warns(UserWarning, match="not in the inventory"):
        assert resolve_cube(code, cubes_df, allow_unknown=True) == code


def test_resolve_cube_exact_suffixed_code():
    import pandas as pd
    df = pd.DataFrame([
        {"theme_code": "ADBA", "theme_name": "t",
         "cube_code": "FE0A01_W", "cube_title": "W title"},
        {"theme_code": "ADBA", "theme_name": "t",
         "cube_code": "FO1B06", "cube_title": "bare"},
        {"theme_code": "ADBA", "theme_name": "t",
         "cube_code": "FO1B06_W", "cube_title": "suffixed"},
    ])
    assert resolve_cube("FE0A01_W", df) == "FE0A01_W"
    assert resolve_cube("FO1B06", df) == "FO1B06"
    assert resolve_cube("FO1B06_W", df) == "FO1B06_W"


# --- members ---------------------------------------------------------------

def test_resolve_member_exact_code(nt5_members):
    assert resolve_member("NTAC001", nt5_members) == ("NTAC001", "Mutatók")


def test_resolve_member_bracketed_code(nt5_members):
    assert resolve_member("[NTAC001]", nt5_members) == ("NTAC001", "Mutatók")


def test_resolve_member_exact_name(nt5_members):
    code, dim = resolve_member("Népesség száma január 1-jén (fő)", nt5_members)
    assert code == "NTAC001" and dim == "Mutatók"


def test_resolve_member_year_code(nt5_members):
    assert resolve_member("2015", nt5_members) == ("2015", "Időszak")


def test_resolve_member_unambiguous_substring_name(nt5_members):
    code, dim = resolve_member("január 1-jén", nt5_members)
    assert code == "NTAC001"


def test_resolve_member_ambiguous_substring_raises(nt5_members):
    # "népesség száma" occurs in both Mutatók names.
    with pytest.raises(AmbiguousMemberError, match="matches 2 members"):
        resolve_member("népesség száma", nt5_members)


def test_resolve_member_unknown_raises_with_hint(nt5_members):
    with pytest.raises(UnknownMemberError, match="not in the member inventory"):
        resolve_member("NTAC999", nt5_members)


def test_resolve_member_unknown_allow_unknown_warns(nt5_members):
    with pytest.warns(UserWarning, match="not in the inventory"):
        code, dim = resolve_member("NTAC999", nt5_members, allow_unknown=True)
    assert code == "NTAC999" and dim == ""


def test_resolve_member_empty_raises(nt5_members):
    with pytest.raises(UnknownMemberError):
        resolve_member("  ", nt5_members)


def test_resolve_bracket_containing_inventory_code():
    # 18 bundled codes contain "]@[" (EB102_W family); the resolver
    # must accept its own inventory codes, bare and MDX-bracketed.
    import pandas as pd
    from kshstatinfo.errors import ValidationError
    from kshstatinfo.resolve import resolve_member
    df = pd.DataFrame([{
        "cube_code": "EB102_W", "dimension_name": "Kivitelező székhelye",
        "dimension_code": "", "member_code": "TERU_EB1]@[064_01",
        "member_name": "Közép-Magyarország (Budapest, Pest megye)",
        "parent_code": "TERU_EB1_TOTAL", "depth": "1"}])
    assert resolve_member("TERU_EB1]@[064_01", df) == (
        "TERU_EB1]@[064_01", "Kivitelező székhelye")
    assert resolve_member("[TERU_EB1]@[064_01]", df) == (
        "TERU_EB1]@[064_01", "Kivitelező székhelye")
    with pytest.raises(ValidationError):
        resolve_member("[NOPE]@[064_01]", df)
