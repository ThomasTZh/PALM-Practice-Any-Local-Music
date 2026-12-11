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


def test_job_manager_cancel_all_closes_active_sse_stream() -> None:
    """Regression for H3: shutdown must close active SSE streams so uvicorn exits promptly."""
    import asyncio

    manager = JobManager(poll_seconds=0.01)
    started = threading.Event()
    release = threading.Event()

    def slow_runner(ctx: JobContext, _params: object) -> str:
        started.set()
        release.wait(timeout=5.0)
        ctx.check_cancelled()
        return "done"

    manager.register("slow", slow_runner)
    job = manager.submit("slow")
    assert started.wait(timeout=2.0)

    async def consume() -> list[str]:
        frames: list[str] = []
        stream = manager.stream_events(job.id)
        first = await anext(stream)
        frames.append(first)
        manager.cancel_all(wait_timeout=0.0)
        async for chunk in stream:
            frames.append(chunk)
        return frames

    try:
        chunks = asyncio.run(asyncio.wait_for(consume(), timeout=2.0))
        assert len(chunks) >= 1
    finally:
        release.set()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process group test")
def test_terminate_subprocess_tree_kills_sigterm_ignoring_child_and_grandchild(
    tmp_path: Path,
) -> None:
    """Regression for H3: SIGTERM-ignoring workers and their children must be SIGKILLed."""
    from basseparate.platform_support import (
        isolated_process_kwargs,
        process_is_alive,
        terminate_subprocess_tree,
    )

    grandchild_pid_file = tmp_path / "grandchild.pid"
    script = (
        "import pathlib, signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import signal, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid), encoding='utf-8')\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(grandchild_pid_file)],
        stdout=subprocess.PIPE,
        text=True,
        **isolated_process_kwargs(),
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "ready"
        grandchild_pid = int(grandchild_pid_file.read_text(encoding="utf-8").strip())
        assert process_is_alive(grandchild_pid)

        started = time.monotonic()
        terminate_subprocess_tree(proc, grace_seconds=0.2)
        elapsed = time.monotonic() - started
        assert elapsed < 3.0
        assert proc.poll() is not None
        deadline = time.monotonic() + 2.0
        while process_is_alive(grandchild_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not process_is_alive(grandchild_pid)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2.0)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX SIGTERM + SSE test")
def test_cli_serve_sigterm_exits_promptly_with_open_sse_stream(tmp_path: Path) -> None:
    """Regression for H3: open SSE /api/jobs/{id}/events must not deadlock SIGTERM shutdown."""
    import urllib.request

    data_root = tmp_path / "data"
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    # Boot server via a thin harness that registers a slow job before serving.
    harness = (
        "import sys, time\n"
        "from basseparate import app as app_mod, cli\n"
        "orig = app_mod.create_app\n"
        "def patched(*a, **kw):\n"
        "    app = orig(*a, **kw)\n"
        "    def slow(ctx, _p):\n"
        "        for _ in range(600):\n"
        "            ctx.check_cancelled()\n"
        "            time.sleep(0.05)\n"
        "        return 'ok'\n"
        "    app.state.jobs.register('slow_test', slow)\n"
        "    job = app.state.jobs.submit('slow_test')\n"
        "    print(f'slow_job:{job.id}', flush=True)\n"
        "    return app\n"
        "app_mod.create_app = patched\n"
        "cli.create_app = patched\n"
        "raise SystemExit(cli.main(sys.argv[1:]))\n"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            harness,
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
    sse_closed = threading.Event()
    try:
        assert proc.stdout is not None
        url = ""
        job_id = ""
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and (not url or not job_id):
            line = proc.stdout.readline()
            if not line and proc.poll() is not None:
                break
            if line.startswith("slow_job:"):
                job_id = line.split(":", 1)[1].strip()
            elif line.startswith("bootstrap:"):
                url = line.split("bootstrap:", 1)[1].strip()
        assert url and job_id

        sse_connected = threading.Event()

        def read_sse() -> None:
            try:
                with urllib.request.urlopen(  # noqa: S310 - loopback test server
                    f"{url.rstrip('/')}/api/jobs/{job_id}/events", timeout=10
                ) as resp:
                    resp.readline()
                    sse_connected.set()
                    resp.read()
            except OSError:
                pass
            finally:
                sse_closed.set()

        reader = threading.Thread(target=read_sse, daemon=True)
        reader.start()
        assert sse_connected.wait(timeout=5.0)

        started = time.monotonic()
        os.kill(proc.pid, signal.SIGTERM)
        code = proc.wait(timeout=8.0)
        assert code == 0
        assert time.monotonic() - started < 7.0
        assert sse_closed.wait(timeout=3.0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
