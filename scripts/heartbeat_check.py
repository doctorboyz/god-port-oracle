#!/usr/bin/env python3
"""Container healthcheck probe (ISSUE-092) — heartbeat age check.

Healthy iff the engine stamped its heartbeat within
HEARTBEAT_MAX_AGE_SECONDS (default 900 = 3 × the 300s cycle).

This replaces the old healthcheck that imported LiveCollector + LiveTrader
(takes > 10s on the VPS → every engine container was permanently
unhealthy). Stdlib ONLY — importing metty/broky here would reintroduce
ISSUE-092.

Exit codes: 0 healthy · 1 unhealthy (stale/missing/corrupt heartbeat).
"""

import os
import sys
from pathlib import Path

# Repo-root bootstrap (same pattern as the other scripts/ entry points).
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from shared.heartbeat import DEFAULT_MAX_AGE_SECONDS, is_fresh  # noqa: E402


def main() -> int:
    path = os.environ.get("HEARTBEAT_PATH", "/app/data/heartbeat.json")
    max_age = float(os.environ.get("HEARTBEAT_MAX_AGE_SECONDS", DEFAULT_MAX_AGE_SECONDS))
    if is_fresh(path, max_age):
        return 0
    print(
        f"unhealthy: no heartbeat fresher than {max_age:.0f}s at {path}",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
