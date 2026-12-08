"""Portable worker stdout reading; Windows cannot select() anonymous pipes."""

from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time

import basseparate.stems as stems
from basseparate.stems import _read_worker_line, _start_worker_reader

WORKER_SCRIPT = """
import json, time
print(json.dumps({"type": "progress", "fraction": 0.5}), flush=True)
time.sleep(0.05)
print(json.dumps({"type": "done"}), flush=True)
"""


def _spawn(script: str) -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout is not None
    return process


def _drain(
    lines: queue.Queue[bytes | None], deadline: float
) -> tuple[list[dict[str, object]], bool]:
    events: list[dict[str, object]] = []
    eof = False
    while not eof:
        event, eof = _read_worker_line(lines, deadline)
        if event is not None:
            events.append(event)
    return events, eof


def test_stems_worker_reader_does_not_import_select() -> None:
    assert not hasattr(stems, "select")


def test_reader_drains_pipe_without_select() -> None:
    process = _spawn(WORKER_SCRIPT)
    lines = _start_worker_reader(process.stdout)
    try:
        events, eof = _drain(lines, time.monotonic() + 5)
        assert events == [{"type": "progress", "fraction": 0.5}, {"type": "done"}]
        assert eof is True
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def test_reader_reports_eof_when_the_worker_exits_silently() -> None:
    process = _spawn("pass")
    lines = _start_worker_reader(process.stdout)
    try:
        event, eof = _read_worker_line(lines, time.monotonic() + 5)
        assert event is None
        assert eof is True
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def test_reader_preserves_the_poll_timeout() -> None:
    process = _spawn("import time; time.sleep(2)")
    lines = _start_worker_reader(process.stdout)
    try:
        started = time.monotonic()
        event, eof = _read_worker_line(lines, started + 0.05)
        assert (event, eof) == (None, False)
        assert time.monotonic() - started < 2
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)


def test_reader_thread_is_daemon() -> None:
    process = _spawn("import time; time.sleep(2)")
    readers_before = {thread.ident for thread in threading.enumerate()}
    _start_worker_reader(process.stdout)
    try:
        readers = [
            thread
            for thread in threading.enumerate()
            if thread.ident not in readers_before and thread.name == "palm-stem-stdout"
        ]
        assert readers, "the worker reader thread was not started"
        assert all(thread.daemon for thread in readers)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
