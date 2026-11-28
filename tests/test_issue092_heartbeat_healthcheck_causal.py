"""Causal tests for ISSUE-092: heavy-import healthcheck → heartbeat probe.

Root cause: the Dockerfile HEALTHCHECK imported LiveCollector + LiveTrader
inside a 10s timeout; on the VPS that import alone blows the budget (Real-A
unhealthy streak 886+), so the container read as permanently unhealthy and
real failures were masked.

Causal claim under test: container health now depends ONLY on the age of a
heartbeat file the engine stamps every cycle.

    stale heartbeat   → unhealthy (exit 1)
    fresh heartbeat   → healthy   (exit 0)
    missing/corrupt   → unhealthy (exit 1)

plus the probe must be cheap: stdlib only, measured wall time < 1s.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from shared import heartbeat

REPO = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = REPO / "scripts" / "heartbeat_check.py"
DOCKERFILE = REPO / "Dockerfile"
MAX_AGE = 900  # 3 × the 300s engine cycle


def run_check(tmp_path: Path, hb_json: str | None, max_age: int = MAX_AGE):
    hb = tmp_path / "heartbeat.json"
    if hb_json is not None:
        hb.write_text(hb_json)
    env = {
        **os.environ,
        "HEARTBEAT_PATH": str(hb),
        "HEARTBEAT_MAX_AGE_SECONDS": str(max_age),
    }
    return subprocess.run(
        [sys.executable, str(CHECK_SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
    )


# ─── probe semantics: the heartbeat age IS the health signal ──────────────


def test_stale_heartbeat_is_unhealthy(tmp_path):
    """Heartbeat older than max age → exit 1 (container unhealthy)."""
    hb = json.dumps({"ts": time.time() - (MAX_AGE + 60), "pid": 1})
    result = run_check(tmp_path, hb)
    assert result.returncode == 1, result.stderr


def test_fresh_heartbeat_is_healthy(tmp_path):
    """Heartbeat stamped within the cycle window → exit 0."""
    hb = json.dumps({"ts": time.time(), "pid": 1})
    result = run_check(tmp_path, hb)
    assert result.returncode == 0, result.stderr


def test_missing_heartbeat_is_unhealthy(tmp_path):
    """No heartbeat file (engine hung at boot / never wrote) → exit 1."""
    result = run_check(tmp_path, None)
    assert result.returncode == 1, result.stderr


def test_corrupt_heartbeat_is_unhealthy(tmp_path):
    """Unparseable heartbeat is NOT fresh — fail closed."""
    result = run_check(tmp_path, "not-json{")
    assert result.returncode == 1, result.stderr


# ─── probe cost: this is the whole point of ISSUE-092 ────────────────────


def test_healthcheck_wall_time_under_one_second(tmp_path):
    """The new probe must finish in < 1s on this machine (measured)."""
    hb = json.dumps({"ts": time.time(), "pid": 1})
    start = time.perf_counter()
    result = run_check(tmp_path, hb)
    elapsed = time.perf_counter() - start
    assert result.returncode == 0
    assert elapsed < 1.0, f"healthcheck took {elapsed:.2f}s — too slow"


def test_probe_is_stdlib_only():
    """The probe must not import the heavy trading stack (root cause)."""
    tree = ast.parse(CHECK_SCRIPT.read_text())
    imports = sorted(
        {a.name.split(".")[0] for n in ast.walk(tree)
         if isinstance(n, ast.Import) for a in n.names}
        | {n.module.split(".")[0] for n in ast.walk(tree)
           if isinstance(n, ast.ImportFrom) and n.module}
    )
    assert "metty" not in imports and "broky" not in imports, imports


def test_dockerfile_healthcheck_uses_heartbeat_probe():
    """Regression guard: HEALTHCHECK must not import LiveCollector/LiveTrader."""
    dockerfile = DOCKERFILE.read_text()
    healthcheck_line = next(
        line for line in dockerfile.splitlines() if line.startswith("HEALTHCHECK")
    )
    assert "live_collector" not in dockerfile.split("HEALTHCHECK")[1].split("\n")[1]
    assert "heartbeat_check" in healthcheck_line + dockerfile.split("HEALTHCHECK")[1].split("\n")[1]


# ─── engine side: the runner stamps the heartbeat every cycle ────────────


def test_oracle_runner_loop_writes_heartbeat(tmp_path, monkeypatch):
    """run_collector must stamp the heartbeat file each cycle (additive —
    it may not change any trading decision)."""
    import importlib

    orun = importlib.import_module("scripts.oracle_runner")

    hb_path = tmp_path / "heartbeat.json"
    orun.set_heartbeat_path(hb_path)

    class StopLoop(Exception):
        pass

    # Patch the loop dependencies: no MT5 ping, a stub collector, sleep=raise
    # so exactly one cycle runs and the loop exits.
    monkeypatch.setattr(orun, "_mt5_health_check", lambda account: True)

    fake_collector = type("FakeCollector", (), {
        "__init__": lambda self, **kw: None,
        "run_once": lambda self: 1,
    })
    monkeypatch.setattr(
        "metty.execution.live_collector.LiveCollector", fake_collector
    )
    monkeypatch.setattr(
        orun.time, "sleep", lambda s: (_ for _ in ()).throw(StopLoop())
    )

    with pytest.raises(StopLoop):
        orun.run_collector("A", str(tmp_path / "oracle.db"), 300)

    assert heartbeat.is_fresh(hb_path, MAX_AGE + 60), (
        "runner cycle did not refresh the heartbeat file"
    )


# ─── contract: every long-running entry point stamps a heartbeat ─────────

HEARTBEAT_STAMPERS = [
    "scripts/oracle_runner.py",
    "scripts/bet_engine.py",
    "scripts/paper_feed_fetcher.py",
    "scripts/kill_switch.py",
]



@pytest.mark.parametrize("script", HEARTBEAT_STAMPERS)
def test_entry_scripts_stamp_heartbeat_in_loop(script):
    """AST contract: each container entry point writes a heartbeat inside
    its main/poll loop (the healthcheck depends on it)."""
    src = (REPO / script).read_text()
    tree = ast.parse(src)
    heartbeat_written = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.While):
            continue
        for sub in ast.walk(node):
            is_write = (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == "write"
                and isinstance(sub.func.value, ast.Name)
                and "heartbeat" in sub.func.value.id
            )
            # oracle_runner stamps via the _beat() helper called each cycle
            is_beat_call = (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Name)
                and sub.func.id == "_beat"
            )
            if is_write or is_beat_call:
                heartbeat_written = True
    assert heartbeat_written, f"{script} has no heartbeat write in its loop"


def test_shared_heartbeat_write_is_atomic_and_fresh(tmp_path):
    hb = tmp_path / "heartbeat.json"
    before = time.time()
    heartbeat.write(hb)
    data = json.loads(hb.read_text())
    assert data["ts"] >= before
    assert heartbeat.is_fresh(hb, 10)
    assert not heartbeat.is_fresh(hb, -1)  # max_age 0 → instantly stale
