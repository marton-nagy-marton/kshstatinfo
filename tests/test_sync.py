"""Sync mode (v0.4.0): ``sync=True`` prunes + reports the diff.

Tests use mocked sessions — no live requests. Cube sync is scoped
to the themes actually crawled; member sync is scoped to the
dimensions actually enumerated.
"""
import shutil

import pandas as pd
import pytest
import requests

from conftest import FakeResponse, FakeSession, fixture_bytes, fixture_path
from kshstatinfo.inventory import (
    load_cube_inventory,
    load_member_inventory,
    parse_cubes,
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


def _empty_cube_routes():
    """A theme whose fresh crawl returns zero cubes."""
    return [
        ("post", "ThemeRequestServlet",
         FakeResponse(b"", 200, f"{BASE}/index.jsp")),
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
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


# --- cube sync ---------------------------------------------------------------

def test_cube_sync_adds_removes_and_reports(tmp_data_dir):
    stored_aaab = {"NT1A01", "NT5C01", "NT6C01"}
    fresh = set(parse_cubes(fixture_bytes("theme_AAAB_index.html")))
    assert len(fresh) == 16
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_cube_routes()),
        sleep=0, sync=True,
    )
    assert summary["sync_report"] == {
        "added": sorted(fresh - stored_aaab),
        "removed": sorted(stored_aaab - fresh),
        "unchanged": len(fresh & stored_aaab),
        "skipped_empty": [],
    }
    df = load_cube_inventory(tmp_data_dir)
    assert set(df[df["theme_code"] == "AAAB"]["cube_code"]) == fresh
    assert summary["cubes_total"] == len(df)
    # Cubes of themes NOT crawled survive untouched.
    assert "UAE101" in set(df["cube_code"])


def test_cube_sync_scoped_to_crawled_themes(tmp_data_dir):
    # The fixture seed has AAAB cubes NT1A01/NT5C01/NT6C01; the fresh
    # crawl returns all three, so nothing is removed — but a cube
    # planted in an uncrawled theme must survive a sync run.
    df = load_cube_inventory(tmp_data_dir)
    extra = pd.DataFrame([{
        "theme_code": "CABA", "theme_name": "Levegőszennyezés",
        "cube_code": "ZZZ999", "cube_title": "planted, uncrawled theme"}])
    pd.concat([df, extra], ignore_index=True).to_csv(
        tmp_data_dir / "cubes.csv", index=False)
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_cube_routes()),
        sleep=0, sync=True,
    )
    assert summary["sync_report"]["removed"] == []
    df = load_cube_inventory(tmp_data_dir)
    assert "ZZZ999" in set(df["cube_code"])


def test_cube_sync_empty_theme_not_pruned(tmp_data_dir):
    # A crawled theme whose fresh crawl returned zero cubes is NOT
    # pruned (more likely a parse quirk than a theme losing every
    # cube); it is listed in skipped_empty instead.
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_empty_cube_routes()),
        sleep=0, sync=True,
    )
    assert summary["sync_report"] == {
        "added": [], "removed": [], "unchanged": 0,
        "skipped_empty": ["AAAB"],
    }
    df = load_cube_inventory(tmp_data_dir)
    assert set(df[df["theme_code"] == "AAAB"]["cube_code"]) == {
        "NT1A01", "NT5C01", "NT6C01"}


def test_cube_sync_false_keeps_append_only(tmp_data_dir):
    # Default behaviour: no pruning, no sync_report key. The fresh
    # crawl adds 13 new AAAB cubes; the 3 stored ones stay even if
    # they were absent from the fresh crawl (they are not, here).
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_cube_routes()),
        sleep=0, sync=False,
    )
    assert "sync_report" not in summary
    df = load_cube_inventory(tmp_data_dir)
    assert len(df) == 9 + 13
    assert set(df[df["theme_code"] == "AAAB"]["cube_code"]) == set(
        parse_cubes(fixture_bytes("theme_AAAB_index.html")))


def test_cube_sync_false_no_pruning_when_fresh_is_subset(tmp_data_dir):
    # With an empty fresh crawl and sync=False, nothing is dropped.
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_empty_cube_routes()),
        sleep=0, sync=False,
    )
    assert "sync_report" not in summary
    df = load_cube_inventory(tmp_data_dir)
    assert len(df) == 9


# --- member sync -------------------------------------------------------------

def _mocked_nt5_dir(tmp_path, name="mocked"):
    """A data dir whose NT5C01 rows are exactly what the mocked
    enumeration produces (5 dims x the 2 canned members from
    member_select.html). The fixture members.csv carries the real
    per-dimension codes, which the mocked page does not return, so
    sync tests seed from a mocked run instead of the fixture."""
    d = tmp_path / name
    d.mkdir()
    shutil.copy(fixture_path("cubes.csv"), d / "cubes.csv")
    shutil.copy(fixture_path("members.csv"), d / "members.csv")
    update_member_inventory(
        "NT5C01", data_dir=d, workers=1,
        session=FakeSession(_member_routes()), sleep=0)
    return d


def test_member_sync_unchanged(tmp_path):
    d = _mocked_nt5_dir(tmp_path)
    summary = update_member_inventory(
        "NT5C01", data_dir=d, workers=1,
        session=FakeSession(_member_routes()), sleep=0, sync=True,
    )
    assert summary["status"] == "ok"
    assert summary["sync_report"] == {
        "added": [], "removed": [], "unchanged": 10, "partial": False,
        "dimensions": ["Időszak", "Korcsoport", "Mutatók", "Nem",
                       "Terület"],
    }


def test_member_sync_added_and_removed(tmp_path):
    # Seed: one NT5C01 row dropped (will be "added" back) and one
    # stale row planted (will be "removed").
    d = _mocked_nt5_dir(tmp_path)
    members = pd.read_csv(d / "members.csv", dtype=str,
                          keep_default_na=False)
    nt5 = members[members["cube_code"] == "NT5C01"]
    dropped = nt5.iloc[0]
    members = members.drop(nt5.index[0])
    stale = pd.DataFrame([{
        "cube_code": "NT5C01", "dimension_name": "Nem",
        "dimension_code": "", "member_code": "STALE1",
        "member_name": "Stale member", "parent_code": "", "depth": "0"}])
    pd.concat([members, stale], ignore_index=True).to_csv(
        d / "members.csv", index=False)
    summary = update_member_inventory(
        "NT5C01", data_dir=d, workers=1,
        session=FakeSession(_member_routes()), sleep=0, sync=True,
    )
    assert summary["status"] == "ok"
    assert summary["sync_report"] == {
        "added": [dropped["member_code"]],
        "removed": ["STALE1"],
        "unchanged": 9,
        "partial": False,
        "dimensions": ["Időszak", "Korcsoport", "Mutatók", "Nem",
                       "Terület"],
    }
    df = load_member_inventory(d)
    assert "STALE1" not in set(df["member_code"])
    assert dropped["member_code"] in set(
        df[df["cube_code"] == "NT5C01"]["member_code"])


class FailingSecondPostSession(FakeSession):
    """First dimension POST succeeds; the second raises ConnectionError.

    ``retries=0`` in the test keeps _timed_request from sleeping on
    the retry backoff.
    """

    def __init__(self, routes):
        super().__init__(routes)
        self.posts = 0

    def request(self, method, url, timeout=None, **kw):
        if method.lower() == "post":
            self.posts += 1
            if self.posts >= 2:
                raise requests.ConnectionError("boom")
        return super().request(method, url, timeout=timeout, **kw)


def test_member_sync_partial_report(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=FailingSecondPostSession(_member_routes()),
        sleep=0, sync=True, retries=0,
    )
    assert summary["status"] == "failed"
    assert "error" in summary
    report = summary["sync_report"]
    assert report["partial"] is True
    # Only the first dimension (Mutatók) completed.
    assert report["dimensions"] == ["Mutatók"]
    assert report["unchanged"] == 2  # Mutatók's 2 members, re-enumerated
    assert report["added"] == []
    assert report["removed"] == []
    # The completed dimension's rows are on disk.
    df = load_member_inventory(tmp_data_dir)
    nt5 = df[df["cube_code"] == "NT5C01"]
    assert len(nt5) == 2
    assert set(nt5["dimension_name"]) == {"Mutatók"}


def test_member_sync_false_failure_raises(tmp_data_dir):
    # sync=False keeps the pre-0.4.0 behaviour: the failure raises,
    # no summary (and no sync_report) is returned.
    with pytest.raises(requests.ConnectionError, match="boom"):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir, workers=1,
            session=FailingSecondPostSession(_member_routes()),
            sleep=0, sync=False, retries=0,
        )
    # The completed dimension's rows are still on disk.
    df = load_member_inventory(tmp_data_dir)
    nt5 = df[df["cube_code"] == "NT5C01"]
    assert len(nt5) == 2


def test_member_sync_false_no_sync_report(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=FakeSession(_member_routes()), sleep=0, sync=False,
    )
    assert summary["status"] == "ok"
    assert "sync_report" not in summary
