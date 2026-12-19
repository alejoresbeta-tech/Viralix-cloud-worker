from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run(env: dict) -> subprocess.CompletedProcess:
    merged = os.environ.copy()
    merged.update(env)
    merged["PYTHONPATH"] = str(ROOT)
    return subprocess.run([sys.executable, "-m", "lican_core.viralix.check_pending"], cwd=ROOT,
                          capture_output=True, text=True, env=merged, timeout=20)


def test_check_pending_stdout_only_pending_line(bridge_server):
    base, state = bridge_server
    proc = _run({"VIRALIX_WORKER_TOKEN": state.token, "VIRALIX_BRIDGE_URL": base, "VIRALIX_QUEUE_TRANSPORT": "rest"})
    assert proc.returncode == 0
    assert proc.stdout == "PENDING=2\n"
    assert "PENDING=" not in proc.stderr


def test_check_pending_warning_goes_to_stderr(bridge_server):
    base, state = bridge_server
    state.fail_pending = True
    proc = _run({"VIRALIX_WORKER_TOKEN": state.token, "VIRALIX_BRIDGE_URL": base, "VIRALIX_QUEUE_TRANSPORT": "rest"})
    assert proc.returncode == 0
    assert proc.stdout == "PENDING=1\n"
    assert "Aviso:" in proc.stderr
    assert "PENDING=" not in proc.stderr


def test_check_pending_missing_token_stdout_clean():
    proc = _run({"VIRALIX_WORKER_TOKEN": "", "VIRALIX_BRIDGE_URL": "http://127.0.0.1:9"})
    assert proc.returncode == 0
    assert proc.stdout == "PENDING=0\n"
    assert "VIRALIX_WORKER_TOKEN" in proc.stderr
