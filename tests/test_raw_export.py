"""raw_export: save the raw Print export + .ssq alongside get_data.

Offline: the scraper flow runs against captured pages (FakeSession),
and get_data/get_data_many against a monkeypatched scrape that fills
the raw-artefact dict the way the real scraper does.
"""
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
    assert (out / "NT5C01.csv").read_bytes() == RAW
    assert (out / "NT5C01.ssq").read_bytes() == SSQ
    assert df.attrs["raw_export"] == str(out / "NT5C01.csv")
    assert df.attrs["ssq_path"] == str(out / "NT5C01.ssq")
    assert not list(out.glob("*.tmp"))


def test_raw_export_creates_nested_dir_and_overwrites(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    out = tmp_path / "a" / "b" / "raw"
    _query(tmp_data_dir, no_http_session, raw_export=str(out))
    (out / "NT5C01.csv").write_bytes(b"stale")
    _query(tmp_data_dir, no_http_session, raw_export=out)
    assert (out / "NT5C01.csv").read_bytes() == RAW


def test_raw_export_xlsx_extension_for_print_type_2(
        tmp_data_dir, fake_scrape_raw, no_http_session, tmp_path):
    df = _query(tmp_data_dir, no_http_session, raw_export=tmp_path,
                print_type=2)
    assert (tmp_path / "NT5C01.xlsx").read_bytes() == RAW
    assert (tmp_path / "NT5C01.ssq").read_bytes() == SSQ
    assert df.attrs["raw_export"].endswith("NT5C01.xlsx")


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
        allow_unknown=True, raw_export=tmp_path)
    for cube in ("NT5C01", "KA0010"):
        assert (tmp_path / f"{cube}.csv").read_bytes() == RAW
        assert (tmp_path / f"{cube}.ssq").read_bytes() == SSQ
        assert out[cube].attrs["raw_export"] == str(tmp_path / f"{cube}.csv")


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
