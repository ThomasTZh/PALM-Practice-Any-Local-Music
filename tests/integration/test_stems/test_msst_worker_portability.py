"""MSST worker startup when the host lacks Unix facilities.

The packaged Windows runtime has no ``resource`` module and may refuse signal
handlers; the worker must still validate its arguments, load the engine and
write stems. A tiny ``msst.inference`` stub keeps torch and weights out of the
test, while a wrapper hides ``resource`` the way Windows does.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKER = ROOT / "analysis" / "separate_msst.py"
WRAPPER = """\
import runpy
import signal
import sys

import psutil  # noqa: F401 - preload the host platform module before hiding resource


def refuse(signum, handler):
    raise ValueError("signal only works in main thread of the main interpreter")


HIDE_SIGNALS = {hide_signals!r}
if HIDE_SIGNALS:
    signal.signal = refuse
sys.modules["resource"] = None
worker = sys.argv[1]
sys.argv = [worker, *sys.argv[2:]]
runpy.run_path(worker, run_name="__main__")
"""
STUB_SOURCE = """\
import os

import numpy as np


class Separator:
    def __init__(self, *, config_path, checkpoint_path, model_type="mdx23c",
                 device_ids=0, force_cpu=False, detailed_progress=True, **kwargs):
        self.sample_rate = 44100
        self.device = "cpu"
        self.instruments = tuple(
            os.environ.get("STUB_INSTRUMENTS", "drums,bass,other,vocals").split(",")
        )

    def separate(self, audio, *, sample_rate=None, channels_first=True):
        frames = int(audio.shape[-1] * self.sample_rate / sample_rate) + 123
        return {
            label: np.full((2, frames), 0.01 * (index + 1), dtype=np.float32)
            for index, label in enumerate(self.instruments)
        }

    def close(self):
        pass
"""


def write_stub(tmp_path: Path) -> Path:
    stub = tmp_path / "stub"
    (stub / "msst").mkdir(parents=True)
    (stub / "msst" / "__init__.py").write_text('__version__ = "0.1.0-stub"\n', encoding="utf-8")
    (stub / "msst" / "inference.py").write_text(STUB_SOURCE, encoding="utf-8")
    return stub


def make_root(tmp_path: Path) -> Path:
    checkpoint = b"checkpoint"
    config = b"model: {}\n"
    root = tmp_path / "root"
    model_dir = root / "models" / "scnet-xl-ihf"
    (root / "analysis").mkdir(parents=True)
    model_dir.mkdir(parents=True)
    (model_dir / "model.ckpt").write_bytes(checkpoint)
    (model_dir / "model.yaml").write_bytes(config)
    entry = {
        "id": "scnet-xl-ihf",
        "name": "Stub SCNet",
        "engine": "msst",
        "engine_command": "echo",
        "labels": ["drums", "bass", "other", "vocals"],
        "sample_rate": 44100,
        "size_bytes": len(checkpoint) + len(config),
        "source_url": "https://example.invalid/model",
        "license": "test",
        "install_dir": "models/scnet-xl-ihf",
        "files": [
            {
                "role": "checkpoint",
                "name": "model.ckpt",
                "url": "https://example.invalid/model.ckpt",
                "size_bytes": len(checkpoint),
                "sha256": hashlib.sha256(checkpoint).hexdigest(),
            },
            {
                "role": "config",
                "name": "model.yaml",
                "url": "https://example.invalid/model.yaml",
                "size_bytes": len(config),
                "sha256": hashlib.sha256(config).hexdigest(),
            },
        ],
    }
    (root / "analysis" / "models.json").write_text(
        json.dumps({"schema_version": 2, "models": [entry]}), encoding="utf-8"
    )
    (root / "input.f32").write_bytes(b"\x00" * (4800 * 2 * 4))
    return root


def run_worker(
    tmp_path: Path, *, hide_signals: bool
) -> tuple[subprocess.CompletedProcess[str], Path]:
    stub = write_stub(tmp_path)
    root = make_root(tmp_path)
    wrapper = tmp_path / "run_worker_without_resource.py"
    wrapper.write_text(WRAPPER.format(hide_signals=hide_signals), encoding="utf-8")
    out = root / "out"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(stub)
    result = subprocess.run(
        [
            sys.executable,
            str(wrapper),
            str(WORKER),
            "--input",
            str(root / "input.f32"),
            "--out",
            str(out),
            "--model-id",
            "scnet-xl-ihf",
            "--sample-rate",
            "48000",
            "--channels",
            "2",
            "--models-root",
            str(root),
            "--registry",
            str(root / "analysis" / "models.json"),
            "--device",
            "cpu",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    return result, out


def assert_worker_completed(result: subprocess.CompletedProcess[str], out: Path) -> None:
    assert result.returncode == 0, result.stderr
    assert "ModuleNotFoundError" not in result.stderr
    assert "No module named 'resource'" not in result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    assert [event["type"] for event in events] == [
        "progress",
        "progress",
        "progress",
        "progress",
        "done",
    ]
    assert [event["stage"] for event in events[:-1]] == [
        "loading",
        "separating",
        "resampling",
        "writing",
    ]
    assert events[-1]["peak_rss_kb"] is None
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "complete"
    assert meta["model_id"] == "scnet-xl-ihf"
    assert meta["frames"] == 4800
    assert meta["peak_rss_kb"] is None
    for label in meta["labels"]:
        assert (out / f"{label}.f32").stat().st_size == 4800 * 2 * 4
    assert not list(out.glob(".msst-stage-*"))


def test_msst_worker_runs_without_resource_module(tmp_path: Path) -> None:
    result, out = run_worker(tmp_path, hide_signals=False)
    assert_worker_completed(result, out)


def test_msst_worker_runs_when_signal_handlers_are_unsupported(tmp_path: Path) -> None:
    result, out = run_worker(tmp_path, hide_signals=True)
    assert_worker_completed(result, out)
