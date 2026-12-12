"""Shared fixtures for the kshstatinfo test suite.

All offline tests run against captured pages and small inventory
slices in ``tests/fixtures/`` — no live requests. The live tests are
in ``test_live.py`` and are deselected by default (``addopts`` in
``pyproject.toml``); run them explicitly with ``-m live``.
"""
import shutil
import sys
from pathlib import Path

import pandas as pd
import pytest

# Make the src layout importable even without an install.
SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def fixture_path(name):
    return FIXTURES / name


def fixture_bytes(name):
    return (FIXTURES / name).read_bytes()


@pytest.fixture()
def cubes_df():
    return pd.read_csv(FIXTURES / "cubes.csv", dtype=str, keep_default_na=False)


@pytest.fixture()
def members_df():
    return pd.read_csv(FIXTURES / "members.csv", dtype=str, keep_default_na=False)


@pytest.fixture()
def nt5_members(members_df):
    return members_df[members_df["cube_code"] == "NT5C01"].reset_index(drop=True)


@pytest.fixture()
def tmp_data_dir(tmp_path):
    """A writable inventory dir seeded with the fixture CSVs."""
    shutil.copy(FIXTURES / "cubes.csv", tmp_path / "cubes.csv")
    shutil.copy(FIXTURES / "members.csv", tmp_path / "members.csv")
    return tmp_path


@pytest.fixture(autouse=True)
def _block_live_requests(request, monkeypatch):
    """Offline guard: any real HTTP request in a non-live test fails.

    FakeSession does not subclass requests.Session, so injected fakes
    are unaffected; a test that forgets to inject a session (workers=1
    with no ``session=``) would otherwise hit the real site — the
    full sweep runs against it, so that must never happen silently.
    Tests carrying the ``live`` marker are exempt.
    """
    if request.node.get_closest_marker("live"):
        return
    import requests

    def _blocked(self, *args, **kwargs):
        raise AssertionError(
            "live HTTP request attempted in an offline test — "
            "inject a FakeSession/session_factory")

    monkeypatch.setattr(requests.Session, "request", _blocked)


class FakeResponse:
    """Minimal requests.Response stand-in."""

    def __init__(self, content=b"", status_code=200, url="", headers=None):
        self.content = content if isinstance(content, bytes) else content.encode("utf-8")
        self.status_code = status_code
        self.url = url
        self.headers = headers or {}

    @property
    def text(self):
        return self.content.decode("utf-8", errors="ignore")

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code} for {self.url}")


class FakeSession:
    """A requests.Session stand-in serving canned responses.

    ``routes`` is a list of ``(method, url_substring, FakeResponse)``
    tried in order; the first match wins. ``calls`` records every
    (method, url) so tests can assert no request was made.
    """

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.headers = {}

    def _match(self, method, url):
        self.calls.append((method, url))
        for m, sub, resp in self.routes:
            if m == method and sub in url:
                return resp
        raise AssertionError(f"FakeSession: no route for {method} {url}")

    def request(self, method, url, timeout=None, **kw):
        return self._match(method.lower(), url)

    def get(self, url, timeout=None, **kw):
        return self._match("get", url)

    def post(self, url, timeout=None, **kw):
        return self._match("post", url)

    def close(self):
        pass
