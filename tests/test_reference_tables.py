"""Reference-table builder (scripts/build_reference_tables.py).

Runs the builder on a small fixture slice (not the live sweep files)
and checks the CSVs it writes.
"""
import csv
import importlib.util
import json
from pathlib import Path

import pytest

BUILDER = Path(__file__).resolve().parent.parent / "scripts" / \
    "build_reference_tables.py"


def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_reference_tables", BUILDER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ALL_ROWS = [
    {"cube_code": "HC1008", "dimension_name": "Ország",
     "dimension_code": "", "member_code": "H54_001",
     "member_name": "Magyarország", "parent_code": "", "depth": "0"},
    {"cube_code": "HC1008", "dimension_name": "Ország",
     "dimension_code": "", "member_code": "H54_178",
     "member_name": "Németország", "parent_code": "", "depth": "0"},
    {"cube_code": "HC1008", "dimension_name": "Ország",
     "dimension_code": "", "member_code": "H54_051",
     "member_name": "Csehszlovákia", "parent_code": "", "depth": "0"},
    {"cube_code": "HC1008", "dimension_name": "Ország",
     "dimension_code": "", "member_code": "H54_275",
     "member_name": "Korea", "parent_code": "", "depth": "0"},
    {"cube_code": "HC1008", "dimension_name": "Ország",
     "dimension_code": "", "member_code": "H54_TOTAL",
     "member_name": "Mindösszesen Ország", "parent_code": "", "depth": "0"},
    {"cube_code": "LC501", "dimension_name": "TEÁOR'08 és összevont szakágazatok",
     "dimension_code": "", "member_code": "Y581_CNCCC",
     "member_name": "C Feldolgozóipar", "parent_code": "", "depth": "0"},
    {"cube_code": "LC501", "dimension_name": "TEÁOR'08 és összevont szakágazatok",
     "dimension_code": "", "member_code": "Y581_CAATCA==",
     "member_name": "10-12 CA Élelmiszer, ital, dohánytermék gyártása",
     "parent_code": "Y581_CNCCC", "depth": "1"},
    {"cube_code": "LC501", "dimension_name": "TEÁOR'08 és összevont szakágazatok",
     "dimension_code": "", "member_code": "Y581_UWAANG==",
     "member_name": "NG== Nemzetgazdaság összesen",
     "parent_code": "", "depth": "0"},
    {"cube_code": "LC501", "dimension_name": "Mutatók",
     "dimension_code": "", "member_code": "LCAA001",
     "member_name": "Valami mutató (db)", "parent_code": "", "depth": "0"},
]

EXPANDED_ROWS = [
    {"cube_code": "LC501", "dimension_name": "TEÁOR'08 és összevont szakágazatok",
     "dimension_code": "", "member_code": "Y581_CAAA10==",
     "member_name": "10== Élelmiszergyártás",
     "parent_code": "Y581_CAATCA==", "depth": "2"},
]

COLUMNS = ["cube_code", "dimension_name", "dimension_code", "member_code",
           "member_name", "parent_code", "depth"]


@pytest.fixture()
def slice_files(tmp_path):
    def _write(name, rows):
        p = tmp_path / name
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(rows)
        return p

    return {
        "all": _write("members_all.csv", ALL_ROWS),
        "expanded": _write("members_expanded.csv", EXPANDED_ROWS),
        "out": tmp_path / "out",
        "iso": Path(__file__).resolve().parent.parent / "scripts"
               / "iso_countries.json",
    }


def _read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_builder_on_fixture_slice(slice_files, capsys):
    mod = _load_builder()
    rc = mod.main([
        "--members-all", str(slice_files["all"]),
        "--members-expanded", str(slice_files["expanded"]),
        "--members-bundled", str(slice_files["out"] / "no-such.csv"),
        "--iso", str(slice_files["iso"]),
        "--out-dir", str(slice_files["out"]),
    ])
    assert rc == 0
    out = slice_files["out"]

    countries = _read_csv(out / "countries.csv")
    assert len(countries) == 4  # H54_TOTAL is not a country
    by_code = {r["h54_code"]: r for r in countries}
    assert by_code["H54_001"]["iso_alpha2"] == "HU"
    assert by_code["H54_001"]["iso_alpha3"] == "HUN"
    assert by_code["H54_001"]["name_en"] == "Hungary"
    assert by_code["H54_178"]["iso_alpha2"] == "DE"
    # Historical override: ISO 3166-3.
    assert by_code["H54_051"]["iso_alpha2"] == "CS"
    assert by_code["H54_051"]["iso_alpha3"] == "CSK"
    assert by_code["H54_051"]["name_en"] == "Czechoslovakia"
    # No ISO code: blank fields, documented reason.
    assert by_code["H54_275"]["iso_alpha2"] == ""
    assert "ambiguous" in by_code["H54_275"]["note"]

    teaor = _read_csv(out / "teaor.csv")
    assert len(teaor) == 4  # the Mutatók row is not TEÁOR
    by_site = {r["site_code"]: r for r in teaor}
    sec = by_site["Y581_CNCCC"]
    assert sec["teaor_number"] == "C" and sec["level"] == "section"
    assert sec["version"] == "08" and sec["family"] == "Y581"
    agg = by_site["Y581_CAATCA=="]
    assert agg["teaor_number"] == "10-12" and agg["level"] == "aggregate"
    assert agg["parent_code"] == "Y581_CNCCC"
    div = by_site["Y581_CAAA10=="]
    assert div["teaor_number"] == "10" and div["level"] == "division"
    assert div["parent_code"] == "Y581_CAATCA=="
    assert by_site["Y581_UWAANG=="]["teaor_number"] == ""
    assert by_site["Y581_UWAANG=="]["level"] == "other"

    meta = json.loads((out / "reference_tables_meta.json").read_text(
        encoding="utf-8"))
    assert meta["cubes_covered"] == 2
    assert meta["countries"]["countries"] == 4
    assert meta["teaor"]["teaor_rows"] == 4
    assert "Full coverage" in meta["note"]
    # The slice covers one TEÁOR dimension, so the rest of the
    # registry is (correctly) reported missing — but the dimension
    # the slice does have must not be listed.
    missing = meta["registry_verification"]["missing_registry_names"]
    assert "TEÁOR'08 és összevont szakágazatok" not in missing
    assert "Időszak" in missing
    assert "Terület" in missing


def test_builder_is_rerunnable(slice_files):
    mod = _load_builder()
    args = [
        "--members-all", str(slice_files["all"]),
        "--members-expanded", str(slice_files["expanded"]),
        "--members-bundled", str(slice_files["out"] / "no-such.csv"),
        "--iso", str(slice_files["iso"]),
        "--out-dir", str(slice_files["out"]),
    ]
    assert mod.main(args) == 0
    first = (slice_files["out"] / "teaor.csv").read_bytes()
    assert mod.main(args) == 0
    second = (slice_files["out"] / "teaor.csv").read_bytes()
    assert first == second


def test_builder_korea_note_names_hc1008(slice_files, capsys):
    # Country polish (v0.6.0): the generic "Korea" note records the
    # evidence — it coexists with both specific Koreas in HC1008 —
    # so the ambiguity is documented, not just asserted.
    mod = _load_builder()
    rc = mod.main([
        "--members-all", str(slice_files["all"]),
        "--members-expanded", str(slice_files["expanded"]),
        "--members-bundled", str(slice_files["out"] / "no-such.csv"),
        "--iso", str(slice_files["iso"]),
        "--out-dir", str(slice_files["out"]),
    ])
    assert rc == 0
    countries = _read_csv(slice_files["out"] / "countries.csv")
    note = {r["h54_code"]: r for r in countries}["H54_275"]["note"]
    assert "HC1008" in note
    assert "H54_057" in note and "H54_070" in note


def test_builder_new_teaor_dimensions_get_versions():
    # Two TEÁOR dimensions the sweep surfaced after v0.5.0 (YE2A02,
    # YE301): their TOTAL-row families (Y059NN, Y581LL) and the
    # TEÁOR'03 name must still infer a version — '03 is the 2003
    # revision of TEÁOR'98, not a separate version.
    mod = _load_builder()
    from kshstatinfo.codes import infer_teaor_version
    assert infer_teaor_version(
        "TEÁOR'03 - C- I ,K, M-O (al)ágazatok", "Y059NN") == "98"
    assert infer_teaor_version(
        "TEÁOR'08 (4-3-2-jegy, alág, ág, ipar összesen) 01-63;68-82;85-96",
        "Y581LL") == "08"
    rows = [
        {"cube_code": "YE2A02",
         "dimension_name": "TEÁOR'03 - C- I ,K, M-O (al)ágazatok",
         "dimension_code": "", "member_code": "Y059NN_TOTAL",
         "member_name": "Mindösszesen TEÁOR'03 - C- I ,K, M-O (al)ágazatok",
         "parent_code": "", "depth": "0"},
        {"cube_code": "YE301",
         "dimension_name": "TEÁOR'08 (4-3-2-jegy, alág, ág, ipar összesen) 01-63;68-82;85-96",
         "dimension_code": "", "member_code": "Y581LL_TOTAL",
         "member_name": "Mindösszesen TEÁOR'08 (4-3-2-jegy, ...)",
         "parent_code": "", "depth": "0"},
    ]
    teaor, report = mod.build_teaor(rows, {
        "TEÁOR'03 - C- I ,K, M-O (al)ágazatok",
        "TEÁOR'08 (4-3-2-jegy, alág, ág, ipar összesen) 01-63;68-82;85-96",
    })
    assert report["no_version"] == 0
    by_site = {r["site_code"]: r for r in teaor}
    assert by_site["Y059NN_TOTAL"]["version"] == "98"
    assert by_site["Y581LL_TOTAL"]["version"] == "08"


def test_teaor_total_named_rows_are_level_total():
    import pandas as pd
    from pathlib import Path
    import kshstatinfo
    p = Path(kshstatinfo.__file__).parent / "data" / "teaor.csv"
    df = pd.read_csv(p, dtype=str, keep_default_na=False)
    named = df[df["name_hu"].str.match(r"(Mindösszesen|Összesen)(?![a-záéíóöőúüű])")]
    assert len(named) == 134
    assert set(named["level"]) == {"total"}
