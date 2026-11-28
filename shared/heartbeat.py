"""Engine cycle heartbeat — lightweight container healthcheck (ISSUE-092).

The old Dockerfile HEALTHCHECK imported LiveCollector + LiveTrader inside a
10s timeout; on the VPS that import alone blows the budget (Real-A showed
an unhealthy streak of 886+ checks), so every engine container read as
permanently unhealthy and real failures were masked.

New contract: every long-running entry point stamps a heartbeat file once
per cycle; the container healthcheck only compares the file's age against
HEARTBEAT_MAX_AGE_SECONDS (default 3 × the 300s cycle = 900s).

Rules:
- Pure stdlib. The healthcheck process must never import the trading stack.
- Atomic writes (tmp + os.replace) — the probe never reads a torn file.
- Heartbeats are ADDITIVE: they say "the loop is alive" and never gate any
  trading decision.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

DEFAULT_MAX_AGE_SECONDS = 900  # 3 × the 300s engine cycle

HEARTBEAT_FILENAME = "heartbeat.json"


def default_heartbeat_path(db_path: str | Path) -> Path:
    """Heartbeat lives next to the engine's DB (one per container)."""
    return Path(db_path).parent / HEARTBEAT_FILENAME


def write(path: str | Path, now: float | None = None) -> None:
    """Stamp the heartbeat atomically (tmp + os.replace, same directory)."""
    import time

    payload = json.dumps({"ts": time.time() if now is None else now, "pid": os.getpid()})
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".heartbeat-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(payload)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_ts(path: str | Path) -> float | None:
    """Return the heartbeat timestamp, or None when missing/unparseable.

    An unprovable heartbeat is NOT a fresh one (fail closed).
    """
    try:
        with open(path) as f:
            return float(json.load(f)["ts"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def is_fresh(path: str | Path, max_age_seconds: int | float = DEFAULT_MAX_AGE_SECONDS) -> bool:
    """True iff the heartbeat exists and its age is within max_age_seconds."""
    import time

    ts = read_ts(path)
    return ts is not None and (time.time() - ts) <= max_age_seconds
