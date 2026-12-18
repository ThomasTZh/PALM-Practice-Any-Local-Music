"""PALM launcher: roots, single instance, URL, signals and CLI options."""

from __future__ import annotations

import io
import json
import signal
from pathlib import Path
from typing import Any

import pytest

from basseparate import launcher
from basseparate.config import RuntimePaths, runtime_paths
from basseparate.doctor import DoctorCheck, DoctorReport
from basseparate.launcher import (
    InstanceLock,
    Launcher,
    LauncherPaths,
    RunState,
    build_parser,
    build_server_command,
    launcher_environment,
    main,
    open_terminal,
    parse_bootstrap_url,
    read_run_state,
    run_doctor,
    run_setup,
    run_status,
    run_stop,
    terminal_active,
    terminal_command,
    wait_for_run_state,
    write_run_state,
)


@pytest.fixture(autouse=True)
def clear_palm_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "PALM_MODE",
        "PALM_APP_ROOT",
        "PALM_DATA_DIR",
        "BASSEPARATE_DATA_DIR",
        "PYTHONPATH",
        "PYTHONDONTWRITEBYTECODE",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def runtime(tmp_path: Path) -> RuntimePaths:
    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    data.mkdir()
    return runtime_paths(mode="packaged", app_root=app, data_root=data)


def make_state(url: str = "http://127.0.0.1:4123/") -> RunState:
    return RunState(
        url=url,
        port=4123,
        pid=111,
        launcher_pid=222,
        started_at="2026-01-01T00:00:00+00:00",
        mode="packaged",
        app_root="/app",
        data_root="/data",
    )


def test_paths_and_environment_stay_under_data_root(
    runtime: RuntimePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    (runtime.app_root / "src").mkdir()
    paths = LauncherPaths.from_runtime(runtime)
    assert paths.run_dir == runtime.data_root / "run"
    assert paths.logs_root == runtime.data_root / "logs"
    assert paths.state_file == paths.run_dir / "server.json"
    paths.ensure()
    assert paths.run_dir.is_dir()
    assert paths.logs_root.is_dir()
    assert not (runtime.app_root / "logs").exists()

    env = launcher_environment(runtime, base={"PATH": "/bin"})
    assert env["PALM_MODE"] == "packaged"
    assert env["PALM_APP_ROOT"] == str(runtime.app_root)
    assert env["PALM_DATA_DIR"] == str(runtime.data_root)
    assert env["BASSEPARATE_DATA_DIR"] == str(runtime.data_root)
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["PYTHONPATH"].split(":")[0] == str(runtime.app_root / "src")

    command = build_server_command(runtime, port=0, python=Path("/app/bin/python"))
    assert command[:4] == ["/app/bin/python", "-m", "basseparate.cli", "serve"]
    assert "--no-browser" in command
    assert command[command.index("--data-root") + 1] == str(runtime.data_root)
    assert command[command.index("--web-dir") + 1] == str(runtime.web_dir)


def test_source_mode_resolves_app_root() -> None:
    source = runtime_paths()
    assert source.mode == "source"
    assert launcher_environment(source, base={})["PALM_MODE"] == "source"
    paths = LauncherPaths.from_runtime(source)
    assert paths.run_dir.is_relative_to(source.data_root)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("bootstrap: http://127.0.0.1:4123/\n", "http://127.0.0.1:4123/"),
        ("bootstrap: http://localhost:9\n", "http://localhost:9/"),
        ("bootstrap: http://[::1]:8000/\n", "http://[::1]:8000/"),
        ("basseparate studio: http://127.0.0.1:1/", None),
        ("bootstrap: https://127.0.0.1:1/", None),
        ("bootstrap: http://example.com:1/", None),
        ("bootstrap: http://127.0.0.1/", None),
        ("bootstrap:", None),
    ],
)
def test_parse_bootstrap_url(line: str, expected: str | None) -> None:
    assert parse_bootstrap_url(line) == expected


def test_run_state_round_trip_and_corruption(tmp_path: Path) -> None:
    path = tmp_path / "run" / "server.json"
    state = make_state()
    write_run_state(path, state)
    assert read_run_state(path) == state
    payload = json.loads(path.read_text())
    assert payload["url"] == state.url
    assert payload["version"] == 1
    path.write_text("not json")
    assert read_run_state(path) is None
    assert wait_for_run_state(path, timeout=0, sleep=lambda _: None) is None


def test_instance_lock_is_exclusive(runtime: RuntimePaths) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    first = InstanceLock(paths)
    second = InstanceLock(paths)
    assert first.acquire() is True
    assert second.acquire() is False
    first.release()
    assert second.acquire() is True
    second.release()


def test_second_launch_reports_running_url(
    runtime: RuntimePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    holder = InstanceLock(paths)
    assert holder.acquire()
    state = make_state()
    write_run_state(paths.state_file, state)
    opened: list[str] = []
    second = Launcher(
        paths,
        open_browser=True,
        browser_open=lambda url: opened.append(url) or True,
        state_timeout=0.1,
        sleep=lambda _: None,
    )
    try:
        assert second.run() == 0
    finally:
        holder.release()
    assert opened == [state.url]
    assert state.url in capsys.readouterr().out


def test_launcher_starts_existing_cli_and_records_url(
    runtime: RuntimePaths, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    captured: dict[str, Any] = {}

    class FakeStream:
        def __init__(self) -> None:
            self._lines = iter(
                [
                    "basseparate studio: http://127.0.0.1:4321/\n",
                    "bootstrap: http://127.0.0.1:4321/\n",
                ]
            )

        def __iter__(self) -> FakeStream:
            return self

        def __next__(self) -> str:
            return next(self._lines)

        def close(self) -> None:
            captured["closed"] = True

    class FakeProcess:
        pid = 4242

        def __init__(self) -> None:
            self.stdout = FakeStream()
            self.returncode = 0
            self.signals: list[int] = []

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode

        def send_signal(self, signum: int) -> None:
            self.signals.append(signum)

        def kill(self) -> None:
            self.returncode = -9

    process = FakeProcess()

    def factory(command: list[str], **kwargs: Any) -> FakeProcess:
        captured["command"] = command
        captured["env"] = kwargs["env"]
        captured["cwd"] = kwargs["cwd"]
        return process

    opened: list[str] = []
    launcher_instance = Launcher(
        paths,
        port=0,
        browser_open=lambda url: opened.append(url) or True,
        popen_factory=factory,
        startup_timeout=2,
        state_timeout=0.1,
    )
    assert launcher_instance.run() == 0
    assert captured["command"][1:4] == ["-m", "basseparate.cli", "serve"]
    assert "--data-root" in captured["command"]
    assert captured["env"]["PALM_DATA_DIR"] == str(runtime.data_root)
    assert opened == ["http://127.0.0.1:4321/"]
    assert not paths.state_file.exists()  # cleaned up after the child exits
    assert "bootstrap: http://127.0.0.1:4321/" in (paths.server_log.read_text())
    out = capsys.readouterr().out
    assert "http://127.0.0.1:4321/" in out


def test_pump_streams_live_lines_and_keeps_server_log(runtime: RuntimePaths) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    output = io.StringIO()
    instance = Launcher(paths, open_browser=False, stream=output)
    instance._server_log = paths.server_log.open("a", encoding="utf-8")
    try:
        instance._pump(
            io.StringIO(
                "basseparate studio: http://127.0.0.1:4321/\nbootstrap: http://127.0.0.1:4321/\n"
            )
        )
    finally:
        if instance._server_log is not None:
            instance._server_log.close()
    assert "bootstrap: http://127.0.0.1:4321/" in output.getvalue()
    assert "bootstrap: http://127.0.0.1:4321/" in paths.server_log.read_text()
    assert instance._url == "http://127.0.0.1:4321/"


def test_terminal_command_selects_the_first_available_emulator() -> None:
    seen: list[str] = []

    def which(name: str) -> str | None:
        seen.append(name)
        return "/usr/bin/xterm" if name == "xterm" else None

    command = terminal_command(
        ["python", "-m", "basseparate.launcher"], which=which, platform="linux"
    )
    assert command == ["/usr/bin/xterm", "-e", "python", "-m", "basseparate.launcher"]
    assert seen == ["x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal", "xterm"]


def test_macos_terminal_command_quotes_paths_and_passes_environment() -> None:
    command = terminal_command(
        [
            "/path with spaces/PALM/python/bin/python3.11",
            "-m",
            "basseparate.launcher",
            "--no-terminal",
        ],
        which=lambda name: "/usr/bin/osascript" if name == "osascript" else None,
        platform="darwin",
        environment={
            "PALM_MODE": "packaged",
            "PALM_DATA_DIR": "/tmp/PALM data/ü",
            "PYTHONPATH": "/tmp/PALM data/ü/src",
        },
    )
    assert command is not None
    assert command[:2] == ["/usr/bin/osascript", "-e"]
    script = command[2]
    assert 'tell application "Terminal" to do script' in script
    assert "PALM data/ü" in script
    assert "PALM_DATA_DIR=" in script
    assert "--no-terminal" in script
    assert terminal_command(["python"], platform="win32") is None


def test_macos_open_terminal_keeps_args_and_recursion_guard() -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def popen(command: list[str], **kwargs: Any) -> object:
        calls.append((command, kwargs))
        return object()

    def which(name: str) -> str | None:
        return "/usr/bin/osascript" if name == "osascript" else None

    assert open_terminal(
        ["--data-dir", "/tmp/PALM Å root"],
        which=which,
        popen=popen,
        environment={"PALM_MODE": "packaged", "PALM_DATA_DIR": "/tmp/PALM Å root"},
        platform="darwin",
    )
    command, kwargs = calls[0]
    assert command[:2] == ["/usr/bin/osascript", "-e"]
    assert "/tmp/PALM Å root" in command[2]
    assert kwargs["env"][launcher.TERMINAL_MARKER] == "1"
    assert kwargs["start_new_session"] is True
    assert not open_terminal(
        [], which=which, popen=popen, environment={launcher.TERMINAL_MARKER: "1"}
    )


def test_windows_cmd_sets_embedded_runtime_and_utf8() -> None:
    command = (Path(__file__).resolve().parents[3] / "palm.cmd").read_bytes().decode()
    assert "%~dp0python\\python.exe" in command
    assert "%~dp0python\\Scripts\\python.exe" in command
    assert "PALM_MODE=packaged" in command
    assert "PALM_APP_ROOT=%~dp0" in command
    assert "PALM_DATA_DIR=%LOCALAPPDATA%\\palm" in command
    assert "PYTHONPATH=%~dp0src" in command
    assert "PYTHONUTF8=1" in command
    assert "PYTHONIOENCODING=utf-8" in command
    assert "%*" in command
    assert "py " not in command.lower()
    assert "start " not in command.lower()


def test_macos_app_wrapper_and_info_plist() -> None:
    root = Path(__file__).resolve().parents[3] / "packaging/macos/PALM.app/Contents"
    wrapper = root / "MacOS/palm"
    assert wrapper.is_file() and wrapper.stat().st_mode & 0o111
    text = wrapper.read_text()
    assert "Contents/Resources/app" in text
    assert "PALM_MODE=packaged" in text
    assert 'exec "$APP_ROOT/bin/palm" "$@"' in text
    plist = (root / "Info.plist").read_text()
    assert "<key>CFBundleExecutable</key><string>palm</string>" in plist
    assert "<key>CFBundleIdentifier</key>" in plist


def test_open_terminal_attaches_a_guarded_child_and_falls_back() -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def popen(command: list[str], **kwargs: Any) -> object:
        calls.append((command, kwargs))
        return object()

    def which(name: str) -> str | None:
        return "/usr/bin/x-terminal-emulator" if name == "x-terminal-emulator" else None

    assert open_terminal(
        ["--no-browser", "--data-dir", "/tmp/palm-data"],
        which=which,
        popen=popen,
        environment={"DISPLAY": ":0"},
        platform="linux",
    )
    command, kwargs = calls[0]
    assert command[:2] == ["/usr/bin/x-terminal-emulator", "-e"]
    assert "--no-terminal" in command
    assert command[-3:] == ["--no-browser", "--data-dir", "/tmp/palm-data"]
    assert kwargs["env"][launcher.TERMINAL_MARKER] == "1"
    assert kwargs["start_new_session"] is True

    before = len(calls)
    assert not open_terminal(
        [],
        which=which,
        popen=popen,
        environment={launcher.TERMINAL_MARKER: "1"},
        platform="linux",
    )
    assert len(calls) == before
    assert not open_terminal([], which=lambda _name: None, popen=popen, platform="linux")
    assert terminal_active({launcher.TERMINAL_MARKER: "1"}) is True
    assert terminal_active({}) is False


def test_forward_signal_reaches_child() -> None:
    class FakeProcess:
        def __init__(self) -> None:
            self.signals: list[int] = []

        def poll(self) -> int | None:
            return None

        def send_signal(self, signum: int) -> None:
            self.signals.append(signum)

    process = FakeProcess()
    launcher.forward_signal(process, signal.SIGTERM)  # type: ignore[arg-type]
    assert process.signals == [signal.SIGTERM]


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_signal_handler_stops_and_cleans_up(tmp_path: Path, signum: int) -> None:
    runtime = runtime_paths(mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data")
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()

    class FakeProcess:
        pid = 7

        def __init__(self) -> None:
            self.signals: list[int] = []
            self.returncode: int | None = None

        def poll(self) -> int | None:
            return self.returncode

        def send_signal(self, signum: int) -> None:
            self.signals.append(signum)
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            self.returncode = 0
            return 0

        def kill(self) -> None:
            self.returncode = -9

    process = FakeProcess()
    launcher_instance = Launcher(paths, open_browser=False)
    assert launcher_instance._lock.acquire()
    write_run_state(paths.state_file, make_state())
    launcher_instance._server = process  # type: ignore[assignment]
    launcher_instance._handle_signal(signum, None)
    assert launcher_instance._stop.is_set()
    assert process.signals == [signum]
    launcher_instance._cleanup()
    assert not paths.state_file.exists()
    assert not launcher_instance._lock.held


def test_setup_and_doctor_do_not_write_app_root(
    runtime: RuntimePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = sorted(str(path) for path in runtime.app_root.rglob("*"))
    assert run_setup(runtime) in {0, 1}
    assert runtime.setup_state.is_file()
    assert (runtime.data_root / "run").is_dir()
    assert sorted(str(path) for path in runtime.app_root.rglob("*")) == before

    report = DoctorReport(
        (
            DoctorCheck(
                id="python",
                label="Python",
                status="ok",
                detail="3.11",
                required=True,
            ),
        )
    )
    monkeypatch.setattr(launcher, "diagnose", lambda _layout: report)
    stream = io.StringIO()
    assert run_doctor(runtime, stream=stream) == 0
    assert "doctor: ok" in stream.getvalue()
    assert sorted(str(path) for path in runtime.app_root.rglob("*")) == before


def _write_health_state(paths: LauncherPaths, data_root: Path) -> RunState:
    state = make_state()
    state = RunState(
        url=state.url,
        port=state.port,
        pid=111,
        launcher_pid=222,
        started_at=state.started_at,
        mode="packaged",
        app_root=str(data_root.parent / "app"),
        data_root=str(data_root),
    )
    write_run_state(paths.state_file, state)
    return state


def test_status_reports_url_roots_and_pids_without_starting(
    runtime: RuntimePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    _write_health_state(paths, runtime.data_root)
    monkeypatch.setattr(launcher, "process_is_alive", lambda pid: pid in {111, 222})
    monkeypatch.setattr(
        launcher,
        "process_command",
        lambda pid: (
            "python -m basseparate.cli serve --data-root /data"
            if pid == 111
            else "python -m basseparate.launcher"
        ),
    )
    output = io.StringIO()
    assert run_status(paths, stream=output) == 0
    text = output.getvalue()
    assert "palm: URL http://127.0.0.1:4123/" in text
    assert f"palm: data root {runtime.data_root}" in text
    assert "palm: server pid 111, launcher pid 222" in text


def test_status_reports_stale_state(runtime: RuntimePaths, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    _write_health_state(paths, runtime.data_root)
    monkeypatch.setattr(launcher, "process_is_alive", lambda _pid: False)
    output = io.StringIO()
    assert run_status(paths, stream=output) == 1
    assert "stale run state" in output.getvalue()
    assert paths.state_file.exists()


def test_stop_validates_and_terminates_launcher_and_server(
    runtime: RuntimePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    _write_health_state(paths, runtime.data_root)
    alive = {111, 222}
    signals: list[tuple[int, int]] = []

    def kill(pid: int, signum: int) -> bool:
        signals.append((pid, signum))
        alive.discard(pid)
        return True

    monkeypatch.setattr(launcher, "process_is_alive", lambda pid: pid in alive)
    monkeypatch.setattr(
        launcher,
        "process_command",
        lambda pid: (
            "python -m basseparate.cli serve --data-root /data"
            if pid == 111
            else "python -m basseparate.launcher"
        ),
    )
    monkeypatch.setattr(launcher, "signal_process", kill)
    monkeypatch.setattr(launcher.time, "sleep", lambda _seconds: None)
    output = io.StringIO()
    assert run_stop(paths, stream=output, timeout=1) == 0
    assert signals == [(222, signal.SIGTERM), (111, signal.SIGTERM)]
    assert "stopped launcher pid 222" in output.getvalue()
    assert "server pid 111" in output.getvalue()
    assert not paths.state_file.exists()


def test_stop_cleans_stale_state_and_refuses_unrelated_pids(
    runtime: RuntimePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    _write_health_state(paths, runtime.data_root)
    monkeypatch.setattr(launcher, "process_is_alive", lambda _pid: False)
    monkeypatch.setattr(launcher, "signal_process", lambda _pid, _signum: False)
    output = io.StringIO()
    assert run_stop(paths, stream=output, sleep=lambda _seconds: None) == 0
    assert "stale launcher, server process record removed" in output.getvalue()
    assert not paths.state_file.exists()

    _write_health_state(paths, runtime.data_root)
    monkeypatch.setattr(launcher, "process_is_alive", lambda _pid: True)
    monkeypatch.setattr(launcher, "process_command", lambda _pid: "some other program")
    output = io.StringIO()
    assert run_stop(paths, stream=output, sleep=lambda _seconds: None) == 0
    assert "command does not match PALM" in output.getvalue()
    assert not paths.state_file.exists()


def test_stop_refuses_another_data_root(
    runtime: RuntimePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    state = _write_health_state(paths, runtime.data_root)
    state = RunState(
        url=state.url,
        port=state.port,
        pid=state.pid,
        launcher_pid=state.launcher_pid,
        started_at=state.started_at,
        mode=state.mode,
        app_root=state.app_root,
        data_root="/some/other/root",
    )
    write_run_state(paths.state_file, state)
    monkeypatch.setattr(launcher, "process_is_alive", lambda _pid: True)
    monkeypatch.setattr(launcher, "process_command", lambda _pid: "basseparate.launcher")
    assert run_stop(paths, stream=io.StringIO(), sleep=lambda _seconds: None) == 2
    assert paths.state_file.exists()


def test_parser_defaults_and_flags() -> None:
    args = build_parser().parse_args([])
    assert args.port == 0
    assert args.no_browser is False
    assert args.no_terminal is False
    assert args.stop is False
    assert args.status is False
    assert args.setup is False
    assert args.doctor is False
    assert args.data_dir is None
    args = build_parser().parse_args(
        ["--no-browser", "--port", "8123", "--data-dir", "data", "--setup"]
    )
    assert args.port == 8123
    assert args.no_browser is True
    assert args.data_dir == Path("data")
    assert args.setup is True
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--setup", "--doctor"])
    assert build_parser().parse_args(["--detach"]).no_terminal is True
    assert build_parser().parse_args(["--no-terminal"]).no_terminal is True
    assert main(["--port", "70000"]) == 2
    assert build_parser().parse_args(["--stop"]).stop is True
    assert build_parser().parse_args(["--status"]).status is True


def test_desktop_entry_uses_control_window_without_terminal() -> None:
    entry = (Path(__file__).resolve().parents[3] / "packaging/launcher/palm.desktop").read_text()
    assert "Terminal=false" in entry
    assert "Exec=palm --window" in entry
    readme = (Path(__file__).resolve().parents[3] / "packaging/launcher/README.md").read_text()
    assert "ln -sf" in readme
    assert ".local/share/applications" in readme


def test_closed_socket_errors_are_handled_without_masking_other_errors() -> None:
    from basseparate import cli

    class ClosedSocket:
        def close(self) -> None:
            raise OSError(10038, "operation on something that is not a socket")

    cli._safe_close(ClosedSocket(), "shutdown")  # type: ignore[arg-type]

    class BrokenSocket:
        def close(self) -> None:
            raise OSError(5, "input/output error")

    with pytest.raises(OSError, match="input/output"):
        cli._safe_close(BrokenSocket(), "shutdown")  # type: ignore[arg-type]


def test_browser_launch_oserror_is_logged_without_traceback(
    runtime: RuntimePaths, tmp_path: Path
) -> None:
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    log = paths.logs_root / "launcher.log"
    instance = Launcher(
        paths,
        open_browser=True,
        browser_open=lambda _url: (_ for _ in ()).throw(OSError(10038, "closed")),
    )
    instance._server_log = log.open("a", encoding="utf-8")
    try:
        assert instance._open_browser("http://127.0.0.1:1/") is False
    finally:
        instance._server_log.close()
    assert "browser launch failed" in log.read_text()


def test_uvicorn_owned_socket_is_not_closed_again() -> None:
    from basseparate import cli

    class Socket:
        closed = False

        def close(self) -> None:
            self.closed = True

    owned = Socket()
    cli._close_if_owned(owned, True, "server shutdown")  # type: ignore[arg-type]
    assert owned.closed is False

    unowned = Socket()
    cli._close_if_owned(unowned, False, "server shutdown")  # type: ignore[arg-type]
    assert unowned.closed is True


def test_explicit_window_failure_never_opens_terminal_and_notifies_on_macos(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from basseparate import control

    opened_terminal: list[object] = []
    alerts: list[Path] = []

    monkeypatch.setattr(control, "run_control", lambda _paths, **_kw: None)
    monkeypatch.setattr(
        launcher, "open_terminal", lambda argv: opened_terminal.append(argv) or True
    )
    monkeypatch.setattr(launcher, "_show_macos_window_error", lambda log: alerts.append(log))
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    monkeypatch.setattr(launcher.sys, "stdin", io.StringIO())

    code = main(["--window", "--data-dir", str(tmp_path)])
    assert code == 1
    assert opened_terminal == []
    assert alerts == [tmp_path / "logs" / "launcher.log"]
    assert (
        "control window unavailable under --window"
        in (tmp_path / "logs" / "launcher.log").read_text()
    )
    assert "could not open the control window" in capsys.readouterr().err


def test_open_url_in_browser_uses_usr_bin_open_on_macos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> Any:
        seen.append(cmd)
        return launcher.subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    monkeypatch.setattr(
        launcher.shutil, "which", lambda name: "/usr/bin/open" if name == "open" else None
    )
    monkeypatch.setattr(launcher.subprocess, "run", fake_run)
    assert launcher.open_url_in_browser("http://127.0.0.1:4321/") is True
    assert seen == [["/usr/bin/open", "http://127.0.0.1:4321/"]]


def test_show_macos_window_error_suppresses_timeout_expired(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("PALM_NO_GUI_ALERT", raising=False)
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "/usr/bin/osascript")

    def slow_run(*_args: object, **_kwargs: object) -> Any:
        raise launcher.subprocess.TimeoutExpired(["osascript"], 30)

    monkeypatch.setattr(launcher.subprocess, "run", slow_run)
    launcher._show_macos_window_error(tmp_path / "launcher.log")


def test_launcher_environment_strips_tcl_and_tk_library(runtime: RuntimePaths) -> None:
    env = launcher.launcher_environment(
        runtime,
        base={
            "TCL_LIBRARY": "/opt/tcl",
            "TK_LIBRARY": "/opt/tk",
            "PYTHONEXECUTABLE": "/tmp/python",
            "PYTHONUSERBASE": "/tmp/userbase",
        },
    )
    assert "TCL_LIBRARY" not in env
    assert "TK_LIBRARY" not in env
    assert "PYTHONEXECUTABLE" not in env
    assert "PYTHONUSERBASE" not in env
    assert env["PYTHONNOUSERSITE"] == "1"


def test_health_url_bypasses_system_http_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression for P3-3: loopback health checks must ignore HTTP_PROXY."""
    import http.server
    import threading

    class HealthHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HealthHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Point HTTP_PROXY at a dead loopback port; urllib default opener would fail.
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        assert launcher.health_url(f"http://127.0.0.1:{port}/", timeout=2.0) is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_launcher_adopts_orphaned_live_server_and_stops_it_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for P2-5 & F2: adopts an orphaned server only when build identity matches."""
    from basseparate import __version__
    from basseparate.config import runtime_build_id

    runtime = runtime_paths(mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data")
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    build_id = runtime_build_id(runtime)
    orphan = RunState(
        url="http://127.0.0.1:49123/",
        port=49123,
        pid=54321,
        launcher_pid=99999,
        started_at="2026-01-01T00:00:00Z",
        mode="packaged",
        app_root=str(runtime.app_root),
        data_root=str(runtime.data_root),
        build_id=build_id,
    )
    write_run_state(paths.state_file, orphan)

    alive_pids = {54321}
    terminated: list[int] = []
    spawned: list[object] = []

    monkeypatch.setattr(launcher, "process_is_alive", lambda pid: pid in alive_pids)
    monkeypatch.setattr(
        launcher,
        "process_command",
        lambda pid: "python -m basseparate.cli serve" if pid == 54321 else None,
    )
    monkeypatch.setattr(
        launcher,
        "health_payload",
        lambda url, timeout=1.0: (
            {
                "status": "ok",
                "version": __version__,
                "app_root": str(runtime.app_root),
                "data_root": str(runtime.data_root),
                "build_id": build_id,
            }
            if url == orphan.url
            else None
        ),
    )
    monkeypatch.setattr(
        launcher,
        "signal_process",
        lambda pid, _sig: terminated.append(pid) or alive_pids.discard(pid) or True,
    )
    monkeypatch.setattr(
        launcher.subprocess,
        "Popen",
        lambda *args, **kwargs: spawned.append((args, kwargs)),
    )

    instance = Launcher(paths, open_browser=False)
    url = instance.start()
    assert url == orphan.url
    assert spawned == []
    assert instance.is_alive() is True
    rewritten = read_run_state(paths.state_file)
    assert rewritten is not None
    assert rewritten.pid == 54321
    assert rewritten.launcher_pid == launcher.os.getpid()
    assert rewritten.build_id == build_id

    instance.stop()
    assert terminated == [54321]
    assert instance.is_alive() is False
    assert not paths.state_file.exists()


@pytest.mark.parametrize("case", ["different_app_root", "same_path_new_build_id", "unhealthy"])
def test_launcher_replaces_mismatched_or_unhealthy_orphan_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Regressions for F2 and F4: stale or unhealthy orphans are terminated, not adopted."""
    from basseparate import __version__
    from basseparate.config import runtime_build_id

    app_dir = tmp_path / "app"
    (app_dir / "web" / "dist").mkdir(parents=True)
    (app_dir / "web" / "dist" / "index.html").write_text("<html>new</html>", encoding="utf-8")
    runtime = runtime_paths(mode="packaged", app_root=app_dir, data_root=tmp_path / "data")
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()

    orphan_app_root = (
        str(tmp_path / "old-app") if case == "different_app_root" else str(runtime.app_root)
    )
    orphan_build = (
        "oldbuild00000000" if case == "same_path_new_build_id" else runtime_build_id(runtime)
    )
    orphan = RunState(
        url="http://127.0.0.1:49124/",
        port=49124,
        pid=65432,
        launcher_pid=99999,
        started_at="2026-01-01T00:00:00Z",
        mode="packaged",
        app_root=orphan_app_root,
        data_root=str(runtime.data_root),
        build_id=orphan_build,
    )
    write_run_state(paths.state_file, orphan)

    alive_pids = {65432}
    terminated: list[int] = []
    started_fresh: list[bool] = []

    monkeypatch.setattr(launcher, "process_is_alive", lambda pid: pid in alive_pids)
    monkeypatch.setattr(
        launcher,
        "process_command",
        lambda pid: "python -m basseparate.cli serve" if pid == 65432 else None,
    )
    monkeypatch.setattr(
        launcher,
        "health_payload",
        lambda _url, timeout=1.0: (
            None
            if case == "unhealthy"
            else {
                "status": "ok",
                "version": __version__,
                "app_root": orphan_app_root,
                "data_root": str(runtime.data_root),
                "build_id": orphan_build,
            }
        ),
    )
    monkeypatch.setattr(
        launcher,
        "signal_process",
        lambda pid, _sig: terminated.append(pid) or alive_pids.discard(pid) or True,
    )

    class FakeServer:
        pid = 77777

        def poll(self) -> int | None:
            return None

    instance = Launcher(paths, open_browser=False, sleep=lambda _s: None)

    def fake_start_server() -> None:
        started_fresh.append(True)
        instance._server = FakeServer()  # type: ignore[assignment]
        instance._url = "http://127.0.0.1:50001/"
        instance._url_event.set()

    monkeypatch.setattr(instance, "_start_server", fake_start_server)
    url = instance.start()
    assert terminated == [65432]
    assert started_fresh == [True]
    assert url == "http://127.0.0.1:50001/"
    instance._lock.release()


def test_cli_serve_rejects_second_server_on_same_data_root(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression for F4: server-side run/server.lock blocks dual servers on one data root."""
    from basseparate import cli
    from basseparate.platform_support import FileLock

    data_root = tmp_path / "data"
    lock_path = data_root / "run" / "server.lock"
    with FileLock(lock_path, blocking=False):
        args = cli.build_parser().parse_args(
            ["serve", "--no-browser", "--port", "0", "--data-root", str(data_root)]
        )
        code = cli.serve(args)
    assert code == 1
    assert "another server already owns data root" in capsys.readouterr().err


def test_non_owning_controller_timeout_does_not_stop_existing_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for P2-5: duplicate launcher failing health probe must not kill primary."""
    runtime = runtime_paths(mode="packaged", app_root=tmp_path / "app", data_root=tmp_path / "data")
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()

    stopped: list[bool] = []
    controller = launcher.LauncherController(
        paths,
        open_browser=False,
        health_check=lambda _url: False,
        health_timeout=0.0,
    )
    monkeypatch.setattr(controller._launcher, "start", lambda: "http://127.0.0.1:41111/")
    monkeypatch.setattr(controller._launcher, "stop", lambda: stopped.append(True))
    controller._launcher._owns_instance = False

    with pytest.raises(launcher.LauncherError, match="did not become healthy"):
        controller.start()
    assert stopped == []


def test_env_palm_open_browser_zero_disables_browser_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for P3-2: PALM_OPEN_BROWSER=0 suppresses browser launch for Finder smokes."""
    from basseparate import control

    seen: list[bool] = []
    monkeypatch.setenv("PALM_OPEN_BROWSER", "0")
    monkeypatch.setattr(
        control,
        "run_control",
        lambda _paths, *, open_browser=True, **_kw: seen.append(open_browser) or 0,
    )
    code = main(["--window", "--data-dir", str(tmp_path)])
    assert code == 0
    assert seen == [False]


def test_launcher_includes_macos_quarantine_hint_on_server_block_or_sigkill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F3: Gatekeeper blocking child python3.11 surfaces xattr hint."""
    from basseparate import platform_support

    monkeypatch.setattr(platform_support, "MACOS", True)
    app_root = tmp_path / "PALM.app" / "Contents" / "Resources" / "app"
    app_root.mkdir(parents=True)
    runtime = runtime_paths(mode="packaged", app_root=app_root, data_root=tmp_path / "data")
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()

    # Case 1: Popen raises PermissionError.
    def deny_popen(*_args: object, **_kwargs: object) -> object:
        raise PermissionError("Operation not permitted")

    blocked = launcher.Launcher(paths, open_browser=False, popen_factory=deny_popen)
    with pytest.raises(launcher.LauncherError, match="xattr -dr com.apple.quarantine"):
        blocked._start_server()

    # Case 2: spawned server dies with SIGKILL (-9) before printing bootstrap URL.
    class KilledServer:
        returncode = -9

        def poll(self) -> int:
            return -9

    killed = launcher.Launcher(paths, open_browser=False, startup_timeout=1.0)
    killed._server = KilledServer()  # type: ignore[assignment]
    killed._server_executable = str(app_root / "python" / "bin" / "python3.11")
    with pytest.raises(launcher.LauncherError, match="xattr -dr com.apple.quarantine"):
        killed._wait_for_url()
