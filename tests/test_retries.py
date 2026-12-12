"""The ``retries`` parameter (v0.4.0): user-adjustable retry count.

``retries`` is the number of retries per request after the first
attempt (default 2, i.e. up to 3 attempts total; 0 = a single attempt),
with backoff 10 s, 20 s, ... 429/403 are never retried. Tests use
fake sessions — no live requests. Sleeps are patched out.
"""
import inspect

import pytest
import requests

from conftest import FakeResponse, fixture_bytes
from kshstatinfo.api import get_data
from kshstatinfo.inventory import (
    _fetch_theme_cubes,
    _timed_request,
    update_cube_inventory,
    update_member_inventory,
)
from kshstatinfo.scraper import _request_with_retry

BASE = "https://statinfo.ksh.hu/Statinfo"


class SequenceSession:
    """A session returning queued responses/exceptions in order."""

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

    def get(self, url, timeout=None, **kw):
        return self.request("get", url, timeout=timeout, **kw)

    def post(self, url, timeout=None, **kw):
        return self.request("post", url, timeout=timeout, **kw)

    def close(self):
        pass


def _ok(url=f"{BASE}/index.jsp"):
    return FakeResponse(b"<html></html>", 200, url)


def _err500(url=f"{BASE}/index.jsp"):
    return FakeResponse(b"error", 500, url)


def _err429(url=f"{BASE}/index.jsp"):
    return FakeResponse(b"error", 429, url)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)


# --- defaults -----------------------------------------------------------------

@pytest.mark.parametrize(
    "fn", [update_cube_inventory, update_member_inventory, get_data])
def test_retries_default_is_2(fn):
    assert inspect.signature(fn).parameters["retries"].default == 2


# --- _timed_request (inventory path) ------------------------------------------

def test_timed_request_retries_then_succeeds():
    sess = SequenceSession([_err500(), _err500(), _ok()])
    resp = _timed_request(sess, "get", f"{BASE}/index.jsp", 120, retries=2)
    assert resp.status_code == 200
    assert len(sess.calls) == 3


def test_timed_request_retries_zero_is_single_attempt():
    sess = SequenceSession([_err500(), _ok()])
    with pytest.raises(requests.HTTPError):
        _timed_request(sess, "get", f"{BASE}/index.jsp", 120, retries=0)
    assert len(sess.calls) == 1


def test_timed_request_retries_connection_errors():
    sess = SequenceSession([
        requests.ConnectionError("boom"),
        requests.ConnectionError("boom"),
        _ok(),
    ])
    resp = _timed_request(sess, "get", f"{BASE}/index.jsp", 120, retries=2)
    assert resp.status_code == 200
    assert len(sess.calls) == 3


def test_timed_request_never_retries_429():
    sess = SequenceSession([_err429(), _ok()])
    with pytest.raises(requests.HTTPError):
        _timed_request(sess, "get", f"{BASE}/index.jsp", 120, retries=2)
    assert len(sess.calls) == 1


def test_timed_request_exhausted_retries_raise():
    sess = SequenceSession([_err500(), _err500(), _err500()])
    with pytest.raises(requests.HTTPError):
        _timed_request(sess, "get", f"{BASE}/index.jsp", 120, retries=2)
    assert len(sess.calls) == 3


# --- scraper path --------------------------------------------------------------

def test_scraper_request_retries_then_succeeds():
    sess = SequenceSession([_err500(), _ok()])
    resp = _request_with_retry(sess, "get", f"{BASE}/index.jsp", 120,
                               retries=1)
    assert resp.status_code == 200
    assert len(sess.calls) == 2


# --- threading: _fetch_theme_cubes honours retries -----------------------------

def test_fetch_theme_cubes_retries():
    sess = SequenceSession([
        _err500(f"{BASE}/ThemeRequestServlet"),
        _ok(f"{BASE}/index.jsp"),  # POST retry
        FakeResponse(fixture_bytes("theme_AAAB_index.html"), 200,
                     f"{BASE}/index.jsp"),
    ])
    cubes = _fetch_theme_cubes(sess, "AAAB", 120, retries=1)
    assert "NT5C01" in cubes
    assert len(sess.calls) == 3


# --- validation -----------------------------------------------------------------

@pytest.mark.parametrize("bad", [-1, 1.5, "2", True, None])
def test_retries_invalid_rejected(tmp_data_dir, bad):
    with pytest.raises(ValueError, match="retries"):
        update_cube_inventory(data_dir=tmp_data_dir, themes=["CABA"],
                              retries=bad)
    with pytest.raises(ValueError, match="retries"):
        update_member_inventory("NT5C01", data_dir=tmp_data_dir,
                                retries=bad)
    with pytest.raises(ValueError, match="retries"):
        get_data("NT5C01", ["2015"], ["Férfi"], data_dir=tmp_data_dir,
                 retries=bad)
