"""Axis normalisation and structural validation (all local, no HTTP)."""
import pytest

from kshstatinfo.errors import ValidationError
from kshstatinfo.validate import estimate_cells, normalize_axis, validate_resolved


def R(code, dim):
    return (code, dim)


# --- normalize_axis --------------------------------------------------------

def test_single_string_is_one_level():
    assert normalize_axis("[NTAC001]", "rows") == [["[NTAC001]"]]


def test_flat_list_is_one_level():
    assert normalize_axis(["[2015]", "[2016]"], "rows") == [["[2015]", "[2016]"]]


def test_list_of_lists_kept():
    assert normalize_axis(
        [["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]], "rows"
    ) == [["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]]


def test_tuple_accepted():
    assert normalize_axis(("[2015]", "[2016]"), "rows") == [["[2015]", "[2016]"]]


@pytest.mark.parametrize("bad", [None, 42, 3.5, {"a": 1}, [], "", "   ", [[]], ["[2015]", []]])
def test_malformed_axes_raise(bad):
    with pytest.raises(ValidationError):
        normalize_axis(bad, "rows")


def test_mixed_string_and_list_raises():
    with pytest.raises(ValidationError, match="mixes"):
        normalize_axis(["[2015]", ["[N101_1]"]], "rows")


def test_non_string_member_raises():
    with pytest.raises(ValidationError):
        normalize_axis([2015, 2016], "rows")


# --- estimate_cells ----------------------------------------------------------

def test_estimate_cells():
    assert estimate_cells([[R("a", "D")]], [[R("b", "E")]]) == 1
    assert estimate_cells(
        [[R("a", "D"), R("b", "D")], [R("c", "F")]],
        [[R("d", "E"), R("e", "E"), R("f", "E")]],
    ) == 2 * 1 * 3


# --- validate_resolved ---------------------------------------------------------

def test_valid_query_passes():
    rows = [[R("2015", "Időszak"), R("2016", "Időszak")], [R("N101_1", "Nem")]]
    cols = [[R("NTAC001", "Mutatók")]]
    assert validate_resolved(rows, cols) == 2


def test_duplicate_member_in_axis_raises():
    rows = [[R("2015", "Időszak"), R("2015", "Időszak")]]
    with pytest.raises(ValidationError, match="Duplicate member '2015'"):
        validate_resolved(rows, [[R("NTAC001", "Mutatók")]])


def test_duplicate_across_levels_raises():
    rows = [[R("2015", "Időszak")], [R("2015", "Időszak")]]
    with pytest.raises(ValidationError, match="Duplicate member"):
        validate_resolved(rows, [[R("NTAC001", "Mutatók")]])


def test_mixed_dimensions_in_one_level_raises():
    rows = [[R("2015", "Időszak"), R("N101_1", "Nem")]]
    with pytest.raises(ValidationError, match="mixes members of different"):
        validate_resolved(rows, [[R("NTAC001", "Mutatók")]])


def test_same_dimension_on_rows_and_columns_raises():
    rows = [[R("2015", "Időszak"), R("2016", "Időszak")]]
    cols = [[R("2017", "Időszak")]]
    with pytest.raises(ValidationError, match="multiple axis levels"):
        validate_resolved(rows, cols)


def test_same_dimension_in_two_row_levels_raises():
    rows = [[R("2015", "Időszak")], [R("2016", "Időszak")]]
    with pytest.raises(ValidationError, match="multiple axis levels"):
        validate_resolved(rows, [[R("NTAC001", "Mutatók")]])


def test_same_dimension_in_two_column_levels_raises():
    cols = [[R("2015", "Időszak")], [R("2016", "Időszak")]]
    with pytest.raises(ValidationError, match="multiple axis levels"):
        validate_resolved([[R("NTAC001", "Mutatók")]], cols)


def test_known_member_pins_level_for_repeated_dimension_check():
    # An unknown member does not hide the known member's dimension.
    rows = [[R("2015", "Időszak"), R("XXXX", "")]]
    cols = [[R("2016", "Időszak")]]
    with pytest.raises(ValidationError, match="multiple axis levels"):
        validate_resolved(rows, cols)


def test_duplicate_member_across_axes_raises():
    with pytest.raises(ValidationError, match="Duplicate member 'XXXX'"):
        validate_resolved([[R("XXXX", "")]], [[R("XXXX", "")]])


def test_unknown_members_exempt_from_dimension_check():
    # allow_unknown members have dimension "" — they cannot be checked,
    # but still count for duplicates and the cell estimate.
    rows = [[R("XXXX", ""), R("YYYY", "")]]
    assert validate_resolved(rows, [[R("NTAC001", "Mutatók")]]) == 2


def test_cell_limit_raises():
    # 300 x 200 = 60,000 > 40,000.
    rows = [[R(f"r{i}", "D") for i in range(300)]]
    cols = [[R(f"c{i}", "E") for i in range(200)]]
    with pytest.raises(ValidationError, match="exceed the Statinfo limit"):
        validate_resolved(rows, cols)


def test_cell_limit_boundary_ok():
    rows = [[R(f"r{i}", "D") for i in range(200)]]
    cols = [[R(f"c{i}", "E") for i in range(200)]]
    assert validate_resolved(rows, cols) == 40_000
