"""Packaged managed-environment smoke checks for the MSST/SCNet worker.

Set ``PALM_TEST_MSST_PYTHON`` to the interpreter of a managed CPU/CUDA
environment created from ``analysis/envs/{cpu,cuda,cpu-windows,cpu-macos}``.
Without it the checks skip: building the environment needs the network and
about 1.2 GiB, far too heavy for the default gate.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
WORKER = ROOT / "analysis" / "separate_msst.py"
REGISTRY = ROOT / "analysis" / "models.json"
MODEL_DIR = ROOT / "models" / "scnet-xl-ihf"
ENV_PYTHON = os.environ.get("PALM_TEST_MSST_PYTHON")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        ENV_PYTHON is None or not MODEL_DIR.is_dir(),
        reason="set PALM_TEST_MSST_PYTHON to a managed CPU/CUDA environment python",
    ),
]


def managed_python() -> Path:
    python = Path(ENV_PYTHON or "")
    assert python.is_file(), python
    return python


def test_managed_environment_imports_the_application_platform_layer() -> None:
    probe = (
        f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); "
        "import basseparate.platform_support, basseparate.model_registry; print('ok')"
    )
    result = subprocess.run(
        [str(managed_python()), "-c", probe],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
    assert "PALM requires psutil" not in result.stderr


def test_managed_environment_runs_the_scnet_worker(tmp_path: Path) -> None:
    pcm = tmp_path / "pcm.f32"
    pcm.write_bytes(b"\x00" * (4800 * 2 * 4))
    out = tmp_path / "out"
    result = subprocess.run(
        [
            str(managed_python()),
            str(WORKER),
            "--input",
            str(pcm),
            "--out",
            str(out),
            "--model-id",
            "scnet-xl-ihf",
            "--sample-rate",
            "48000",
            "--channels",
            "2",
            "--models-root",
            str(ROOT),
            "--registry",
            str(REGISTRY),
            "--device",
            "cpu",
        ],
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
        env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
    )
    assert result.returncode == 0, result.stderr[-4000:]
    assert "PALM requires psutil" not in result.stderr
    assert "ModuleNotFoundError" not in result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    stages = [event.get("stage") for event in events if event.get("type") == "progress"]
    assert stages == ["loading", "separating", "resampling", "writing"]
    assert events[-1]["type"] == "done"
    assert events[-1]["peak_rss_kb"] > 0
    meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "complete"
    assert meta["model_id"] == "scnet-xl-ihf"
    assert meta["frames"] == 4800
    for label in meta["labels"]:
        assert (out / f"{label}.f32").stat().st_size == 4800 * 2 * 4
    assert not list(out.glob(".msst-stage-*"))
