"""Adaptive concurrency (v0.4.0): port of the sweep runner's controller.

Tests the pure decision function, the permit pool and the controller
thread against fake stats (no network), plus the public update
functions with adaptive=True against mocked sessions. The decision
table is ported from members/test_adaptive.py in the sweep runner.
"""
import inspect
import threading
import time

import pytest

from conftest import FakeResponse, FakeSession, fixture_bytes
from kshstatinfo.adaptive import (
    AdaptiveContext,
    AdaptivePool,
    AdaptiveStats,
    _adaptive_controller,
    adaptive_decide,
    adaptive_summary_disabled,
)
from kshstatinfo.inventory import (
    load_cube_inventory,
    load_member_inventory,
    update_cube_inventory,
    update_member_inventory,
)

BASE = "https://statinfo.ksh.hu/Statinfo"


def outcomes(latencies, n_fail=0):
    out = [(s, True) for s in latencies]
    out += [(None, False)] * n_fail
    return out


# --- the pure decision function ---------------------------------------------

def test_decide():
    # Too few samples: hold whatever the count is.
    assert adaptive_decide(outcomes([3.0] * 5), 16, 1, 32)[0] == 16
    # Fast + clean: grow by one.
    assert adaptive_decide(outcomes([3.0] * 60), 16, 1, 32)[0] == 17
    # Fast + clean at the ceiling: stay.
    assert adaptive_decide(outcomes([3.0] * 60), 32, 1, 32)[0] == 32
    # Slow: shrink by one.
    assert adaptive_decide(outcomes([25.0] * 60), 16, 1, 32)[0] == 15
    # Slow at the floor: stay.
    assert adaptive_decide(outcomes([25.0] * 60), 1, 1, 32)[0] == 1
    # Mid band: hold.
    assert adaptive_decide(outcomes([12.0] * 60), 16, 1, 32)[0] == 16
    # Errors 10%: shrink by one even though latency is fine.
    assert adaptive_decide(outcomes([5.0] * 54, 6), 16, 1, 32)[0] == 15
    # Errors 30%: shrink by two.
    assert adaptive_decide(outcomes([5.0] * 42, 18), 16, 1, 32)[0] == 14
    # Fast but 5% errors: hold (not clean enough to grow).
    assert adaptive_decide(outcomes([3.0] * 57, 3), 16, 1, 32)[0] == 16
    # Outage pattern: requests look fast (small error page) but cubes fail.
    assert adaptive_decide(outcomes([3.8] * 40, 20), 16, 1, 32)[0] == 14
    # Boundaries: median exactly 8.0 grows, exactly 20.0 shrinks.
    assert adaptive_decide(outcomes([8.0] * 60), 16, 1, 32)[0] == 17
    assert adaptive_decide(outcomes([20.0] * 60), 16, 1, 32)[0] == 15


# --- the permit pool --------------------------------------------------------

def test_pool_targets():
    # Idle permits move immediately; busy permits are held back on release.
    pool = AdaptivePool(ceiling=32, initial=4)
    assert pool.live == 4
    pool.acquire()
    pool.acquire()  # 2 in use, 2 free
    pool.set_target(3)
    assert pool.live == 3, pool.live  # one idle permit held at once
    pool.release()  # live stays 3: permit returned, target met
    assert pool.live == 3
    pool.set_target(2)
    assert pool.live == 2
    pool.set_target(4)
    assert pool.live == 4  # held permits released immediately

    # The case the semaphore version failed: all permits in use, target
    # drops, and the decrease applies the moment a unit finishes.
    pool = AdaptivePool(ceiling=8, initial=2)
    pool.acquire()
    pool.acquire()  # free 0, in use 2
    pool.set_target(1)
    assert pool.live == 2  # nothing free to take yet
    pool.release()
    assert pool.live == 1, pool.live  # finished unit's permit held back
    pool.release()
    assert pool.live == 1  # further releases keep it at target


# --- the controller thread ---------------------------------------------------

def _run_controller(pool, stats, state, interval, seconds):
    stop = threading.Event()
    t = threading.Thread(
        target=_adaptive_controller,
        args=(pool, stats, state, interval, 1, 32, stop), daemon=True)
    t.start()
    time.sleep(seconds)
    stop.set()
    t.join(timeout=10)
    assert not t.is_alive(), "controller thread did not stop"
    return state


def test_controller_moves_pool():
    # Shrink: 4 workers, slow server -> fewer, live count tracks state.
    pool = AdaptivePool(ceiling=32, initial=4)
    stats = AdaptiveStats()
    for _ in range(60):
        stats.record_request(25.0, True)
    state = {"workers": 4, "adjustments": 0, "lock": threading.Lock()}
    _run_controller(pool, stats, state, 1, 2.5)
    assert state["workers"] < 4, state
    assert state["adjustments"] >= 1
    assert pool.live == state["workers"]

    # Grow: 2 workers, fast clean server -> more, live count tracks state.
    pool = AdaptivePool(ceiling=32, initial=2)
    stats = AdaptiveStats()
    for _ in range(60):
        stats.record_request(3.0, True)
    state = {"workers": 2, "adjustments": 0, "lock": threading.Lock()}
    _run_controller(pool, stats, state, 1, 2.5)
    assert state["workers"] > 2, state
    assert pool.live == state["workers"]


def test_decrease_waits_for_running_unit():
    # Both permits held by running units; the controller wants 2 -> 1
    # and the decrease lands as soon as a unit finishes, without the
    # controller blocking on the permits.
    pool = AdaptivePool(ceiling=8, initial=2)

    def hold():
        pool.acquire()
        time.sleep(2)
        pool.release()

    holders = [threading.Thread(target=hold) for _ in range(2)]
    for h in holders:
        h.start()
    time.sleep(0.2)  # let both holders take the permits
    assert pool.live == 2
    stats = AdaptiveStats()
    for _ in range(60):
        stats.record_request(25.0, True)
    state = {"workers": 2, "adjustments": 0, "lock": threading.Lock()}
    _run_controller(pool, stats, state, 1, 5)
    for h in holders:
        h.join(timeout=5)
    assert state["workers"] == 1, state
    assert pool.live == 1


def test_stats_thread_safe():
    stats = AdaptiveStats()

    def rec(n):
        for i in range(n):
            stats.record_request(1.0 + (i % 5), True)
            if i % 10 == 0:
                stats.record_unit_failure()

    threads = [threading.Thread(target=rec, args=(200,)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    recent = stats.recent(100000)
    assert len(recent) == 1000, len(recent)  # deque maxlen caps it
    assert sum(1 for _s, ok in recent if not ok) > 0


def test_stats_unit_failure_counts_as_error():
    stats = AdaptiveStats()
    for _ in range(40):
        stats.record_request(3.8, True)
    for _ in range(20):
        stats.record_unit_failure()
    # Outage pattern: fast requests + failed units -> shrink by two.
    assert adaptive_decide(stats.recent(60), 16, 1, 32)[0] == 14


# --- the context + summary shape --------------------------------------------

def test_adaptive_context_clamps_initial():
    ctx = AdaptiveContext(16, 1, 8, 30)
    assert ctx.initial == 8  # workers above the range is clamped
    assert ctx.summary()["initial"] == 8
    assert ctx.summary()["range"] == [1, 8]
    ctx = AdaptiveContext(0, 1, 8, 30)
    assert ctx.initial == 1  # workers below the range is clamped


def test_adaptive_summary_disabled():
    assert adaptive_summary_disabled() == {"enabled": False}


# --- public API: defaults, validation, end-to-end ----------------------------

@pytest.mark.parametrize(
    "fn", [update_cube_inventory, update_member_inventory])
def test_adaptive_param_defaults(fn):
    params = inspect.signature(fn).parameters
    assert params["adaptive"].default is False
    assert params["workers_min"].default == 1
    assert params["workers_max"].default == 32
    assert params["adaptive_interval"].default == 30


@pytest.mark.parametrize(
    "kwargs",
    [dict(workers_min=0), dict(workers_min=-1), dict(workers_min=1.5),
     dict(workers_min="1"), dict(workers_min=True),
     dict(workers_max=0), dict(workers_max=-2),
     dict(workers_min=8, workers_max=4),
     dict(adaptive_interval=0), dict(adaptive_interval=-5),
     dict(adaptive_interval="30")])
def test_adaptive_params_invalid_rejected(tmp_data_dir, kwargs):
    with pytest.raises(ValueError):
        update_cube_inventory(data_dir=tmp_data_dir, themes=["CABA"],
                              adaptive=True, **kwargs)
    with pytest.raises(ValueError):
        update_member_inventory("NT5C01", data_dir=tmp_data_dir,
                                adaptive=True, **kwargs)


def test_adaptive_params_not_validated_when_off(tmp_data_dir):
    # Validation only applies when adaptive=True (sweep behaviour):
    # out-of-range bounds are ignored when the feature is off.
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["CABA"], workers=1,
        session=FakeSession(_cube_routes()),
        adaptive=False, workers_min=0, workers_max=0, adaptive_interval=0,
    )
    assert summary["adaptive"] == {"enabled": False}
    assert summary["themes_done"] == 1


def test_adaptive_false_keeps_fixed_worker_path(tmp_data_dir):
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=4,
        session_factory=lambda: FakeSession(_cube_routes()),
    )
    assert summary["adaptive"] == {"enabled": False}
    assert summary["workers"] == 4
    assert summary["themes_done"] == 1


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


def test_adaptive_cube_end_to_end_mocked(tmp_data_dir):
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=4,
        session_factory=lambda: FakeSession(_cube_routes()),
        adaptive=True, workers_min=1, workers_max=8, adaptive_interval=1,
        sleep=0,
    )
    assert summary["themes_done"] == 1
    block = summary["adaptive"]
    assert block["enabled"] is True
    assert block["initial"] == 4
    assert block["final"] == 4  # too few outcomes to adjust (< 20)
    assert block["adjustments"] == 0
    assert block["range"] == [1, 8]
    assert len(load_cube_inventory(tmp_data_dir)) == 9 - 3 + 16


def test_adaptive_workers_clamped_to_range(tmp_data_dir):
    summary = update_cube_inventory(
        data_dir=tmp_data_dir, themes=["AAAB"], workers=16,
        session_factory=lambda: FakeSession(_cube_routes()),
        adaptive=True, workers_min=1, workers_max=8, adaptive_interval=1,
        sleep=0,
    )
    assert summary["adaptive"]["initial"] == 8
    assert summary["adaptive"]["range"] == [1, 8]


def test_adaptive_member_end_to_end_mocked(tmp_data_dir):
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=4,
        session_factory=lambda: FakeSession(_member_routes()),
        adaptive=True, workers_min=1, workers_max=8, adaptive_interval=1,
        sleep=0,
    )
    assert summary["status"] == "ok"
    assert summary["members"] == 10
    block = summary["adaptive"]
    assert block["enabled"] is True
    assert block["initial"] == 4
    assert block["range"] == [1, 8]
    df = load_member_inventory(tmp_data_dir)
    assert len(df[df["cube_code"] == "NT5C01"]) == 10


def test_adaptive_workers1_allowed(tmp_data_dir):
    # workers=1 + adaptive=True is allowed: sequential path, no
    # controller thread, target stays 1, block still reported.
    summary = update_member_inventory(
        "NT5C01", data_dir=tmp_data_dir, workers=1,
        session=FakeSession(_member_routes()),
        adaptive=True, workers_min=1, workers_max=8, adaptive_interval=1,
        sleep=0,
    )
    assert summary["status"] == "ok"
    block = summary["adaptive"]
    assert block["enabled"] is True
    assert block["initial"] == 1
    assert block["final"] == 1
    assert block["adjustments"] == 0


def test_controller_decides_from_target_not_live():
    # A shrink to 14 is pending (16 permits in use); the next tick's
    # shrink signal must not raise the target back to 15.
    pool = AdaptivePool(32, 16)
    for _ in range(16):
        pool.acquire()
    pool.set_target(14)
    assert pool.live == 16 and pool.target == 14
    new, _reason = adaptive_decide(
        [(1.0, True)] * 18 + [(None, False)] * 2, pool.target, 1, 32)
    assert new <= 14
