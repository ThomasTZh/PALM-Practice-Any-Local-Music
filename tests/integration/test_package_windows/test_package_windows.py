"""Windows portable ZIP packaging checks (no Windows execution required)."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
import time
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load_script():  # type: ignore[no-untyped-def]
    path = ROOT / "scripts" / "package_windows.py"
    spec = importlib.util.spec_from_file_location("package_windows", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_help_and_manifest() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/package_windows.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "Windows x64 portable" in result.stdout
    manifest = (ROOT / "packaging/windows/build-manifest.toml").read_text()
    assert "python-build-standalone" in manifest
    assert "x86_64-pc-windows-msvc" in manifest
    assert "sha256" in manifest


def test_windows_launcher_and_package_layout(tmp_path: Path) -> None:
    command = (ROOT / "palm.cmd").read_bytes().decode()
    assert "%~dp0python\\python.exe" in command
    assert "PALM_MODE=packaged" in command
    assert "PYTHONUTF8=1" in command
    assert "%*" in command
    assert "[project]" in (ROOT / "pyproject.toml").read_text()


def test_check_zip_accepts_required_content(tmp_path: Path) -> None:
    module = load_script()
    archive = tmp_path / "PALM-test-windows-x86_64.zip"
    required = [
        "palm-0.1.0-dev-windows-x86_64/palm.cmd",
        "palm-0.1.0-dev-windows-x86_64/python/python.exe",
        "palm-0.1.0-dev-windows-x86_64/bin/uv.exe",
        "palm-0.1.0-dev-windows-x86_64/web/dist/index.html",
        "palm-0.1.0-dev-windows-x86_64/analysis/models.json",
        "palm-0.1.0-dev-windows-x86_64/analysis/checkpoints.json",
        "palm-0.1.0-dev-windows-x86_64/analysis/separate_track.py",
        "palm-0.1.0-dev-windows-x86_64/analysis/separate_msst.py",
        "palm-0.1.0-dev-windows-x86_64/analysis/envs/cpu-windows/uv.lock",
        "palm-0.1.0-dev-windows-x86_64/analysis/envs/msst-windows/uv.lock",
        "palm-0.1.0-dev-windows-x86_64/analysis/envs/cpu-windows/pyproject.toml",
        "palm-0.1.0-dev-windows-x86_64/LICENSE-INSTALL.txt",
        "palm-0.1.0-dev-windows-x86_64/licenses/LICENSE",
        "palm-0.1.0-dev-windows-x86_64/licenses/third_party/manifest.json",
        "palm-0.1.0-dev-windows-x86_64/install.json",
        "palm-0.1.0-dev-windows-x86_64/RELEASE-NOTES.md",
        "palm-0.1.0-dev-windows-x86_64/PALM.exe",
        "palm-0.1.0-dev-windows-x86_64/runtime-requirements.txt",
        "palm-0.1.0-dev-windows-x86_64/tools/ffmpeg/ffmpeg.exe",
        "palm-0.1.0-dev-windows-x86_64/tools/ffmpeg/ffprobe.exe",
        "palm-0.1.0-dev-windows-x86_64/tools/sonic-annotator/sonic-annotator.exe",
        "palm-0.1.0-dev-windows-x86_64/tools/vamp-plugins/qm-vamp-plugins.dll",
        "palm-0.1.0-dev-windows-x86_64/tools/vamp-plugins/nnls-chroma.dll",
        "palm-0.1.0-dev-windows-x86_64/licenses/bundled-tools/sources/ffmpeg-9.0.2.tar.xz",
        "palm-0.1.0-dev-windows-x86_64/licenses/bundled-tools/manifest.json",
    ]
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in required:
            bundle.writestr(name, "x")
    assert module.check_zip(archive) == 0
    with zipfile.ZipFile(archive, "a") as bundle:
        bundle.writestr("palm-0.1.0-dev-windows-x86_64/models/weight.bin", "x")
    with pytest.raises(module.PackageError):
        module.check_zip(archive)


def test_built_zip_has_only_allowed_payload_when_present() -> None:
    zips = sorted((ROOT / "dist").glob("PALM-*-windows-x86_64.zip"))
    if not zips:
        pytest.skip("Windows ZIP has not been built")
    module = load_script()
    assert module.check_zip(zips[-1]) == 0
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()
        install = next(name for name in names if name.endswith("/install.json"))
        import json

        payload = json.loads(archive.read(install))
        assert payload["channel"] == "windows-x86_64"
        assert payload["assets"]["windows-x86_64"]["name"].endswith(".zip")
    lower = [name.lower() for name in names]
    assert any(name.endswith("palm.cmd") for name in lower)
    assert any(name.endswith("python/python.exe") for name in lower)
    assert any(name.endswith("bin/uv.exe") for name in lower)
    assert any(name.endswith("web/dist/index.html") for name in lower)
    assert any(name.endswith("analysis/envs/cpu-windows/uv.lock") for name in lower)
    assert any(name.endswith("/palm.exe") for name in lower)
    assert any(name.endswith("/install.json") for name in lower)
    assert any(name.endswith("/licenses/third_party/manifest.json") for name in lower)
    assert any(name.endswith("/tools/ffmpeg/ffmpeg.exe") for name in lower)
    assert any(name.endswith("/tools/sonic-annotator/sonic-annotator.exe") for name in lower)
    assert any(name.endswith("/tools/vamp-plugins/qm-vamp-plugins.dll") for name in lower)
    root_forbidden = {"models", "environments", "cache", "tests", "storage"}
    assert not any(
        len(Path(name).parts) >= 2 and Path(name).parts[1] in root_forbidden for name in lower
    )


def test_built_zip_ships_queue_based_stem_reader() -> None:
    """The packaged app must not ship the Windows-broken pipe select() reader."""
    zips = sorted((ROOT / "dist").glob("PALM-*-windows-x86_64.zip"))
    if not zips:
        pytest.skip("Windows ZIP has not been built")
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()
        stems = archive.read(
            next(name for name in names if name.endswith("/src/basseparate/stems.py"))
        ).decode("utf-8")
        jobs = archive.read(
            next(name for name in names if name.endswith("/src/basseparate/jobs.py"))
        ).decode("utf-8")
    assert "import select" not in stems
    assert "select.select(" not in stems
    assert "queue.Queue" in stems
    assert "palm-stem-stdout" in stems
    assert "daemon=True" in stems
    assert 'logger.exception("job %s (%s) failed", job_id, kind)' in jobs


def test_built_zip_hides_sonic_analysis_consoles() -> None:
    """Every packaged Sonic subprocess launch must carry the hidden-process flags."""
    zips = sorted((ROOT / "dist").glob("PALM-*-windows-x86_64.zip"))
    if not zips:
        pytest.skip("Windows ZIP has not been built")
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()
        sonic = archive.read(
            next(name for name in names if name.endswith("/src/basseparate/sonic_annotator.py"))
        ).decode("utf-8")
        platform = archive.read(
            next(name for name in names if name.endswith("/src/basseparate/platform_support.py"))
        ).decode("utf-8")
    assert "from basseparate.platform_support import hidden_process_kwargs" in sonic
    calls = [
        node
        for node in ast.walk(ast.parse(sonic))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("run", "Popen")
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ]
    assert len(calls) == 4, [call.lineno for call in calls]  # type: ignore[attr-defined]
    for call in calls:
        assert any(
            keyword.arg is None
            and isinstance(keyword.value, ast.Call)
            and getattr(keyword.value.func, "id", "") == "hidden_process_kwargs"
            for keyword in call.keywords
        ), f"subprocess.{call.func.attr} at line {call.lineno} lacks hidden_process_kwargs"  # type: ignore[attr-defined]
    assert "def hidden_process_kwargs" in platform
    assert "CREATE_NO_WINDOW" in platform
    assert "STARTF_USESHOWWINDOW" in platform


def test_built_zip_ships_managed_environment_and_windows_safe_worker() -> None:
    """The ZIP must ship the shared inference environment with Demucs/psutil."""
    zips = sorted((ROOT / "dist").glob("PALM-*-windows-x86_64.zip"))
    if not zips:
        pytest.skip("Windows ZIP has not been built")
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()
        root = names[0].split("/", 1)[0]
        project = tomllib.loads(
            archive.read(f"{root}/analysis/envs/cpu-windows/pyproject.toml").decode("utf-8")
        )
        lock = archive.read(f"{root}/analysis/envs/cpu-windows/uv.lock").decode("utf-8")
        worker = archive.read(f"{root}/analysis/separate_msst.py").decode("utf-8")
    dependencies = project["project"]["dependencies"]
    assert any(item.startswith("demucs==") for item in dependencies), dependencies
    assert any(item.startswith("psutil==") for item in dependencies), dependencies
    for module in ("demucs", "msst", "psutil"):
        assert f'name = "{module}"' in lock, module
    # `resource` is Unix-only; importing it unconditionally kills the packaged
    # Windows MSST worker before argument validation.
    assert "\nimport resource" not in worker
    assert "resource = None" in worker
    assert "def peak_rss_kb" in worker
    assert "def install_termination_handlers" in worker


def test_native_launcher_builds_and_sets_packaged_environment() -> None:
    source = (ROOT / "packaging/windows/palm_launcher.c").read_text()
    script = (ROOT / "packaging/windows/build_launcher.ps1").read_text()
    packager = (ROOT / "scripts/package_windows.py").read_text()
    assert "PALM_MODE" in source and "packaged" in source
    assert "PALM_APP_ROOT" in source
    assert "PALM_DATA_DIR" in source
    assert "PYTHONPATH" in source
    assert "PYTHONUTF8" in source
    assert "pythonw.exe" in source
    assert "WaitForSingleObject" in source
    assert "exit code %lu" in source
    assert "palm.cmd --help" in source
    assert "palm_launcher.c" in script and "$Out" in script and "SUBSYSTEM:WINDOWS" in script
    assert "build_launcher" in packager and "palm_launcher.c" in packager
    native = ROOT / "packaging/windows/PALM.exe"
    if native.is_file():
        binary = native.read_bytes()
        assert binary[:2] == b"MZ"
        assert len(binary) > 4096


def test_inno_installer_contract() -> None:
    script = (ROOT / "packaging/windows/PALM.iss").read_text()
    packager = (ROOT / "scripts/package_windows.py").read_text()
    for value in (
        "PrivilegesRequired=admin",
        "PrivilegesRequiredOverridesAllowed=dialog commandline",
        "DefaultDirName={autopf}\\PALM",
        "AppId={{",
        "{autoprograms}\\PALM",
        "{autodesktop}\\PALM",
        "runasoriginaluser",
        "UninstallDisplayIcon={app}\\PALM.exe",
        "CloseApplications=yes",
        "LicenseFile={#PayloadDir}\\LICENSE-INSTALL.txt",
        "TaskDialogMsgBox",
        "MB_YESNOCANCEL",
        "'Remove PALM only'",
        "'Remove PALM and all user data'",
        "'Cancel'",
        "IDYES",
        "IDNO",
        "UninstallSilent",
        "DeleteData",
        "{localappdata}\\palm",
    ):
        assert value in script, value
    # The old Yes/No prompt must be gone, and the old hidden per-user default
    # must not come back.
    assert "MB_DEFBUTTON1" not in script
    assert "MB_YESNO or" not in script
    assert "PrivilegesRequired=lowest" not in script
    assert "DefaultDirName={localappdata}" not in script
    assert "write_install_license" in packager
    assert "LICENSE-INSTALL.txt" in packager
    assert "build_installer" in packager and "ISCC.exe" in packager and "PALM.iss" in packager
    assert "PALM-{version_value}-windows-x86_64-installer.exe" in packager
    assert not any(
        path.name.endswith("-installer.exe")
        for path in (ROOT / "packaging").rglob("*")
        if path.is_file()
    )


def test_install_license_is_generated_from_staged_payload(tmp_path: Path) -> None:
    module = load_script()
    stage = tmp_path / "stage"
    licenses = stage / "licenses"
    bundled = licenses / "bundled-tools"
    sources = bundled / "sources"
    tools = stage / "tools"
    sources.mkdir(parents=True)
    tools.mkdir(parents=True)
    (licenses / "LICENSE").write_text("MIT License\n\nPALM source licence text.\n")
    (bundled / "COPYING.GPLv3").write_text("GNU GENERAL PUBLIC LICENSE version 3\n")
    source_pins = {
        "ffmpeg-9.0.2.tar.xz": {
            "url": "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz",
            "sha256": "a" * 64,
        },
        "sonic-annotator-master.tar.gz": {
            "url": "https://github.com/sonic-visualiser/sonic-annotator/archive/refs/heads/master.tar.gz",
            "sha256": "b" * 64,
        },
        "qm-vamp-plugins.tar.gz": {
            "url": "https://github.com/c4dm/qm-vamp-plugins/archive/refs/heads/master.tar.gz",
            "sha256": "c" * 64,
        },
        "nnls-chroma.tar.gz": {
            "url": "https://github.com/c4dm/nnls-chroma/archive/refs/heads/master.tar.gz",
            "sha256": "d" * 64,
        },
        "vamp-plugin-sdk.tar.gz": {
            "url": "https://github.com/c4dm/vamp-plugin-sdk/archive/refs/heads/master.tar.gz",
            "sha256": "e" * 64,
        },
    }
    for name in source_pins:
        (sources / name).write_bytes(b"source")
    (bundled / "manifest.json").write_text(json.dumps({"sources": source_pins}) + "\n")
    (tools / "bundled-tools.json").write_text(
        json.dumps(
            {
                "platform": "windows",
                "ffmpeg": {
                    "version": "9.0.2",
                    "source": "https://www.gyan.dev/ffmpeg/builds/",
                    "license": "GPL-3.0-or-later",
                },
                "sonic_annotator": {
                    "version": "1.7",
                    "source": "https://github.com/sonic-visualiser/sonic-annotator",
                    "license": "GPL-2.0-or-later",
                },
                "vamp_plugins": {
                    "version": "2026-11-20",
                    "source": "https://github.com/c4dm/qm-vamp-plugins + nnls-chroma",
                    "license": "GPL-2.0-or-later / AGPL-3.0",
                },
            }
        )
        + "\n"
    )
    first = module.write_install_license(stage)
    text = first.read_text()
    assert first.name == "LICENSE-INSTALL.txt"
    for value in (
        "PALM",
        "MIT License",
        "PALM source licence text.",
        "FFmpeg and FFprobe",
        "GPL-3.0-or-later",
        "Sonic Annotator",
        "GPL-2.0-or-later",
        "Vamp plugins",
        "AGPL-3.0",
        "Corresponding source offers",
        "GNU GENERAL PUBLIC LICENSE version 3",
        "COPYING.GPLv3",
    ):
        assert value in text, value
    for name, entry in source_pins.items():
        assert f"{name}: {entry['url']}" in text, name
        assert entry["sha256"] in text, name
    # Deterministic output.
    assert module.write_install_license(stage).read_bytes() == first.read_bytes()
    # Older stages without a manifest fall back to tools metadata when it has sources.
    (bundled / "manifest.json").unlink()
    metadata = json.loads((tools / "bundled-tools.json").read_text())
    metadata["sources"] = source_pins
    (tools / "bundled-tools.json").write_text(json.dumps(metadata) + "\n")
    assert module.write_install_license(stage).read_text().count("Corresponding source offers") == 1
    # No source offers at all is an error: the licence page must not ship an
    # empty corresponding-source section.
    (tools / "bundled-tools.json").write_text(json.dumps({"platform": "windows"}) + "\n")
    with pytest.raises(module.PackageError):
        module.write_install_license(stage)
    with pytest.raises(module.PackageError):
        module.write_install_license(tmp_path / "empty")


def test_built_zip_ships_generated_install_license() -> None:
    zips = sorted((ROOT / "dist").glob("PALM-*-windows-x86_64.zip"))
    if not zips:
        pytest.skip("Windows ZIP has not been built")
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()
        license_name = next(name for name in names if name.endswith("/LICENSE-INSTALL.txt"))
        text = archive.read(license_name).decode("utf-8")
    for value in (
        "PALM",
        "MIT License",
        "FFmpeg and FFprobe",
        "Sonic Annotator",
        "Vamp plugins",
        "GPL-3.0-or-later",
        "GPL-2.0-or-later",
        "AGPL-3.0",
        "Corresponding source offers",
    ):
        assert value in text, value
    assert len(text) > 10_000
    assert any(name.endswith("/licenses/bundled-tools/manifest.json") for name in names)
    source_urls = {
        "ffmpeg-9.0.2.tar.xz": "https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz",
        "sonic-annotator-master.tar.gz": (
            "https://github.com/sonic-visualiser/sonic-annotator/archive/refs/heads/master.tar.gz"
        ),
        "qm-vamp-plugins.tar.gz": (
            "https://github.com/c4dm/qm-vamp-plugins/archive/refs/heads/master.tar.gz"
        ),
        "nnls-chroma.tar.gz": (
            "https://github.com/c4dm/nnls-chroma/archive/refs/heads/master.tar.gz"
        ),
        "vamp-plugin-sdk.tar.gz": (
            "https://github.com/c4dm/vamp-plugin-sdk/archive/refs/heads/master.tar.gz"
        ),
    }
    for name, url in source_urls.items():
        assert f"{name}: {url}" in text, name


UNINSTALL_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    r"\{8F8C62F2-9B42-4A38-9E3B-6E2C1D4C7A11}_is1"
)
# HKEY_LOCAL_MACHINE / HKEY_CURRENT_USER values (winreg is imported lazily so
# this module still imports on non-Windows hosts).
HKLM = 0x80000002
HKCU = 0x80000001


def _uninstall_key_present(hive: int) -> bool:
    import winreg

    try:
        winreg.OpenKey(hive, UNINSTALL_KEY)
    except FileNotFoundError:
        return False
    return True


@pytest.mark.skipif(sys.platform != "win32", reason="native installer test requires Windows")
def test_native_installer_install_upgrade_uninstall(tmp_path: Path) -> None:
    installer = next(
        iter(sorted((ROOT / "dist").glob("PALM-*-windows-x86_64-installer.exe"))), None
    )
    if installer is None:
        pytest.skip("installer has not been built")
    app_dir = tmp_path / "PALM app"
    data_dir = Path(os.environ["LOCALAPPDATA"]) / "palm"
    data_dir.mkdir(parents=True, exist_ok=True)
    keep = data_dir / "projects" / "keep.txt"
    keep.parent.mkdir(parents=True, exist_ok=True)
    keep.write_text("keep")
    common_start_menu = (
        Path(os.environ["PROGRAMDATA"]) / "Microsoft/Windows/Start Menu/Programs/PALM.lnk"
    )
    user_start_menu = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/PALM.lnk"
    base = [
        str(installer),
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        f"/DIR={app_dir}",
    ]
    # Default all-users (administrative) install; the CI runner is elevated.
    assert subprocess.run(base, check=False).returncode == 0
    assert (app_dir / "PALM.exe").is_file()
    assert (app_dir / "unins000.exe").is_file()
    assert common_start_menu.exists(), "all-users install did not create the All Users shortcut"
    assert _uninstall_key_present(HKLM)
    env = {**os.environ, "PALM_DATA_DIR": str(data_dir)}
    proc = subprocess.Popen([str(app_dir / "PALM.exe")], env=env)
    state = data_dir / "run/server.json"
    for _ in range(120):
        if state.is_file():
            break
        time.sleep(0.5)
    assert state.is_file(), "installed PALM.exe did not start"
    subprocess.run([str(app_dir / "palm.cmd"), "--stop", "--data-dir", str(data_dir)], check=False)
    proc.terminate()
    marker = app_dir / "upgrade-marker.txt"
    marker.write_text("old")
    assert subprocess.run(base, check=False).returncode == 0
    assert (app_dir / "PALM.exe").is_file()
    assert marker.exists()
    assert keep.is_file()
    marker.unlink()
    uninstaller = app_dir / "unins000.exe"
    assert (
        subprocess.run(
            [str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=False
        ).returncode
        == 0
    )
    for _ in range(60):
        if not app_dir.exists():
            break
        time.sleep(0.5)
    assert not app_dir.exists()
    assert keep.is_file()
    # Silent uninstall removes shortcuts and the per-machine uninstall entry.
    assert not common_start_menu.exists()
    assert not _uninstall_key_present(HKLM)

    # Per-user no-admin override keeps the old localappdata layout and entries.
    user_app_dir = tmp_path / "PALM user app"
    user_base = [
        str(installer),
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/CURRENTUSER",
        f"/DIR={user_app_dir}",
    ]
    assert subprocess.run(user_base, check=False).returncode == 0
    assert (user_app_dir / "PALM.exe").is_file()
    assert user_start_menu.exists(), "per-user install did not create the user shortcut"
    assert _uninstall_key_present(HKCU)
    assert not _uninstall_key_present(HKLM)
    assert (
        subprocess.run(
            [str(user_app_dir / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
            check=False,
        ).returncode
        == 0
    )
    for _ in range(60):
        if not user_app_dir.exists():
            break
        time.sleep(0.5)
    assert not user_app_dir.exists()
    assert not user_start_menu.exists()
    assert not _uninstall_key_present(HKCU)
    assert keep.is_file()
