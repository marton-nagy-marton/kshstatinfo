"""cube_reachable(): classified detail-page probe, offline-mocked."""
import pytest
import requests

from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo import CubeReachability, cube_reachable
from kshstatinfo.errors import AmbiguousCubeError, ValidationError

BASE = "https://statinfo.ksh.hu/Statinfo"


def _session(detail):
    return FakeSession([
        ("get", "index.jsp", FakeResponse(b"<html>index</html>", 200,
                                          f"{BASE}/index.jsp")),
        ("get", "QueryServlet", detail),
    ])


def _error_page(message):
    return FakeResponse(
        f"<html><body>{message}</body></html>".encode("utf-8"),
        200, f"{BASE}/error.jsp")


def test_reachable_detail_page(tmp_data_dir):
    detail = FakeResponse(
        fixture_bytes("step1a_queryservlet.html"), 200,
        f"{BASE}/haDetails.jsp?query=kshquery&lang=hu")
    session = _session(detail)
    result = cube_reachable("NT5C01", data_dir=tmp_data_dir,
                            session=session)
    assert isinstance(result, CubeReachability)
    assert result.cube == "NT5C01"
    assert result.reachable is True
    assert bool(result) is True
    assert result.status == "reachable"
    assert result.http_status == 200
    assert "dimension" in result.detail
    assert [url for _method, url in session.calls] == [
        f"{BASE}/index.jsp", f"{BASE}/QueryServlet?ha=NT5C01"]


def test_reachable_by_title(tmp_data_dir):
    detail = FakeResponse(
        fixture_bytes("step1a_queryservlet.html"), 200,
        f"{BASE}/haDetails.jsp?query=kshquery&lang=hu")
    result = cube_reachable(
        "A továbbszámított népesség száma járások szerint 2015-től",
        data_dir=tmp_data_dir, session=_session(detail))
    assert result.cube == "NT5C01"
    assert result.status == "reachable"


@pytest.mark.parametrize("message,status", [
    ("Az adatkör nincs engedélyezve!", "denied"),
    ("Nem sikerült csatlakozni az adatbázishoz.", "database_error"),
    ("Adatbázis hiba történt az adatok lekérdezése során",
     "database_error"),
    ("Valami más hiba történt.", "error_page"),
])
def test_error_page_statuses(tmp_data_dir, message, status):
    result = cube_reachable(
        "NT5C01", data_dir=tmp_data_dir,
        session=_session(_error_page(message)))
    assert result.reachable is False
    assert bool(result) is False
    assert result.status == status
    assert message.split(".")[0] in result.detail
    assert result.http_status == 200


def test_empty_and_unexpected_responses(tmp_data_dir):
    empty = cube_reachable(
        "NT5C01", data_dir=tmp_data_dir,
        session=_session(FakeResponse(b"  ", 200, f"{BASE}/QueryServlet")))
    assert empty.status == "empty_response"

    unexpected = cube_reachable(
        "NT5C01", data_dir=tmp_data_dir,
        session=_session(FakeResponse(
            b"<html><body>maintenance</body></html>", 200,
            f"{BASE}/index.jsp")))
    assert unexpected.status == "unexpected_response"
    assert unexpected.reachable is False


def test_http_error_status(tmp_data_dir):
    result = cube_reachable(
        "NT5C01", data_dir=tmp_data_dir,
        session=_session(FakeResponse(b"forbidden", 403,
                                      f"{BASE}/QueryServlet?ha=NT5C01")))
    assert result.status == "http_error"
    assert result.http_status == 403
    assert result.reachable is False


class _FlakySession:
    def __init__(self, items):
        self.items = list(items)
        self.calls = []
        self.headers = {}

    def request(self, method, url, timeout=None, **kw):
        self.calls.append((method, url))
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        pass


def test_connection_error_after_retries(tmp_data_dir, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    session = _FlakySession([
        FakeResponse(b"index", 200, f"{BASE}/index.jsp"),
        requests.ConnectionError("proxy boom"),
        requests.ConnectionError("proxy boom"),
    ])
    result = cube_reachable("NT5C01", data_dir=tmp_data_dir,
                            session=session, retries=1)
    assert result.status == "connection_error"
    assert "proxy boom" in result.detail
    assert len(session.calls) == 3  # index + two detail attempts


def test_connection_retry_can_recover(tmp_data_dir, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    session = _FlakySession([
        FakeResponse(b"index", 200, f"{BASE}/index.jsp"),
        requests.Timeout("slow"),
        FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                     f"{BASE}/haDetails.jsp?query=kshquery&lang=hu"),
    ])
    result = cube_reachable("NT5C01", data_dir=tmp_data_dir,
                            session=session, retries=1)
    assert result.status == "reachable"
    assert len(session.calls) == 3


def test_unknown_cube_makes_no_request(tmp_data_dir):
    session = FakeSession([])
    result = cube_reachable("NT5C99", data_dir=tmp_data_dir,
                            session=session)
    assert result.cube == "NT5C99"
    assert result.status == "unknown_cube"
    assert result.reachable is False
    assert session.calls == []


def test_unknown_title_allow_unknown_still_unknown(tmp_data_dir):
    session = FakeSession([])
    result = cube_reachable("No such cube title", allow_unknown=True,
                            data_dir=tmp_data_dir, session=session)
    assert result.status == "unknown_cube"
    assert session.calls == []


def test_unknown_code_allow_unknown_is_probed(tmp_data_dir):
    session = _session(_error_page("Az adatkör nincs engedélyezve!"))
    with pytest.warns(UserWarning, match="not in the inventory"):
        result = cube_reachable("NT5C99", allow_unknown=True,
                                data_dir=tmp_data_dir, session=session)
    assert result.cube == "NT5C99"
    assert result.status == "denied"
    assert len(session.calls) == 2


def test_ambiguous_title_raises(tmp_data_dir):
    with pytest.raises(AmbiguousCubeError):
        cube_reachable("továbbszámított népesség száma járások",
                       data_dir=tmp_data_dir, session=FakeSession([]))


@pytest.mark.parametrize("kwargs", [
    {"cube": ""},
    {"cube": None},
    {"cube": "NT5C01", "allow_unknown": "yes"},
    {"cube": "NT5C01", "timeout": 0},
    {"cube": "NT5C01", "timeout": (1, 2, 3)},
    {"cube": "NT5C01", "retries": -1},
    {"cube": "NT5C01", "retries": True},
    {"cube": "NT5C01", "base": ""},
])
def test_argument_validation(tmp_data_dir, kwargs):
    with pytest.raises((ValidationError, ValueError)):
        cube_reachable(data_dir=tmp_data_dir, session=FakeSession([]),
                       **kwargs)


def test_index_failure_detail_names_the_index_stage(tmp_data_dir):
    session = FakeSession([
        ("get", "index.jsp", FakeResponse(b"forbidden", 403,
                                          f"{BASE}/index.jsp")),
    ])
    result = cube_reachable("NT5C01", data_dir=tmp_data_dir,
                            session=session)
    assert result.status == "http_error"
    assert result.http_status == 403
    assert "index" in result.detail
    assert len(session.calls) == 1


def test_invalid_session_raises_validation_error(tmp_data_dir):
    with pytest.raises(ValidationError, match="session"):
        cube_reachable("NT5C01", data_dir=tmp_data_dir, session=object())


def test_database_error_page_with_wrong_charset_meta(tmp_data_dir):
    # Live RD1A01 error page: UTF-8 bytes under a legacy charset meta,
    # which BeautifulSoup would mojibake ("Nem sikerÃ¼lt...") and the
    # Hungarian substring check would miss, misclassifying the cube as
    # a generic error_page instead of database_error.
    html = (
        '<html><head><meta http-equiv="Content-Type" '
        'content="text/html; charset=ISO-8859-2"></head><body>'
        'Nem sikerült csatlakozni az adatbázishoz.</body></html>')
    detail = FakeResponse(html.encode("utf-8"), 200, f"{BASE}/error.jsp")
    result = cube_reachable("NT5C01", data_dir=tmp_data_dir,
                            session=_session(detail))
    assert result.status == "database_error"
    assert "Nem sikerült" in result.detail
