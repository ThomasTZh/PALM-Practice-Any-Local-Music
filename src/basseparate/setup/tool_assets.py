"""Pinned Windows/macOS tool assets and per-user extraction.

Linux uses the preserved Sonic Visualiser/Piper AppImage installer. Packaged
macOS and Windows builds bundle prebuilt arm64/x64 Sonic Annotator and Vamp
plugin payloads. In macOS source checkouts, Sonic Annotator is downloaded from
the pinned release tarball and the pinned arm64 QM Vamp / NNLS-Chroma plugins
are built locally via ``packaging/bundled-tools/build-macos-vamp.sh`` (the
upstream Vamp Plugin Pack DMG is a GUI installer without standalone dylibs).
Windows source-mode analysis remains blocked without the bundled 64-bit plugin
payload. No asset is installed system-wide.
"""

from __future__ import annotations

import hashlib
import platform as platform_module
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from basseparate import platform_support
from basseparate.config import RuntimePaths
from basseparate.platform_support import (
    hidden_process_kwargs,
    isolated_process_kwargs,
    plugin_suffix,
    terminate_subprocess_tree,
)
from basseparate.setup.download import download_verified
from basseparate.setup.errors import SetupCancelled, SetupInstallError

PlatformName = Literal["linux", "windows", "macos"]
Runner = Callable[[list[str]], subprocess.CompletedProcess[str] | None]
Downloader = Callable[["PinnedToolAsset", Path], None]
Progress = Callable[[float, str], None]
Cancel = Callable[[], bool]


@dataclass(frozen=True)
class PinnedToolAsset:
    tool: Literal["sonic_annotator", "vamp_plugin_pack"]
    platform: Literal["windows", "macos"]
    version: str
    url: str
    sha256: str
    size: int
    filename: str
    kind: Literal["zip", "tar.gz", "exe", "dmg"]
    install_name: str


PLATFORM_ASSETS: dict[tuple[str, str], PinnedToolAsset] = {
    ("windows", "sonic_annotator"): PinnedToolAsset(
        tool="sonic_annotator",
        platform="windows",
        version="1.7",
        url="https://github.com/sonic-visualiser/sonic-annotator/releases/download/sonic-annotator-1.7/sonic-annotator-1.7-win64.zip",
        sha256="c40717e029210cf1e1c97bc7dadea00cf4386327e67fdf9ca66027a91ea26693",
        size=6_618_013,
        filename="sonic-annotator-1.7-win64.zip",
        kind="zip",
        install_name="sonic-annotator-1.7.0",
    ),
    ("macos", "sonic_annotator"): PinnedToolAsset(
        tool="sonic_annotator",
        platform="macos",
        version="1.7",
        url="https://github.com/sonic-visualiser/sonic-annotator/releases/download/sonic-annotator-1.7/sonic-annotator-1.7.0-macos.tar.gz",
        sha256="cb54f46af0f6c16b8274998d025019021b3b6c50410b8a8e2024d0aa7e65b040",
        size=10_638_233,
        filename="sonic-annotator-1.7.0-macos.tar.gz",
        kind="tar.gz",
        install_name="sonic-annotator-1.7.0",
    ),
}


def platform_name() -> PlatformName:
    if platform_support.WINDOWS:
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def asset_for(platform: PlatformName, tool: str) -> PinnedToolAsset:
    try:
        return PLATFORM_ASSETS[(platform, tool)]
    except KeyError as error:
        raise SetupInstallError(f"no pinned {tool} asset for {platform}") from error


def _safe_members(names: list[str], destination: Path) -> list[str]:
    root = destination.resolve()
    safe: list[str] = []
    for name in names:
        target = (destination / name).resolve()
        if target != root and root not in target.parents:
            raise SetupInstallError(f"tool archive contains an unsafe path: {name}")
        safe.append(name)
    return safe


def _extract_zip(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as bundle:
        names = _safe_members(bundle.namelist(), destination)
        bundle.extractall(destination, members=names)


def _extract_tar(archive: Path, destination: Path) -> None:
    with tarfile.open(archive, "r:gz") as bundle:
        names = set(_safe_members(bundle.getnames(), destination))
        members = [member for member in bundle.getmembers() if member.name in names]
        bundle.extractall(destination, members=members, filter="data")


def _find(root: Path, filename: str) -> Path | None:
    return next((path for path in root.rglob(filename) if path.is_file()), None)


def _publish_tree(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.staging-", dir=target.parent))
    try:
        bundle = staging / "bundle"
        shutil.copytree(source, bundle, symlinks=True)
        if target.exists():
            shutil.rmtree(target)
        bundle.replace(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _verify_archive(asset: PinnedToolAsset, path: Path) -> None:
    if not path.is_file():
        raise SetupInstallError(f"the {asset.filename} download is missing")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if path.stat().st_size != asset.size or digest != asset.sha256:
        raise SetupInstallError(
            f"{asset.filename} failed size/SHA-256 verification; refusing to extract"
        )


def _download(asset: PinnedToolAsset, path: Path, *, cancel: Cancel | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    download_verified(
        asset.url,
        path,
        size_bytes=asset.size,
        sha256=asset.sha256,
        cancel=cancel,
    )


def _cancellable_run(
    command: list[str], *, cancel: Cancel | None = None
) -> subprocess.CompletedProcess[str]:
    if cancel is None:
        return subprocess.run(
            command, capture_output=True, text=True, check=False, **hidden_process_kwargs()
        )
    with (
        tempfile.TemporaryFile(mode="w+") as stdout_file,
        tempfile.TemporaryFile(mode="w+") as stderr_file,
    ):
        popen_kwargs = {**isolated_process_kwargs(), **hidden_process_kwargs()}
        process = subprocess.Popen(
            command,
            stdout=stdout_file,
            stderr=stderr_file,
            text=True,
            **popen_kwargs,
        )
        try:
            while process.poll() is None:
                if cancel():
                    terminate_subprocess_tree(process, grace_seconds=2.0)
                    raise SetupCancelled("tool installation cancelled")
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                terminate_subprocess_tree(process, grace_seconds=0.0)
        stdout_file.seek(0)
        stderr_file.seek(0)
        return subprocess.CompletedProcess(
            command,
            process.returncode if process.returncode is not None else 1,
            stdout_file.read(),
            stderr_file.read(),
        )


WINDOWS_ANALYSIS_BLOCKER = (
    "Windows analysis is unavailable: no 64-bit Vamp plugin distribution is "
    "available. Do not use the GUI Vamp Plugin Pack or copy DLLs manually. "
    "Import, playback and stem separation remain available when their own "
    "media tools and models are installed."
)


MACOS_SOURCE_VAMP_GUIDANCE = (
    "Install Xcode Command Line Tools and Homebrew Boost (`brew install boost`), "
    "then retry or run `packaging/bundled-tools/build-macos-vamp.sh`, or use the "
    "packaged PALM.app bundle which includes prebuilt arm64 Vamp plugins."
)


def _ensure_tools_root(runtime: RuntimePaths) -> Path:
    if runtime.packaged:
        return runtime.ensure_data_path(runtime.tools_root)
    runtime.tools_root.mkdir(parents=True, exist_ok=True)
    return runtime.tools_root


def _macos_vamp_complete(directory: Path, suffix: str) -> bool:
    return (directory / f"qm-vamp-plugins{suffix}").is_file() and (
        directory / f"nnls-chroma{suffix}"
    ).is_file()


def _install_vamp_macos_from_source(
    runtime: RuntimePaths,
    target: Path,
    runner: Runner,
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> None:
    suffix = plugin_suffix()
    if platform_support.MACOS and platform_module.machine().lower() not in {"arm64", "aarch64"}:
        raise SetupInstallError(
            "PALM macOS Vamp plugin builds target Apple Silicon (arm64) only; "
            f"detected {platform_module.machine()}."
        )
    prebuilt = runtime.app_root / "storage" / "bundled-tools" / "macos" / "vamp-plugins"
    if _macos_vamp_complete(prebuilt, suffix):
        _publish_tree(prebuilt, target)
        return
    script = runtime.app_root / "packaging" / "bundled-tools" / "build-macos-vamp.sh"
    if not script.is_file():
        raise SetupInstallError(
            f"macOS Vamp source build helper is missing at {script}. {MACOS_SOURCE_VAMP_GUIDANCE}"
        )
    missing = [tool for tool in ("make", "clang++", "curl", "brew") if which(tool) is None]
    if missing:
        raise SetupInstallError(
            "macOS source checkouts must compile pinned arm64 QM Vamp and NNLS-Chroma "
            f"plugins locally, but {', '.join(missing)} is not on PATH. "
            f"{MACOS_SOURCE_VAMP_GUIDANCE}"
        )
    brew_result = runner(["brew", "--prefix"])
    brew_code = getattr(brew_result, "returncode", 0) if brew_result is not None else 0
    brew_prefix = str(getattr(brew_result, "stdout", "") or "").strip()
    if brew_code != 0 or not brew_prefix or not (Path(brew_prefix) / "include" / "boost").is_dir():
        raise SetupInstallError(
            "Homebrew Boost headers were not found for building macOS Vamp plugins. "
            f"{MACOS_SOURCE_VAMP_GUIDANCE}"
        )
    _ensure_tools_root(runtime)
    with tempfile.TemporaryDirectory(prefix=".vamp-build-", dir=runtime.tools_root) as scratch:
        out_dir = Path(scratch) / "out"
        build_result = runner(["/bin/sh", str(script), str(out_dir)])
        build_code = getattr(build_result, "returncode", 0) if build_result is not None else 0
        if build_code != 0:
            raw_err = (
                str(getattr(build_result, "stderr", "") or "")
                or str(getattr(build_result, "stdout", "") or "")
            ).strip()
            tail = " | ".join(line.strip() for line in raw_err.splitlines()[-4:] if line.strip())
            detail = f": {tail}" if tail else ""
            raise SetupInstallError(
                f"macOS Vamp plugin build failed ({build_code}){detail}. "
                f"{MACOS_SOURCE_VAMP_GUIDANCE}"
            )
        built_plugins = out_dir / "vamp-plugins"
        if not _macos_vamp_complete(built_plugins, suffix):
            raise SetupInstallError(
                f"macOS Vamp build did not produce qm-vamp-plugins{suffix} and "
                f"nnls-chroma{suffix} under {built_plugins}. {MACOS_SOURCE_VAMP_GUIDANCE}"
            )
        _publish_tree(built_plugins, target)


def install_sonic_annotator(
    runtime: RuntimePaths,
    *,
    platform: PlatformName | None = None,
    downloader: Downloader | None = None,
    cancel: Cancel | None = None,
) -> Path:
    selected = platform or platform_name()
    asset = asset_for(selected, "sonic_annotator")
    target = runtime.tools_root / asset.install_name
    executable_name = "sonic-annotator.exe" if selected == "windows" else "sonic-annotator"
    executable = target / executable_name
    if executable.is_file():
        return executable
    _ensure_tools_root(runtime)
    with tempfile.TemporaryDirectory(prefix=".sonic-annotator-", dir=runtime.tools_root) as tmp:
        archive = Path(tmp) / asset.filename
        if downloader is not None:
            downloader(asset, archive)
        else:
            _download(asset, archive, cancel=cancel)
        _verify_archive(asset, archive)
        extracted = Path(tmp) / "extracted"
        extracted.mkdir()
        if asset.kind == "zip":
            _extract_zip(archive, extracted)
        elif asset.kind == "tar.gz":
            _extract_tar(archive, extracted)
        else:
            raise SetupInstallError(f"unsupported Sonic Annotator archive: {asset.kind}")
        found = _find(extracted, executable_name)
        if found is None:
            raise SetupInstallError(f"{asset.filename} did not contain {executable_name}")
        _publish_tree(found.parent, target)
        executable = target / executable_name
        executable.chmod(executable.stat().st_mode | 0o111)
        return executable


def install_vamp_plugin_pack(
    runtime: RuntimePaths,
    *,
    platform: PlatformName | None = None,
    downloader: Downloader | None = None,
    runner: Runner | None = None,
    which: Callable[[str], str | None] = shutil.which,
    cancel: Cancel | None = None,
) -> Path:
    del downloader  # macOS source builds compile pinned commits via build-macos-vamp.sh.
    selected = platform or platform_name()
    if selected == "windows":
        raise SetupInstallError(WINDOWS_ANALYSIS_BLOCKER)
    if selected != "macos":
        raise SetupInstallError("Vamp pack platform installation is only for macOS")
    target = runtime.tools_root / "vamp-plugins"
    suffix = plugin_suffix()
    if _macos_vamp_complete(target, suffix):
        return target
    if cancel is not None and cancel():
        raise SetupCancelled("tool installation cancelled")
    _ensure_tools_root(runtime)
    run = runner or (lambda command: _cancellable_run(command, cancel=cancel))
    _install_vamp_macos_from_source(runtime, target, run, which=which)
    if not _macos_vamp_complete(target, suffix):
        raise SetupInstallError(
            f"Vamp plugin build did not install qm-vamp-plugins{suffix} and "
            f"nnls-chroma{suffix} under {target}"
        )
    return target


def install_platform_tools(
    runtime: RuntimePaths,
    *,
    platform: PlatformName | None = None,
    progress: Progress | None = None,
    cancel: Cancel | None = None,
    downloader: Downloader | None = None,
    runner: Runner | None = None,
) -> None:
    selected = platform or platform_name()
    if selected == "linux":
        raise SetupInstallError("use the preserved Linux Piper installer")
    if progress is not None:
        progress(0.05, "installing Sonic Annotator")
    install_sonic_annotator(runtime, platform=selected, downloader=downloader, cancel=cancel)
    if cancel is not None and cancel():
        raise SetupCancelled("tool installation cancelled")
    if selected == "windows":
        if progress is not None:
            progress(1.0, "Sonic Annotator installed; Windows Vamp analysis unavailable")
        return
    if progress is not None:
        progress(0.6, "installing Vamp plugin pack")
    install_vamp_plugin_pack(
        runtime, platform=selected, downloader=downloader, runner=runner, cancel=cancel
    )
    if progress is not None:
        progress(1.0, "tools installed")


__all__ = [
    "PLATFORM_ASSETS",
    "PinnedToolAsset",
    "WINDOWS_ANALYSIS_BLOCKER",
    "asset_for",
    "install_platform_tools",
    "install_sonic_annotator",
    "install_vamp_plugin_pack",
    "platform_name",
]
