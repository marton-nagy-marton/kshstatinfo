"""Clean stop (v0.4.0): KeyboardInterrupt returns a summary.

A fake session raises KeyboardInterrupt mid-run; the update must
return the normal summary dict with ``stopped_early=True`` and the
already-finished units' rows must be on disk. No live requests.
"""
import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo.inventory import (
    load_cube_inventory,
    load_member_inventory,
    update_cube_inventory,
    update_member_inventory,
)

BASE = "https://statinfo.ksh.hu/Statinfo"


def _cube_routes():
    return [
        ("post", "ThemeRequestServlet",
         FakeResponse(b"", 200, f"{BASE}/index.jsp")),
        ("get", "index.jsp",
         FakeResponse(fixture_bytes("theme_AAAB_index.html"), 200,
                      f"{BASE}/index.jsp")),
    ]


def _member_routes():
    return [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(fixture_bytes("step1a_queryservlet.html"), 200,
                      f"{BASE}/haDetails.jsp?query=kshquery&lang=hu")),
        ("post", "haDetails.jsp",
         FakeResponse(fixture_bytes("member_select.html"), 200,
                      f"{BASE}/haDetails.jsp")),
    ]


class InterruptOnNthPostSession(FakeSession):
    """Raises KeyboardInterrupt on the Nth POST (1-based)."""

    def __init__(self, routes, n):
        super().__init__(routes)
        self.n = n
        self.posts = 0

    def request(self, method, url, timeout=None, **kw):
        if method.lower() == "post":
            self.posts += 1
            if self.posts >= self.n:
                raise KeyboardInterrupt("simulated Ctrl-C")
        return super().request(method, url, timeout=timeout, **kw)


def test_cube_stop_sequential(tmp_data_dir):
    # Theme 1 crawls fine (POST 1), theme 2's POST raises
    # KeyboardInterrupt: the run stops with theme 1 saved.
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB", "ABBA"], workers=1,
        session=InterruptOnNthPostSession(_cube_routes(), 2), sleep=0,
    )
    assert summary["stopped_early"] is True
    assert summary["themes_done"] == 1
    assert "adaptive" in summary
    df = load_cube_inventory(tmp_data_dir)
    # Exactly one theme was crawled to 16 cubes (the fixture page is
    # served for whichever theme went first).
    crawled = [t for t in ("AAAB", "ABBA")
               if len(df[df["theme_code"] == t]) == 16]
    assert len(crawled) == 1
    assert summary["cubes_total"] == len(df)


def test_member_stop_sequential(tmp_data_dir):
    # Dimension 1 (Mutatók) enumerates fine (POST 1); dimension 2's
    # POST raises KeyboardInterrupt: the run stops with dimension 1
    # saved.
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=InterruptOnNthPostSession(_member_routes(), 2),
        sleep=0,
    )
    assert summary["stopped_early"] is True
    assert summary["status"] == "stopped"
    assert summary["dims"] == 1
    assert summary["members"] == 2
    assert summary["dimensions_completed"] == ["Mutatók"]
    df = load_member_inventory(tmp_data_dir)
    nt5 = df[df["cube_code"] == "NT5C01"]
    assert len(nt5) == 2
    assert set(nt5["dimension_name"]) == {"Mutatók"}
    # Other cubes' rows are untouched.
    assert len(df) == 350 - 10 + 2


def test_member_stop_parallel_setup(tmp_data_dir):
    # KeyboardInterrupt during the setup phase (before any dimension
    # starts) returns a stopped summary with 0 dimensions, and does
    # not propagate.
    class InterruptOnGetSession(FakeSession):
        def request(self, method, url, timeout=None, **kw):
            if method.lower() == "get" and "index.jsp" in url:
                raise KeyboardInterrupt("simulated Ctrl-C")
            return super().request(method, url, timeout=timeout, **kw)

    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=4,
        session_factory=lambda: InterruptOnGetSession(_member_routes()),
        sleep=0,
    )
    assert summary["stopped_early"] is True
    assert summary["status"] == "stopped"
    assert summary["dims"] == 0
    assert summary["members"] == 0
    assert summary["dimensions_completed"] == []
    # Nothing was written for the cube (the seed rows are intact).
    df = load_member_inventory(tmp_data_dir)
    assert len(df[df["cube_code"] == "NT5C01"]) == 10


def test_member_stop_sequential_with_sync(tmp_data_dir):
    # A stopped run with sync=True returns the partial sync report
    # instead of raising, and the sync post-pass is skipped for cubes.
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=InterruptOnNthPostSession(_member_routes(), 2),
        sleep=0, sync=True,
    )
    assert summary["stopped_early"] is True
    assert summary["status"] == "stopped"
    report = summary["sync_report"]
    assert report["partial"] is True
    assert report["dimensions"] == ["Mutatók"]
    assert report["unchanged"] == 2


def test_cube_stop_with_sync_skips_pruning(tmp_data_dir):
    # A stopped cube run must NOT prune: the sync post-pass applies
    # only to completed runs, so no sync_report key is present.
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB", "ABBA"], workers=1,
        session=InterruptOnNthPostSession(_cube_routes(), 2), sleep=0,
        sync=True,
    )
    assert summary["stopped_early"] is True
    assert "sync_report" not in summary
    df = load_cube_inventory(tmp_data_dir)
    # Theme 1's cubes were added (13 new if AAAB went first, 16 if
    # ABBA did — the fixture page is served for either theme) and
    # nothing was pruned: the seed's 9 rows all survive.
    assert len(df) in (22, 25)
    assert len(df[df["theme_code"] == "AAAB"]) >= 3
