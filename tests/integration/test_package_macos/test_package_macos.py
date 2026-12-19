"""macOS app packaging checks (SHA/content and wrapper contract)."""

from __future__ import annotations

import importlib.util
import os
import plistlib
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
EXECUTABLES = (
    "PALM.app/Contents/MacOS/palm",
    "PALM.app/Contents/Resources/app/bin/palm",
    "PALM.app/Contents/Resources/app/bin/uv",
    "PALM.app/Contents/Resources/app/python/bin/python3.11",
)


def load_script():  # type: ignore[no-untyped-def]
    path = ROOT / "scripts" / "package_macos.py"
    spec = importlib.util.spec_from_file_location("package_macos", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_help_and_pins() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/package_macos.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert "macOS Apple Silicon" in result.stdout
    manifest = (ROOT / "packaging/macos/build-manifest.toml").read_text()
    assert "aarch64-apple-darwin" in manifest
    assert "sha256" in manifest


def test_app_wrapper_uses_library_data_root_not_xdg(tmp_path: Path) -> None:
    bundle = tmp_path / "PALM.app"
    macro = bundle / "Contents/MacOS"
    app = bundle / "Contents/Resources/app"
    macro.mkdir(parents=True)
    app.mkdir(parents=True)
    wrapper = macro / "palm"
    wrapper.write_text((ROOT / "packaging/macos/PALM.app/Contents/MacOS/palm").read_text())
    wrapper.chmod(0o755)
    fake = app / "bin/palm"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/sh\n"
        "printf 'PALM_DATA_DIR=%s\\n' \"${PALM_DATA_DIR:-}\"\n"
        "printf 'PALM_APP_ROOT=%s\\n' \"${PALM_APP_ROOT:-}\"\n"
        "printf 'PYTHONPATH=%s\\n' \"${PYTHONPATH:-}\"\n"
        "printf 'PYTHONHOME=%s\\n' \"${PYTHONHOME:-}\"\n"
        "printf 'ARGS=%s\\n' \"$*\"\n"
    )
    fake.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PALM_DATA_DIR", "PALM_APP_ROOT"}
    }
    env.update(
        {
            "HOME": str(home),
            "XDG_DATA_HOME": str(tmp_path / "xdg"),
            "PALM_APP_ROOT": "/hijacked/app",
            "PYTHONPATH": "/host/polluted/site-packages",
            "PYTHONHOME": "/host/conda",
        }
    )
    result = subprocess.run(
        [str(wrapper), "--status"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0
    expected = str(home / "Library" / "Application Support" / "palm")
    assert f"PALM_DATA_DIR={expected}" in result.stdout
    assert "xdg" not in result.stdout
    assert f"PALM_APP_ROOT={app}" in result.stdout
    assert f"PYTHONPATH={app / 'src'}\n" in result.stdout
    assert "PYTHONHOME=\n" in result.stdout
    assert "ARGS=--status" in result.stdout

    # LaunchServices -psn_* and Cocoa defaults (-Apple*, -NS*) are stripped so
    # default launch passes --window cleanly.
    psn_result = subprocess.run(
        [
            str(wrapper),
            "-psn_0_12345",
            "-AppleLanguages",
            "(en)",
            "-NSDocumentRevisionsDebugMode",
            "YES",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert psn_result.returncode == 0
    assert "ARGS=--window" in psn_result.stdout
    assert "-psn_" not in psn_result.stdout
    assert "-AppleLanguages" not in psn_result.stdout
    assert "-NSDocumentRevisionsDebugMode" not in psn_result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="Mach-O launcher requires macOS clang")
def test_native_macho_launcher_contract(tmp_path: Path) -> None:
    module = load_script()
    bundle = tmp_path / "PALM Café Test" / "PALM.app"
    exe = bundle / "Contents/MacOS/palm"
    app = bundle / "Contents/Resources/app"
    fake = app / "bin/palm"
    fake.parent.mkdir(parents=True)
    fake.write_text(
        "#!/bin/sh\n"
        "printf 'PALM_MODE=%s\\n' \"${PALM_MODE:-}\"\n"
        "printf 'PALM_DATA_DIR=%s\\n' \"${PALM_DATA_DIR:-}\"\n"
        "printf 'PALM_APP_ROOT=%s\\n' \"${PALM_APP_ROOT:-}\"\n"
        "printf 'PYTHONPATH=%s\\n' \"${PYTHONPATH:-}\"\n"
        "printf 'PYTHONHOME=%s\\n' \"${PYTHONHOME:-}\"\n"
        "printf 'DYLD_LIBRARY_PATH=%s\\n' \"${DYLD_LIBRARY_PATH:-}\"\n"
        "printf 'TCL_LIBRARY=%s\\n' \"${TCL_LIBRARY:-}\"\n"
        "printf 'TK_LIBRARY=%s\\n' \"${TK_LIBRARY:-}\"\n"
        "printf 'ARGS=%s\\n' \"$*\"\n"
    )
    fake.chmod(0o755)
    module.compile_launcher(exe)

    home = tmp_path / "home"
    home.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PALM_DATA_DIR", "PALM_APP_ROOT"}
    }
    env.update(
        {
            "HOME": str(home),
            "XDG_DATA_HOME": str(tmp_path / "xdg"),
            "PALM_APP_ROOT": "/hijacked/app",
            "PYTHONPATH": "/host/polluted",
            "PYTHONHOME": "/host/conda",
            "DYLD_LIBRARY_PATH": "/host/lib",
            "TCL_LIBRARY": "/bad/tcl",
            "TK_LIBRARY": "/bad/tk",
            "PALM_NO_GUI_ALERT": "1",
        }
    )

    psn = subprocess.run(
        [
            str(exe),
            "-psn_0_98765",
            "-AppleLanguages",
            "(en)",
            "-NSDocumentRevisionsDebugMode",
            "YES",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert psn.returncode == 0, psn.stderr
    expected_data = str(home / "Library" / "Application Support" / "palm")
    assert "PALM_MODE=packaged" in psn.stdout
    assert f"PALM_DATA_DIR={expected_data}" in psn.stdout
    assert "xdg" not in psn.stdout
    assert f"PALM_APP_ROOT={app.resolve()}" in psn.stdout
    assert f"PYTHONPATH={app.resolve() / 'src'}\n" in psn.stdout
    assert "PYTHONHOME=\n" in psn.stdout
    assert "DYLD_LIBRARY_PATH=\n" in psn.stdout
    assert "TCL_LIBRARY=\n" in psn.stdout
    assert "TK_LIBRARY=\n" in psn.stdout
    assert "ARGS=--window" in psn.stdout
    assert "-psn_" not in psn.stdout
    assert "-AppleLanguages" not in psn.stdout
    assert "-NSDocumentRevisionsDebugMode" not in psn.stdout

    status = subprocess.run(
        [str(exe), "--status"], capture_output=True, text=True, check=False, env=env
    )
    assert status.returncode == 0, status.stderr
    assert "ARGS=--status" in status.stdout


def test_check_zip_accepts_required_content(tmp_path: Path) -> None:
    module = load_script()
    archive = tmp_path / "PALM-test-macos-arm64.zip"
    required = [
        "PALM.app/Contents/MacOS/palm",
        "PALM.app/Contents/Info.plist",
        "PALM.app/Contents/Resources/PALM.icns",
        "PALM.app/Contents/Resources/app/bin/palm",
        "PALM.app/Contents/Resources/app/python/bin/python3.11",
        "PALM.app/Contents/Resources/app/bin/uv",
        "PALM.app/Contents/Resources/app/web/dist/index.html",
        "PALM.app/Contents/Resources/app/analysis/models.json",
        "PALM.app/Contents/Resources/app/analysis/checkpoints.json",
        "PALM.app/Contents/Resources/app/analysis/separate_track.py",
        "PALM.app/Contents/Resources/app/analysis/separate_msst.py",
        "PALM.app/Contents/Resources/app/analysis/envs/cpu-macos/uv.lock",
        "PALM.app/Contents/Resources/app/analysis/envs/msst-macos/uv.lock",
        "PALM.app/Contents/Resources/app/licenses/LICENSE",
        "PALM.app/Contents/Resources/app/licenses/third_party/manifest.json",
        "PALM.app/Contents/Resources/app/install.json",
        "PALM.app/Contents/Resources/app/tools/ffmpeg/ffmpeg",
        "PALM.app/Contents/Resources/app/tools/ffmpeg/ffprobe",
        "PALM.app/Contents/Resources/app/tools/sonic-annotator/sonic-annotator",
        "PALM.app/Contents/Resources/app/tools/vamp-plugins/qm-vamp-plugins.dylib",
        "PALM.app/Contents/Resources/app/tools/vamp-plugins/nnls-chroma.dylib",
        "PALM.app/Contents/Resources/app/tools/bundled-tools.json",
        "PALM.app/Contents/Resources/app/licenses/bundled-tools/sources/ffmpeg-9.0.2.tar.xz",
        "PALM.app/Contents/Resources/app/RELEASE-NOTES.md",
        "PALM.app/Contents/Resources/app/runtime-requirements.txt",
    ]
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in required:
            bundle.writestr(name, "x")
    assert module.check_zip(archive) == 0
    with zipfile.ZipFile(archive, "a") as bundle:
        bundle.writestr("PALM.app/Contents/Resources/app/models/weight.bin", "x")
    with pytest.raises(module.PackageError):
        module.check_zip(archive)


def test_zip_writer_records_unix_executable_modes(tmp_path: Path) -> None:
    module = load_script()
    for name in EXECUTABLES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
    plain = tmp_path / "PALM.app/Contents/Resources/app/README.md"
    plain.write_text("readme")
    plain.chmod(0o600)
    archive = tmp_path / "PALM-test-macos-arm64.zip"
    module.build_zip(tmp_path, archive)
    with zipfile.ZipFile(archive) as bundle:
        for name in EXECUTABLES:
            info = bundle.getinfo(name)
            assert info.create_system == 3
            mode = (info.external_attr >> 16) & 0o777
            assert mode & 0o111, (name, oct(mode))
        plain_info = bundle.getinfo("PALM.app/Contents/Resources/app/README.md")
        assert plain_info.create_system == 3
        assert (plain_info.external_attr >> 16) & 0o777 == 0o644


def test_zip_writer_preserves_symlinks_and_roundtrips(tmp_path: Path) -> None:
    import shutil
    import stat

    module = load_script()
    stage = tmp_path / "stage"
    pybin = stage / "PALM.app/Contents/Resources/app/python/bin"
    pybin.mkdir(parents=True)
    real = pybin / "python3.11"
    real.write_bytes(b"binary")
    real.chmod(0o755)
    link = pybin / "python3"
    link.symlink_to("python3.11")

    archive = tmp_path / "PALM-symlink.zip"
    module.build_zip(stage, archive)
    with zipfile.ZipFile(archive) as bundle:
        link_info = bundle.getinfo("PALM.app/Contents/Resources/app/python/bin/python3")
        assert link_info.create_system == 3
        assert link_info.compress_type == zipfile.ZIP_STORED
        assert stat.S_ISLNK(link_info.external_attr >> 16)
        assert bundle.read(link_info).decode("utf-8") == "python3.11"

    unzip = shutil.which("unzip")
    if unzip is not None:
        extracted = tmp_path / "extracted"
        extracted.mkdir()
        subprocess.run([unzip, "-q", str(archive), "-d", str(extracted)], check=True)
        restored = extracted / "PALM.app/Contents/Resources/app/python/bin/python3"
        assert restored.is_symlink()
        assert str(restored.readlink()) == "python3.11"


def test_info_plist_and_manifest_macos_pins(tmp_path: Path) -> None:
    import json
    import plistlib

    module = load_script()
    source_plist = ROOT / "packaging/macos/PALM.app/Contents/Info.plist"
    data = plistlib.loads(source_plist.read_bytes())
    assert data["CFBundleDisplayName"] == "PALM"
    assert data["CFBundleIconFile"] == "PALM"
    assert data["LSApplicationCategoryType"] == "public.app-category.music"
    assert data["LSMinimumSystemVersion"] == "12.0"

    copied = tmp_path / "Info.plist"
    copied.write_bytes(source_plist.read_bytes())
    module.sync_info_plist(copied, "0.2.0")
    assert plistlib.loads(copied.read_bytes())["CFBundleShortVersionString"] == "0.2.0"

    pinned = json.loads((ROOT / "packaging/bundled-tools/manifest-macos.json").read_text())
    assert pinned["platform"] == "macos-arm64"
    for key in ("ffmpeg", "ffprobe", "sonic_annotator"):
        entry = pinned["assets"][key]
        assert len(entry["sha256"]) == 64
        assert entry["url"].startswith("https://")
    for name, entry in pinned["sources"].items():
        assert len(entry["sha256"]) == 64, name
        assert "refs/heads/master" not in entry["url"], name


def test_sign_bundle_signs_macho_bottom_up_then_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = load_script()
    bundle = tmp_path / "PALM.app"
    app = bundle / "Contents/Resources/app"
    dylib = app / "tools/vamp-plugins/qm-vamp-plugins.dylib"
    exe = app / "tools/ffmpeg/ffmpeg"
    script = app / "bin/palm"
    symlink = app / "tools/vamp-plugins/link.dylib"
    for path in (dylib, exe, script):
        path.parent.mkdir(parents=True, exist_ok=True)
    dylib.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 16)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 16)
    script.write_text("#!/bin/sh\nexit 0\n")
    symlink.symlink_to("qm-vamp-plugins.dylib")

    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(
        module.shutil, "which", lambda name: "/usr/bin/codesign" if name == "codesign" else None
    )
    monkeypatch.setattr(module.subprocess, "run", fake_run)

    module.sign_bundle(bundle)
    signed = [cmd[-1] for cmd in commands if "--sign" in cmd]
    assert signed == [str(dylib), str(exe), str(bundle)]
    assert str(script) not in signed
    assert str(symlink) not in signed
    assert commands[-1][:5] == [
        "/usr/bin/codesign",
        "--verify",
        "--deep",
        "--strict",
        "--verbose=2",
    ]
    assert commands[-1][-1] == str(bundle)


def test_sign_bundle_preserves_valid_developer_id_signatures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = load_script()
    bundle = tmp_path / "PALM.app"
    app = bundle / "Contents/Resources/app"
    dylib = app / "tools/vamp-plugins/qm-vamp-plugins.dylib"
    ffmpeg = app / "tools/ffmpeg/ffmpeg"
    for path in (dylib, ffmpeg):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 16)

    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        if "-d" in cmd and "--verbose=2" in cmd and cmd[-1] == str(ffmpeg):
            return subprocess.CompletedProcess(
                cmd,
                0,
                "",
                "Executable=/app/ffmpeg\nAuthority=Developer ID Application: Martin Riedl\n",
            )
        if "-d" in cmd and "--verbose=2" in cmd and cmd[-1] == str(dylib):
            return subprocess.CompletedProcess(cmd, 0, "", "Signature=adhoc\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(
        module.shutil, "which", lambda name: "/usr/bin/codesign" if name == "codesign" else None
    )
    monkeypatch.setattr(module.subprocess, "run", fake_run)

    module.sign_bundle(bundle)
    signed = [cmd[-1] for cmd in commands if "--sign" in cmd]
    assert signed == [str(dylib), str(bundle)]
    assert str(ffmpeg) not in signed


def test_install_runtime_pins_macos_12_target_on_darwin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = load_script()
    app = tmp_path / "app"
    (app / "bin").mkdir(parents=True)
    req = tmp_path / "requirements.txt"
    req.write_text("numpy==2.4.6\n")
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        env = kwargs.get("env")
        assert isinstance(env, dict)
        seen.append((cmd, {str(k): str(v) for k, v in env.items()}))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(module.subprocess, "run", fake_run)

    module.install_runtime(app, req)
    assert len(seen) == 1
    cmd, env = seen[0]
    assert "--python-platform" in cmd
    assert "aarch64-apple-darwin" in cmd
    assert "--only-binary" in cmd
    assert env["MACOSX_DEPLOYMENT_TARGET"] == "12.0"


def test_verify_macos_deployment_target_rejects_minos_above_12(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = load_script()
    bundle = tmp_path / "PALM.app"
    good = bundle / "Contents/MacOS/palm"
    bad = bundle / "Contents/Resources/app/python/lib/python3.11/site-packages/numpy/_core.so"
    for path in (good, bad):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 16)

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[-1] == str(good):
            return subprocess.CompletedProcess(
                cmd, 0, "  cmd LC_BUILD_VERSION\n  minos 11.0\n  sdk 15.0\n", ""
            )
        return subprocess.CompletedProcess(
            cmd, 0, "  cmd LC_BUILD_VERSION\n  minos 14.0\n  sdk 15.0\n", ""
        )

    monkeypatch.setattr(module.sys, "platform", "darwin")
    monkeypatch.setattr(
        module.shutil, "which", lambda name: "/usr/bin/otool" if name == "otool" else None
    )
    monkeypatch.setattr(module.subprocess, "run", fake_run)

    with pytest.raises(module.PackageError, match="minos 14.0"):
        module.verify_macos_deployment_target(bundle)

    bad.unlink()
    assert module.verify_macos_deployment_target(bundle) == 1


def test_write_install_json_includes_macos_zip_and_dmg(tmp_path: Path) -> None:
    import json

    module = load_script()
    dest = tmp_path / "install.json"
    module.write_install_json(dest, "macos-arm64", "0.2.0")
    payload = json.loads(dest.read_text(encoding="utf-8"))
    assert payload["assets"]["macos-arm64"]["name"] == "PALM-0.2.0-macos-arm64.zip"
    assert payload["assets"]["macos-arm64-dmg"]["name"] == "PALM-0.2.0-macos-arm64.dmg"
    assert payload["assets"]["macos-arm64-dmg"]["kind"] == "dmg"


def test_checksum_file_uses_flat_basenames(tmp_path: Path) -> None:
    module = load_script()
    files = [
        tmp_path / "PALM-0.1.0-dev-macos-arm64.zip",
        tmp_path / "PALM-0.1.0-dev-macos-arm64.dmg",
    ]
    for path in files:
        path.write_bytes(path.name.encode())
    checksums = module.write_checksums(tmp_path, "0.1.0-dev")
    lines = checksums.read_text().splitlines()
    assert len(lines) == 2
    for line in lines:
        digest, name = line.split("  ", 1)
        assert len(digest) == 64
        assert name in {path.name for path in files}
        assert "dist/" not in name
        assert digest == module.sha256(tmp_path / name)


def test_built_macos_zip_when_present() -> None:
    zips = sorted((ROOT / "dist").glob("PALM-*-macos-arm64.zip"))
    if not zips:
        pytest.skip("macOS ZIP has not been built")
    module = load_script()
    assert module.check_zip(zips[-1]) == 0
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()
        for name in EXECUTABLES:
            info = archive.getinfo(name)
            assert info.create_system == 3, name
            assert (info.external_attr >> 16) & 0o111, name
    lower = [name.lower() for name in names]
    assert any(name.endswith("palm.app/contents/macos/palm") for name in lower)
    assert any(name.endswith("resources/app/install.json") for name in lower)
    assert any(name.endswith("resources/app/licenses/third_party/manifest.json") for name in lower)
    assert any(name.endswith("resources/app/python/bin/python3.11") for name in lower)
    assert any(name.endswith("resources/app/bin/uv") for name in lower)
    assert any(name.endswith("resources/app/web/dist/index.html") for name in lower)
    import json

    install = next(name for name in names if name.lower().endswith("resources/app/install.json"))
    with zipfile.ZipFile(zips[-1]) as archive:
        payload = json.loads(archive.read(install))
    assert payload["channel"] == "macos-arm64"
    assert payload["assets"]["macos-arm64"]["name"].endswith(".zip")
    root_forbidden = {"models", "tools", "environments", "cache", "tests", "storage"}
    assert not any(
        len(Path(name).parts) >= 2 and Path(name).parts[1] in root_forbidden for name in lower
    )


def test_built_macos_zip_ships_inference_environment_fixes() -> None:
    """The app must ship the Demucs/psutil environment and portable workers."""
    zips = sorted((ROOT / "dist").glob("PALM-*-macos-arm64.zip"))
    if not zips:
        pytest.skip("macOS ZIP has not been built")
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()

        def read(relative: str) -> str:
            member = next(name for name in names if name.endswith("/" + relative))
            return archive.read(member).decode("utf-8")

        project = tomllib.loads(read("analysis/envs/cpu-macos/pyproject.toml"))
        lock = tomllib.loads(read("analysis/envs/cpu-macos/uv.lock"))
        worker = read("analysis/separate_msst.py")
        environments = read("src/basseparate/setup/environments.py")
        service = read("src/basseparate/setup/service.py")
    dependencies = list(project["project"]["dependencies"])
    versions = {entry["name"]: entry.get("version") for entry in lock.get("package", [])}
    assert "demucs==4.1.0" in dependencies, dependencies
    assert "psutil==7.2.2" in dependencies, dependencies
    assert versions.get("demucs") == "4.1.0"
    assert versions.get("psutil") == "7.2.2"
    # The macOS app ships arm64 only; demucs pins torch<2.3 on macOS x86_64.
    assert project["tool"]["uv"]["environments"] == [
        "sys_platform == 'darwin' and platform_machine == 'arm64'"
    ]
    for name in ("cpu-macos", "msst-macos"):
        assert any(item.endswith(f"/analysis/envs/{name}/uv.lock") for item in names), name
    # `resource` is Unix-only; the shared MSST worker must import it optionally.
    assert "\nimport resource\n" not in worker
    assert "resource = None" in worker
    assert "def peak_rss_kb" in worker
    assert "def install_termination_handlers" in worker
    # The environment-repair revision must be shipped so upgrades detect it.
    assert '("demucs", "msst", "psutil")' in environments
    assert "def environment_modules" in environments
    assert "requires_environment_repair" in service


def test_built_macos_zip_hides_analysis_console_windows() -> None:
    """The packaged Sonic backend must pass the platform hidden-process flags."""
    zips = sorted((ROOT / "dist").glob("PALM-*-macos-arm64.zip"))
    if not zips:
        pytest.skip("macOS ZIP has not been built")
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()

        def read(relative: str) -> str:
            member = next(name for name in names if name.endswith("/" + relative))
            return archive.read(member).decode("utf-8")

        sonic = read("src/basseparate/sonic_annotator.py")
        platform_support = read("src/basseparate/platform_support.py")
    assert "from basseparate.platform_support import hidden_process_kwargs" in sonic
    # --list, plugin skeleton, plugin version and the transform Popen all pass
    # the hidden-process kwargs; Windows analysis must not flash a console.
    assert sonic.count("**hidden_process_kwargs(),") == 4
    assert "def hidden_process_kwargs()" in platform_support
    assert "CREATE_NO_WINDOW" in platform_support
    assert "STARTF_USESHOWWINDOW" in platform_support


def test_built_macos_zip_ships_corrected_install_docs() -> None:
    """Embedded README/release notes must carry the corrected installer docs."""
    zips = sorted((ROOT / "dist").glob("PALM-*-macos-arm64.zip"))
    if not zips:
        pytest.skip("macOS ZIP has not been built")
    with zipfile.ZipFile(zips[-1]) as archive:
        names = archive.namelist()

        def read(relative: str) -> bytes:
            member = next(name for name in names if name.endswith("/" + relative))
            return archive.read(member)

        readme = read("README.md")
        notes = read("RELEASE-NOTES.md")
    # The app embeds the repository README and release notes verbatim; a docs
    # fix that is not rebuilt leaves stale installer instructions in the app.
    assert readme == (ROOT / "README.md").read_bytes()
    assert notes == (ROOT / "packaging" / "release-notes.md").read_bytes()
    readme_text = readme.decode("utf-8")
    notes_text = notes.decode("utf-8")
    for text in (readme_text, notes_text):
        assert "C:\\Program Files\\PALM" in text
        assert "/CURRENTUSER" in text
    assert "Install for me only" in readme_text
    for choice in ("Remove PALM only", "Remove PALM and all user data", "Cancel"):
        assert choice in notes_text, choice


def test_dmg_source_has_applications_symlink() -> None:
    source = (ROOT / "scripts/package_macos.py").read_text()
    assert 'symlink_to("/Applications"' in source
    assert "-srcfolder" in source
    assert "PALM.app" in source


@pytest.mark.skipif(sys.platform != "darwin", reason="DMG mount requires macOS")
def test_native_dmg_mounts_with_applications_link(tmp_path: Path) -> None:
    module = load_script()
    bundle = tmp_path / "PALM.app"
    (bundle / "Contents/MacOS").mkdir(parents=True)
    wrapper = bundle / "Contents/MacOS/palm"
    wrapper.write_text("#!/bin/sh\nexit 0\n")
    wrapper.chmod(0o755)
    dmg = module.build_dmg(bundle, tmp_path / "PALM-test-macos-arm64.dmg")
    assert dmg is not None and dmg.is_file()
    mount = tmp_path / "mount"
    mount.mkdir()

    def detach_stale_image() -> None:
        info = subprocess.run(["hdiutil", "info", "-plist"], capture_output=True, check=False)
        if info.returncode != 0 or not info.stdout:
            return
        try:
            payload = plistlib.loads(info.stdout)
        except Exception:
            return
        target = str(dmg.resolve())
        for image in payload.get("images", []):
            image_path = str(image.get("image-path", ""))
            if image_path != str(dmg) and image_path != target:
                continue
            for entity in image.get("system-entities", []):
                dev = entity.get("dev-entry")
                if isinstance(dev, str) and dev:
                    subprocess.run(["hdiutil", "detach", dev, "-force"], check=False)
                    break

    attach: subprocess.CompletedProcess[str] | None = None
    for attempt in range(1, 7):
        attach = subprocess.run(
            [
                "hdiutil",
                "attach",
                "-nobrowse",
                "-readonly",
                "-noverify",
                "-noautoopen",
                "-mountpoint",
                str(mount),
                str(dmg),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if attach.returncode == 0:
            break
        detach_stale_image()
        if "Resource temporarily unavailable" not in attach.stderr or attempt == 6:
            break
        import time

        time.sleep(3)
    assert attach is not None
    if attach.returncode != 0:
        info = subprocess.run(["hdiutil", "info"], capture_output=True, text=True, check=False)
        pytest.fail(f"{attach.stderr.strip()}\nhdiutil info:\n{info.stdout.strip()}")
    try:
        link = mount / "Applications"
        assert link.is_symlink()
        assert link.readlink() == Path("/Applications")
        app = mount / "PALM.app"
        assert app.is_dir()
        assert (app / "Contents/MacOS/palm").stat().st_mode & 0o111
    finally:
        subprocess.run(["hdiutil", "detach", str(mount), "-force"], check=False)
        detach_stale_image()
