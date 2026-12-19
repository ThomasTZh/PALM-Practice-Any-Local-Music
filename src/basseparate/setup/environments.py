"""CPU/CUDA inference environment creation under the writable data root."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from basseparate.config import RuntimePaths, runtime_paths
from basseparate.platform_support import (
    MACOS,
    hidden_process_kwargs,
    isolated_process_kwargs,
    macos_quarantine_hint,
    terminate_subprocess_tree,
    venv_python,
)
from basseparate.setup.errors import SetupCancelled, SetupInstallError

EnvVariant = Literal["cpu", "cuda"]
ENV_VARIANTS: tuple[EnvVariant, ...] = ("cpu", "cuda")
PLATFORM_ENV_PROJECTS = {
    "cpu-windows": "Windows CPU",
    "cpu-macos": "macOS CPU",
    "msst-windows": "Windows MSST",
    "msst-macos": "macOS MSST",
}
ENV_INDEX_URLS: dict[EnvVariant, str] = {
    "cpu": "https://download.pytorch.org/whl/cpu",
    "cuda": "https://download.pytorch.org/whl/cu128",
}
# The managed inference environments are the shared runtime for both workers:
# packaged Demucs separations fall back to the CPU/CUDA environment because no
# separate demucs environment is created. Any environment setup installs must
# therefore contain both separation runtimes, plus psutil because the MSST
# worker imports the application's model registry, whose config layer requires
# it. Environments created from older locks are rebuilt when a module is absent.
ENVIRONMENT_MODULES: dict[EnvVariant, tuple[str, ...]] = {
    "cpu": ("demucs", "msst", "psutil"),
    "cuda": ("demucs", "msst", "psutil"),
}
RunUv = Callable[[list[str], dict[str, str], Path], None]
Progress = Callable[[float, str], None]
Cancel = Callable[[], bool]


@dataclass(frozen=True)
class EnvironmentSpec:
    variant: EnvVariant
    project_dir: Path
    target: Path
    python: Path
    uv: Path
    cache_dir: Path
    index_url: str


def available_env_variants() -> tuple[EnvVariant, ...]:
    """CUDA is a Linux-only inference target."""
    from basseparate.platform_support import MACOS, WINDOWS

    if WINDOWS or MACOS:
        return ("cpu",)
    return ENV_VARIANTS


def environment_project_name(variant: EnvVariant) -> str:
    from basseparate.platform_support import MACOS, WINDOWS

    if variant == "cuda":
        return "cuda"
    if WINDOWS:
        return "cpu-windows"
    if MACOS:
        return "cpu-macos"
    return "cpu"


def environment_spec(variant: EnvVariant, runtime: RuntimePaths | None = None) -> EnvironmentSpec:
    active = runtime or runtime_paths()
    if variant not in available_env_variants():
        raise SetupInstallError(
            f"environment variant {variant!r} is not available on this platform"
        )
    project = active.analysis_dir / "envs" / environment_project_name(variant)
    target = active.data_path("environments", variant)
    python = active.bundled_python
    return EnvironmentSpec(
        variant=variant,
        project_dir=project,
        target=target,
        python=python,
        uv=active.uv,
        cache_dir=active.caches_root / "uv",
        index_url=ENV_INDEX_URLS[variant],
    )


def _environment_has_package(root: Path, module: str) -> bool:
    """Probe an existing environment tree for an installed package by path.

    Filesystem checks keep setup status cheap: importing torch or demucs just
    to render the setup page would cost seconds and hundreds of MiB.
    """
    for library in ("lib/python*/site-packages", "Lib/site-packages"):
        if next(root.glob(f"{library}/{module}/__init__.py"), None) is not None:
            return True
    return False


def environment_modules(variant: EnvVariant, root: Path) -> dict[str, bool]:
    """Report which shared worker runtimes an environment tree provides."""
    return {
        module: _environment_has_package(root, module) for module in ENVIRONMENT_MODULES[variant]
    }


def _venv_minor_version(target: Path) -> str | None:
    """Return the ``X.Y`` minor version recorded by a virtualenv, if detectable."""
    cfg = target / "pyvenv.cfg"
    if cfg.is_file():
        try:
            for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                key, sep, value = line.partition("=")
                if sep and key.strip() == "version_info":
                    parts = value.strip().split(".")
                    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                        return f"{parts[0]}.{parts[1]}"
        except OSError:
            pass
    lib = target / "lib"
    if lib.is_dir():
        for candidate in sorted(lib.glob("python*.*")):
            if candidate.is_dir() and (candidate / "site-packages").is_dir():
                return candidate.name.removeprefix("python")
    return None


def _python_minor_version(python: Path) -> str:
    """Infer ``X.Y`` for ``bundled_python`` from its filename or current interpreter."""
    name = python.name
    if name.startswith("python") and "." in name:
        suffix = name.removeprefix("python")
        parts = suffix.split(".")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return f"{parts[0]}.{parts[1]}"
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def repair_relocated_venv(target: Path, bundled_python: Path) -> bool:
    """Repoint stale or dangling POSIX venv symlinks when a portable app moves.

    Running Setup from a mounted DMG, ``~/Downloads``, or macOS App
    Translocation path records that location inside
    ``environments/<variant>/bin/python*`` symlinks and ``pyvenv.cfg``. Once
    the user copies or moves ``PALM.app`` to ``/Applications``, those symlinks
    either dangle or keep pointing at the old bundle/DMG while it is still
    mounted. When the bundled Python minor version matches the existing
    site-packages, repointing stale symlinks and ``pyvenv.cfg`` binds the
    environment to the running bundle immediately without re-downloading ~500 MB.
    """
    python = venv_python(target)
    if not python.is_symlink() or not bundled_python.is_file():
        return False
    venv_minor = _venv_minor_version(target)
    bundled_minor = _python_minor_version(bundled_python)
    if venv_minor is not None and venv_minor != bundled_minor:
        return False
    resolved_bundled = bundled_python.resolve(strict=False)
    resolved_python = python.resolve(strict=False)
    bin_dir = python.parent
    cfg = target / "pyvenv.cfg"
    expected_home = f"home = {bundled_python.parent}"
    try:
        cfg_lines = (
            cfg.read_text(encoding="utf-8", errors="replace").splitlines() if cfg.is_file() else []
        )
        cfg_home = next(
            (
                line.strip()
                for line in cfg_lines
                if "=" in line and line.partition("=")[0].strip() == "home"
            ),
            None,
        )
        cfg_needs_update = cfg.is_file() and cfg_home != expected_home
        stale_symlinks = [
            entry
            for entry in list(bin_dir.iterdir())
            if entry.is_symlink()
            and entry.name.startswith("python")
            and (not entry.exists() or entry.resolve(strict=False) != resolved_bundled)
        ]
        if not stale_symlinks and not cfg_needs_update and resolved_python == resolved_bundled:
            return False
        for entry in stale_symlinks:
            entry.unlink()
            entry.symlink_to(bundled_python)
        if cfg_needs_update:
            updated: list[str] = []
            replaced = False
            for line in cfg_lines:
                key, sep, _value = line.partition("=")
                if sep and key.strip() == "home":
                    updated.append(expected_home)
                    replaced = True
                else:
                    updated.append(line)
            if not replaced:
                updated.insert(0, expected_home)
            cfg.write_text("\n".join(updated) + "\n", encoding="utf-8")
    except OSError:
        return False
    return python.is_file() and python.resolve(strict=False) == resolved_bundled


def environment_status(
    variant: EnvVariant, runtime: RuntimePaths | None = None
) -> dict[str, object]:
    active = runtime or runtime_paths()
    spec = environment_spec(variant, active)
    python = venv_python(spec.target)
    broken_symlink = False
    if python.is_symlink():
        if active.packaged:
            repair_relocated_venv(spec.target, spec.python)
        broken_symlink = python.is_symlink() and not python.is_file()
    installed = python.is_file()
    modules: dict[str, bool] = {}
    complete = False
    if installed:
        modules = environment_modules(variant, spec.target)
        complete = all(modules.values())
    elif broken_symlink:
        # Preserve visibility as an incomplete environment so Setup offers
        # one-click repair instead of silently pretending nothing exists.
        installed = True
        modules = dict.fromkeys(ENVIRONMENT_MODULES[variant], False)
        complete = False
    # The source checkout already has one working inference environment; keep
    # it visible as the CPU variant instead of making development run setup.
    # Its modules are not probed (empty mapping means "not probed") because the
    # shared analysis-models layout differs from the managed environment; treat
    # it as complete so source mode never prompts for a repair.
    if not installed and not active.packaged and variant == "cpu" and active.msst_python.is_file():
        python = active.msst_python
        installed = True
        complete = True
    return {
        "variant": variant,
        "installed": installed,
        "complete": complete,
        "modules": modules,
        "path": str(spec.target),
        "python": str(python),
        "project": str(spec.project_dir),
        "uv": str(spec.uv),
    }


def environments_status(runtime: RuntimePaths | None = None) -> dict[str, dict[str, object]]:
    return {variant: environment_status(variant, runtime) for variant in available_env_variants()}


def _default_run_uv(
    command: list[str],
    env: dict[str, str],
    cwd: Path,
    *,
    cancel: Cancel | None = None,
    progress: Progress | None = None,
) -> None:
    with (
        tempfile.TemporaryFile(mode="w+") as stdout_file,
        tempfile.TemporaryFile(mode="w+") as stderr_file,
    ):
        popen_kwargs = {**isolated_process_kwargs(), **hidden_process_kwargs()}
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdout=stdout_file,
                stderr=stderr_file,
                text=True,
                **popen_kwargs,
            )
        except OSError as error:
            hint = macos_quarantine_hint(
                command[0] if command else None,
                permission_error=isinstance(error, PermissionError),
                detail=str(error),
            )
            raise SetupInstallError(f"uv sync could not be started: {error}{hint}") from error
        if progress is not None:
            progress(0.25, "uv sync running")
        try:
            while process.poll() is None:
                if cancel is not None and cancel():
                    terminate_subprocess_tree(process, grace_seconds=2.0)
                    raise SetupCancelled("environment creation cancelled")
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                terminate_subprocess_tree(process, grace_seconds=0.0)
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read()
        stderr = stderr_file.read()
    if process.returncode != 0:
        lines = [line.strip() for line in (stderr or stdout or "").splitlines() if line.strip()]
        summary = " | ".join(lines[-6:]) if lines else "no output"
        hint = macos_quarantine_hint(
            command[0] if command else None,
            returncode=process.returncode,
            detail=summary,
        )
        raise SetupInstallError(f"uv sync failed ({process.returncode}): {summary}{hint}")
    if progress is not None:
        progress(0.7, "uv sync finished")


def create_environment(
    variant: EnvVariant,
    *,
    runtime: RuntimePaths | None = None,
    run_uv: RunUv | None = None,
    progress: Progress | None = None,
    cancel: Cancel | None = None,
    offline: bool = False,
    uv: Path | None = None,
) -> dict[str, object]:
    """Create one environment in staging, then atomically publish it."""
    if MACOS and platform.machine().lower() not in {"arm64", "aarch64"}:
        raise SetupInstallError(
            "PALM managed macOS inference environments target Apple Silicon (arm64) only; "
            f"detected {platform.machine()}."
        )
    active = runtime or runtime_paths()
    spec = environment_spec(variant, active)
    if uv is not None:
        spec = EnvironmentSpec(
            variant=spec.variant,
            project_dir=spec.project_dir,
            target=spec.target,
            python=spec.python,
            uv=Path(uv),
            cache_dir=spec.cache_dir,
            index_url=spec.index_url,
        )
    if active.packaged:
        repair_relocated_venv(spec.target, spec.python)
    if venv_python(spec.target).is_file() and all(
        environment_modules(variant, spec.target).values()
    ):
        if progress is not None:
            progress(1.0, f"{variant} environment already installed")
        return environment_status(variant, active)
    # An environment created from an older lock can be missing the Demucs
    # runtime; rebuild it in staging instead of reporting it as installed.
    parents = active.ensure_data_path(spec.target.parent)
    staging = parents / f".{variant}.staging-{uuid.uuid4().hex}"
    environment = dict(os.environ)
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONEXECUTABLE", None)
    environment.pop("UV_CONFIG_FILE", None)
    environment["UV_PROJECT_ENVIRONMENT"] = str(staging)
    environment["UV_CACHE_DIR"] = str(spec.cache_dir)
    environment["UV_PYTHON"] = str(spec.python)
    environment["PALM_ENV_VARIANT"] = variant
    # Always pass --frozen, --no-install-project, --no-config, and --system-certs
    # so uv never rewrites uv.lock inside a read-only bundle, never inherits a host
    # uv.toml override, and trusts system/corporate CAs (e.g. macOS Keychain).
    command = [
        str(spec.uv),
        "sync",
        "--frozen",
        "--no-install-project",
        "--no-config",
        "--system-certs",
    ]
    if MACOS and platform.machine().lower() in {"arm64", "aarch64"}:
        # Match PALM.app's LSMinimumSystemVersion=12.0 so environments created on
        # macOS 14/15 stay compatible if a data root is reused on macOS 12-13.
        environment["MACOSX_DEPLOYMENT_TARGET"] = "12.0"
        command.extend(["--python-platform", "aarch64-apple-darwin"])
    if offline:
        command.append("--offline")
    command.extend(
        [
            "--directory",
            str(spec.project_dir),
            "--python",
            str(spec.python),
        ]
    )
    runner = run_uv
    try:
        if cancel is not None and cancel():
            raise SetupCancelled(f"{variant} environment creation cancelled")
        if progress is not None:
            progress(0.1, f"creating {variant} environment")
        if runner is not None:
            runner(command, environment, spec.project_dir)
        else:
            _default_run_uv(
                command,
                environment,
                spec.project_dir,
                cancel=cancel,
                progress=progress,
            )
        if cancel is not None and cancel():
            raise SetupCancelled(f"{variant} environment creation cancelled")
        if not venv_python(staging).is_file():
            raise SetupInstallError(f"uv finished but {venv_python(staging)} is missing")
        if spec.target.exists():
            shutil.rmtree(spec.target)
        staging.replace(spec.target)
        if progress is not None:
            progress(1.0, f"{variant} environment installed")
        return environment_status(variant, active)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
