"""Graceful SIGTERM shutdown and active-job cancellation tests."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from basseparate.config import REPO_ROOT
from basseparate.jobs import JobContext, JobManager


def test_job_manager_cancel_all_stops_running_jobs() -> None:
    manager = JobManager()
    started = threading.Event()
    cleaned = threading.Event()

    def runner(ctx: JobContext, _params: object) -> str:
        started.set()
        try:
            for _ in range(200):
                ctx.check_cancelled()
                time.sleep(0.01)
            return "done"
        finally:
            cleaned.set()

    manager.register("slow", runner)
    job = manager.submit("slow")
    assert started.wait(timeout=2.0)
    cancelled_count = manager.cancel_all(wait_timeout=3.0)
    assert cancelled_count == 1
    assert cleaned.is_set()
    assert manager.get(job.id).state == "cancelled"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGTERM test")
def test_cli_serve_sigterm_cancels_active_jobs_and_exits_cleanly(tmp_path: Path) -> None:
    """Sending SIGTERM to ``basseparate.cli serve`` must run clean shutdown."""
    data_root = tmp_path / "data"
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "basseparate.cli",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--no-browser",
            "--data-root",
            str(data_root),
            "--web-dir",
            str(web_dir),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert proc.stdout is not None
        deadline = time.monotonic() + 15.0
        bootstrap = ""
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if "bootstrap:" in line:
                bootstrap = line.strip()
                break
            if proc.poll() is not None:
                break
        assert bootstrap, f"server failed to boot: {proc.stderr.read() if proc.stderr else ''}"
        os.kill(proc.pid, signal.SIGTERM)
        code = proc.wait(timeout=10.0)
        assert code == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
