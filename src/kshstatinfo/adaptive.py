"""Adaptive concurrency for inventory updates (ported from the sweep
runner, ``members/sweep_combined.py``).

The Statinfo server is a single slow app: per-request latency grows
with concurrency, and under load it sheds connections or returns
empty/DB-error pages. A fixed worker count is therefore either too
timid when the server is fast or too aggressive when it is slow.
With ``adaptive=True``, a controller thread watches the *measured*
request latency and error rate over a recent window and moves the
live worker count between ``workers_min`` and ``workers_max``, one
step at a time (two on severe errors). Enforcement is a permit pool:
the executor always runs at the ceiling, but a unit of work may only
start while it holds a permit, and the controller adds/removes
permits. Latency here is per request as the client sees it
(including the server being slow), so the count follows the server
rather than a fixed guess. DB-error pages return fast but fail the
unit, so unit failures count as errors too — otherwise the
controller would wrongly speed up into an outage.
"""
import threading
import time
from collections import deque

ADAPTIVE_WINDOW = 60           # recent outcomes considered per decision
ADAPTIVE_MIN_SAMPLE = 20       # outcomes needed before any decision
ADAPTIVE_LAT_LO = 8.0          # median latency (s): at/below -> grow
ADAPTIVE_LAT_HI = 20.0         # median latency (s): at/above -> shrink
ADAPTIVE_ERR_LO = 0.02         # error rate: at/below -> may grow
ADAPTIVE_ERR_HI = 0.08         # error rate: at/above -> shrink by 1
ADAPTIVE_ERR_SEVERE = 0.20     # error rate: at/above -> shrink by 2


class AdaptiveStats:
    """Thread-safe ring of recent request/unit outcomes: (seconds|None, ok)."""

    def __init__(self, maxlen=1000):
        self.lock = threading.Lock()
        self.outcomes = deque(maxlen=maxlen)

    def record_request(self, seconds, ok):
        with self.lock:
            self.outcomes.append((seconds, ok))

    def record_unit_failure(self):
        """A unit of work (theme crawl / dimension enumeration) failed.

        Recorded as an error outcome with no latency: fast error
        pages (e.g. a DB-error page) must drive the count *down*,
        not up.
        """
        with self.lock:
            self.outcomes.append((None, False))

    def recent(self, n):
        with self.lock:
            return list(self.outcomes)[-n:]


def adaptive_decide(outcomes, current, lo, hi):
    """Pure decision: recent outcomes + current workers -> (new, reason)."""
    if len(outcomes) < ADAPTIVE_MIN_SAMPLE:
        return current, "warming up"
    lats = sorted(s for s, ok in outcomes if ok and s is not None)
    errs = sum(1 for _s, ok in outcomes if not ok)
    err_rate = errs / len(outcomes)
    med = lats[len(lats) // 2] if lats else None
    if err_rate >= ADAPTIVE_ERR_SEVERE:
        return max(lo, current - 2), f"error rate {err_rate:.0%} >= {ADAPTIVE_ERR_SEVERE:.0%}"
    if err_rate >= ADAPTIVE_ERR_HI:
        return max(lo, current - 1), f"error rate {err_rate:.0%} >= {ADAPTIVE_ERR_HI:.0%}"
    if med is not None and med >= ADAPTIVE_LAT_HI:
        return max(lo, current - 1), f"median latency {med:.1f}s >= {ADAPTIVE_LAT_HI:.0f}s"
    if med is not None and med <= ADAPTIVE_LAT_LO and err_rate <= ADAPTIVE_ERR_LO:
        return min(hi, current + 1), f"median latency {med:.1f}s <= {ADAPTIVE_LAT_LO:.0f}s, errors {err_rate:.0%}"
    return current, "hold"


class AdaptivePool:
    """Permits with a movable target: the executor runs at the ceiling,
    but only `target` units may run at once. Decreases apply as soon as
    a unit finishes -- its permit is held back instead of returned --
    so a long-running unit never blocks the throttle; increases release
    held permits immediately. Total permits = ceiling, so the count can
    always grow back up to it."""

    def __init__(self, ceiling, initial):
        self.cond = threading.Condition()
        self.free = initial
        self.in_use = 0
        self.held = ceiling - initial
        self.target = initial

    @property
    def live(self):
        with self.cond:
            return self.free + self.in_use

    def acquire(self):
        with self.cond:
            while self.free <= 0:
                self.cond.wait()
            self.free -= 1
            self.in_use += 1

    def release(self):
        with self.cond:
            self.in_use -= 1
            if self.free + self.in_use >= self.target:
                self.held += 1  # hold back: live count drops by one
            else:
                self.free += 1
                self.cond.notify()

    def set_target(self, new):
        with self.cond:
            self.target = new
            while self.free > 0 and self.free + self.in_use > new:
                self.free -= 1
                self.held += 1
            while self.held > 0 and self.free + self.in_use < new:
                self.held -= 1
                self.free += 1
            if self.free:
                self.cond.notify_all()


def _adaptive_controller(pool, stats, state, interval, lo, hi, stop_event):
    """Daemon: every `interval` seconds, move the live worker target."""
    while not stop_event.is_set():
        stop_event.wait(interval)
        if stop_event.is_set():
            break
        outcomes = stats.recent(ADAPTIVE_WINDOW)
        # Decide from the target, not live: a shrink that has not
        # applied yet (permits in use) must not be recomputed from
        # the un-shrunk live count, which could raise the target on
        # a shrink signal.
        cur = pool.target
        # Refresh even when no adjustment happens: a decrease set earlier
        # applies when a unit finishes, changing live without a new tick.
        with state["lock"]:
            state["workers"] = cur
        new, reason = adaptive_decide(outcomes, cur, lo, hi)
        if new == cur:
            continue
        pool.set_target(new)
        applied = pool.live
        with state["lock"]:
            state["workers"] = applied
            state["adjustments"] += 1


class AdaptiveContext:
    """One update run's adaptive machinery: stats, pool, controller.

    Created by the public update functions when ``adaptive=True``.
    ``workers`` is the initial live count (clamped into
    [``workers_min``, ``workers_max``]); the executor runs at the
    ceiling ``workers_max`` and the pool enforces the live count.
    With ``workers=1`` the run is sequential, so no controller thread
    is started and the target stays 1 — ``summary()`` still reports
    the adaptive block for consistency.
    """

    def __init__(self, workers, workers_min=1, workers_max=32, interval=30):
        self.lo = workers_min
        self.hi = workers_max
        self.interval = interval
        self.initial = min(max(workers, workers_min), workers_max)
        self.stats = AdaptiveStats()
        self.pool = AdaptivePool(workers_max, self.initial)
        self.state = {"workers": self.initial, "adjustments": 0,
                      "lock": threading.Lock()}
        self.stop_event = threading.Event()
        self._thread = None

    def start(self):
        """Start the controller thread (parallel runs only)."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=_adaptive_controller,
            args=(self.pool, self.stats, self.state, self.interval,
                  self.lo, self.hi, self.stop_event),
            daemon=True)
        self._thread.start()

    def stop(self):
        """Stop the controller thread (no-op if never started)."""
        self.stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=max(5.0, self.interval + 5))
            self._thread = None

    def acquire(self):
        self.pool.acquire()

    def release(self):
        self.pool.release()

    def summary(self):
        """Adaptive block for the run summary (sweep summary shape)."""
        return {
            "enabled": True,
            "initial": self.initial,
            "final": self.pool.live,
            "adjustments": self.state["adjustments"],
            "range": [self.lo, self.hi],
        }


def adaptive_summary_disabled():
    """Adaptive block for the run summary when adaptive is off."""
    return {"enabled": False}
