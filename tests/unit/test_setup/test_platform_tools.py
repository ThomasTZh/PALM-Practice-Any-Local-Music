"""Pinned Windows/macOS tool acquisition with fake archives and installers."""

from __future__ import annotations

import hashlib
import io
import tarfile
import tomllib
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from basseparate.config import RuntimePaths
from basseparate.setup import tool_assets
from basseparate.setup.errors import SetupInstallError
from basseparate.setup.tool_assets import (
    PLATFORM_ASSETS,
    install_sonic_annotator,
    install_vamp_plugin_pack,
)


def _asset(tool: str, platform: str, data: bytes):
    current = PLATFORM_ASSETS[(platform, tool)]
    return replace(
        current,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _zip_bytes() -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("sonic-annotator-win64/sonic-annotator.exe", b"exe")
    return stream.getvalue()


def _tar_bytes() -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        payload = b"binary"
        info = tarfile.TarInfo("sonic-annotator-1.7.0-macos/sonic-annotator")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return stream.getvalue()


def test_all_platform_assets_are_pinned() -> None:
    expected = {
        ("windows", "sonic_annotator"),
        ("macos", "sonic_annotator"),
    }
    assert set(PLATFORM_ASSETS) == expected
    assert ("macos", "vamp_plugin_pack") not in PLATFORM_ASSETS
    for asset in PLATFORM_ASSETS.values():
        assert asset.url.startswith("https://github.com/")
        assert len(asset.sha256) == 64 and int(asset.sha256, 16) >= 0
        assert asset.size > 0


def test_windows_sonic_zip_extracts_into_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _zip_bytes()
    asset = _asset("sonic_annotator", "windows", data)
    monkeypatch.setitem(PLATFORM_ASSETS, ("windows", "sonic_annotator"), asset)
    runtime = RuntimePaths.from_environment(
        mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data with spaces"
    )
    runtime.app_root.mkdir()
    result = install_sonic_annotator(
        runtime,
        platform="windows",
        downloader=lambda _asset, path: path.write_bytes(data),
    )
    assert result.is_file()
    assert result.parent == runtime.tools_root / "sonic-annotator-1.7.0"


def test_macos_sonic_tar_extracts_into_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _tar_bytes()
    asset = _asset("sonic_annotator", "macos", data)
    monkeypatch.setitem(PLATFORM_ASSETS, ("macos", "sonic_annotator"), asset)
    runtime = RuntimePaths.from_environment(
        mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data"
    )
    runtime.app_root.mkdir()
    result = install_sonic_annotator(
        runtime,
        platform="macos",
        downloader=lambda _asset, path: path.write_bytes(data),
    )
    assert result.is_file()
    assert result.name == "sonic-annotator"


def test_bad_hash_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = b"not the pinned archive"
    monkeypatch.setitem(
        PLATFORM_ASSETS,
        ("windows", "sonic_annotator"),
        replace(_asset("sonic_annotator", "windows", data), sha256="0" * 64),
    )
    runtime = RuntimePaths.from_environment(
        mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data"
    )
    runtime.app_root.mkdir()
    with pytest.raises(SetupInstallError, match="SHA-256"):
        install_sonic_annotator(
            runtime,
            platform="windows",
            downloader=lambda _asset, path: path.write_bytes(data),
        )


def test_windows_vamp_analysis_is_blocked_without_deleted_asset(
    tmp_path: Path,
) -> None:
    root = Path(__file__).resolve().parents[3]
    assert ("windows", "vamp_plugin_pack") not in PLATFORM_ASSETS
    runtime = RuntimePaths.from_environment(
        mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data"
    )
    runtime.app_root.mkdir()
    called: list[object] = []
    with pytest.raises(SetupInstallError) as caught:
        install_vamp_plugin_pack(
            runtime,
            platform="windows",
            downloader=lambda *_args: called.append("download"),
            runner=lambda *_args: called.append("runner"),
        )
    message = str(caught.value)
    assert "Windows analysis is unavailable" in message
    assert "no 64-bit Vamp plugin distribution" in message
    assert "Do not use the GUI Vamp Plugin Pack" in message
    assert "copy DLLs manually" in message
    assert called == []

    bundled = (root / "packaging/bundled-tools/manifest.json").read_text()
    docs = (root / "THIRD_PARTY_DOWNLOADS.md").read_text()
    assert '"vamp_plugins"' in bundled
    assert "ffmpeg-9.0.2" in bundled
    assert "41475f374966a3d2126c84e0d434fbc774738e427c01b5aeccfd025dfc143863" in docs


def test_windows_tools_install_sonic_and_leave_analysis_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = RuntimePaths.from_environment(
        mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data"
    )
    runtime.app_root.mkdir()
    monkeypatch.setattr(
        tool_assets,
        "install_sonic_annotator",
        lambda *_args, **_kwargs: runtime.tools_root / "sonic-annotator-1.7.0",
    )
    tool_assets.install_platform_tools(runtime, platform="windows")
    assert not (runtime.tools_root / "vamp-plugins" / "qm-vamp-plugins.dll").exists()


def test_macos_source_vamp_reuses_prebuilt_bundled_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F1: macOS source mode reuses prebuilt bundled-tools dylibs without DMG."""
    monkeypatch.setattr(tool_assets, "plugin_suffix", lambda: ".dylib")
    runtime = RuntimePaths.from_environment(
        mode="source", app_root=tmp_path / "app", data_root=tmp_path / "data"
    )
    prebuilt = runtime.app_root / "storage" / "bundled-tools" / "macos" / "vamp-plugins"
    prebuilt.mkdir(parents=True)
    (prebuilt / "qm-vamp-plugins.dylib").write_bytes(b"qm")
    (prebuilt / "nnls-chroma.dylib").write_bytes(b"nnls")

    target = install_vamp_plugin_pack(
        runtime,
        platform="macos",
        runner=lambda _cmd: (_ for _ in ()).throw(AssertionError("should not run build script")),
    )
    assert (target / "qm-vamp-plugins.dylib").read_bytes() == b"qm"
    assert (target / "nnls-chroma.dylib").read_bytes() == b"nnls"


def test_macos_source_vamp_builds_via_helper_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F1: macOS source mode invokes build-macos-vamp.sh instead of broken Qt DMG."""
    monkeypatch.setattr(tool_assets, "plugin_suffix", lambda: ".dylib")
    runtime = RuntimePaths.from_environment(
        mode="source", app_root=tmp_path / "app", data_root=tmp_path / "data"
    )
    script = runtime.app_root / "packaging" / "bundled-tools" / "build-macos-vamp.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    brew_prefix = tmp_path / "homebrew"
    (brew_prefix / "include" / "boost").mkdir(parents=True)

    commands: list[list[str]] = []

    def runner(command: list[str]):
        commands.append(command)
        if command == ["brew", "--prefix"]:
            return tool_assets.subprocess.CompletedProcess(command, 0, f"{brew_prefix}\n", "")
        if command[:2] == ["/bin/sh", str(script)]:
            out_plugins = Path(command[2]) / "vamp-plugins"
            out_plugins.mkdir(parents=True)
            (out_plugins / "qm-vamp-plugins.dylib").write_bytes(b"qm-built")
            (out_plugins / "nnls-chroma.dylib").write_bytes(b"nnls-built")
            return tool_assets.subprocess.CompletedProcess(command, 0, "ok\n", "")
        raise AssertionError(f"unexpected command: {command}")

    target = install_vamp_plugin_pack(
        runtime,
        platform="macos",
        runner=runner,
        which=lambda tool: f"/usr/bin/{tool}",
    )
    assert (target / "qm-vamp-plugins.dylib").read_bytes() == b"qm-built"
    assert (target / "nnls-chroma.dylib").read_bytes() == b"nnls-built"
    assert commands[0] == ["brew", "--prefix"]
    assert commands[1][:2] == ["/bin/sh", str(script)]


def test_macos_source_vamp_reports_missing_prerequisites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F1: missing Homebrew/Xcode tools fails fast with actionable instructions."""
    monkeypatch.setattr(tool_assets, "plugin_suffix", lambda: ".dylib")
    runtime = RuntimePaths.from_environment(
        mode="source", app_root=tmp_path / "app", data_root=tmp_path / "data"
    )
    script = runtime.app_root / "packaging" / "bundled-tools" / "build-macos-vamp.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    with pytest.raises(SetupInstallError, match="brew install boost"):
        install_vamp_plugin_pack(
            runtime,
            platform="macos",
            which=lambda _tool: None,
        )


def test_windows_and_macos_environment_projects_exist() -> None:
    root = Path(__file__).resolve().parents[3] / "analysis" / "envs"
    for name in ("cpu-windows", "cpu-macos", "msst-windows", "msst-macos"):
        assert (root / name / "pyproject.toml").is_file()
        assert (root / name / "uv.lock").is_file()
        assert (root / name / f"{name}.json").is_file()


MANAGED_ENVIRONMENT_PROJECTS = ("cpu", "cpu-windows", "cpu-macos", "cuda")
SPHN_PLATFORM_WHEELS = {
    "cpu": "manylinux",
    "cuda": "manylinux",
    "cpu-windows": "win_amd64",
    "cpu-macos": "macosx_11_0_arm64",
}


def _managed_environment_project(name: str) -> tuple[dict, dict]:
    root = Path(__file__).resolve().parents[3] / "analysis" / "envs" / name
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    return project, lock


def test_managed_environments_pin_the_worker_runtime() -> None:
    for name in MANAGED_ENVIRONMENT_PROJECTS:
        project, lock = _managed_environment_project(name)
        dependencies = project["project"]["dependencies"]
        assert "demucs==4.1.0" in dependencies, name
        assert "psutil==7.2.2" in dependencies, name
        packages = {entry["name"]: entry for entry in lock["package"]}
        assert packages["demucs"]["version"] == "4.1.0", name
        assert packages["psutil"]["version"] == "7.2.2", name
        runtime_dependencies = {entry["name"] for entry in packages["demucs"]["dependencies"]}
        assert {"torch", "sphn", "lameenc", "julius", "einops"} <= runtime_dependencies, name
        assert packages["torch"]["version"].startswith("2.9.1"), name
        wheels = [wheel["url"].rsplit("/", 1)[-1] for wheel in packages["sphn"]["wheels"]]
        assert any(SPHN_PLATFORM_WHEELS[name] in wheel for wheel in wheels), (name, wheels)


def test_managed_environment_locks_are_limited_to_their_install_platform() -> None:
    expected = {
        "cpu": "sys_platform == 'linux'",
        "cuda": "sys_platform == 'linux'",
        "cpu-windows": "sys_platform == 'win32'",
        "cpu-macos": "sys_platform == 'darwin' and platform_machine == 'arm64'",
    }
    for name, marker in expected.items():
        project, _ = _managed_environment_project(name)
        assert project["tool"]["uv"]["environments"] == [marker], name


def test_environment_status_reports_worker_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from basseparate import platform_support
    from basseparate.setup.environments import environment_status

    monkeypatch.setattr(platform_support, "WINDOWS", False)
    monkeypatch.setattr(platform_support, "MACOS", False)
    app = tmp_path / "app"
    data = tmp_path / "data"
    (app / "analysis" / "envs" / "cpu").mkdir(parents=True)
    runtime = RuntimePaths.from_environment(mode="packaged", app_root=app, data_root=data)
    environment = data / "environments" / "cpu"
    (environment / "bin").mkdir(parents=True)
    (environment / "bin" / "python").write_text("python", encoding="utf-8")
    site_packages = environment / "lib" / "python3.11" / "site-packages"
    site_packages.mkdir(parents=True)
    missing = environment_status("cpu", runtime)
    assert missing["installed"] is True
    assert missing["complete"] is False
    assert missing["modules"] == {
        "demucs": False,
        "msst": False,
        "psutil": False,
    }
    for module in ("demucs", "msst"):
        (site_packages / module).mkdir()
        (site_packages / module / "__init__.py").write_text("", encoding="utf-8")
    stale = environment_status("cpu", runtime)
    assert stale["installed"] is True
    assert stale["complete"] is False
    assert stale["modules"] == {"demucs": True, "msst": True, "psutil": False}
    (site_packages / "psutil").mkdir()
    (site_packages / "psutil" / "__init__.py").write_text("", encoding="utf-8")
    status = environment_status("cpu", runtime)
    assert status["installed"] is True
    assert status["complete"] is True
    assert status["modules"] == {"demucs": True, "msst": True, "psutil": True}


def test_source_fallback_environment_is_complete_without_module_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from basseparate import platform_support
    from basseparate.setup.environments import environment_status

    monkeypatch.setattr(platform_support, "WINDOWS", False)
    monkeypatch.setattr(platform_support, "MACOS", False)
    app = tmp_path / "app"
    data = tmp_path / "data"
    (app / "analysis" / "envs" / "cpu").mkdir(parents=True)
    fallback_python = app / "analysis-models" / ".venv" / "bin" / "python"
    fallback_python.parent.mkdir(parents=True)
    fallback_python.write_text("python", encoding="utf-8")
    runtime = RuntimePaths.from_environment(mode="source", app_root=app, data_root=data)
    status = environment_status("cpu", runtime)
    assert status["installed"] is True
    assert status["python"] == str(fallback_python)
    # An empty module mapping means "not probed" for the shared source layout;
    # it must not be mistaken for an incomplete managed environment.
    assert status["modules"] == {}
    assert status["complete"] is True


def test_cuda_is_hidden_outside_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from basseparate import platform_support
    from basseparate.setup.environments import (
        available_env_variants,
        create_environment,
        environment_spec,
        environments_status,
    )

    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    monkeypatch.setattr(platform_support, "WINDOWS", True)
    monkeypatch.setattr(platform_support, "MACOS", False)
    runtime = RuntimePaths.from_environment(mode="packaged", app_root=app, data_root=data)
    assert available_env_variants() == ("cpu",)
    assert set(environments_status(runtime)) == {"cpu"}
    assert environment_spec("cpu", runtime).project_dir.name == "cpu-windows"
    with pytest.raises(SetupInstallError, match="not available"):
        environment_spec("cuda", runtime)
    with pytest.raises(SetupInstallError, match="not available"):
        create_environment("cuda", runtime=runtime, run_uv=lambda *_: None)


def test_windows_macos_tool_status_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from basseparate import platform_support
    from basseparate.setup.tools import tools_status

    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    monkeypatch.setattr(platform_support, "WINDOWS", False)
    monkeypatch.setattr(platform_support, "MACOS", False)
    windows_exe = data / "tools" / "sonic-annotator-1.7.0" / "sonic-annotator.exe"
    windows_exe.parent.mkdir(parents=True)
    windows_exe.write_bytes(b"exe")
    windows_plugin = data / "tools" / "vamp-plugins" / "qm-vamp-plugins.dll"
    windows_plugin.parent.mkdir(parents=True)
    windows_plugin.write_bytes(b"dll")
    monkeypatch.setattr(platform_support, "WINDOWS", True)
    monkeypatch.setattr(tool_assets, "plugin_suffix", lambda: ".dll")
    runtime = RuntimePaths.from_environment(mode="packaged", app_root=app, data_root=data)
    assert tools_status(runtime) == {}
    assert windows_exe.exists() and windows_plugin.exists()


def test_windows_bundled_tools_resolve_from_app_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from basseparate import platform_support
    from basseparate.setup import media_tools, tools

    app = tmp_path / "app"
    data = tmp_path / "data"
    (app / "tools" / "ffmpeg").mkdir(parents=True)
    (app / "tools" / "sonic-annotator").mkdir(parents=True)
    (app / "tools" / "vamp-plugins").mkdir(parents=True)
    (app / "tools" / "ffmpeg" / "ffmpeg.exe").write_bytes(b"MZ")
    (app / "tools" / "ffmpeg" / "ffprobe.exe").write_bytes(b"MZ")
    (app / "tools" / "sonic-annotator" / "sonic-annotator.exe").write_bytes(b"MZ")
    (app / "tools" / "vamp-plugins" / "qm-vamp-plugins.dll").write_bytes(b"MZ")
    (app / "tools" / "vamp-plugins" / "nnls-chroma.dll").write_bytes(b"MZ")
    (app / "tools" / "bundled-tools.json").write_text('{"ffmpeg":{"version":"9.0.2"}}')
    monkeypatch.setattr(platform_support, "WINDOWS", True)
    monkeypatch.setattr(tool_assets, "plugin_suffix", lambda: ".dll")
    runtime = RuntimePaths.from_environment(mode="packaged", app_root=app, data_root=data)
    status = tools.tools_status(runtime)
    assert status["sonic_visualiser"]["installed"] is True
    assert status["vamp_plugin_pack"]["installed"] is True
    assert status["vamp_plugin_pack"]["license"] == "GPL-2.0-or-later"
    assert status["vamp_plugin_pack"]["name"] == "QM Vamp & NNLS-Chroma Plugins"
    media = media_tools.media_tools_status(runtime)
    assert media["ffmpeg"]["installed"] is True
    assert media["ffmpeg"]["version"] == "9.0.2"

    # Missing nnls-chroma.dll must mark vamp_plugin_pack as not installed (M4).
    (app / "tools" / "vamp-plugins" / "nnls-chroma.dll").unlink()
    assert tools.tools_status(runtime)["vamp_plugin_pack"]["installed"] is False


def test_msst_macos_environment_pins_psutil() -> None:
    """Regression for F12: analysis/envs/msst-macos includes psutil==7.2.2 in lockfile."""
    project, lock = _managed_environment_project("msst-macos")
    assert "psutil==7.2.2" in project["project"]["dependencies"]
    packages = {entry["name"]: entry for entry in lock["package"]}
    assert packages["psutil"]["version"] == "7.2.2"


def test_macos_disk_check_uses_important_available_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for M3: APFS purgeable space reported via CoreFoundation avoids false lockout."""
    from types import SimpleNamespace

    from basseparate.setup import checks

    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    data.mkdir()
    runtime = RuntimePaths.from_environment(mode="packaged", app_root=app, data_root=data)
    monkeypatch.setattr(checks, "MACOS", True)
    monkeypatch.setattr(checks, "WINDOWS", False)
    monkeypatch.setattr(
        checks.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=100 * 1024**3, used=98 * 1024**3, free=2 * 1024**3),
    )
    monkeypatch.setattr(checks, "_macos_important_available_bytes", lambda _p: 20 * 1024**3)
    report = checks.system_checks(runtime)
    assert report["disk"]["ok"] is True
    assert "20480 MiB" in str(report["disk"]["detail"])
