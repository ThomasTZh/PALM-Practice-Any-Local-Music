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


def test_msst_cpu_outer_windowing_overlap_add_and_in_place_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression for M2: exercises source_frames > window_frames CPU overlap-add path."""
    import hashlib
    import json

    import numpy as np

    worker = load_worker("separate_msst_window_unit")
    sample_rate = 44100
    source_frames = 26460  # 0.6 s > patched 0.2 s window -> multiple overlapping windows
    input_pcm = tmp_path / "input.f32"
    # Distinct constant values on L/R channels verify unity-gain raised-cosine stitching.
    signal = np.zeros((source_frames, 2), dtype="<f4")
    signal[:, 0] = 0.25
    signal[:, 1] = -0.5
    signal.tofile(input_pcm)

    model_dir = tmp_path / "models" / "scnet-xl-ihf"
    model_dir.mkdir(parents=True)
    ckpt_bytes = b"ckpt"
    yaml_bytes = b"audio: {}\n"
    (model_dir / "scnet.ckpt").write_bytes(ckpt_bytes)
    (model_dir / "scnet.yaml").write_bytes(yaml_bytes)
    registry_path = tmp_path / "models.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "models": [
                    {
                        "id": "scnet-xl-ihf",
                        "name": "SCNet XL IHF",
                        "engine": "msst",
                        "engine_command": "python separate_msst.py",
                        "labels": ["drums", "bass", "other", "vocals"],
                        "sample_rate": 44100,
                        "install_dir": "models/scnet-xl-ihf",
                        "size_bytes": len(ckpt_bytes) + len(yaml_bytes),
                        "license": "MIT",
                        "license_url": "https://example.invalid/license",
                        "source_url": "https://example.invalid/source",
                        "files": [
                            {
                                "role": "checkpoint",
                                "name": "scnet.ckpt",
                                "sha256": hashlib.sha256(ckpt_bytes).hexdigest(),
                                "size_bytes": len(ckpt_bytes),
                                "url": "https://example.invalid/ckpt",
                            },
                            {
                                "role": "config",
                                "name": "scnet.yaml",
                                "sha256": hashlib.sha256(yaml_bytes).hexdigest(),
                                "size_bytes": len(yaml_bytes),
                                "url": "https://example.invalid/yaml",
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    seen_window_lengths: list[int] = []

    class FakeSeparator:
        instruments = ["drums", "bass", "other", "vocals"]
        sample_rate = 44100

        def __init__(self, **_kwargs: object) -> None:
            pass

        def separate(
            self,
            audio: np.ndarray,
            *,
            sample_rate: int,
            channels_first: bool,
        ) -> dict[str, np.ndarray]:
            assert channels_first is True
            assert sample_rate == 44100
            seen_window_lengths.append(int(audio.shape[-1]))
            return {
                "drums": audio * 0.5,
                "bass": audio * 0.25,
                "other": audio * 0.15,
                "vocals": audio * 0.1,
            }

        def close(self) -> None:
            pass

    fake_msst = ModuleType("msst")
    fake_inference = ModuleType("msst.inference")
    fake_inference.Separator = FakeSeparator  # type: ignore[attr-defined]
    fake_msst.inference = fake_inference  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "msst", fake_msst)
    monkeypatch.setitem(sys.modules, "msst.inference", fake_inference)
    monkeypatch.setattr(worker, "CPU_WINDOW_SECONDS", 30.0)
    monkeypatch.setattr(worker, "CPU_OVERLAP_SECONDS", 4.0)
    monkeypatch.setenv("PALM_MSST_CPU_WINDOW_SECONDS", "0.2")
    monkeypatch.setenv("PALM_MSST_CPU_OVERLAP_SECONDS", "0.05")

    out_dir = tmp_path / "out"
    code = worker.main(
        [
            "--input",
            str(input_pcm),
            "--out",
            str(out_dir),
            "--model-id",
            "scnet-xl-ihf",
            "--registry",
            str(registry_path),
            "--models-root",
            str(tmp_path),
            "--sample-rate",
            str(sample_rate),
            "--channels",
            "2",
            "--device",
            "cpu",
        ]
    )
    assert code == 0
    assert len(seen_window_lengths) >= 3
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    window_events = [e for e in events if e.get("type") == "progress" and "window" in e]
    assert len(window_events) == len(seen_window_lengths)
    drums = np.fromfile(out_dir / "drums.f32", dtype="<f4").reshape(source_frames, 2)
    assert np.allclose(drums[:, 0], 0.125, atol=1e-5)
    assert np.allclose(drums[:, 1], -0.25, atol=1e-5)
    assert not list(out_dir.glob(".msst-stage-*"))
