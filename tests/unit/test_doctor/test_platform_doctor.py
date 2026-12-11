"""Doctor checks the analysis tool that the platform actually uses."""

from __future__ import annotations

from pathlib import Path

import pytest

from basseparate import doctor, platform_support
from basseparate.config import RuntimePaths
from basseparate.doctor import DoctorLayout, diagnose


def _fake_tool(_command: str, _args: tuple[str, ...], _timeout: float):
    return 0, "version-test"


def _fake_gpu():
    return True, "Test GPU"


def _runtime(tmp_path: Path) -> RuntimePaths:
    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    return RuntimePaths.from_environment(mode="packaged", app_root=app, data_root=data)


def test_windows_reports_sonic_annotator_not_piper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "WINDOWS", True)
    monkeypatch.setattr(doctor, "MACOS", False)
    monkeypatch.setattr(platform_support, "WINDOWS", True)
    monkeypatch.setattr(platform_support, "MACOS", False)
    runtime = _runtime(tmp_path)
    sonic = runtime.tools_root / "sonic-annotator-1.7.0" / "sonic-annotator.exe"
    sonic.parent.mkdir(parents=True)
    sonic.write_bytes(b"exe")
    plugin = runtime.tools_root / "vamp-plugins" / "qm-vamp-plugins.dll"
    plugin.parent.mkdir(parents=True)
    plugin.write_bytes(b"dll")
    (runtime.tools_root / "vamp-plugins" / "nnls-chroma.dll").write_bytes(b"dll")

    report = diagnose(
        DoctorLayout.from_runtime(runtime), tool_probe=_fake_tool, gpu_probe=_fake_gpu
    )
    checks = {check.id: check for check in report.checks}
    assert checks["sonic_annotator"].status == "ok"
    assert "piper" not in checks
    assert checks["vamp_plugins"].status == "ok"


def test_macos_missing_sonic_annotator_is_not_false_green(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "WINDOWS", False)
    monkeypatch.setattr(doctor, "MACOS", True)
    monkeypatch.setattr(platform_support, "WINDOWS", False)
    monkeypatch.setattr(platform_support, "MACOS", True)
    runtime = _runtime(tmp_path)
    plugin = runtime.tools_root / "vamp-plugins" / "qm-vamp-plugins.dylib"
    plugin.parent.mkdir(parents=True)
    plugin.write_bytes(b"dylib")

    report = diagnose(
        DoctorLayout.from_runtime(runtime), tool_probe=_fake_tool, gpu_probe=_fake_gpu
    )
    checks = {check.id: check for check in report.checks}
    assert checks["sonic_annotator"].status == "missing"
    assert "sonic_annotator" in report.missing
    assert "piper" not in checks


def test_packaged_macos_layout_reports_bundled_tools_and_cpu_env_healthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor, "WINDOWS", False)
    monkeypatch.setattr(doctor, "MACOS", True)
    monkeypatch.setattr(platform_support, "WINDOWS", False)
    monkeypatch.setattr(platform_support, "MACOS", True)
    runtime = _runtime(tmp_path)
    runtime.data_root.mkdir(parents=True)
    # Bundled tools under app_root/tools/
    for rel in (
        "tools/ffmpeg/ffmpeg",
        "tools/ffmpeg/ffprobe",
        "tools/sonic-annotator/sonic-annotator",
        "tools/vamp-plugins/qm-vamp-plugins.dylib",
        "tools/vamp-plugins/nnls-chroma.dylib",
    ):
        target = runtime.app_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"bin")
        target.chmod(0o755)
    # Managed CPU environment under data_root/environments/cpu/
    cpu_py = runtime.data_root / "environments" / "cpu" / "bin" / "python"
    cpu_py.parent.mkdir(parents=True)
    cpu_py.write_bytes(b"py")
    cpu_py.chmod(0o755)
    # Demucs model bundle under data_root/models/htdemucs_ft/
    model_dir = runtime.data_root / "models" / "htdemucs_ft"
    model_dir.mkdir(parents=True)
    for i in range(4):
        (model_dir / f"c{i}.th").write_bytes(b"ck")
    (model_dir / "._c0.th").write_bytes(b"appledouble")
    (model_dir / "htdemucs_ft.yaml").write_text("models: []\n", encoding="utf-8")

    report = diagnose(
        DoctorLayout.from_runtime(runtime), tool_probe=_fake_tool, gpu_probe=_fake_gpu
    )
    checks = {check.id: check for check in report.checks}
    assert report.ok is True, [(c.id, c.status, c.detail) for c in report.checks if c.required]
    assert checks["ffmpeg"].status == "ok"
    assert checks["ffprobe"].status == "ok"
    assert checks["sonic_annotator"].status == "ok"
    assert checks["vamp_plugins"].status == "ok"
    assert checks["analysis_venv"].status == "ok"
    assert checks["model_bundle"].status == "ok"


def test_doctor_is_read_only_and_accepts_msst_only_or_analysis_only_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for M4: read-only doctor, nnls-chroma check, MSST-only/analysis-only ok."""
    import hashlib
    import json

    monkeypatch.setattr(doctor, "WINDOWS", False)
    monkeypatch.setattr(doctor, "MACOS", True)
    monkeypatch.setattr(platform_support, "WINDOWS", False)
    monkeypatch.setattr(platform_support, "MACOS", True)
    runtime = _runtime(tmp_path)
    runtime.data_root.mkdir(parents=True)
    for rel in (
        "tools/ffmpeg/ffmpeg",
        "tools/ffmpeg/ffprobe",
        "tools/sonic-annotator/sonic-annotator",
        "tools/vamp-plugins/qm-vamp-plugins.dylib",
        "tools/vamp-plugins/nnls-chroma.dylib",
        "python/bin/python3.11",
    ):
        target = runtime.app_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"bin")
        target.chmod(0o755)

    # 1. Analysis-only packaged install (no PyTorch env, no separation models) is ok.
    analysis_only = diagnose(
        DoctorLayout.from_runtime(runtime), tool_probe=_fake_tool, gpu_probe=_fake_gpu
    )
    assert analysis_only.ok is True, [
        (c.id, c.status, c.detail) for c in analysis_only.checks if c.required
    ]

    # 2. Missing nnls-chroma.dylib must degrade vamp_plugins on macOS.
    chordino = runtime.app_root / "tools/vamp-plugins/nnls-chroma.dylib"
    chordino.unlink()
    missing_chordino = diagnose(
        DoctorLayout.from_runtime(runtime), tool_probe=_fake_tool, gpu_probe=_fake_gpu
    )
    assert missing_chordino.ok is False
    assert {c.id: c for c in missing_chordino.checks}["vamp_plugins"].status == "missing"
    chordino.write_bytes(b"bin")
    chordino.chmod(0o755)

    # 3. MSST-only install (scnet-xl-ihf, no htdemucs_ft) is ok.
    cpu_py = runtime.data_root / "environments" / "cpu" / "bin" / "python"
    cpu_py.parent.mkdir(parents=True)
    cpu_py.write_bytes(b"py")
    cpu_py.chmod(0o755)
    scnet_dir = runtime.data_root / "models" / "scnet-xl-ihf"
    scnet_dir.mkdir(parents=True)
    ckpt = scnet_dir / "scnet.ckpt"
    ckpt.write_bytes(b"weights")
    ckpt_sha = hashlib.sha256(b"weights").hexdigest()
    reg_dir = runtime.app_root / "analysis"
    reg_dir.mkdir(parents=True, exist_ok=True)
    (reg_dir / "models.json").write_text(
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
                        "size_bytes": 7,
                        "license": "MIT",
                        "license_url": "https://example.invalid/license",
                        "source_url": "https://example.invalid/source",
                        "files": [
                            {
                                "role": "checkpoint",
                                "name": "scnet.ckpt",
                                "sha256": ckpt_sha,
                                "size_bytes": 7,
                                "url": "https://example.invalid/ckpt",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    msst_only = diagnose(
        DoctorLayout.from_runtime(runtime), tool_probe=_fake_tool, gpu_probe=_fake_gpu
    )
    assert msst_only.ok is True
    assert {c.id: c for c in msst_only.checks}["model_bundle"].status == "ok"

    # 4. Doctor must remain strictly read-only and never rewrite dangling venv symlinks.
    cpu_py.unlink()
    dangling_target = tmp_path / "gone-bundle" / "python3.11"
    cpu_py.symlink_to(dangling_target)
    broken = diagnose(
        DoctorLayout.from_runtime(runtime), tool_probe=_fake_tool, gpu_probe=_fake_gpu
    )
    assert broken.ok is False
    assert cpu_py.is_symlink()
    assert cpu_py.readlink() == dangling_target
