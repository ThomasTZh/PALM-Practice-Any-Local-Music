"""Portable operating-system boundary for PALM.

This module is the only place that knows whether the process is POSIX or
Windows: advisory locks, process inspection/termination, virtual-environment
interpreter names, plugin suffixes, FFmpeg discovery and hidden child-process
flags. Callers keep platform-independent policy.
"""

from __future__ import annotations

import contextlib
import importlib
import os
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

WINDOWS = sys.platform.startswith("win")
MACOS = sys.platform == "darwin"
POSIX = os.name == "posix"

PSUTIL_REQUIRED_MESSAGE = (
    "PALM requires psutil 7.2.2 for portable process inspection. "
    "Install the pinned application dependencies (uv sync --locked) and retry."
)
try:
    import psutil  # type: ignore[import-untyped]
except ImportError as error:  # pragma: no cover - exercised by the missing-import test
    raise ImportError(PSUTIL_REQUIRED_MESSAGE) from error


class PlatformError(RuntimeError):
    """A platform operation failed with a user-facing message."""


def process_supported() -> bool:
    return True


def _process(pid: int) -> Any | None:
    try:
        return psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied) as error:
        if isinstance(error, psutil.AccessDenied):
            raise PlatformError(f"cannot inspect process {pid}: access denied") from error
        return None


def process_is_alive(pid: int) -> bool:
    """Whether pid exists and is not a zombie; never changes the process."""
    if pid <= 1:
        return False
    process = _process(pid)
    if process is None:
        return False
    try:
        return bool(process.is_running()) and process.status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def process_command(pid: int) -> str | None:
    """Return a printable process command line, or None when unavailable."""
    if pid <= 1:
        return None
    process = _process(pid)
    if process is None:
        return None
    try:
        return " ".join(process.cmdline()).strip() or None
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def signal_process(pid: int, signum: int) -> bool:
    """Send a signal/termination request; return whether it was delivered."""
    if pid <= 1:
        return False
    process = _process(pid)
    if process is None:
        return False
    try:
        process.send_signal(signum)
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return False
    return True


def terminate_process(pid: int) -> bool:
    """Ask a process to stop (SIGTERM/terminate)."""
    if pid <= 1:
        return False
    process = _process(pid)
    if process is None:
        return False
    try:
        process.terminate()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return False
    return True


def kill_process(pid: int) -> bool:
    """Force-stop a process (SIGKILL/kill)."""
    if pid <= 1:
        return False
    process = _process(pid)
    if process is None:
        return False
    try:
        process.kill()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return False
    return True


def wait_process(pid: int, timeout: float) -> bool:
    """Wait up to timeout for pid to exit; returns True when it is gone."""
    import time

    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() <= deadline:
        if not process_is_alive(pid):
            return True
        time.sleep(0.05)
    return not process_is_alive(pid)


class FileLock:
    """Cross-platform advisory exclusive lock for one lock file."""

    def __init__(self, path: Path, *, blocking: bool = True) -> None:
        self.path = Path(path)
        self.blocking = blocking
        self._fd: int | None = None
        self._windows_locked = False

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if POSIX:
                import fcntl

                flags = fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB)
                try:
                    fcntl.flock(descriptor, flags)
                except BlockingIOError:
                    os.close(descriptor)
                    return False
            elif WINDOWS:
                msvcrt = cast(Any, importlib.import_module("msvcrt"))
                if self.path.stat().st_size == 0:
                    os.write(descriptor, b"\0")
                os.lseek(descriptor, 0, os.SEEK_SET)
                mode = msvcrt.LK_LOCK if self.blocking else msvcrt.LK_NBLCK
                try:
                    msvcrt.locking(descriptor, mode, 1)
                except OSError:
                    os.close(descriptor)
                    return False
                self._windows_locked = True
            else:
                raise PlatformError(f"file locking is not supported on {sys.platform}")
        except BaseException:
            if self._fd is None:
                with contextlib.suppress(OSError):
                    os.close(descriptor)
            raise
        self._fd = descriptor
        return True

    def release(self) -> None:
        descriptor = self._fd
        if descriptor is None:
            return
        self._fd = None
        try:
            if POSIX:
                import fcntl

                fcntl.flock(descriptor, fcntl.LOCK_UN)
            elif WINDOWS and self._windows_locked:
                msvcrt = cast(Any, importlib.import_module("msvcrt"))
                os.lseek(descriptor, 0, os.SEEK_SET)
                with contextlib.suppress(OSError):
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        finally:
            self._windows_locked = False
            os.close(descriptor)

    def __enter__(self) -> FileLock:
        if not self.acquire():
            raise PlatformError(f"cannot acquire lock {self.path}")
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def fsync_directory(directory: Path) -> None:
    """Durably persist a directory entry; Windows has no directory fsync."""
    if not POSIX:
        return
    descriptor = os.open(Path(directory), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    lock = FileLock(path, blocking=True)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


def venv_python(root: Path) -> Path:
    """The interpreter path for a virtual environment on this platform."""
    root = Path(root)
    candidates = (
        root / "Scripts" / "python.exe",
        root / "Scripts" / "python",
        root / "bin" / "python",
        root / "bin" / "python3",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0] if WINDOWS else candidates[2]


def python_executable(root: Path, name: str = "python") -> Path:
    """Resolve a named interpreter in a venv-like root."""
    candidate = venv_python(root)
    if name == "python":
        return candidate
    return candidate.with_name(name + (".exe" if WINDOWS else ""))


def plugin_suffix() -> str:
    if WINDOWS:
        return ".dll"
    if MACOS:
        return ".dylib"
    return ".so"


def plugin_glob(stem: str = "*") -> str:
    return f"{stem}{plugin_suffix()}"


def managed_media_binary(name: str, *, runtime: Any = None) -> Path | None:
    """The setup-managed FFmpeg/FFprobe under the runtime data root."""
    from basseparate.config import runtime_paths

    active = runtime if runtime is not None else runtime_paths()
    suffix = ".exe" if WINDOWS else ""
    bundled = active.app_root / "tools" / "ffmpeg" / f"{name}{suffix}"
    if bundled.is_file():
        return bundled
    candidate = active.data_root / "tools" / "ffmpeg" / f"{name}{suffix}"
    return candidate if candidate.is_file() else None


def ffmpeg_binary(*, which: Any = None, runtime: Any = None) -> str:
    for key in ("PALM_FFMPEG", "BASSEPARATE_FFMPEG"):
        override = os.environ.get(key)
        if override:
            return override
    managed = managed_media_binary("ffmpeg", runtime=runtime)
    if managed is not None:
        return str(managed)
    find = which or shutil.which
    return find("ffmpeg") or "ffmpeg"


def ffprobe_binary(*, which: Any = None, runtime: Any = None) -> str:
    for key in ("PALM_FFPROBE", "BASSEPARATE_FFPROBE"):
        override = os.environ.get(key)
        if override:
            return override
    managed = managed_media_binary("ffprobe", runtime=runtime)
    if managed is not None:
        return str(managed)
    find = which or shutil.which
    return find("ffprobe") or "ffprobe"


def hidden_process_kwargs() -> dict[str, Any]:
    """Creation flags for child processes that should not flash a console."""
    if not WINDOWS:
        return {}
    startup_class = getattr(subprocess, "STARTUPINFO", None)
    startupinfo = startup_class() if startup_class is not None else None
    if startupinfo is not None:
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "startupinfo": startupinfo,
    }


def isolated_process_kwargs() -> dict[str, Any]:
    """Subprocess kwargs placing POSIX children in their own session/process group."""
    kwargs = hidden_process_kwargs()
    if POSIX and not WINDOWS:
        kwargs["start_new_session"] = True
    return kwargs


def terminate_subprocess_tree(
    process: subprocess.Popen[Any],
    *,
    grace_seconds: float = 2.0,
) -> None:
    """Terminate a subprocess and its process group/children, then force-kill."""
    if process.poll() is not None:
        return
    raw_pid = getattr(process, "pid", None)
    pid = raw_pid if isinstance(raw_pid, int) and raw_pid > 1 else None
    if POSIX:
        pgid: int | None = None
        if pid is not None:
            with contextlib.suppress(OSError):
                pgid = os.getpgid(pid)
        if grace_seconds > 0:
            if pgid is not None and pgid == pid:
                with contextlib.suppress(OSError):
                    os.killpg(pgid, signal.SIGTERM)
            else:
                with contextlib.suppress(OSError):
                    process.terminate()
            try:
                process.wait(timeout=grace_seconds)
                return
            except subprocess.TimeoutExpired:
                pass
        if pgid is not None and pgid == pid:
            with contextlib.suppress(OSError):
                os.killpg(pgid, signal.SIGKILL)
        else:
            with contextlib.suppress(OSError):
                process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            process.wait(timeout=2.0)
        return

    children: list[Any] = []
    if pid is not None:
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            children = psutil.Process(pid).children(recursive=True)
    if grace_seconds > 0:
        for child in children:
            with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                child.terminate()
        with contextlib.suppress(OSError):
            process.terminate()
        try:
            process.wait(timeout=grace_seconds)
            return
        except subprocess.TimeoutExpired:
            pass
    for child in children:
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            child.kill()
    with contextlib.suppress(OSError):
        process.kill()
    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
        process.wait(timeout=2.0)


@contextlib.contextmanager
def macos_sleep_guard(pid: int | None = None) -> Iterator[None]:
    """Prevent macOS idle system sleep for the lifetime of a long job.

    Spawns ``/usr/bin/caffeinate -i -w <pid>`` so the power assertion is tied
    to ``pid`` (defaulting to the current process) and exits automatically if
    the process dies unexpectedly. No-op outside macOS.
    """
    if not MACOS:
        yield
        return
    target_pid = os.getpid() if pid is None else pid
    caffeinate = Path("/usr/bin/caffeinate")
    if target_pid <= 0 or not caffeinate.is_file():
        yield
        return
    guard: subprocess.Popen[bytes] | None = None
    try:
        guard = subprocess.Popen(
            [str(caffeinate), "-i", "-w", str(target_pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **isolated_process_kwargs(),
        )
    except OSError:
        guard = None
    try:
        yield
    finally:
        if guard is not None:
            if guard.poll() is None:
                terminate_subprocess_tree(guard, grace_seconds=1.0)
            else:
                with contextlib.suppress(OSError):
                    guard.wait(timeout=0.5)


MACOS_QUARANTINE_HINT = (
    " On macOS unsigned builds, Gatekeeper may have blocked a bundled binary; "
    "run: xattr -dr com.apple.quarantine /Applications/PALM.app"
)


def macos_app_bundle_path(candidate: str | Path | None = None) -> Path | None:
    """Return the enclosing .app bundle path for candidate or the active app_root."""
    probe_paths: list[Path] = []
    if candidate is not None:
        probe_paths.append(Path(candidate))
    else:
        app_root = os.environ.get("PALM_APP_ROOT")
        if app_root:
            probe_paths.append(Path(app_root))
    for path in probe_paths:
        for parent in (path, *path.parents):
            if parent.suffix == ".app" and parent.name:
                return parent
    if candidate is not None:
        app_root = os.environ.get("PALM_APP_ROOT")
        if app_root:
            root_path = Path(app_root)
            for parent in (root_path, *root_path.parents):
                if parent.suffix == ".app" and parent.name:
                    return parent
    return None


def _quarantine_hint_for(binary: str | Path | None) -> str:
    bundle = macos_app_bundle_path(binary)
    target = shlex.quote(str(bundle)) if bundle is not None else "/Applications/PALM.app"
    return (
        " On macOS unsigned builds, Gatekeeper may have blocked a bundled binary; "
        f"run: xattr -dr com.apple.quarantine {target}"
    )


def _has_macos_quarantine(binary: Path) -> bool:
    xattr = Path("/usr/bin/xattr")
    if not binary.exists() or not xattr.is_file():
        return False
    try:
        result = subprocess.run(
            [str(xattr), "-p", "com.apple.quarantine", str(binary)],
            capture_output=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def macos_quarantine_hint(
    binary: str | Path | None = None,
    *,
    returncode: int | None = None,
    detail: str = "",
    permission_error: bool = False,
) -> str:
    """Return an actionable xattr hint when macOS Gatekeeper likely killed a tool."""
    if not MACOS:
        return ""
    lowered = detail.lower()
    if (
        permission_error
        or returncode in (-9, 137)
        or "code signature" in lowered
        or "quarantine" in lowered
        or "library validation" in lowered
        or "not valid for use in process" in lowered
        or "developer cannot be verified" in lowered
        or "unidentified developer" in lowered
    ):
        return _quarantine_hint_for(binary)
    if binary is not None and _has_macos_quarantine(Path(binary)):
        return _quarantine_hint_for(binary)
    return ""


def native_data_root(app_name: str = "palm") -> Path | None:
    """Platform-native per-user data directory, or None for platformdirs."""
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return (Path(base) / app_name) if base else None
    if MACOS:
        return Path.home() / "Library" / "Application Support" / app_name
    return None


__all__ = [
    "FileLock",
    "MACOS",
    "MACOS_QUARANTINE_HINT",
    "POSIX",
    "WINDOWS",
    "PlatformError",
    "ffmpeg_binary",
    "ffprobe_binary",
    "file_lock",
    "fsync_directory",
    "hidden_process_kwargs",
    "isolated_process_kwargs",
    "kill_process",
    "macos_app_bundle_path",
    "macos_quarantine_hint",
    "macos_sleep_guard",
    "managed_media_binary",
    "native_data_root",
    "plugin_glob",
    "plugin_suffix",
    "process_command",
    "process_is_alive",
    "process_supported",
    "python_executable",
    "signal_process",
    "terminate_process",
    "terminate_subprocess_tree",
    "venv_python",
    "wait_process",
]
