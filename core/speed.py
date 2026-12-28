"""How fast the pages answer. Every web request is timed (by route name, never by address, query or person), the last few
thousand are kept in memory for the Database admin start page, and each one is written as a JSON line to logs/requests.log.
The memory belongs to one running server process and starts empty after a restart."""

from __future__ import annotations

import logging
import threading
from collections import defaultdict, deque

KEEP = 3000                 # the last requests kept in memory
SLOW_MS = 2000              # a request slower than this is logged as a warning
_lock = threading.Lock()
_recent: deque = deque(maxlen=KEEP)          # (route, milliseconds, status)
log = logging.getLogger("crm.request")


def record(route: str, method: str, status: int, ms: float) -> None:
    with _lock:
        _recent.append((route, ms, status))
    log.log(logging.WARNING if ms >= SLOW_MS else logging.INFO, "slow request" if ms >= SLOW_MS else "request",
            extra={"route": route, "method": method, "status": status, "ms": round(ms, 1)})


def percentile(values: list, p: float) -> float:
    """The value that p percent of the answers were as fast as or faster than (nearest rank)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * p // 100))           # round up
    return float(ordered[int(rank) - 1])


def reset() -> None:
    with _lock:
        _recent.clear()


def summary(worst: int = 5, at_least: int = 5) -> dict:
    with _lock:
        rows = list(_recent)
    times = [ms for _, ms, _ in rows]
    by_route = defaultdict(list)
    for route, ms, _ in rows:
        by_route[route].append(ms)
    slowest = sorted(({"route": r, "count": len(v), "p95": round(percentile(v, 95))} for r, v in by_route.items() if len(v) >= at_least),
                     key=lambda x: -x["p95"])[:worst]
    return {"count": len(rows), "p50": round(percentile(times, 50)), "p95": round(percentile(times, 95)), "p99": round(percentile(times, 99)),
            "slow": sum(1 for t in times if t >= SLOW_MS), "slow_ms": SLOW_MS, "errors": sum(1 for _, _, s in rows if s >= 500), "worst": slowest}
