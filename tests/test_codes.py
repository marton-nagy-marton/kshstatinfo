"""Code compilers (kshstatinfo.codes): pure functions, no HTTP."""
import warnings

import pytest

from kshstatinfo.codes import (
    CompiledMember,
    countries,
    counties,
    cumulative_months,
    half_years,
    months,
    parse_teaor_number,
    periods,
    quarters,
    regions,
    sexes,
    teaor,
    teaor_children,
    teaor_level,
    teaor_matches,
    teaor_sections,
    year_range,
    years,
)
from kshstatinfo.errors import (
    AmbiguousMemberError,
    UnknownMemberError,
    ValidationError,
)


# ------------------------------------------------------------------ dates

def test_years_range_and_single():
    assert years(2015, 2017) == ["2015", "2016", "2017"]
    assert years(2020) == ["2020"]
    assert year_range(2020, 2020) == ["2020"]
    assert all(isinstance(c, CompiledMember) for c in years(2015, 2016))


def test_years_reversed_and_non_int():
    with pytest.raises(ValidationError, match="Reversed"):
        years(2020, 2015)
    with pytest.raises(ValidationError, match="integer"):
        years("2015", 2020)
    with pytest.raises(ValidationError, match="integer"):
        years(True, 2020)


def test_quarters_forms():
    assert quarters("2020Q1", "2020Q4") == [
        "2020-N1", "2020-N2", "2020-N3", "2020-N4"]
    assert quarters("2020-Q2", "2020-Q3") == ["2020-N2", "2020-N3"]
    assert quarters((2020, 4), (2021, 1)) == ["2020-N4", "2021-N1"]
    assert quarters("2020q1") == ["2020-N1"]


def test_quarters_invalid():
    with pytest.raises(ValidationError):
        quarters("2020Q5")
    with pytest.raises(ValidationError):
        quarters("2020Q0")
    with pytest.raises(ValidationError):
        quarters((2020, 5))
    with pytest.raises(ValidationError, match="Reversed"):
        quarters("2021Q1", "2020Q1")
    with pytest.raises(ValidationError):
        quarters("2020")


def test_half_years():
    assert half_years("2020H1", "2020H2") == ["2020-F1", "2020-F2"]
    assert half_years("2020F1") == ["2020-F1"]
    assert half_years((2020, 2), (2021, 1)) == ["2020-F2", "2021-F1"]
    with pytest.raises(ValidationError):
        half_years("2020H3")


def test_months():
    assert months("2021-01", "2021-03") == ["2021-01", "2021-02", "2021-03"]
    assert months((2021, 12), (2022, 1)) == ["2021-12", "2022-01"]
    assert months("2021-05") == ["2021-05"]
    with pytest.raises(ValidationError):
        months("2021-13")
    with pytest.raises(ValidationError):
        months("2021-00")
    with pytest.raises(ValidationError, match="Reversed"):
        months("2021-06", "2021-01")


def test_cumulative_months():
    assert cumulative_months(2024, 3) == ["2024-0102", "2024-0103"]
    assert cumulative_months(2024, 12)[-1] == "2024-0112"
    assert len(cumulative_months(2024, 12)) == 11
    with pytest.raises(ValidationError):
        cumulative_months(2024, 1)  # January alone is just "2024-01"
    with pytest.raises(ValidationError):
        cumulative_months(2024, 13)


def test_periods_ranges_and_singles():
    assert periods("2015:2017") == ["2015", "2016", "2017"]
    assert periods("2020Q1:2020Q2") == ["2020-N1", "2020-N2"]
    assert periods("2021-01:2021-02") == ["2021-01", "2021-02"]
    assert periods("2020H1:2020H2") == ["2020-F1", "2020-F2"]
    assert periods("2024-0102:2024-0104") == [
        "2024-0102", "2024-0103", "2024-0104"]
    assert periods("2020") == ["2020"]
    assert periods("2020Q3") == ["2020-N3"]
    assert periods("2021-05") == ["2021-05"]
    assert periods("2024-0103") == ["2024-0103"]
    assert periods("2020H2") == ["2020-F2"]


def test_periods_last_n_years():
    from datetime import date
    current = date.today().year
    assert periods("last 5 years") == [
        str(y) for y in range(current - 4, current + 1)]
    assert periods("Last 1 Year") == [str(current)]


def test_periods_invalid():
    with pytest.raises(ValidationError, match="Mixed-granularity"):
        periods("2020:2020Q4")
    with pytest.raises(ValidationError, match="within one year"):
        periods("2024-0102:2025-0103")
    with pytest.raises(ValidationError, match="Reversed"):
        periods("2024-0106:2024-0102")
    with pytest.raises(ValidationError, match="Unrecognised"):
        periods("banana")
    with pytest.raises(ValidationError):
        periods("last 0 years")


# -------------------------------------------------------------- geography

def test_regions_all_and_names():
    assert regions() == [
        "064_01", "064_02", "064_03", "064_04", "064_05", "064_06",
        "064_07", "064_08", "064_09", "064_11", "064_12"]
    assert regions("Közép-Magyarország") == ["064_01"]
    assert regions("kozep-magyarorszag") == ["064_01"]
    assert regions(["Budapest régió", "Pest régió"]) == ["064_11", "064_12"]
    assert regions("064_03") == ["064_03"]
    with pytest.raises(UnknownMemberError):
        regions("Atlantisz")


def test_counties_all_and_names():
    assert len(counties()) == 22
    assert counties()[0] == "T03_01"
    assert counties()[-1] == "T03_22"
    assert counties("Pest") == ["T03_13"]
    assert counties("Pest megye") == ["T03_13"]
    assert counties("Pest vármegye") == ["T03_13"]
    assert counties("Csongrád") == ["T03_06"]
    assert counties("Csongrad-Csanad") == ["T03_06"]
    assert counties(["Budapest", "T03_02"]) == ["T03_01", "T03_02"]
    with pytest.raises(UnknownMemberError):
        counties("Atlantisz")


# -------------------------------------------------------------------- sex

def test_sexes_canonical():
    assert sexes() == ["N101_1", "N101_2"]
    assert all(isinstance(c, CompiledMember) for c in sexes())
    assert sexes(as_names=True) == ["Férfi", "Nő"]


def test_sexes_cube_aware(tmp_data_dir):
    # NT5C01 has the canonical family; LD1A01 uses L176_1/L176_2.
    assert sexes("NT5C01", data_dir=tmp_data_dir) == ["N101_1", "N101_2"]
    assert sexes("LD1A01", data_dir=tmp_data_dir) == ["L176_1", "L176_2"]
    assert sexes("LD1A01", data_dir=tmp_data_dir, as_names=True) == [
        "Férfi", "Nő"]
    # Codes from the inventory are plain strings, not compiled.
    assert not any(isinstance(c, CompiledMember)
                   for c in sexes("LD1A01", data_dir=tmp_data_dir))


def test_sexes_cube_without_sex_dimension(tmp_data_dir):
    with pytest.raises(UnknownMemberError, match="no sex dimension"):
        sexes("KA0010", data_dir=tmp_data_dir)


# --------------------------------------------------------------- countries

def test_countries_iso_and_names(tmp_data_dir):
    # The bundled tables are shipped in the package data dir; the
    # tmp fixture dir has no countries.csv, so point at the package.
    from kshstatinfo.inventory import bundled_data_dir
    data_dir = bundled_data_dir()
    assert countries("FR", data_dir=data_dir) == "H54_083"
    assert countries("FRA", data_dir=data_dir) == "H54_083"
    assert countries("Franciaország", data_dir=data_dir) == "H54_083"
    assert countries("France", data_dir=data_dir) == "H54_083"
    assert countries("H54_083", data_dir=data_dir) == "H54_083"
    assert countries("HU", data_dir=data_dir) == "H54_001"
    assert countries("Magyarország", data_dir=data_dir) == "H54_001"
    # Historical entries map to ISO 3166-3 codes.
    assert countries("Csehszlovákia", data_dir=data_dir) == "H54_051"
    assert countries("CSK", data_dir=data_dir) == "H54_051"
    assert countries("Szovjetunió", data_dir=data_dir) == "H54_238"


def test_countries_ambiguous_iso(tmp_data_dir):
    from kshstatinfo.inventory import bundled_data_dir
    data_dir = bundled_data_dir()
    # DE is listed twice on the site (Németország + Német
    # Szövetségi Köztársaság): honest ambiguity, not a guess.
    with pytest.raises(AmbiguousMemberError, match="matches 2 entries"):
        countries("DE", data_dir=data_dir)
    # ... but each name resolves on its own.
    assert countries("Német Szövetségi Köztársaság",
                     data_dir=data_dir) == "H54_186"


def test_countries_no_iso_and_unknown(tmp_data_dir):
    from kshstatinfo.inventory import bundled_data_dir
    data_dir = bundled_data_dir()
    # "Korea" is ambiguous North/South and has no ISO code — but it
    # resolves by name, because the site lists it as a member.
    assert countries("Korea", data_dir=data_dir) == "H54_275"
    assert countries("Hontalan vagy ismeretlen",
                     data_dir=data_dir) == "H54_999"
    with pytest.raises(UnknownMemberError):
        countries("Atlantisz", data_dir=data_dir)
    assert countries(["HU", "FR"], data_dir=data_dir) == [
        "H54_001", "H54_083"]
    all_codes = countries(data_dir=data_dir)
    assert len(all_codes) == 279
    assert all_codes[0] == "H54_001"


def test_countries_koreas_distinguished():
    # Country-mapping polish (v0.6.0): the inventory lists all three
    # Koreas, so the two specific ones resolve — only the generic
    # entry stays ambiguous (see the table note for H54_275).
    from kshstatinfo.inventory import bundled_data_dir
    data_dir = bundled_data_dir()
    assert countries("Dél-Korea", data_dir=data_dir) == "H54_057"
    assert countries("Észak-Korea", data_dir=data_dir) == "H54_070"
    assert countries("Korea", data_dir=data_dir) == "H54_275"


def test_countries_other_duplicate_isos_are_genuine():
    # The remaining duplicate ISO codes are all genuine site/ISO
    # facts, not builder bugs: CS is an ISO code reused across eras
    # (Czechoslovakia, then Serbia and Montenegro), TF is one
    # territory under two site names, GE is a historic code reused
    # by Georgia, SK is historic Sikkim vs Slovakia. ISO lookup
    # raises honestly; each Hungarian name resolves on its own.
    from kshstatinfo.inventory import bundled_data_dir
    data_dir = bundled_data_dir()
    cases = {
        "CS": [("H54_051", "Csehszlovákia"),
               ("H54_231", "Szerbia és Montenegró")],
        "TF": [("H54_079", "Francia Déli- és Antarktiszi-Területek"),
               ("H54_080", "Francia Déli Területek")],
        "GE": [("H54_089", "Gilbert- és Ellice-szigetek"),
               ("H54_093", "Grúzia")],
        "SK": [("H54_220", "Szikkim"),
               ("H54_234", "Szlovákia")],
    }
    for iso, entries in cases.items():
        with pytest.raises(AmbiguousMemberError) as excinfo:
            countries(iso, data_dir=data_dir)
        for code, name in entries:
            assert code in str(excinfo.value)
            assert countries(name, data_dir=data_dir) == code


def test_countries_no_iso_entries():
    # Every entry without an ISO code resolves by name only, and the
    # set is exactly the eight the builder documents (four US
    # Pacific islands, Dronning Maud Land, pre-1948 Palestine,
    # Szomálipart, generic Korea, stateless) — none of them has a
    # code to guess.
    from kshstatinfo.codes import _load_reference_table
    from kshstatinfo.inventory import bundled_data_dir
    data_dir = bundled_data_dir()
    df = _load_reference_table("countries.csv", data_dir)
    no_iso = sorted(df.loc[df["iso_alpha2"] == ""]["h54_code"])
    assert no_iso == ["H54_061", "H54_118", "H54_166", "H54_194",
                      "H54_237", "H54_269", "H54_275", "H54_999"]
    for code in no_iso:
        row = df.loc[df["h54_code"] == code].iloc[0]
        assert row["note"]  # a documented reason, never a blank
        assert countries(str(row["name_hu"]),
                         data_dir=data_dir) == code


# ------------------------------------------------------------------ TEÁOR

def test_parse_teaor_number():
    cases = {
        "C Feldolgozóipar": "C",
        "A=== MEZŐGAZDASÁG, ERDŐGAZDÁLKODÁS, HALÁSZAT": "A",
        "10-12 CA Élelmiszer, ital, dohánytermék gyártása": "10-12",
        "011-013 Növénytermesztés": "011-013",
        "2735 ...": "2735",
        "01== Növénytermesztés, állattenyésztés": "01",
        "68A ebből: saját lakás szolgáltatás": "68A",
        "000= Nincs besorolva": "000",
        "C22_23 - Gumi-, műanyag termék gyártása": "C22-23",
        "10_12 Élelmiszer": "10-12",
        "CA Élelmiszer, ital, dohánytermék gyártása": "CA",
        "B+C+D+E+F Ipar és építőipar": "B+C+D+E+F",
        "G-U Szolgáltatások összesen": "G-U",
        "D - 15 Feldolgozóipar élelmiszeripar nélkül": "D",
        "69+70 Jogi, számviteli, üzleti tevékenység": "69+70",
        "Mindösszesen TEÁOR'08 és összevont szakágazatok": None,
        "A forrás összesenből: Piaci kibocsátás (": None,
        "A háztartások levegőkibocsátásai": None,
        "NG== Nemzetgazdaság összesen": None,
        "Bruttó állóeszköz-felhalmozás": None,
    }
    for name, want in cases.items():
        assert parse_teaor_number(name) == want, name


def test_teaor_level():
    assert teaor_level("C", "C Feldolgozóipar", "Y581_CNCCC") == "section"
    assert teaor_level("CA", "CA Élelmiszer...", "X") == "division"
    assert teaor_level("10", "10== ...", "X") == "division"
    assert teaor_level("011", "011= ...", "X") == "group"
    assert teaor_level("2735", "2735 ...", "X") == "class"
    assert teaor_level("10-12", "10-12 ...", "X") == "aggregate"
    assert teaor_level("G-U", "G-U ...", "X") == "aggregate"
    assert teaor_level(None, "Mindösszesen ...", "0581_TOTAL") == "total"
    assert teaor_level("000", "000= Nincs besorolva", "X") == "unclassified"
    assert teaor_level(None, "Bruttó állóeszköz-felhalmozás", "X") == "other"


def _pkg_data_dir():
    from kshstatinfo.inventory import bundled_data_dir
    return bundled_data_dir()


def test_teaor_by_number_and_name():
    dd = _pkg_data_dir()
    # UAE101's Y581 family: section C and division 10-12.
    assert teaor("C", cube="UAE101", data_dir=dd) == "Y581_CNCCC"
    assert teaor("10-12", cube="UAE101", data_dir=dd) == "Y581_CAATCA=="
    # A unique name substring resolves; "Feldolgozóipar" alone would
    # be ambiguous (it also appears in "Fémfeldolgozási..." names).
    assert teaor("dohánytermék gyártása", cube="UAE101",
                 data_dir=dd) == "Y581_CAATCA=="
    # A site code passes through.
    assert teaor("Y581_CNCCC", data_dir=dd) == "Y581_CNCCC"


def test_teaor_unscoped_ambiguity():
    dd = _pkg_data_dir()
    # "10" exists in several families with different codes.
    with pytest.raises(AmbiguousMemberError, match="matches .* codes"):
        teaor("10", data_dir=dd)
    # Version scoping narrows it but the Y581/0581 families still
    # disagree — still ambiguous, honestly.
    with pytest.raises(AmbiguousMemberError):
        teaor("10", version="08", data_dir=dd)


def test_teaor_sections():
    dd = _pkg_data_dir()
    secs = teaor_sections("C", cube="UAE101", data_dir=dd)
    assert secs == ["Y581_CNCCC"]
    all_c = teaor_sections(cube="UAE101", data_dir=dd)
    assert "Y581_CNCCC" in all_c and "Y581_FFFFF" in all_c
    with pytest.raises(ValidationError):
        teaor_sections("CC", data_dir=dd)


def test_teaor_children():
    dd = _pkg_data_dir()
    # LC501's tree has parent links (from the sweep); UAE101's rows
    # are top-level only, so its children would be empty.
    kids = teaor_children("Y581_CNCCC", cube="LC501", data_dir=dd)
    assert "Y581_CABACA" in kids  # CA sub-section under section C
    assert kids == sorted(kids)
    with pytest.raises(UnknownMemberError):
        teaor_children("Y581_NOPE", cube="LC501", data_dir=dd)


def test_teaor_matches_dataframe():
    dd = _pkg_data_dir()
    df = teaor_matches("26", cube="UAE101", data_dir=dd)
    assert len(df) == 1
    assert df.iloc[0]["site_code"] == "Y581_CIAA26=="
    assert df.iloc[0]["level"] == "division"
    assert teaor_matches("zzz-no-such-teaor", data_dir=dd).empty


def test_teaor_missing_table(tmp_path):
    with pytest.raises(FileNotFoundError, match="teaor.csv"):
        teaor("10", data_dir=tmp_path)
    with pytest.raises(FileNotFoundError, match="countries.csv"):
        countries("DE", data_dir=tmp_path)


# ------------------------------------------------- compiled-code handling

def test_compiled_member_warns_and_proceeds(members_df):
    from kshstatinfo.resolve import resolve_member
    # 2019 is grammatically valid but NT5C01's Időszak starts at 2015
    # and the fixture only lists 2015-2017: absent from the inventory.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        code, dim = resolve_member(
            CompiledMember("2019"), members_df[
                members_df["cube_code"] == "NT5C01"],
            allow_compiled=True)
    assert code == "2019" and dim == ""
    assert len(caught) == 1
    assert "Compiled member code" in str(caught[0].message)


def test_compiled_member_strict_when_disallowed(members_df):
    from kshstatinfo.resolve import resolve_member
    with pytest.raises(UnknownMemberError, match="allow_compiled=True"):
        resolve_member(
            CompiledMember("2019"),
            members_df[members_df["cube_code"] == "NT5C01"],
            allow_compiled=False)


def test_compiled_member_in_inventory_resolves_silently(members_df):
    from kshstatinfo.resolve import resolve_member
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # any warning fails the test
        code, dim = resolve_member(
            CompiledMember("2015"),
            members_df[members_df["cube_code"] == "NT5C01"])
    assert (code, dim) == ("2015", "Időszak")


def test_compiled_member_never_matches_names(members_df):
    # "2019" must not substring-match a Mutatók name mentioning 2019.
    from kshstatinfo.resolve import resolve_member
    import pandas as pd
    rows = pd.DataFrame([{
        "cube_code": "XX1A01", "dimension_name": "Mutatók",
        "dimension_code": "", "member_code": "XXAA001",
        "member_name": "Valami 2019-ben mérve", "parent_code": "",
        "depth": "0"}])
    with pytest.raises(UnknownMemberError):
        resolve_member(CompiledMember("2019"), rows, allow_compiled=False)


# ------------------------------------------------- edge-case audit 0.8.0

def test_year_compilers_reject_non_yyyy_years():
    for fn in (lambda: years(0), lambda: years(-1), lambda: years(999),
               lambda: years(10000), lambda: quarters((999, 1)),
               lambda: months((99, 1)), lambda: half_years((999, 1)),
               lambda: cumulative_months(99, 6),
               lambda: periods("0000"), lambda: periods("0001:0002")):
        with pytest.raises(ValidationError, match="year"):
            fn()


def test_year_compilers_accept_numpy_integers():
    import numpy as np
    assert years(np.int64(2020)) == ["2020"]
    assert quarters((np.int64(2020), np.int64(1))) == ["2020-N1"]
    assert cumulative_months(np.int64(2024), np.int64(3)) == [
        "2024-0102", "2024-0103"]


def test_counties_csongrad_alias_with_suffix_and_code_case():
    assert counties("Csongrád megye") == ["T03_06"]
    assert counties("Csongrád vármegye") == ["T03_06"]
    assert counties("csongrad megye") == ["T03_06"]
    assert counties("t03_13") == ["T03_13"]
    assert regions("064_01") == ["064_01"]


def test_regions_counties_non_iterable_spec():
    with pytest.raises(ValidationError):
        regions(123)
    with pytest.raises(ValidationError):
        counties(123)


def test_teaor_version_validation_and_03_alias():
    # TEÁOR'03 is the 2003 revision of TEÁOR'98.
    assert teaor("10", version="03") == teaor("10", version="98")
    with pytest.raises(ValidationError, match="version"):
        teaor("10", version="99")
    with pytest.raises(ValidationError, match="version"):
        teaor_sections("C", version="99")
    with pytest.raises(ValidationError, match="version"):
        teaor_matches("10", version="99")
    with pytest.raises(ValidationError, match="version"):
        teaor_children("Y581_CNCCC", version="99")


def test_teaor_lowercase_section_letters():
    assert teaor("c", cube="UAE101") == teaor("C", cube="UAE101")
    with pytest.raises(UnknownMemberError):
        teaor("ca", cube="UAE101")


def test_teaor_children_empty_code_raises():
    with pytest.raises(UnknownMemberError, match="Empty"):
        teaor_children("")
    with pytest.raises(UnknownMemberError, match="Empty"):
        teaor_children("  ", cube="UAE101")


def test_sexes_duplicate_name_rows_raise(tmp_path):
    import pandas as pd
    pd.DataFrame([{
        "theme_code": "AAAB", "theme_name": "T", "cube_code": "XX1A01",
        "cube_title": "X"}]).to_csv(tmp_path / "cubes.csv", index=False)
    pd.DataFrame([
        {"cube_code": "XX1A01", "dimension_name": "Nem",
         "dimension_code": "", "member_code": "D_1",
         "member_name": "Férfi", "parent_code": "", "depth": "0"},
        {"cube_code": "XX1A01", "dimension_name": "Nem",
         "dimension_code": "", "member_code": "D_1B",
         "member_name": "Férfi", "parent_code": "", "depth": "0"},
        {"cube_code": "XX1A01", "dimension_name": "Nem",
         "dimension_code": "", "member_code": "D_2",
         "member_name": "Nő", "parent_code": "", "depth": "0"},
    ]).to_csv(tmp_path / "members.csv", index=False)
    with pytest.raises(AmbiguousMemberError):
        sexes("XX1A01", data_dir=tmp_path)


def test_teaor_matches_invalid_level_raises():
    with pytest.raises(ValidationError, match="level"):
        teaor_matches("10", cube="LC501", level="bogus")
    # Case/whitespace variants of a real level are accepted.
    df = teaor_matches("10", cube="LC501", level=" Division ")
    assert len(df) == 1


def test_teaor_level_total_by_name():
    # fold() strips diacritics, so the check must use folded forms;
    # "Összesenből" (of which) is not a total.
    assert teaor_level(None, "Mindösszesen Nemzetgazdasági ágazatok", "X1") == "total"
    assert teaor_level(None, "Összesen", "X1") == "total"
    assert teaor_level(None, "Összesenből: feldolgozóipar", "X1") == "other"


def test_countries_nested_and_empty_rejected():
    with pytest.raises(ValidationError):
        countries([["FR"]])
    with pytest.raises(ValidationError):
        countries([])
    with pytest.raises(ValidationError):
        regions([])
    with pytest.raises(ValidationError):
        sexes(as_names="false")


def test_teaor_matches_bogus_dimension_raises():
    with pytest.raises(ValidationError):
        teaor_matches("10", dimension="bogusdim")
