"""End-to-end scrape flow against captured pages (mocked HTTP)."""
from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo.scraper import scrape

BASE = "https://statinfo.ksh.hu/Statinfo"


def _routes():
    return [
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
                      headers={"Content-Type": "text/plain; charset=windows-1250"})),
    ]


def test_full_flow_mocked():
    session = FakeSession(_routes())
    df = scrape(
        "NT5C01", "[NTAC001]",
        [["[2015]", "[2016]"], ["[N101_1]", "[N101_2]"]],
        session=session,
    )
    assert df.shape == (4, 3)
    assert list(df.iloc[:, 2]) == [4687436, 5128422, 4678478, 5101174]
    # The flow really went through all five steps.
    urls = [u for _, u in session.calls]
    assert any("QueryServlet?ha=NT5C01" in u for u in urls)
    assert any("QueryServlet?load=1" in u for u in urls)
    assert any("Print?cube=01&type=0" in u for u in urls)


def test_scrape_error_page_names_server_message():
    # RD1A01 live: the detail GET lands on error.jsp with a database
    # message; scrape must surface that, not "form not found".
    import pytest

    from kshstatinfo.errors import ScrapingError

    html = (
        '<html><head><meta http-equiv="Content-Type" '
        'content="text/html; charset=ISO-8859-2"></head><body>'
        'Nem sikerült csatlakozni az adatbázishoz.</body></html>')
    session = FakeSession([
        ("get", "QueryServlet?ha=RD1A01",
         FakeResponse(html.encode("utf-8"), 200, f"{BASE}/error.jsp")),
    ])
    with pytest.raises(ScrapingError, match="Nem sikerült csatlakozni"):
        scrape("RD1A01", "[RDAA001]", "[2017]", session=session)
    assert len(session.calls) == 1


def test_scrape_retries_whole_flow_on_missing_upload_form(monkeypatch):
    # Live 2026-12-12: the haViewer step intermittently returns a
    # page without the upload form (session state lost upstream);
    # per-request retries cannot recover because each request
    # itself succeeds. scrape() retries the whole flow, bounded
    # by the retries parameter.
    import pandas as pd

    import kshstatinfo.scraper as scraper
    from kshstatinfo.errors import ScrapingError

    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) < 3:
            raise ScrapingError(
                "Upload form with file input loadQueryName + "
                "loadbutton not found")
        return pd.DataFrame({"v": [1]})

    monkeypatch.setattr(scraper, "_scrape_once", flaky)
    monkeypatch.setattr(scraper.time, "sleep", lambda s: None)
    df = scrape("KA0130", "[KAAC115]", "[2026-10]", retries=2)
    assert len(calls) == 3
    assert df.iloc[0, 0] == 1
