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
