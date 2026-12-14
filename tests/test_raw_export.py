"""raw_export: save the raw Print export + .ssq alongside get_data.

Offline: the scraper flow runs against captured pages (FakeSession),
and get_data/get_data_many against a monkeypatched scrape that fills
the raw-artefact dict the way the real scraper does.
"""
import re
from pathlib import Path

import pandas as pd
import pytest

import kshstatinfo.api as api_mod
from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo import get_data, get_data_many
from kshstatinfo.errors import KSHStatinfoError, ValidationError
from kshstatinfo.scraper import scrape

BASE = "https://statinfo.ksh.hu/Statinfo"
RAW = "cím;érték\r\nárvíztűrő;108,5\r\n".encode("cp1250")
SSQ = b"## Statinfo Saved Query ##\nCube: NT5C01\nMDX: SELECT {[NTAC001]} ON COLUMNS, {[2015]} ON ROWS \n"
# Generated stem: <CUBE>_<YYYYMMDD-HHMMSS>_<full uuid4>
GENERATED = re.compile(
    r"^(?P<cube>[A-Z0-9_]+)_\d{8}-\d{6}_"
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


@pytest.fixture()
def no_http_session():
    return FakeSession([])  # raises AssertionError on any request


@pytest.fixture()
def fake_scrape_raw(monkeypatch):
    calls = []

    def _fake(code, column, row, base=None, timeout=None, session=None,
              print_type=None, retries=None, _raw_out=None):
        calls.append({"code": code, "print_type": print_type,
                      "_raw_out": _raw_out})
        if _raw_out is not None:
            _raw_out["raw"] = RAW
            _raw_out["ssq"] = SSQ
        return pd.DataFrame({"Időszak": ["2015. év"], "v": [42]})

    monkeypatch.setattr(api_mod, "scrape", _fake)
    return calls


def _query(tmp_data_dir, session, **kw):
    return get_data("NT5C01", rows="2015", columns="NTAC001",
                    data_dir=tmp_data_dir, session=session, **kw)


def test_raw_export_writes_byte_identical_files(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    out = tmp_path / "raw"
    df = _query(tmp_data_dir, no_http_session, raw_export=out)
    # Directory created; frame still returned.
    assert df.iloc[0]["v"] == 42
    raw_path, ssq_path = Path(df.attrs["raw_export"]), Path(df.attrs["ssq_path"])
    assert raw_path.parent == out and ssq_path.parent == out
    assert raw_path.suffix == ".csv" and ssq_path.suffix == ".ssq"
    assert raw_path.stem == ssq_path.stem
    m = GENERATED.match(raw_path.stem)
    assert m and m.group("cube") == "NT5C01"
    assert raw_path.read_bytes() == RAW
    assert ssq_path.read_bytes() == SSQ
    assert not list(out.glob("*.tmp"))


def test_raw_export_generated_names_unique_across_calls(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    # Same cube queried repeatedly never overwrites earlier artefacts.
    out = tmp_path / "raw"
    df1 = _query(tmp_data_dir, no_http_session, raw_export=out)
    df2 = _query(tmp_data_dir, no_http_session, raw_export=out)
    assert df1.attrs["raw_export"] != df2.attrs["raw_export"]
    assert df1.attrs["ssq_path"] != df2.attrs["ssq_path"]
    files = sorted(p.name for p in out.iterdir())
    assert len(files) == 4
    for df in (df1, df2):
        assert Path(df.attrs["raw_export"]).read_bytes() == RAW
        assert Path(df.attrs["ssq_path"]).read_bytes() == SSQ


def test_raw_export_creates_nested_dir(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    out = tmp_path / "a" / "b" / "raw"
    df = _query(tmp_data_dir, no_http_session, raw_export=str(out))
    assert Path(df.attrs["raw_export"]).parent == out
    assert Path(df.attrs["raw_export"]).read_bytes() == RAW


def test_raw_export_xlsx_extension_for_print_type_2(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    df = _query(tmp_data_dir, no_http_session, raw_export=tmp_path,
                print_type=2)
    raw_path = Path(df.attrs["raw_export"])
    assert raw_path.suffix == ".xlsx"
    assert GENERATED.match(raw_path.stem)
    assert raw_path.read_bytes() == RAW
    assert Path(df.attrs["ssq_path"]).read_bytes() == SSQ


def test_raw_export_user_filename_both_files(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    target = tmp_path / "sub" / "myquery.csv"
    df = _query(tmp_data_dir, no_http_session, raw_export=target)
    # Exact stem for both; parent dir created.
    assert df.attrs["raw_export"] == str(target)
    assert df.attrs["ssq_path"] == str(tmp_path / "sub" / "myquery.ssq")
    assert target.read_bytes() == RAW
    assert (tmp_path / "sub" / "myquery.ssq").read_bytes() == SSQ
    # Explicit filename overwrites on repeat.
    target.write_bytes(b"stale")
    _query(tmp_data_dir, no_http_session, raw_export=str(target))
    assert target.read_bytes() == RAW


def test_raw_export_user_filename_xlsx(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    target = tmp_path / "my.query.xlsx"
    df = _query(tmp_data_dir, no_http_session, raw_export=target,
                print_type=2)
    assert df.attrs["raw_export"] == str(target)
    assert df.attrs["ssq_path"] == str(tmp_path / "my.query.ssq")
    assert target.read_bytes() == RAW


def test_raw_export_user_filename_suffix_case_preserved(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    # The filename the user specified is the filename saved,
    # including suffix case (e.g. Windows-style .CSV).
    target = tmp_path / "MyQuery.CSV"
    df = _query(tmp_data_dir, no_http_session, raw_export=target)
    assert df.attrs["raw_export"] == str(target)
    assert df.attrs["ssq_path"] == str(tmp_path / "MyQuery.ssq")
    assert target.read_bytes() == RAW


def test_raw_export_existing_dir_with_csv_suffix_is_directory(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    # An existing directory is the directory form even when its
    # name ends in .csv/.xlsx: generated unique stem inside it.
    out = tmp_path / "exports.csv"
    out.mkdir()
    df = _query(tmp_data_dir, no_http_session, raw_export=out)
    raw_path = Path(df.attrs["raw_export"])
    assert raw_path.parent == out
    assert GENERATED.match(raw_path.stem)
    assert raw_path.read_bytes() == RAW


@pytest.mark.parametrize("name,print_type", [
    ("myquery.xlsx", 0), ("myquery.csv", 2)])
def test_raw_export_suffix_mismatch_raises_pre_http(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path,
        name, print_type):
    with pytest.raises(ValidationError, match="print_type"):
        _query(tmp_data_dir, no_http_session,
               raw_export=tmp_path / name, print_type=print_type)
    assert fake_scrape_raw == []
    assert no_http_session.calls == []


def test_raw_export_user_filename_target_is_dir_raises_pre_http(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    (tmp_path / "myquery.ssq").mkdir()
    with pytest.raises(ValidationError, match="existing directory"):
        _query(tmp_data_dir, no_http_session,
               raw_export=tmp_path / "myquery.csv")
    assert fake_scrape_raw == []


def test_raw_export_default_none_writes_nothing(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path,
        monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    df = _query(tmp_data_dir, no_http_session)
    assert "raw_export" not in df.attrs
    assert "ssq_path" not in df.attrs
    assert fake_scrape_raw[0]["_raw_out"] is None
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("bad", [123, True, ["x"], "", "   ", b"/tmp"])
def test_raw_export_invalid_type_raises_pre_http(
        tmp_data_dir, fake_scrape_raw, no_http_session, bad):
    with pytest.raises(ValidationError, match="raw_export"):
        _query(tmp_data_dir, no_http_session, raw_export=bad)
    assert fake_scrape_raw == []
    assert no_http_session.calls == []


def test_raw_export_existing_file_raises_pre_http(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    target = tmp_path / "not-a-dir"
    target.write_text("x")
    with pytest.raises(ValidationError, match="not a directory"):
        _query(tmp_data_dir, no_http_session, raw_export=target)
    assert fake_scrape_raw == []
    assert no_http_session.calls == []


def test_raw_export_save_failure_raises(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path,
        monkeypatch):
    # Simulate a disk failure at write time (after validation).
    def _boom(self, data):
        raise OSError("No space left on device")

    monkeypatch.setattr(api_mod.Path, "write_bytes", _boom)
    with pytest.raises(KSHStatinfoError, match="could not save raw"):
        _query(tmp_data_dir, no_http_session, raw_export=tmp_path)
    assert not list(tmp_path.glob("*.tmp"))


def test_get_data_many_raw_export_per_cube(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    out = get_data_many(
        ["NT5C01", "KA0010"], rows="2015", columns="NTAC001",
        data_dir=tmp_data_dir, session=no_http_session,
        allow_unknown=True, raw_export=tmp_path / "raw")
    seen = set()
    for cube in ("NT5C01", "KA0010"):
        raw_path = Path(out[cube].attrs["raw_export"])
        ssq_path = Path(out[cube].attrs["ssq_path"])
        m = GENERATED.match(raw_path.stem)
        assert m and m.group("cube") == cube
        assert raw_path.stem == ssq_path.stem
        assert raw_path.read_bytes() == RAW
        assert ssq_path.read_bytes() == SSQ
        seen.add(raw_path)
    assert len(seen) == 2
    assert len(list((tmp_path / "raw").iterdir())) == 4


def test_get_data_many_user_filename_multiple_cubes_raises_pre_http(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    with pytest.raises(ValidationError, match="get_data_many"):
        get_data_many(["NT5C01", "KA0010"], rows="2015",
                      columns="NTAC001", data_dir=tmp_data_dir,
                      session=no_http_session, allow_unknown=True,
                      raw_export=tmp_path / "myquery.csv")
    assert fake_scrape_raw == []
    assert no_http_session.calls == []


def test_get_data_many_user_filename_single_cube_ok(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    out = get_data_many(
        ["NT5C01"], rows="2015", columns="NTAC001",
        data_dir=tmp_data_dir, session=no_http_session,
        raw_export=tmp_path / "myquery.csv")
    assert out["NT5C01"].attrs["raw_export"] == str(
        tmp_path / "myquery.csv")
    assert out["NT5C01"].attrs["ssq_path"] == str(
        tmp_path / "myquery.ssq")
    assert (tmp_path / "myquery.csv").read_bytes() == RAW


def test_get_data_many_invalid_raw_export_raises_pre_http(
        tmp_data_dir, fake_scrape_raw, no_http_session):
    with pytest.raises(ValidationError, match="raw_export"):
        get_data_many(["NT5C01"], rows="2015", columns="NTAC001",
                      data_dir=tmp_data_dir, session=no_http_session,
                      raw_export=123)
    assert fake_scrape_raw == []


def test_scraper_flow_fills_raw_out_byte_identical():
    routes = [
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                      f"{BASE}/haDetails.jsp?query=kshquery&lang=hu")),
        ("get", "haDetails.jsp",
         FakeResponse(fixture_bytes("step1b_tabshow.html"), 200,
                      f"{BASE}/haViewer.jsp")),
        ("post", "haDetails.jsp",
         FakeResponse(fixture_bytes("step1b_tabshow.html"), 200,
                      f"{BASE}/haViewer.jsp")),
        ("post", "haViewer.jsp",
         FakeResponse(fixture_bytes("step2_haviewer.html"), 200,
                      f"{BASE}/haViewer.jsp")),
        ("post", "QueryServlet?load=1",
         FakeResponse(fixture_bytes("step3_uploaded.html"), 200,
                      f"{BASE}/haViewer.jsp?lang=hu")),
        ("get", "Print?cube=01&type=0",
         FakeResponse(fixture_bytes("print_type0.raw"), 200,
                      f"{BASE}/Print?cube=01&type=0",
                      headers={"Content-Type":
                               "text/plain; charset=windows-1250"})),
    ]
    raw_out = {}
    df = scrape("NT5C01", "[NTAC001]",
                [["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]],
                session=FakeSession(routes), _raw_out=raw_out)
    assert df.shape == (4, 3)
    assert raw_out["raw"] == fixture_bytes("print_type0.raw")
    ssq = raw_out["ssq"].decode("utf-8")
    assert "Cube: NT5C01" in ssq
    assert "MDX: SELECT {[NTAC001]} ON COLUMNS" in ssq
    assert "{[2015], [2016]}" in ssq
