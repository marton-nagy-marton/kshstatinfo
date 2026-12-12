"""Manifest + inventory_status() (v0.4.0).

Tests use mocked sessions — no live requests. The manifest lives
next to the CSVs in the data dir in use and is written atomically;
a manifest write failure never breaks the inventory write.
"""
import json

import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo.errors import ScrapingError
from kshstatinfo.inventory import (
    inventory_status,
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


def _manifest(tmp_data_dir):
    path = tmp_data_dir / "inventory_manifest.json"
    assert path.exists(), "manifest was not written"
    return json.loads(path.read_text(encoding="utf-8"))


# --- written by the update functions ----------------------------------------

def test_manifest_written_by_cube_update(tmp_data_dir):
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_cube_routes()), sleep=0,
    )
    assert summary["quirks"] == []
    data = _manifest(tmp_data_dir)
    entry = data["themes"]["AAAB"]
    assert entry["cubes"] == 16
    assert entry["checked_at"]  # UTC ISO string
    assert data["cubes"] == {}


def test_manifest_written_by_member_update(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=FakeSession(_member_routes()), sleep=0,
    )
    assert summary["quirks"] == []
    data = _manifest(tmp_data_dir)
    entry = data["cubes"]["NT5C01"]
    assert entry["status"] == "ok"
    assert entry["members"] == 10
    assert entry["dims"] == 5
    assert entry["seconds"] is not None
    # Phase 3: the fingerprint is filled from the enumerated rows.
    assert entry["fingerprint"].startswith("sha256:")
    assert entry["skipped_unchanged"] is False
    assert entry["checked_at"]
    assert data["themes"] == {}


def test_manifest_updated_in_place(tmp_data_dir):
    update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=FakeSession(_member_routes()), sleep=0,
    )
    first = _manifest(tmp_data_dir)["cubes"]["NT5C01"]["checked_at"]
    update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_cube_routes()), sleep=0,
    )
    data = _manifest(tmp_data_dir)
    # The cube entry survives the theme update; the theme entry is added.
    assert data["cubes"]["NT5C01"]["checked_at"] == first
    assert data["themes"]["AAAB"]["cubes"] == 16
    # No temp files left behind by the atomic writes.
    assert not list(tmp_data_dir.glob("*.tmp"))


# --- inventory_status --------------------------------------------------------

def test_inventory_status_without_manifest(tmp_data_dir):
    status = inventory_status(data_dir=tmp_data_dir)
    assert status["cubes"] == 9
    assert status["members"] == 350
    assert status["themes"] == 7
    assert status["newest_check"] is None
    assert status["oldest_check"] is None
    assert status["never_checked"] == sorted(
        load_cube_inventory(tmp_data_dir)["cube_code"])
    assert status["failing"] == []
    assert status["manifest_path"] == str(
        tmp_data_dir / "inventory_manifest.json")


def test_inventory_status_with_manifest(tmp_data_dir):
    update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=FakeSession(_member_routes()), sleep=0,
    )
    update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_cube_routes()), sleep=0,
    )
    status = inventory_status(data_dir=tmp_data_dir)
    assert status["cubes"] == 22  # 9 + 13 new AAAB cubes
    assert status["members"] == 350
    assert status["themes"] == 7
    assert status["newest_check"] is not None
    assert status["oldest_check"] is not None
    assert status["oldest_check"] <= status["newest_check"]
    assert "NT5C01" not in status["never_checked"]
    assert len(status["never_checked"]) == 22 - 1
    assert status["failing"] == []


DB_ERROR_HTML = (
    "<html><head><title>KSH Statinfo v42 | Témakör választó</title></head>"
    "<body>Adatbázis hiba történt az adatok lekérdezése során.</body>"
    "</html>"
).encode()


def test_inventory_status_failing(tmp_data_dir):
    routes = [
        ("get", "index.jsp",
         FakeResponse(b"<html></html>", 200, f"{BASE}/index.jsp")),
        ("get", "QueryServlet?ha=NT5C01",
         FakeResponse(DB_ERROR_HTML, 200, f"{BASE}/error.jsp")),
    ]
    with pytest.raises(ScrapingError, match="Server-side failure"):
        update_member_inventory(
            "NT5C01", data_dir=tmp_data_dir, workers=1,
            session=FakeSession(routes), sleep=0)
    status = inventory_status(data_dir=tmp_data_dir)
    assert status["failing"] == ["NT5C01"]
    assert "NT5C01" not in status["never_checked"]


# --- write-failure tolerance --------------------------------------------------

def test_manifest_write_failure_does_not_break_update(tmp_data_dir):
    # A directory where the manifest file should be: the atomic write
    # cannot replace it, so the manifest update fails — but the
    # inventory write must still succeed and the failure is a quirk.
    (tmp_data_dir / "inventory_manifest.json").mkdir()
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=FakeSession(_member_routes()), sleep=0,
    )
    assert summary["status"] == "ok"
    assert summary["members"] == 10
    assert any("manifest update failed" in q for q in summary["quirks"])
    df = load_member_inventory(tmp_data_dir)
    assert len(df[df["cube_code"] == "NT5C01"]) == 10


def test_manifest_write_failure_cube_update(tmp_data_dir):
    (tmp_data_dir / "inventory_manifest.json").mkdir()
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=1,
        session=FakeSession(_cube_routes()), sleep=0,
    )
    assert summary["themes_done"] == 1
    assert any("manifest update failed" in q for q in summary["quirks"])
    df = load_cube_inventory(tmp_data_dir)
    assert len(df) == 22
