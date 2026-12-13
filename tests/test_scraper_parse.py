"""Print parsing, result-page checks, and export cleanup.

Uses the captured live payloads in tests/fixtures/ (no network).
"""
import pytest

from conftest import fixture_bytes
from kshstatinfo.errors import ScrapingError
from kshstatinfo.scraper import _check_result_page, _read_print, clean_result


# --- _read_print: CSV (live type=0) -----------------------------------

def test_read_print_csv_with_content_type():
    df = _read_print(fixture_bytes("print_type0.raw"), "text/plain; charset=windows-1250")
    assert df.shape == (4, 4)
    assert list(df.iloc[:, 2]) == [4687436, 5128422, 4678478, 5101174]


def test_read_print_csv_sniffed_without_content_type():
    df = _read_print(fixture_bytes("print_type0.raw"))
    assert df.shape == (4, 4)
    assert list(df.iloc[:, 2]) == [4687436, 5128422, 4678478, 5101174]


def test_clean_result_drops_trailing_all_nan_column():
    df = _read_print(fixture_bytes("print_type0.raw"), "text/plain")
    assert "Unnamed: 3" in df.columns  # the CSV's trailing ';'
    cleaned = clean_result(df)
    assert cleaned.shape == (4, 3)
    assert "Unnamed: 3" not in cleaned.columns
    assert list(cleaned.iloc[:, 2]) == [4687436, 5128422, 4678478, 5101174]


def test_read_print_csv_multilevel_columns():
    # Captured live KA0130 export (2026-12-12) with TWO column
    # levels (flow x indicator): the export carries extra
    # column-header rows above the row-dimension header, so a
    # fixed skiprows=6 misreads the header and pandas dies with
    # "Expected 3 fields in line 9, saw 5".
    df = _read_print(
        fixture_bytes("print_type0_multilevel.raw"),
        "text/plain; charset=windows-1250")
    cleaned = clean_result(df)
    assert cleaned.shape == (4, 4)
    assert list(cleaned.columns) == [
        "Időszak", "Feladó/rendeltetési ország",
        "Termék (KN 1-8. poz. szerint)",
        "Határparitásos érték euróban (euro)"]
    assert list(cleaned.iloc[:, 3]) == [
        8134861, 864590203, 4398079, 116348837]


def test_read_print_csv_duplicate_column_names():
    # Live KDA32_W annual cross-tab (2026-12-12): the export header
    # repeats a column name; read_csv used to mangle duplicates
    # (name, name.1) — the header-detecting parser must too, and
    # must not die in numeric conversion on df[col] returning a
    # DataFrame.
    raw = (
        '"Cím"\n"Alcím"\n\n"(Export; 2025)"\n\n'
        '" ";"A forgalom iránya";\n"";"Export";\n"";"Mutatók";\n'
        '"Időszak";"Ország";"Érték";"Érték";\n'
        '"2025";"Németország";"1";"2";\n'
    ).encode("cp1250")
    df = clean_result(_read_print(raw, "text/plain"))
    assert list(df.columns) == ["Időszak", "Ország", "Érték", "Érték.1"]
    assert list(df.iloc[0, 2:]) == [1, 2]


# --- _read_print: .xlsx (live type=2) ----------------------------------

def test_read_print_xlsx():
    df = _read_print(
        fixture_bytes("print_type2.raw"),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    # Same 4 data rows + 2 trailing methodology footnote rows.
    assert df.shape == (6, 3)
    assert list(df.iloc[:4, 2]) == [4687436, 5128422, 4678478, 5101174]


# --- _read_print: failures ----------------------------------------------

def test_read_print_unknown_format_raises():
    with pytest.raises(ScrapingError, match="Unknown Print format"):
        _read_print(b"\x00\x01\x02\x03not a spreadsheet at all")


def test_read_print_html_error_page_raises():
    html = (
        b"<html><head><title>Error</title></head><body>"
        b"<table><tr><td>Internal Server Error</td></tr></table>"
        b"</body></html>"
    )
    with pytest.raises(ScrapingError, match="HTML"):
        _read_print(html)


# --- _check_result_page ---------------------------------------------------

def test_check_result_page_captured_upload_passes():
    # step3_uploaded.html is the live result page: "4 / 40000" cells.
    assert _check_result_page(fixture_bytes("step3_uploaded.html")) is None


def test_check_result_page_zero_cells_raises():
    html = (
        '<html><body><table><tr>'
        '<td class="tech_id nowrap">Megjelenített cellák száma:</td>'
        '<td class="tech_id nowrap">0 / 40000</td>'
        '</tr></table></body></html>'
    ).encode("utf-8")
    with pytest.raises(ScrapingError, match="rendered cells = 0"):
        _check_result_page(html)


def test_check_result_page_error_cell_raises():
    html = (
        '<html><body><table><tr>'
        '<td class="errorMessage nowrap">A táblázat mérete meghaladja</td>'
        '</tr></table></body></html>'
    ).encode("utf-8")
    with pytest.raises(ScrapingError, match="Statinfo error"):
        _check_result_page(html)


def test_check_result_page_no_label_passes():
    # Pages without the cell-count label (e.g. intermediate pages) pass.
    assert _check_result_page(b"<html><body><p>hello</p></body></html>") is None


def test_read_print_csv_decimal_comma_values():
    # Hungarian decimal comma + thousand grouping must parse as floats,
    # not stay strings (live KE1013 price indices, 2026-12-12).
    from kshstatinfo.scraper import _read_print_csv

    rows = [
        ["Title"], ["Subtitle"], [""], ["(fixed)"], [""],
        ["", "2025. január", "2025. február"],
        ["Csoport", "2025. január", "2025. február"],
        ["Mindösszesen", "108,5", "1 234 567,89"],
        ["Másik sor", "99,9", ""],
    ]
    content = "\n".join(";".join(row) + ";" for row in rows).encode("cp1250")
    df = _read_print_csv(content)
    values = df.iloc[:, 1:].values.tolist()
    assert values[0][0] == 108.5
    assert values[0][1] == 1234567.89
    assert values[1][0] == 99.9
