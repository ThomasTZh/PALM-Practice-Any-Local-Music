"""MSST worker portability: Windows has no ``resource`` module.

The worker imports ``resource`` only for peak-memory reporting and installs
SIGTERM/SIGINT handlers only where the platform allows it. These tests load the
worker module with ``resource`` hidden to emulate the packaged Windows runtime.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from basseparate import platform_support  # noqa: F401 - preloads psutil while resource exists

ROOT = Path(__file__).resolve().parents[3]
WORKER = ROOT / "analysis" / "separate_msst.py"


def load_worker(name: str = "separate_msst_unit") -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, WORKER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_worker_without_resource() -> ModuleType:
    """Load the worker as Windows does: ``import resource`` raises ImportError."""
    saved = sys.modules.pop("resource", None)
    sys.modules["resource"] = None  # type: ignore[assignment]
    try:
        return load_worker("separate_msst_without_resource")
    finally:
        if saved is not None:
            sys.modules["resource"] = saved
        else:
            sys.modules.pop("resource", None)


def test_worker_imports_and_reports_no_memory_when_resource_is_missing() -> None:
    worker = load_worker_without_resource()
    assert worker.resource is None
    assert worker.peak_rss_kb() is None


def test_peak_rss_is_reported_where_resource_exists() -> None:
    if sys.platform.startswith("win"):
        pytest.skip("the resource module is Unix-only")
    worker = load_worker()
    peak = worker.peak_rss_kb()
    assert isinstance(peak, int)
    assert peak > 0


def test_peak_rss_converts_macos_bytes_to_kib(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    worker = load_worker()
    fake_resource = SimpleNamespace(
        RUSAGE_SELF=0,
        getrusage=lambda _who: SimpleNamespace(ru_maxrss=3 * 1024 * 1024 * 1024),
    )
    monkeypatch.setattr(worker, "resource", fake_resource)
    monkeypatch.setattr(worker.sys, "platform", "darwin")
    assert worker.peak_rss_kb() == 3 * 1024 * 1024

    monkeypatch.setattr(worker.sys, "platform", "linux")
    assert worker.peak_rss_kb() == 3 * 1024 * 1024 * 1024


def test_termination_handlers_are_skipped_when_signals_are_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = load_worker()

    def refuse(signum: int, handler: object) -> object:
        raise ValueError("signal only works in main thread of the main interpreter")

    monkeypatch.setattr(worker.signal, "signal", refuse)
    assert worker.install_termination_handlers(lambda signum, frame: None) == []
    worker.restore_termination_handlers([])


def test_termination_handlers_install_and_restore(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = load_worker()
    calls: list[tuple[int, object]] = []

    def fake_signal(signum: int, handler: object) -> object:
        calls.append((signum, handler))
        return f"previous-{signum}"

    monkeypatch.setattr(worker.signal, "signal", fake_signal)

    def handler(signum: int, frame: object) -> None:
        return None

    installed = worker.install_termination_handlers(handler)
    signals = [
        getattr(worker.signal, name)
        for name in ("SIGTERM", "SIGINT")
        if getattr(worker.signal, name, None) is not None
    ]
    assert [signum for signum, _ in installed] == signals
    assert all(previous == f"previous-{signum}" for signum, previous in installed)

    calls.clear()
    worker.restore_termination_handlers(installed)
    assert calls == [(signum, f"previous-{signum}") for signum, _ in installed]
