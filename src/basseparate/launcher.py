"""PALM desktop launcher.

The launcher is the small process the tar starts. It owns only
process and file concerns: resolve the app/data roots, enforce one instance,
start the existing ``basseparate.cli serve`` command on loopback, record the
URL, open the browser and forward shutdown signals. It does not create the
FastAPI app or duplicate any server logic.

All writable state (lock, run state, logs, setup state) lives under the
resolved data root. In packaged mode the app root is read-only by contract.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import IO, Any
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from basseparate import __version__
from basseparate.config import (
    DataPaths,
    RuntimePathError,
    RuntimePaths,
    runtime_build_id,
    runtime_paths,
)
from basseparate.doctor import DoctorLayout, diagnose
from basseparate.platform_support import (
    FileLock,
    hidden_process_kwargs,
    macos_quarantine_hint,
    process_command,
    process_is_alive,
    signal_process,
)
from basseparate.setup.recovery import cleanup_abandoned_staging

_LOOPBACK_OPENER = build_opener(ProxyHandler({}))

LOOPBACK_HOST = "127.0.0.1"
DEFAULT_PORT = 0
STARTUP_TIMEOUT_SECONDS = 30.0
SHUTDOWN_GRACE_SECONDS = 10.0
STATE_TIMEOUT_SECONDS = 5.0
RUN_DIR = "run"
LOCK_NAME = "launcher.lock"
STATE_NAME = "server.json"
LAUNCHER_LOG = "launcher.log"
SERVER_LOG = "server.log"
STATE_VERSION = 1
LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
BOOTSTRAP_PREFIX = "bootstrap:"
TERMINAL_MARKER = "PALM_TERMINAL_ACTIVE"
TERMINAL_CANDIDATES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("x-terminal-emulator", ("-e",)),
    ("gnome-terminal", ("--wait", "--")),
    ("konsole", ("-e",)),
    ("xfce4-terminal", ("-e",)),
    ("xterm", ("-e",)),
    ("kitty", ()),
    ("alacritty", ("-e",)),
)


class LauncherError(RuntimeError):
    """A launcher operation failed with a user-facing message."""


@dataclass(frozen=True)
class LauncherPaths:
    """Every writable launcher path, derived from the data root."""

    runtime: RuntimePaths

    @classmethod
    def from_runtime(cls, runtime: RuntimePaths) -> LauncherPaths:
        return cls(runtime=runtime)

    @property
    def run_dir(self) -> Path:
        return self.runtime.data_root / RUN_DIR

    @property
    def lock_file(self) -> Path:
        return self.run_dir / LOCK_NAME

    @property
    def state_file(self) -> Path:
        return self.run_dir / STATE_NAME

    @property
    def logs_root(self) -> Path:
        return self.runtime.logs_root

    @property
    def launcher_log(self) -> Path:
        return self.logs_root / LAUNCHER_LOG

    @property
    def server_log(self) -> Path:
        return self.logs_root / SERVER_LOG

    @property
    def setup_state(self) -> Path:
        return self.runtime.setup_state

    def ensure(self) -> None:
        for path in (self.run_dir, self.logs_root, self.launcher_log, self.server_log):
            self.runtime.ensure_data_path(path)


@dataclass(frozen=True)
class RunState:
    """The state a second launch reads to find the running instance."""

    url: str
    port: int
    pid: int
    launcher_pid: int
    started_at: str
    mode: str
    app_root: str
    data_root: str
    build_id: str = ""

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "version": STATE_VERSION,
            "url": self.url,
            "port": self.port,
            "pid": self.pid,
            "launcher_pid": self.launcher_pid,
            "started_at": self.started_at,
            "mode": self.mode,
            "app_root": self.app_root,
            "data_root": self.data_root,
        }
        if self.build_id:
            payload["build_id"] = self.build_id
        return payload

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> RunState:
        version = payload.get("version")
        if version != STATE_VERSION:
            raise ValueError(f"unsupported run state version {version!r}")
        url = payload.get("url")
        port = payload.get("port")
        pid = payload.get("pid")
        launcher_pid = payload.get("launcher_pid")
        started_at = payload.get("started_at")
        mode = payload.get("mode")
        app_root = payload.get("app_root")
        data_root = payload.get("data_root")
        build_id = payload.get("build_id", "")
        if not isinstance(url, str) or not isinstance(started_at, str):
            raise ValueError("run state has an invalid url or started_at")
        if not isinstance(mode, str) or not isinstance(app_root, str):
            raise ValueError("run state has an invalid mode or app_root")
        if not isinstance(data_root, str):
            raise ValueError("run state has an invalid data_root")
        if not isinstance(build_id, str):
            raise ValueError("run state has an invalid build_id")
        if (
            not isinstance(port, int)
            or not isinstance(pid, int)
            or not isinstance(launcher_pid, int)
        ):
            raise ValueError("run state has an invalid port or pid")
        return cls(
            url=url,
            port=port,
            pid=pid,
            launcher_pid=launcher_pid,
            started_at=started_at,
            mode=mode,
            app_root=app_root,
            data_root=data_root,
            build_id=build_id,
        )


# Process inspection and termination are platform operations owned by
# ``basseparate.platform_support``. The names remain module attributes so the
# launcher tests can inject fakes without knowing the implementation.


@dataclass(frozen=True)
class RunStateHealth:
    """Validated view of the processes named by run/server.json."""

    state: RunState
    server_alive: bool
    server_valid: bool
    launcher_alive: bool
    launcher_valid: bool
    server_command: str | None
    launcher_command: str | None

    @property
    def running(self) -> bool:
        return self.server_alive or self.launcher_alive


def inspect_run_state(
    state: RunState,
    *,
    alive: Callable[[int], bool] | None = None,
    command: Callable[[int], str | None] | None = None,
) -> RunStateHealth:
    """Validate recorded pids against their command lines.

    The server must still be the CLI server for this data root; the launcher
    must still be the PALM launcher. A pid that cannot be inspected (for
    example outside the current platform) is treated as valid when it is alive rather
    than killing an unrelated process.
    """
    alive = process_is_alive if alive is None else alive
    command = process_command if command is None else command
    server_alive = alive(state.pid)
    launcher_alive = alive(state.launcher_pid)
    server_command = command(state.pid) if server_alive else None
    launcher_command = command(state.launcher_pid) if launcher_alive else None
    server_valid = bool(
        server_alive
        and server_command is not None
        and "basseparate.cli" in server_command
        and "serve" in server_command
    )
    launcher_valid = bool(
        launcher_alive
        and launcher_command is not None
        and (
            "basseparate.launcher" in launcher_command
            or "basseparate/launcher.py" in launcher_command
            or "/bin/palm" in launcher_command
            or "/Contents/MacOS/palm" in launcher_command
        )
    )
    return RunStateHealth(
        state=state,
        server_alive=server_alive,
        server_valid=server_valid,
        launcher_alive=launcher_alive,
        launcher_valid=launcher_valid,
        server_command=server_command,
        launcher_command=launcher_command,
    )


def _wait_for_exit(pid: int, *, timeout: float, sleep: Callable[[float], None]) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_is_alive(pid):
            return True
        sleep(0.05)
    return not process_is_alive(pid)


def _terminate(
    pid: int,
    label: str,
    *,
    timeout: float,
    sleep: Callable[[float], None],
) -> tuple[bool, bool]:
    """Terminate one validated pid; return (signalled, forced)."""
    if not process_is_alive(pid):
        return False, False
    if not signal_process(pid, signal.SIGTERM):
        return False, False
    if _wait_for_exit(pid, timeout=timeout, sleep=sleep):
        return True, False
    signal_process(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    _wait_for_exit(pid, timeout=2.0, sleep=sleep)
    return True, True


def run_status(paths: LauncherPaths, *, stream: IO[str] | None = None) -> int:
    """Print the live launcher state without starting or changing anything."""
    output = sys.stdout if stream is None else stream
    state = read_run_state(paths.state_file)
    if state is None:
        if paths.state_file.exists():
            print(f"palm: invalid run state at {paths.state_file}", file=output)
            print("palm: use palm --stop to remove it", file=output)
        else:
            print(f"palm: not running (no {paths.state_file})", file=output)
        return 1
    health = inspect_run_state(state)
    print(f"palm: URL {state.url}", file=output)
    print(f"palm: data root {state.data_root}", file=output)
    print(f"palm: server pid {state.pid}, launcher pid {state.launcher_pid}", file=output)
    if health.server_alive and not health.server_valid:
        print(
            "palm: warning: the recorded server pid no longer matches the server command",
            file=output,
        )
    if health.launcher_alive and not health.launcher_valid:
        print(
            "palm: warning: the recorded launcher pid no longer matches the launcher command",
            file=output,
        )
    if not health.running:
        print("palm: stale run state; both recorded processes are absent", file=output)
        print("palm: use palm --stop to clean it", file=output)
        return 1
    print(
        "palm: running"
        if health.server_valid or health.launcher_valid
        else "palm: recorded pids are present but not validated",
        file=output,
    )
    return 0 if health.server_valid or health.launcher_valid else 1


def run_stop(
    paths: LauncherPaths,
    *,
    stream: IO[str] | None = None,
    timeout: float = SHUTDOWN_GRACE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Stop the processes named by run/server.json and remove its state."""
    output = sys.stdout if stream is None else stream
    state = read_run_state(paths.state_file)
    if state is None:
        if paths.state_file.exists():
            paths.state_file.unlink(missing_ok=True)
            print(f"palm: removed invalid run state {paths.state_file}", file=output)
        else:
            print("palm: nothing to stop (not running)", file=output)
        return 0
    if state.data_root != str(paths.runtime.data_root):
        print(
            f"palm: refusing to stop state for another data root: {state.data_root}",
            file=sys.stderr if stream is None else output,
        )
        return 2
    health = inspect_run_state(state)
    stopped: list[str] = []
    stale: list[str] = []
    for pid, alive, valid, label, command in (
        (
            state.launcher_pid,
            health.launcher_alive,
            health.launcher_valid,
            "launcher",
            health.launcher_command,
        ),
        (state.pid, health.server_alive, health.server_valid, "server", health.server_command),
    ):
        if not alive:
            stale.append(label)
            continue
        if not valid:
            stale.append(label)
            print(
                f"palm: not stopping {label} pid {pid}: command does not match "
                f"PALM ({command or 'unknown'})",
                file=output,
            )
            continue
        signalled, forced = _terminate(pid, label, timeout=timeout, sleep=sleep)
        if signalled:
            stopped.append(f"{label} pid {pid}" + (" (forced)" if forced else ""))
    paths.state_file.unlink(missing_ok=True)
    if stopped:
        print("palm: stopped " + ", ".join(stopped), file=output)
    if stale:
        print("palm: stale " + ", ".join(stale) + " process record removed", file=output)
    if not stopped:
        print("palm: nothing was running; cleaned up run state", file=output)
    print(f"palm: removed run state {paths.state_file}", file=output)
    return 0


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def parse_bootstrap_url(line: str) -> str | None:
    """Return the loopback URL from a CLI ``bootstrap:`` line, if valid."""
    text = line.strip()
    if not text.startswith(BOOTSTRAP_PREFIX):
        return None
    raw = text[len(BOOTSTRAP_PREFIX) :].strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme != "http" or parts.hostname not in LOOPBACK_NAMES:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port is None:
        return None
    return raw.rstrip("/") + "/"


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_run_state(path: Path, state: RunState) -> None:
    _atomic_json(path, state.to_dict())


def read_run_state(path: Path) -> RunState | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        return RunState.from_dict(payload)
    except ValueError:
        return None


def wait_for_run_state(
    path: Path,
    *,
    timeout: float = STATE_TIMEOUT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> RunState | None:
    """Wait for a starting instance to publish its URL, or return None."""
    deadline = time.monotonic() + timeout
    while True:
        state = read_run_state(path)
        if state is not None:
            return state
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        sleep(min(0.05, remaining))


class InstanceLock:
    """A non-blocking advisory lock under the data root."""

    def __init__(self, paths: LauncherPaths) -> None:
        self.paths = paths
        self._fd: int | None = None
        self._lock_handle: FileLock | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        if self._fd is not None:
            return True
        self.paths.runtime.ensure_data_path(self.paths.lock_file)
        lock = FileLock(self.paths.lock_file, blocking=False)
        if not lock.acquire():
            return False
        self._lock_handle = lock
        self._fd = 1
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        self._fd = None
        lock = getattr(self, "_lock_handle", None)
        if lock is not None:
            lock.release()
            self._lock_handle = None

    def __enter__(self) -> InstanceLock:
        if not self.acquire():
            raise LauncherError("another PALM instance holds the launcher lock")
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def open_url_in_browser(url: str) -> bool:
    """Open ``url`` in the default browser.

    On macOS, invoke ``/usr/bin/open`` directly rather than Python 3.11's
    ``webbrowser`` AppleScript (``osascript``) backend, which can trigger
    MDM/TCC blocks on macOS Sonoma and Sequoia.
    """
    if sys.platform == "darwin":
        open_bin = "/usr/bin/open" if Path("/usr/bin/open").is_file() else shutil.which("open")
        if open_bin:
            try:
                completed = subprocess.run(
                    [open_bin, url],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=15,
                )
                return completed.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False
    return bool(webbrowser.open(url))


def launcher_environment(
    runtime: RuntimePaths,
    *,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Environment the server child must inherit, including packaged roots."""
    environment = dict(os.environ if base is None else base)
    environment.pop("PYTHONEXECUTABLE", None)
    environment.pop("PYTHONUSERBASE", None)
    environment.pop("TCL_LIBRARY", None)
    environment.pop("TK_LIBRARY", None)
    environment["PALM_MODE"] = runtime.mode
    environment["PALM_APP_ROOT"] = str(runtime.app_root)
    environment["PALM_DATA_DIR"] = str(runtime.data_root)
    environment["BASSEPARATE_DATA_DIR"] = str(runtime.data_root)
    # Packaged app roots are read-only; never let imports create __pycache__
    # or let host user-site packages shadow bundled dependencies.
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONNOUSERSITE"] = "1"
    if runtime.packaged:
        source = runtime.app_root / "src"
        if source.is_dir():
            existing = environment.get("PYTHONPATH")
            environment["PYTHONPATH"] = (
                str(source) if not existing else f"{source}{os.pathsep}{existing}"
            )
    return environment


def build_server_command(
    runtime: RuntimePaths,
    *,
    port: int = DEFAULT_PORT,
    python: Path | None = None,
) -> list[str]:
    """The existing CLI server command; no server logic is reimplemented here."""
    if python is not None:
        executable = Path(python)
    elif runtime.packaged and runtime.bundled_python.is_file():
        executable = runtime.bundled_python
    else:
        executable = Path(sys.executable)
    return [
        str(executable),
        "-m",
        "basseparate.cli",
        "serve",
        "--host",
        LOOPBACK_HOST,
        "--no-browser",
        "--port",
        str(port),
        "--data-root",
        str(runtime.data_root),
        "--web-dir",
        str(runtime.web_dir),
    ]


def forward_signal(process: subprocess.Popen[str] | None, signum: int) -> None:
    """Forward a shutdown signal to the child if it is still running."""
    if process is None or process.poll() is not None:
        return
    with contextlib.suppress(OSError, ValueError):
        process.send_signal(signum)


def run_setup(runtime: RuntimePaths) -> int:
    """Create the writable data layout and record setup state; no downloads."""
    paths = LauncherPaths.from_runtime(runtime)
    try:
        DataPaths.from_root(runtime.data_root).ensure()
        paths.ensure()
        runtime.ensure_data_path(runtime.caches_root)
    except (OSError, RuntimePathError) as error:
        print(f"palm setup: cannot prepare {runtime.data_root}: {error}", file=sys.stderr)
        return 1
    web_ready = (runtime.web_dir / "index.html").is_file()
    registry_ready = runtime.registry_path.is_file()
    payload = {
        "version": 1,
        "mode": runtime.mode,
        "app_root": str(runtime.app_root),
        "data_root": str(runtime.data_root),
        "created_at": utc_now(),
        "web_ready": web_ready,
        "registry_ready": registry_ready,
        "models_root": str(runtime.models_root),
        "tools_root": str(runtime.tools_root),
        "environments_root": str(runtime.environments_root),
    }
    try:
        _atomic_json(paths.setup_state, payload)
    except OSError as error:
        print(f"palm setup: cannot write {paths.setup_state}: {error}", file=sys.stderr)
        return 1
    print(f"palm setup: data root {runtime.data_root}")
    print(f"palm setup: app root {runtime.app_root} ({runtime.mode})")
    print(
        f"palm setup: UI {'ready' if web_ready else 'missing'} · model registry "
        f"{'ready' if registry_ready else 'missing'}"
    )
    return 0 if web_ready and registry_ready else 1


def run_doctor(runtime: RuntimePaths, *, stream: IO[str] | None = None) -> int:
    """Print the existing doctor report without writing anything."""
    output = sys.stdout if stream is None else stream
    report = diagnose(DoctorLayout.from_runtime(runtime))
    for check in report.checks:
        marker = "ok" if check.status == "ok" else check.status
        print(f"[{marker:12}] {check.label}: {check.detail}", file=output)
    print(f"doctor: {report.status}", file=output)
    return 0 if report.ok else 1


def terminal_command(
    child: Sequence[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
    platform: str | None = None,
    environment: Mapping[str, str] | None = None,
) -> list[str] | None:
    """Return an available terminal command for ``child`` on this platform.

    Linux uses the desktop emulator candidates. macOS uses Terminal.app through
    osascript; Windows relies on the console opened by ``palm.cmd``.
    """
    current = sys.platform if platform is None else platform
    if current == "darwin":
        osascript = which("osascript")
        if not osascript:
            return None
        child_command = " ".join(shlex.quote(str(item)) for item in child)
        prefix = ""
        if environment is not None:
            exported = [
                f"{name}={shlex.quote(str(environment[name]))}"
                for name in (
                    "PALM_MODE",
                    "PALM_APP_ROOT",
                    "PALM_DATA_DIR",
                    "PYTHONPATH",
                    "PYTHONDONTWRITEBYTECODE",
                )
                if name in environment
            ]
            if exported:
                prefix = "env " + " ".join(exported) + " "
        script = f"cd {shlex.quote(str(Path.cwd()))} && exec {prefix}{child_command}"
        escaped = script.replace("\\", "\\\\").replace('"', '\\"')
        return [osascript, "-e", f'tell application "Terminal" to do script "{escaped}"']
    if current.startswith("win"):
        return None
    for name, arguments in TERMINAL_CANDIDATES:
        executable = which(name)
        if executable:
            return [executable, *arguments, *child]
    return None


def terminal_child_command(argv: Sequence[str]) -> list[str]:
    """The launcher command a terminal should run for this same invocation."""
    return [sys.executable, "-m", "basseparate.launcher", "--no-terminal", *argv]


def terminal_active(environment: Mapping[str, str] | None = None) -> bool:
    """True when this process is already the terminal-attached child."""
    source = os.environ if environment is None else environment
    return source.get(TERMINAL_MARKER) == "1"


def open_terminal(
    argv: Sequence[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
    popen: Callable[..., subprocess.Popen[Any]] = subprocess.Popen,
    environment: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> bool:
    """Open a terminal attached to a no-TTY launcher, if possible.

    The child carries ``PALM_TERMINAL_ACTIVE=1`` and ``--no-terminal`` so a
    terminal emulator that itself starts the launcher cannot recurse.
    """
    base = dict(os.environ if environment is None else environment)
    if base.get(TERMINAL_MARKER) == "1":
        return False
    command = terminal_command(
        terminal_child_command(argv), which=which, environment=base, platform=platform
    )
    if command is None:
        return False
    base[TERMINAL_MARKER] = "1"
    try:
        popen(
            command,
            env=base,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            **hidden_process_kwargs(),
        )
    except OSError:
        return False
    return True


class Launcher:
    """Start and supervise the existing local server."""

    def __init__(
        self,
        paths: LauncherPaths,
        *,
        port: int = DEFAULT_PORT,
        open_browser: bool = True,
        startup_timeout: float = STARTUP_TIMEOUT_SECONDS,
        state_timeout: float = STATE_TIMEOUT_SECONDS,
        browser_open: Callable[[str], bool] | None = None,
        popen_factory: Callable[..., subprocess.Popen[str]] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        stream: IO[str] | None = None,
    ) -> None:
        self.paths = paths
        self.port = port
        self._should_open_browser = open_browser
        self.startup_timeout = startup_timeout
        self.state_timeout = state_timeout
        self._browser_open = browser_open if browser_open is not None else open_url_in_browser
        self._popen_factory = popen_factory if popen_factory is not None else subprocess.Popen
        self._sleep = sleep
        self._stream = stream
        self._lock = InstanceLock(paths)
        self._server: subprocess.Popen[str] | None = None
        self._server_executable: str | None = None
        self._adopted_server_pid: int | None = None
        self._server_log: IO[str] | None = None
        self._pump_thread: threading.Thread | None = None
        self._owns_instance = False
        self._browser_opened = False
        self._stop = threading.Event()
        self._url_event = threading.Event()
        self._state_lock = threading.RLock()
        self._url: str | None = None
        self._signum: int | None = None
        self._previous_handlers: dict[int, Any] = {}

    def request_stop(self) -> None:
        """Signal any in-flight startup to abort promptly without mutating state."""
        self._stop.set()

    def _open_browser(self, url: str) -> bool:
        if not self._should_open_browser:
            return False
        try:
            return bool(self._browser_open(url))
        except OSError as error:
            self._write_log(f"browser launch failed: {error}\n")
            return False

    def _write_log(self, line: str) -> None:
        with self._state_lock:
            log = self._server_log
            if log is not None:
                with contextlib.suppress(OSError, ValueError):
                    log.write(line)
                    log.flush()

    def _pump(self, stream: IO[str]) -> None:
        try:
            for line in stream:
                self._write_log(line)
                if self._stream is not None:
                    try:
                        self._stream.write(line)
                        self._stream.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        self._stream = None
                url = parse_bootstrap_url(line)
                if url is not None and not self._url_event.is_set():
                    self._url = url
                    self._url_event.set()
        finally:
            stream.close()

    def _start_server(self) -> subprocess.Popen[str]:
        if self._stop.is_set():
            raise LauncherError("launcher stopped during startup")
        command = build_server_command(self.paths.runtime, port=self.port)
        self._server_executable = command[0] if command else str(self.paths.runtime.bundled_python)
        environment = launcher_environment(self.paths.runtime)
        server_log = self.paths.server_log.open("a", encoding="utf-8")
        with self._state_lock:
            if self._stop.is_set():
                server_log.close()
                raise LauncherError("launcher stopped during startup")
            self._server_log = server_log
        try:
            process = self._popen_factory(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=environment,
                cwd=str(self.paths.runtime.app_root),
                **hidden_process_kwargs(),
            )
        except OSError as error:
            with self._state_lock:
                if self._server_log is server_log:
                    self._server_log = None
                server_log.close()
            hint = macos_quarantine_hint(
                self._server_executable,
                permission_error=isinstance(error, PermissionError),
                detail=str(error),
            )
            raise LauncherError(f"cannot start the server: {error}{hint}") from error
        with self._state_lock:
            self._server = process
            stopped = self._stop.is_set()
        if stopped:
            raise LauncherError("launcher stopped during startup")
        if process.stdout is None:
            raise LauncherError("the server child exposed no stdout")
        pump_thread = threading.Thread(
            target=self._pump, args=(process.stdout,), name="palm-server-log", daemon=True
        )
        self._pump_thread = pump_thread
        pump_thread.start()
        return process

    def _wait_for_url(self) -> str:
        deadline = time.monotonic() + self.startup_timeout
        while True:
            if self._url_event.is_set():
                break
            if self._stop.is_set():
                raise LauncherError("launcher stopped during startup")
            with self._state_lock:
                process = self._server
                pump_thread = self._pump_thread
            if (
                process is not None
                and process.poll() is not None
                and (pump_thread is None or not pump_thread.is_alive())
                and not self._url_event.is_set()
            ):
                hint = macos_quarantine_hint(
                    self._server_executable or self.paths.runtime.bundled_python,
                    returncode=process.returncode,
                )
                raise LauncherError(
                    f"the server exited with code {process.returncode} before startup completed; "
                    f"see {self.paths.server_log}{hint}"
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LauncherError(
                    f"the server did not print a bootstrap URL within {self.startup_timeout:.0f}s; "
                    f"see {self.paths.server_log}"
                )
            self._url_event.wait(min(0.05, remaining))
        if self._url is None:  # pragma: no cover - event implies URL
            raise LauncherError("the server URL was not recorded")
        return self._url

    def _write_running_state(self, url: str) -> RunState:
        parts = urlsplit(url)
        port = parts.port
        if port is None:
            raise LauncherError(f"the server URL has no port: {url}")
        process = self._server
        if process is None:
            raise LauncherError("the server process is not running")
        state = RunState(
            url=url,
            port=port,
            pid=process.pid,
            launcher_pid=os.getpid(),
            started_at=utc_now(),
            mode=self.paths.runtime.mode,
            app_root=str(self.paths.runtime.app_root),
            data_root=str(self.paths.runtime.data_root),
            build_id=runtime_build_id(self.paths.runtime),
        )
        write_run_state(self.paths.state_file, state)
        return state

    def _handle_signal(self, signum: int, _frame: FrameType | None) -> None:
        self._signum = signum
        self._stop.set()
        forward_signal(self._server, signum)

    def _install_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        for signum in (signal.SIGINT, signal.SIGTERM):
            self._previous_handlers[signum] = signal.signal(signum, self._handle_signal)

    def _restore_signal_handlers(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        for signum, handler in self._previous_handlers.items():
            if handler is not None:
                signal.signal(signum, handler)
        self._previous_handlers.clear()

    def _wait_for_exit(self) -> int:
        process = self._server
        if process is None:
            adopted = self._adopted_server_pid
            if adopted is None:
                return 0
            while process_is_alive(adopted):
                if self._stop.wait(0.1):
                    break
            return 0
        while process.poll() is None:
            if self._stop.wait(0.1):
                break
        if self._stop.is_set():
            if process.poll() is None:
                try:
                    process.wait(timeout=SHUTDOWN_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            return 0
        return process.returncode if process.returncode is not None else 0

    def is_alive(self) -> bool:
        """Return whether the managed or adopted server process is still alive."""
        if self._stop.is_set():
            return False
        with self._state_lock:
            process = self._server
            adopted = self._adopted_server_pid
            url = self._url
        if process is not None:
            return process.poll() is None
        if adopted is not None:
            return process_is_alive(adopted)
        if url is not None:
            return health_url(url, timeout=0.5)
        return False

    def _cleanup(self) -> None:
        with self._state_lock:
            process = self._server
            adopted = self._adopted_server_pid
            self._server = None
            self._adopted_server_pid = None
            owned = self._owns_instance
        if process is not None and process.poll() is None:
            forward_signal(process, signal.SIGTERM)
            try:
                process.wait(timeout=SHUTDOWN_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        elif adopted is not None and process_is_alive(adopted):
            _terminate(adopted, "server", timeout=SHUTDOWN_GRACE_SECONDS, sleep=self._sleep)
        with self._state_lock:
            if owned or process is not None or adopted is not None:
                self.paths.state_file.unlink(missing_ok=True)
            if self._server_log is not None:
                with contextlib.suppress(OSError, ValueError):
                    self._server_log.close()
                self._server_log = None
            self._lock.release()
            self._owns_instance = False
        self._restore_signal_handlers()

    def _report_running(self) -> int:
        state = wait_for_run_state(
            self.paths.state_file, timeout=self.state_timeout, sleep=self._sleep
        )
        if state is None:
            print("palm: another instance is starting; retry in a moment", file=sys.stderr)
            return 0
        print(f"palm: already running at {state.url}")
        self._open_browser(state.url)
        return 0

    @property
    def owns_instance(self) -> bool:
        """Whether this object started the instance and owns its shutdown."""
        return self._owns_instance

    def start(self) -> str:
        """Start the server and return its URL without waiting for exit.

        If another launcher already owns the data root, return that instance's
        URL and leave ownership false. The control window and terminal runner
        both use this operation.
        """
        if self._stop.is_set():
            raise LauncherError("launcher stopped before startup")
        try:
            self.paths.ensure()
        except (OSError, RuntimePathError) as error:
            raise LauncherError(f"cannot prepare data root: {error}") from error
        if not self._lock.acquire():
            state = wait_for_run_state(
                self.paths.state_file, timeout=self.state_timeout, sleep=self._sleep
            )
            if state is None:
                raise LauncherError("another instance is starting; retry in a moment")
            self._url = state.url
            return state.url
        with self._state_lock:
            self._owns_instance = True
        try:
            self._install_signal_handlers()
            expected_app_root = str(self.paths.runtime.app_root)
            expected_data_root = str(self.paths.runtime.data_root)
            expected_build_id = runtime_build_id(self.paths.runtime)
            existing = read_run_state(self.paths.state_file)
            if existing is not None:
                existing_health = inspect_run_state(existing)
                if existing_health.server_valid:
                    state_matches = (
                        existing.mode == self.paths.runtime.mode
                        and existing.app_root == expected_app_root
                        and existing.data_root == expected_data_root
                        and (not existing.build_id or existing.build_id == expected_build_id)
                    )
                    payload: dict[str, Any] | None = None
                    if state_matches:
                        for attempt in range(2):
                            payload = health_payload(existing.url, timeout=0.75)
                            if payload is not None:
                                break
                            if attempt == 0:
                                self._sleep(0.2)
                    payload_matches = (
                        payload is not None
                        and ("version" not in payload or payload.get("version") == __version__)
                        and (
                            "app_root" not in payload
                            or payload.get("app_root") == expected_app_root
                        )
                        and (
                            "data_root" not in payload
                            or payload.get("data_root") == expected_data_root
                        )
                        and (
                            "build_id" not in payload
                            or payload.get("build_id") == expected_build_id
                        )
                    )
                    if state_matches and payload_matches:
                        # Adopt a healthy server orphaned by a prior Force Quit / crash
                        # only when app root, version, and build identity all match.
                        with self._state_lock:
                            self._adopted_server_pid = existing.pid
                            self._url = existing.url
                        adopted_state = RunState(
                            url=existing.url,
                            port=existing.port,
                            pid=existing.pid,
                            launcher_pid=os.getpid(),
                            started_at=existing.started_at,
                            mode=self.paths.runtime.mode,
                            app_root=expected_app_root,
                            data_root=expected_data_root,
                            build_id=expected_build_id,
                        )
                        write_run_state(self.paths.state_file, adopted_state)
                        with self.paths.launcher_log.open("a", encoding="utf-8") as log:
                            log.write(
                                f"{utc_now()} adopted live server pid={existing.pid} "
                                f"url={existing.url} build={expected_build_id}\n"
                            )
                            log.flush()
                        print(f"palm: adopted running server at {existing.url}")
                        return existing.url
                    reason = (
                        "app version/location changed"
                        if not state_matches or (payload is not None and not payload_matches)
                        else "server did not pass health check"
                    )
                    with self.paths.launcher_log.open("a", encoding="utf-8") as log:
                        log.write(
                            f"{utc_now()} stopping orphaned server pid={existing.pid} ({reason})\n"
                        )
                        log.flush()
                    _terminate(
                        existing.pid,
                        "server",
                        timeout=SHUTDOWN_GRACE_SECONDS,
                        sleep=self._sleep,
                    )
                self.paths.state_file.unlink(missing_ok=True)
            recovered = cleanup_abandoned_staging(self.paths.runtime)
            if any(recovered.values()):
                with self.paths.launcher_log.open("a", encoding="utf-8") as log:
                    log.write(f"{utc_now()} startup recovery: {recovered}\n")
                    log.flush()
            with self.paths.launcher_log.open("a", encoding="utf-8") as log:
                log.write(
                    f"{utc_now()} starting mode={self.paths.runtime.mode} "
                    f"app={self.paths.runtime.app_root} data={self.paths.runtime.data_root}\n"
                )
                log.flush()
            self._start_server()
            url = self._wait_for_url()
            self._write_running_state(url)
            print(f"palm: running at {url}")
            print(f"palm: logs in {self.paths.logs_root}")
            self._url = url
            return url
        except Exception:
            self._cleanup()
            raise

    def open_browser(self, url: str | None = None) -> bool:
        """Open the studio URL once for the current instance."""
        target = url or self._url
        if target is None or self._browser_opened:
            return False
        self._browser_opened = True
        return self._open_browser(target)

    def stop(self) -> None:
        """Stop this instance and remove its state; safe to call repeatedly."""
        self._stop.set()
        with self._state_lock:
            process = self._server
        forward_signal(process, signal.SIGTERM)
        self._cleanup()

    def run(self) -> int:
        try:
            url = self.start()
        except LauncherError as error:
            print(f"palm: {error}", file=sys.stderr)
            return 1
        except (OSError, RuntimePathError) as error:
            print(f"palm: {error}", file=sys.stderr)
            return 1
        try:
            if not self.owns_instance:
                return self._report_running()
            self._open_browser(url)
            return self._wait_for_exit()
        except LauncherError as error:
            print(f"palm: {error}", file=sys.stderr)
            return 1
        finally:
            if self.owns_instance:
                self._cleanup()


class LauncherController:
    """Start/status/log/stop operations shared by the UI and native wrappers."""

    def __init__(
        self,
        paths: LauncherPaths,
        *,
        port: int = DEFAULT_PORT,
        open_browser: bool = True,
        launcher_factory: Callable[..., Launcher] = Launcher,
        health_check: Callable[[str], bool] | None = None,
        browser_open: Callable[[str], bool] | None = None,
        health_timeout: float = STARTUP_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.paths = paths
        self.port = port
        self._should_open_browser = open_browser
        self._launcher = launcher_factory(paths, port=port, open_browser=False)
        self._health_check = health_check or health_url
        self._browser_open = browser_open or open_url_in_browser
        self._health_timeout = health_timeout
        self._sleep = sleep
        self._url: str | None = None
        self._browser_opened = False
        self._started = False
        self._stop_requested = threading.Event()
        self._lock = threading.RLock()

    @property
    def url(self) -> str | None:
        return self._url

    @property
    def owns_instance(self) -> bool:
        return bool(getattr(self._launcher, "owns_instance", True))

    @property
    def log_path(self) -> Path:
        return self.paths.server_log

    def _wait_health(self) -> bool:
        if self._url is None:
            return False
        deadline = time.monotonic() + self._health_timeout
        while True:
            if self._stop_requested.is_set():
                return False
            if self._health_check(self._url):
                return True
            if time.monotonic() >= deadline:
                return False
            self._sleep(0.1)

    def start(self) -> str:
        if self._started and self._url is not None:
            return self._url
        if self._stop_requested.is_set():
            raise LauncherError("launcher stopped before startup")
        self._url = self._launcher.start()
        if self._stop_requested.is_set():
            if self._launcher.owns_instance:
                self._launcher.stop()
            raise LauncherError("launcher stopped during startup")
        if not self._wait_health():
            if self._launcher.owns_instance:
                self._launcher.stop()
            if self._stop_requested.is_set():
                raise LauncherError("launcher stopped during startup")
            raise LauncherError(
                f"the server did not become healthy within {self._health_timeout:.0f}s; "
                f"see {self.paths.server_log}"
            )
        self._started = True
        if self._should_open_browser and not self._browser_opened:
            try:
                self._browser_open(self._url)
            except OSError as error:
                self._record_browser_error(error)
            self._browser_opened = True
        return self._url

    def status(self) -> str:
        state = read_run_state(self.paths.state_file)
        if state is None:
            return f"not running\nlogs: {self.paths.logs_root}"
        health = inspect_run_state(state)
        status = "running" if health.server_valid or health.launcher_valid else "stale"
        return (
            f"{status}\nURL: {state.url}\ndata: {state.data_root}\n"
            f"server pid: {state.pid}; launcher pid: {state.launcher_pid}"
        )

    def log_tail(self, lines: int = 40) -> str:
        try:
            content = self.paths.server_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return f"no server log yet ({self.paths.server_log})"
        return "\n".join(content.splitlines()[-lines:])

    def open_browser(self) -> bool:
        if self._url is None:
            state = read_run_state(self.paths.state_file)
            self._url = state.url if state else None
        if self._url is None:
            return False
        try:
            return bool(self._browser_open(self._url))
        except OSError as error:
            self._record_browser_error(error)
            return False

    def _record_browser_error(self, error: OSError) -> None:
        try:
            with self.paths.launcher_log.open("a", encoding="utf-8") as handle:
                handle.write(f"{utc_now()} browser launch failed: {error}\n")
        except OSError:
            print(f"palm: browser launch failed: {error}", file=sys.stderr)

    def open_logs(self) -> Path:
        return self.paths.logs_root

    def is_alive(self) -> bool:
        if not self._started:
            return False
        launcher_alive = getattr(self._launcher, "is_alive", None)
        if callable(launcher_alive):
            return bool(launcher_alive())
        return self._url is not None and self._health_check(self._url)

    def stop(self) -> None:
        self._stop_requested.set()
        request_stop = getattr(self._launcher, "request_stop", None)
        if callable(request_stop):
            request_stop()
        with self._lock:
            if self._launcher.owns_instance:
                self._launcher.stop()
            self._started = False


def loopback_urlopen(url: str, *, timeout: float = 1.0) -> Any:
    """Open a local loopback URL directly without consulting OS/env HTTP proxies."""
    return _LOOPBACK_OPENER.open(url, timeout=timeout)


def health_payload(url: str, *, timeout: float = 1.0) -> dict[str, Any] | None:
    """Return the parsed /api/health JSON payload when healthy, else None."""
    try:
        with loopback_urlopen(url.rstrip("/") + "/api/health", timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if isinstance(payload, dict) and payload.get("status") == "ok":
        return payload
    return None


def health_url(url: str, *, timeout: float = 1.0) -> bool:
    """Return whether the local server reports a healthy API."""
    return health_payload(url, timeout=timeout) is not None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="palm",
        description="PALM (Practice Any Local Music) desktop launcher.",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        dest="no_browser",
        help="do not open the studio URL in the browser",
    )
    parser.add_argument(
        "--no-terminal",
        "--detach",
        action="store_true",
        dest="no_terminal",
        help="do not open a terminal emulator when launched without a tty",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="server port; 0 asks the kernel for a free loopback port (default: 0)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="writable data root (default: PALM_DATA_DIR or the per-user data dir)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--window",
        action="store_true",
        help="open the graphical control window (default on a desktop launch)",
    )
    mode.add_argument(
        "--console",
        action="store_true",
        help="run the diagnostic console launcher even when a desktop is available",
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--setup",
        action="store_true",
        help="create the data layout and record setup state, then exit",
    )
    actions.add_argument(
        "--doctor",
        action="store_true",
        help="print the read-only dependency report, then exit",
    )
    actions.add_argument(
        "--status",
        action="store_true",
        help="print the recorded URL, data root and pids, then exit",
    )
    actions.add_argument(
        "--stop",
        action="store_true",
        help="stop the recorded server/launcher and remove the run state",
    )
    return parser


def _show_macos_window_error(log_path: Path) -> None:
    """Show a native macOS modal alert without opening Terminal.app."""
    os.environ["PALM_GUI_ALERT_SHOWN"] = "1"
    if os.environ.get("PALM_NO_GUI_ALERT"):
        return
    osascript = shutil.which("osascript")
    if osascript is None:
        return
    safe_path = str(log_path).replace("\\", "\\\\").replace('"', '\\"')
    script = (
        'display alert "PALM could not open its control window" '
        f'message "See {safe_path} for details." as critical'
    )
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run([osascript, "-e", script], check=False, timeout=30)


def main(argv: Sequence[str] | None = None) -> int:
    # Clear embedded-launcher bootstrap hint so child virtualenvs never inherit it.
    os.environ.pop("PYTHONEXECUTABLE", None)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(raw_argv)
    if not 0 <= args.port <= 65_535:
        print(f"palm: invalid port {args.port}", file=sys.stderr)
        return 2
    try:
        runtime = runtime_paths(data_root=args.data_dir)
    except RuntimePathError as error:
        print(f"palm: {error}", file=sys.stderr)
        return 2
    if args.doctor:
        return run_doctor(runtime)
    if args.setup:
        return run_setup(runtime)
    paths = LauncherPaths.from_runtime(runtime)
    if args.status:
        return run_status(paths)
    if args.stop:
        return run_stop(paths)
    graphical = bool(
        os.environ.get("DISPLAY")
        or os.environ.get("WAYLAND_DISPLAY")
        or sys.platform in {"darwin", "win32"}
    )
    env_browser = os.environ.get("PALM_OPEN_BROWSER", "").strip().lower()
    open_browser = not args.no_browser and env_browser not in {"0", "false", "no", "off"}
    want_window = args.window or (not args.console and not sys.stdin.isatty() and graphical)
    if want_window:
        from basseparate.control import run_control

        result = run_control(paths, port=args.port, open_browser=open_browser)
        if result is not None:
            return result
        if args.window:
            paths.ensure()
            with (
                contextlib.suppress(OSError),
                paths.launcher_log.open("a", encoding="utf-8") as handle,
            ):
                handle.write(f"{utc_now()} control window unavailable under --window\n")
            print(
                f"palm: could not open the control window; see {paths.launcher_log} for details.",
                file=sys.stderr,
            )
            if sys.platform == "darwin":
                _show_macos_window_error(paths.launcher_log)
            return 1
        # Tk/display unavailable on implicit launch: fall through to terminal/headless fallback.
    if (
        not args.console
        and not args.no_terminal
        and not terminal_active()
        and not sys.stdin.isatty()
    ):
        if graphical:
            if open_terminal(raw_argv):
                return 0
            print(
                "palm: no terminal emulator found; running in the background. "
                f"Logs: {paths.server_log}. Use --no-terminal to skip this check.",
                file=sys.stderr,
            )
        else:
            print(
                "palm: no interactive terminal or graphical session; running in "
                f"the background. Logs: {paths.server_log}.",
                file=sys.stderr,
            )
    launcher = Launcher(
        paths,
        port=args.port,
        open_browser=open_browser,
        stream=sys.stdout if sys.stdout.isatty() else None,
    )
    return launcher.run()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
