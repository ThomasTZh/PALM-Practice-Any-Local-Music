#!/usr/bin/env python3
"""Build the unsigned macOS Apple Silicon PALM.app bundle, ZIP, and DMG.

Pinned standalone CPython and uv archives are extracted into the app bundle,
and the hashed app runtime is installed for aarch64-apple-darwin. On macOS,
this script compiles the native arm64 Mach-O launcher (palm_launcher.c),
renders PALM.icns from packaging/palm.svg, stages the bundled GPL media and
analysis tools with their corresponding source archives, signs the bundle
inside-out with an ad-hoc signature (codesign --force --sign -), and builds a
symlink-preserving ZIP and drag-to-Applications DMG. No model weights, PyTorch
inference environments, or test sources are bundled.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

try:
    from release_checksums import update_checksums
except ModuleNotFoundError:  # tests load this file directly via importlib
    import sys as _sys

    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    from release_checksums import update_checksums

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "packaging" / "macos" / "build-manifest.toml"
LAUNCHER_SOURCE = ROOT / "packaging" / "macos" / "palm_launcher.c"
ICON_SVG = ROOT / "packaging" / "palm.svg"
DIST = ROOT / "dist"
CACHE = ROOT / "storage" / "tmp-macos-cache"
MACOS_MIN_VERSION = (12, 0)
MACOS_DEPLOYMENT_TARGET = "12.0"
MACHO_MAGICS = {
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
}
ICONSET_SIZES = (
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
)
FORBIDDEN_ROOT = {
    "models",
    "environments",
    "cache",
    "tests",
    "audio2test",
    "storage",
    ".git",
}
REQUIRED = (
    "PALM.app/Contents/Resources/app/tools/ffmpeg/ffmpeg",
    "PALM.app/Contents/Resources/app/tools/ffmpeg/ffprobe",
    "PALM.app/Contents/Resources/app/tools/sonic-annotator/sonic-annotator",
    "PALM.app/Contents/Resources/app/tools/vamp-plugins/qm-vamp-plugins.dylib",
    "PALM.app/Contents/Resources/app/tools/vamp-plugins/nnls-chroma.dylib",
    "PALM.app/Contents/Resources/app/tools/bundled-tools.json",
    "PALM.app/Contents/Resources/app/licenses/bundled-tools/sources/ffmpeg-9.0.2.tar.xz",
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
    "PALM.app/Contents/Resources/app/RELEASE-NOTES.md",
    "PALM.app/Contents/Resources/app/runtime-requirements.txt",
)


class PackageError(RuntimeError):
    pass


def version() -> str:
    return str(tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"])


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest() -> dict[str, Any]:
    data = tomllib.loads(MANIFEST.read_text())
    if data.get("schema_version") != 1:
        raise PackageError(f"unsupported macOS manifest {MANIFEST}")
    for key in ("python", "uv"):
        if not data.get(key) or not data[key].get("url") or not data[key].get("sha256"):
            raise PackageError(f"macOS manifest lacks {key}")
    return data


def download(entry: dict[str, Any], destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and sha256(destination) == entry["sha256"]:
        return destination
    part = destination.with_suffix(destination.suffix + ".part")
    print(f"package-macos: downloading {entry['url']}")
    try:
        with (
            urllib.request.urlopen(entry["url"], timeout=180) as response,
            part.open("wb") as out,
        ):
            shutil.copyfileobj(response, out)
    except OSError as error:
        part.unlink(missing_ok=True)
        raise PackageError(f"cannot download {entry['url']}: {error}") from error
    if part.stat().st_size != int(entry.get("size", 0)):
        part.unlink(missing_ok=True)
        raise PackageError(f"{entry['url']} has an unexpected size")
    actual = sha256(part)
    if actual != entry["sha256"]:
        part.unlink(missing_ok=True)
        raise PackageError(f"{entry['url']} has sha256 {actual}")
    part.replace(destination)
    return destination


def extract_python(archive: Path, destination: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    with tempfile.TemporaryDirectory(prefix="palm-mac-python-") as scratch:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(scratch, filter="data")
        roots = [path for path in Path(scratch).iterdir() if path.is_dir()]
        if len(roots) != 1:
            raise PackageError("macOS Python archive did not contain one python tree")
        shutil.copytree(roots[0], destination, symlinks=True)
    if not (destination / "bin" / "python3.11").is_file():
        raise PackageError("embedded macOS Python has no bin/python3.11")


def extract_uv(archive: Path, destination: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="palm-mac-uv-") as scratch:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(scratch, filter="data")
        binaries = [path for path in Path(scratch).rglob("uv") if path.is_file()]
        if not binaries:
            raise PackageError("macOS uv archive contains no uv binary")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(binaries[0], destination)
        destination.chmod(0o755)


def export_requirements(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    if uv is None:
        raise PackageError("uv is required to export the runtime lock")
    result = subprocess.run(
        [
            uv,
            "export",
            "--project",
            str(ROOT / "packaging" / "app-runtime"),
            "--locked",
            "--no-header",
            "--format",
            "requirements.txt",
            "--output-file",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "UV_CACHE_DIR": str(CACHE / "uv")},
    )
    if result.returncode != 0:
        raise PackageError(f"cannot export runtime requirements: {result.stderr.strip()}")


def install_runtime(app: Path, requirements: Path) -> None:
    target = app / "python" / "lib" / "python3.11" / "site-packages"
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        uv_bin = str(app / "bin" / "uv")
    else:
        host_uv = shutil.which("uv")
        if host_uv is None:
            raise PackageError("uv is required for a cross-platform macOS build")
        uv_bin = host_uv
    # Always target aarch64-apple-darwin with MACOSX_DEPLOYMENT_TARGET=12.0 so
    # macOS 15 build runners do not select macosx_14_0_arm64 wheels (such as
    # numpy linked against macOS 14 Accelerate NEWLAPACK symbols) that crash on
    # macOS 12-13.
    command = [
        uv_bin,
        "pip",
        "install",
        "--target",
        str(target),
        "--python-platform",
        "aarch64-apple-darwin",
        "--python-version",
        "3.11",
        "--only-binary",
        ":all:",
        "--require-hashes",
        "--requirement",
        str(requirements),
        "--no-config",
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "UV_CACHE_DIR": str(CACHE / "uv"),
            "MACOSX_DEPLOYMENT_TARGET": MACOS_DEPLOYMENT_TARGET,
        },
    )
    if result.returncode != 0:
        raise PackageError(f"macOS runtime install failed: {result.stderr.strip()}")


def copy_tree(source: Path, destination: Path) -> None:
    if not source.is_dir():
        raise PackageError(f"missing staging input {source}")
    shutil.copytree(
        source,
        destination,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".mypy_cache", ".ruff_cache"),
    )


def copy_file(source: Path, destination: Path, *, executable: bool = False) -> None:
    if not source.is_file():
        raise PackageError(f"missing staging input {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    if executable:
        destination.chmod(0o755)


def clean_bytecode(root: Path) -> None:
    for path in sorted(root.rglob("*"), reverse=True):
        if path.name == "__pycache__" and path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.suffix == ".pyc" and path.is_file():
            path.unlink(missing_ok=True)


def sync_info_plist(plist_path: Path, version_value: str) -> None:
    """Keep CFBundleShortVersionString synchronized with pyproject.toml."""
    with plist_path.open("rb") as handle:
        data = plistlib.load(handle)
    data["CFBundleShortVersionString"] = version_value
    with plist_path.open("wb") as handle:
        plistlib.dump(data, handle, fmt=plistlib.FMT_XML, sort_keys=True)


def compile_launcher(output: Path, source: Path = LAUNCHER_SOURCE) -> Path:
    """Compile the native arm64 Mach-O launcher on macOS."""
    if not source.is_file():
        raise PackageError(f"missing macOS launcher source {source}")
    clang = shutil.which("clang")
    if clang is None:
        raise PackageError("clang is required on macOS to compile palm_launcher.c")
    output.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            clang,
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-mmacosx-version-min=12.0",
            "-arch",
            "arm64",
            "-Wl,-rpath,@executable_path/../Resources/app/python/lib",
            "-framework",
            "CoreFoundation",
            str(source),
            "-o",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not output.is_file():
        detail = (result.stderr or result.stdout).strip()
        raise PackageError(f"compiling {source.name} failed: {detail}")
    output.chmod(0o755)
    return output


def build_icon(output_icns: Path, svg_source: Path = ICON_SVG) -> Path:
    """Render packaging/palm.svg to PALM.icns on macOS via rsvg-convert + iconutil."""
    if not svg_source.is_file():
        raise PackageError(f"missing icon source {svg_source}")
    rsvg = shutil.which("rsvg-convert")
    iconutil = shutil.which("iconutil")
    if rsvg is None:
        raise PackageError(
            "rsvg-convert is required on macOS to generate PALM.icns (brew install librsvg)"
        )
    if iconutil is None:
        raise PackageError("iconutil is required on macOS to generate PALM.icns")
    output_icns.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="palm-icon-") as scratch:
        iconset = Path(scratch) / "PALM.iconset"
        iconset.mkdir()
        for filename, size in ICONSET_SIZES:
            target = iconset / filename
            rendered = subprocess.run(
                [rsvg, "-w", str(size), "-h", str(size), str(svg_source), "-o", str(target)],
                capture_output=True,
                text=True,
                check=False,
            )
            if rendered.returncode != 0 or not target.is_file():
                detail = (rendered.stderr or rendered.stdout).strip()
                raise PackageError(f"rsvg-convert failed for {filename}: {detail}")
        packed = subprocess.run(
            [iconutil, "-c", "icns", str(iconset), "-o", str(output_icns)],
            capture_output=True,
            text=True,
            check=False,
        )
        if packed.returncode != 0 or not output_icns.is_file():
            detail = (packed.stderr or packed.stdout).strip()
            raise PackageError(f"iconutil failed: {detail}")
    return output_icns


def is_macho_file(path: Path) -> bool:
    """Return whether ``path`` is a regular non-symlink Mach-O binary."""
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            magic = handle.read(4)
    except OSError:
        return False
    return magic in MACHO_MAGICS


def _parse_macho_min_version(otool_output: str) -> tuple[int, int] | None:
    """Parse the highest macOS minos/version from ``otool -l`` output."""
    current_cmd: str | None = None
    highest: tuple[int, int] | None = None
    for raw_line in otool_output.splitlines():
        tokens = raw_line.strip().split()
        if len(tokens) < 2:
            continue
        if tokens[0] == "cmd":
            current_cmd = tokens[1]
            continue
        if (current_cmd == "LC_BUILD_VERSION" and tokens[0] == "minos") or (
            current_cmd == "LC_VERSION_MIN_MACOSX" and tokens[0] == "version"
        ):
            parts = tokens[1].split(".")
            try:
                parsed = (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
            except ValueError:
                continue
            if highest is None or parsed > highest:
                highest = parsed
    return highest


def verify_macos_deployment_target(
    bundle: Path,
    max_version: tuple[int, int] = MACOS_MIN_VERSION,
) -> int:
    """Verify every Mach-O arm64 slice in ``bundle`` targets <= ``max_version``."""
    if sys.platform != "darwin":
        return 0
    otool_bin = shutil.which("otool")
    if otool_bin is None:
        raise PackageError("otool is required on macOS to verify Mach-O deployment targets")
    violations: list[str] = []
    checked = 0
    highest_seen: tuple[int, int] = (0, 0)
    for path in sorted(bundle.rglob("*")):
        if not is_macho_file(path):
            continue
        result = subprocess.run(
            [otool_bin, "-arch", "arm64", "-l", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise PackageError(f"otool failed for {path}: {detail}")
        checked += 1
        minos = _parse_macho_min_version(result.stdout)
        if minos is not None:
            if minos > highest_seen:
                highest_seen = minos
            if minos > max_version:
                rel = path.relative_to(bundle).as_posix()
                violations.append(f"{rel} (minos {minos[0]}.{minos[1]})")
    if violations:
        limit = f"{max_version[0]}.{max_version[1]}"
        sample = ", ".join(violations[:8])
        raise PackageError(f"Mach-O binaries exceed macOS {limit} deployment target: {sample}")
    print(
        f"package-macos: verified {checked} Mach-O arm64 binaries "
        f"(max minos {highest_seen[0]}.{highest_seen[1]} <= {max_version[0]}.{max_version[1]})"
    )
    return checked


def _has_valid_developer_signature(codesign_bin: str, target: Path) -> bool:
    """Return True when ``target`` already carries a valid non-adhoc signature."""
    verify = subprocess.run(
        [codesign_bin, "--verify", "--strict", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode != 0:
        return False
    # -d --verbose=2 (-dvv) is required on macOS to emit Authority= lines;
    # single-v (-dv) omits Authority= even for Developer ID signed binaries.
    details = subprocess.run(
        [codesign_bin, "-d", "--verbose=2", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if details.returncode != 0:
        return False
    combined = f"{details.stdout}\n{details.stderr}"
    if "Signature=adhoc" in combined:
        return False
    return any(line.startswith("Authority=") for line in combined.splitlines())


def _codesign(codesign_bin: str, target: Path) -> None:
    result = subprocess.run(
        [codesign_bin, "--force", "--sign", "-", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise PackageError(f"codesign failed for {target}: {detail}")


def sign_bundle(bundle: Path) -> None:
    """Ad-hoc sign unsigned/adhoc Mach-O binaries bottom-up, preserving Developer ID ones."""
    if sys.platform != "darwin":
        print("package-macos: ad-hoc codesign skipped (macOS-only)")
        return
    codesign_bin = shutil.which("codesign")
    if codesign_bin is None:
        raise PackageError("codesign is required on macOS to ad-hoc sign PALM.app")
    app = bundle / "Contents" / "Resources" / "app"
    libraries: list[Path] = []
    executables: list[Path] = []
    preserved = 0
    for path in sorted(app.rglob("*"), key=lambda item: (-len(item.parts), item.as_posix())):
        if not is_macho_file(path):
            continue
        if _has_valid_developer_signature(codesign_bin, path):
            preserved += 1
            continue
        if path.suffix in {".dylib", ".so"}:
            libraries.append(path)
        else:
            executables.append(path)
    for target in libraries:
        _codesign(codesign_bin, target)
    for target in executables:
        _codesign(codesign_bin, target)
    _codesign(codesign_bin, bundle)
    verified = subprocess.run(
        [codesign_bin, "--verify", "--deep", "--strict", "--verbose=2", str(bundle)],
        capture_output=True,
        text=True,
        check=False,
    )
    if verified.returncode != 0:
        detail = (verified.stderr or verified.stdout).strip()
        raise PackageError(f"codesign verification failed for {bundle}: {detail}")
    print(
        f"package-macos: ad-hoc signed {len(libraries)} libraries, "
        f"{len(executables)} executables, preserved {preserved} upstream-signed "
        f"binaries, and sealed {bundle.name}"
    )


def stage(stage_root: Path, data: dict[str, Any], requirements: Path, *, online: bool) -> Path:
    if not (ROOT / "web" / "dist" / "index.html").is_file():
        raise PackageError("web/dist/index.html is missing; run make build-web first")
    python_archive = CACHE / f"python-{data['python']['version']}.tar.gz"
    uv_archive = CACHE / "uv-macos.tar.gz"
    if online:
        download(data["python"], python_archive)
        download(data["uv"], uv_archive)
    elif not (python_archive.is_file() and uv_archive.is_file()):
        raise PackageError("macOS archives are not cached; run with --online")
    version_value = version()
    bundle = stage_root / "PALM.app"
    copy_tree(ROOT / "packaging" / "macos" / "PALM.app", bundle)
    sync_info_plist(bundle / "Contents" / "Info.plist", version_value)
    if sys.platform == "darwin":
        compile_launcher(bundle / "Contents" / "MacOS" / "palm")
        build_icon(bundle / "Contents" / "Resources" / "PALM.icns")
    app = bundle / "Contents" / "Resources" / "app"
    app.mkdir(parents=True, exist_ok=True)
    extract_python(python_archive, app / "python")
    extract_uv(uv_archive, app / "bin" / "uv")
    copy_file(ROOT / "packaging" / "launcher" / "palm", app / "bin" / "palm", executable=True)
    copy_tree(ROOT / "src" / "basseparate", app / "src" / "basseparate")
    copy_tree(ROOT / "web" / "dist", app / "web" / "dist")
    for name in (
        "models.json",
        "checkpoints.json",
        "separate_track.py",
        "separate_msst.py",
        "pyproject.toml",
        "uv.lock",
    ):
        copy_file(ROOT / "analysis" / name, app / "analysis" / name)
    for name in ("cpu-macos", "msst-macos"):
        copy_tree(ROOT / "analysis" / "envs" / name, app / "analysis" / "envs" / name)
    copy_file(ROOT / "analysis" / "envs" / "cpu.json", app / "analysis" / "envs" / "cpu.json")
    copy_file(ROOT / "analysis" / "envs" / "cuda.json", app / "analysis" / "envs" / "cuda.json")
    copy_file(ROOT / "scripts" / "install_tools.py", app / "scripts" / "install_tools.py")
    for name in ("LICENSE", "NOTICES.md", "components.json"):
        copy_file(ROOT / "licenses" / name, app / "licenses" / name)
    copy_tree(ROOT / "licenses" / "third_party", app / "licenses" / "third_party")
    write_install_json(app / "install.json", "macos-arm64", version_value)
    copy_file(ROOT / "README.md", app / "README.md")
    copy_file(ROOT / "packaging" / "release-notes.md", app / "RELEASE-NOTES.md")
    copy_file(requirements, app / "runtime-requirements.txt")
    copy_file(ROOT / "packaging" / "macos" / "build-manifest.toml", app / "BUILD-MANIFEST.toml")
    install_runtime(app, requirements)
    clean_bytecode(app)
    return bundle


def forbidden(name: str) -> bool:
    parts = Path(name).parts
    if "__pycache__" in parts or name.endswith(".pyc") or ".git" in parts:
        return True
    marker = ("PALM.app", "Contents", "Resources", "app")
    if len(parts) > len(marker) and tuple(parts[:4]) == marker:
        return parts[4].lower() in FORBIDDEN_ROOT
    return len(parts) >= 2 and parts[1].lower() in FORBIDDEN_ROOT


def check_zip(path: Path) -> int:
    if not path.is_file():
        raise PackageError(f"missing ZIP {path}")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    for required in REQUIRED:
        if not any(name == required or name.endswith("/" + required) for name in names):
            raise PackageError(f"ZIP is missing {required}")
    bad = [name for name in names if forbidden(name)]
    if bad:
        raise PackageError(f"ZIP contains excluded paths: {bad[:5]}")
    print(f"package-macos-check: {len(names)} entries, required content present")
    return 0


def write_install_json(destination: Path, channel: str, version_value: str) -> None:
    mapping = json.loads((ROOT / "packaging" / "install.json").read_text(encoding="utf-8"))
    spec = mapping["channels"][channel]
    asset = str(spec["asset"]).format(version=version_value)
    base_url = (
        f"https://github.com/ThomasTZh/PALM-Practice-Any-Local-Music/releases/download/"
        f"v{version_value}"
    )
    assets: dict[str, dict[str, str]] = {
        channel: {
            "name": asset,
            "kind": spec["kind"],
            "version": version_value,
            "url": f"{base_url}/{asset}",
            "sha256": "",
        }
    }
    dmg_template = spec.get("dmg_asset")
    if isinstance(dmg_template, str) and dmg_template:
        dmg_asset = dmg_template.format(version=version_value)
        assets[f"{channel}-dmg"] = {
            "name": dmg_asset,
            "kind": "dmg",
            "version": version_value,
            "url": f"{base_url}/{dmg_asset}",
            "sha256": "",
        }
    destination.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "channel": channel,
                "version": version_value,
                "assets": assets,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


MAC_BUNDLED = ROOT / "storage" / "bundled-tools" / "macos"


def stage_bundled_tools(app: Path) -> None:
    """Stage the approved macOS media/analysis payload."""
    if not (MAC_BUNDLED / "ffmpeg").is_file() or not (MAC_BUNDLED / "ffprobe").is_file():
        raise PackageError("macOS bundled FFmpeg/FFprobe are missing")
    tools = app / "tools"
    (tools / "ffmpeg").mkdir(parents=True, exist_ok=True)
    copy_file(MAC_BUNDLED / "ffmpeg", tools / "ffmpeg" / "ffmpeg", executable=True)
    copy_file(MAC_BUNDLED / "ffprobe", tools / "ffmpeg" / "ffprobe", executable=True)
    sonic_tar = MAC_BUNDLED / "sonic-annotator-1.7.0-macos.tar.gz"
    if not sonic_tar.is_file():
        raise PackageError("macOS Sonic Annotator archive is missing")
    with tarfile.open(sonic_tar, "r:gz") as archive:
        archive.extractall(tools / "sonic-annotator", filter="data")
    root = next(p for p in (tools / "sonic-annotator").iterdir() if p.is_dir())
    for item in list(root.iterdir()):
        item.rename(tools / "sonic-annotator" / item.name)
    root.rmdir()
    plugin_zip = MAC_BUNDLED / "vamp-plugins-macos-arm64.zip"
    if not plugin_zip.is_file():
        raise PackageError("macOS Vamp plugin bundle is missing")
    plugins = tools / "vamp-plugins"
    plugins.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(plugin_zip) as archive:
        for name in archive.namelist():
            if name.endswith("/") or "/" in name:
                continue
            with archive.open(name) as source, (plugins / name).open("wb") as out:
                shutil.copyfileobj(source, out)
    copy_tree(MAC_BUNDLED / "licenses", app / "licenses" / "bundled-tools")
    copy_tree(MAC_BUNDLED / "sources", app / "licenses" / "bundled-tools" / "sources")
    manifest_src = ROOT / "packaging" / "bundled-tools" / "manifest-macos.json"
    copy_file(manifest_src, app / "licenses" / "bundled-tools" / "manifest.json")
    pins = json.loads(manifest_src.read_text(encoding="utf-8"))
    ffmpeg_pin = pins.get("assets", {}).get("ffmpeg", {})
    sonic_pin = pins.get("assets", {}).get("sonic_annotator", {})
    (tools / "bundled-tools.json").write_text(
        json.dumps(
            {
                "platform": "macos",
                "ffmpeg": {
                    "version": ffmpeg_pin.get("version", "9.0.2"),
                    "build": "bundled macOS FFmpeg",
                    "source": "https://ffmpeg.martin-riedl.de/",
                    "license": ffmpeg_pin.get("license", "GPL-3.0-or-later"),
                    "sha256": sha256(tools / "ffmpeg" / "ffmpeg"),
                },
                "sonic_annotator": {
                    "version": sonic_pin.get("version", "1.7"),
                    "source": "https://github.com/sonic-visualiser/sonic-annotator",
                    "license": sonic_pin.get("license", "GPL-2.0-or-later"),
                },
                "vamp_plugins": {
                    "source": "https://github.com/c4dm/qm-vamp-plugins + nnls-chroma",
                    "license": "GPL-2.0-or-later",
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    for dylib in plugins.glob("*.dylib"):
        dylib.chmod(0o755)


def build_zip(bundle_parent: Path, output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(bundle_parent.rglob("*")):
            relative = path.relative_to(bundle_parent).as_posix()
            if path.is_symlink():
                info = zipfile.ZipInfo(relative)
                info.date_time = (1980, 1, 1, 0, 0, 0)
                info.compress_type = zipfile.ZIP_STORED
                info.create_system = 3
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(info, str(path.readlink()).encode("utf-8"))
            elif path.is_file():
                info = zipfile.ZipInfo(relative)
                info.date_time = (1980, 1, 1, 0, 0, 0)
                info.compress_type = zipfile.ZIP_DEFLATED
                # ZipInfo defaults lose Unix modes. Record the file mode in the
                # high 16 bits and mark the entry as Unix (create_system=3) so
                # Contents/MacOS/palm, bin/palm, bin/uv and the embedded Python
                # stay executable after extraction.
                mode = stat.S_IMODE(path.stat().st_mode)
                if not mode & 0o111:
                    mode = 0o644
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | mode) << 16
                archive.writestr(info, path.read_bytes())
    print(f"package-macos: wrote {output} ({output.stat().st_size} bytes)")
    return output


def write_checksums(output_dir: Path, version_value: str) -> Path:
    """Merge ZIP/DMG basenames into the shared SHA256SUMS manifest."""
    files = sorted(
        path
        for path in output_dir.glob(f"PALM-{version_value}-macos-arm64.*")
        if path.suffix in {".zip", ".dmg"}
    )
    if not files:
        raise PackageError(f"no macOS artifacts found in {output_dir}")
    checksums = update_checksums(output_dir, files)
    print(f"package-macos: wrote {checksums} ({len(files)} mac entries)")
    return checksums


def build_dmg(bundle: Path, output: Path) -> Path | None:
    """Create a drag-to-Applications DMG containing PALM.app and /Applications.

    The app is unsigned and not notarized; this is not an installer package.
    """
    if sys.platform != "darwin":
        print("package-macos: DMG skipped (hdiutil is macOS-only)")
        return None
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="palm-dmg-", dir=output.parent) as scratch:
        root = Path(scratch) / "PALM"
        root.mkdir()
        shutil.copytree(bundle, root / bundle.name, symlinks=True)
        (root / "Applications").symlink_to("/Applications", target_is_directory=True)
        result: subprocess.CompletedProcess[str] | None = None
        for attempt in range(1, 5):
            result = subprocess.run(
                [
                    "hdiutil",
                    "create",
                    "-volname",
                    "PALM",
                    "-srcfolder",
                    str(root),
                    "-fs",
                    "HFS+",
                    "-ov",
                    "-format",
                    "UDZO",
                    str(output),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode == 0:
                break
            if "Resource temporarily unavailable" not in result.stderr or attempt == 4:
                break
            time.sleep(attempt)
    assert result is not None
    if result.returncode != 0:
        raise PackageError(f"hdiutil failed: {result.stderr.strip()}")
    return output


def build(args: argparse.Namespace) -> int:
    data = manifest()
    version_value = version()
    output_dir = Path(args.output).resolve()
    stage_root = output_dir / f"palm-{version_value}-macos-arm64"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    stage_root.mkdir(parents=True)
    requirements = output_dir / "runtime-requirements.txt"
    export_requirements(requirements)
    try:
        bundle = stage(stage_root, data, requirements, online=args.online)
        stage_bundled_tools(bundle / "Contents" / "Resources" / "app")
        clean_bytecode(bundle / "Contents" / "Resources" / "app")
        verify_macos_deployment_target(bundle)
        sign_bundle(bundle)
        zip_path = build_zip(stage_root, output_dir / f"PALM-{version_value}-macos-arm64.zip")
        check_zip(zip_path)
        if args.dmg:
            build_dmg(bundle, output_dir / f"PALM-{version_value}-macos-arm64.dmg")
        write_checksums(output_dir, version_value)
        return 0
    except (PackageError, OSError, tarfile.TarError, zipfile.BadZipFile) as error:
        print(f"package-macos: {error}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(DIST))
    parser.add_argument(
        "--online", action="store_true", help="download pinned macOS Python/uv archives"
    )
    parser.add_argument("--dmg", action="store_true", help="also create a DMG on macOS")
    parser.add_argument("--check", action="store_true", help="validate an existing ZIP")
    args = parser.parse_args(argv)
    if args.check:
        zips = sorted(Path(args.output).glob("PALM-*-macos-arm64.zip"))
        if not zips:
            print("package-macos-check: no ZIP found", file=sys.stderr)
            return 1
        try:
            return check_zip(zips[-1])
        except (PackageError, OSError, zipfile.BadZipFile) as error:
            print(f"package-macos-check: {error}", file=sys.stderr)
            return 1
    return build(args)


if __name__ == "__main__":
    raise SystemExit(main())
