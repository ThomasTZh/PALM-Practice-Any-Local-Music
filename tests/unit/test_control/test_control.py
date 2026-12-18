"""Control-window controller and fallback behavior."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any

import pytest

from basseparate import control
from basseparate.config import runtime_paths
from basseparate.launcher import LauncherController, LauncherError, LauncherPaths


@pytest.fixture
def paths(tmp_path: Path) -> LauncherPaths:
    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    data.mkdir()
    runtime = runtime_paths(mode="packaged", app_root=app, data_root=data)
    paths = LauncherPaths.from_runtime(runtime)
    paths.ensure()
    return paths


class FakeLauncher:
    def __init__(self, paths: LauncherPaths, **_: Any) -> None:
        self.paths = paths
        self.owns_instance = True
        self.stopped = 0
        self.started = 0

    def start(self) -> str:
        self.started += 1
        return "http://127.0.0.1:4321/"

    def stop(self) -> None:
        self.stopped += 1


def test_controller_starts_waits_health_opens_once_and_stops(paths: LauncherPaths) -> None:
    fake = FakeLauncher(paths)
    opened: list[str] = []
    checks: list[str] = []
    controller = LauncherController(
        paths,
        launcher_factory=lambda p, **kw: fake,
        health_check=lambda url: checks.append(url) or True,
        browser_open=lambda url: opened.append(url) or True,
        health_timeout=1,
        sleep=lambda _: None,
    )
    assert controller.start() == "http://127.0.0.1:4321/"
    assert checks == ["http://127.0.0.1:4321/"]
    assert opened == ["http://127.0.0.1:4321/"]
    assert controller.start() == "http://127.0.0.1:4321/"
    assert fake.started == 1
    assert opened == ["http://127.0.0.1:4321/"]
    paths.server_log.write_text("line one\nline two\n")
    assert "line two" in controller.log_tail()
    assert "not running" in controller.status()
    controller.stop()
    assert fake.stopped == 1


def test_controller_fails_when_health_never_arrives(paths: LauncherPaths) -> None:
    fake = FakeLauncher(paths)
    controller = LauncherController(
        paths,
        launcher_factory=lambda p, **kw: fake,
        health_check=lambda _: False,
        browser_open=lambda _: True,
        health_timeout=0.01,
        sleep=lambda _: None,
    )
    with pytest.raises(LauncherError, match="did not become healthy"):
        controller.start()
    assert fake.stopped == 1


def test_control_falls_back_without_tk_or_display(
    paths: LauncherPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unavailable() -> Any:
        raise ImportError("Tk is not installed")

    monkeypatch.setattr(control, "_load_tk", unavailable)
    assert control.run_control(paths) is None
    error = capsys.readouterr().err
    assert "control window unavailable" in error
    assert str(paths.server_log) in error


def test_control_falls_back_without_display(
    paths: LauncherPaths, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class TclError(Exception):
        pass

    def unavailable() -> Any:
        raise TclError("no display name")

    monkeypatch.setattr(control, "_load_tk", unavailable)
    assert control.run_control(paths) is None
    error = capsys.readouterr().err
    assert "no graphical display" in error
    assert str(paths.server_log) in error


def test_native_wrapper_sources_and_desktop_entry() -> None:
    root = Path(__file__).resolve().parents[3]
    c_source = (root / "packaging/windows/palm_launcher.c").read_text()
    native = root / "packaging/windows/PALM.exe"
    if native.exists():
        assert native.read_bytes()[:2] == b"MZ"
        assert native.stat().st_size > 4096
    else:
        # Release checkouts do not carry the generated Windows binary. The
        # native Windows packaging job builds and tests it from this source.
        build_script = root / "packaging/windows/build_launcher.ps1"
        assert build_script.is_file()
        assert "PALM.exe" in build_script.read_text()
    assert "wWinMain" in c_source
    assert "pythonw.exe" in c_source
    assert "CreateProcessW" in c_source
    assert "CREATE_NO_WINDOW" in c_source
    assert "--window" in c_source
    assert "GetModuleFileNameW" in c_source
    assert "GetModuleFileNameW" in c_source
    desktop = (root / "packaging/launcher/palm.desktop").read_text()
    assert "Terminal=false" in desktop
    assert "Exec=palm --window" in desktop
    command = (root / "palm.cmd").read_bytes().decode()
    assert "--console" in command
    assert "%*" in command
    mac = (root / "packaging/macos/PALM.app/Contents/MacOS/palm").read_text()
    assert "set -- --window" in mac
    assert 'exec "$APP_ROOT/bin/palm" "$@"' in mac
    mac_c = (root / "packaging/macos/palm_launcher.c").read_text()
    for marker in (
        "_NSGetExecutablePath",
        "realpath",
        "Library/Application Support/palm",
        "-psn_",
        "CFUserNotificationDisplayAlert",
        "TCL_LIBRARY",
        "TK_LIBRARY",
        "python/lib/tcl9.0",
        "python/lib/tk9.0",
        "PYTHONHOME",
        "DYLD_LIBRARY_PATH",
        "getpwuid",
        "dlopen",
        "Py_BytesMain",
        "-Apple",
        "-NS",
        "--window",
        "execv",
    ):
        assert marker in mac_c, marker


def test_control_window_starts_and_quits_with_shared_controller() -> None:
    from types import SimpleNamespace

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def grid(self, **_kwargs: Any) -> None:
            pass

        def pack(self, **_kwargs: Any) -> None:
            pass

        def configure(self, **_kwargs: Any) -> None:
            pass

        def insert(self, *_args: Any) -> None:
            pass

        def delete(self, *_args: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def winfo_exists(self) -> bool:
            return True

        def lift(self) -> None:
            pass

    class FakeFrame(Widget):
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class FakeLabel(Widget):
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class FakeButton(Widget):
        def __init__(self, *_args: Any, command: Any = None, **_kwargs: Any) -> None:
            self.command = command

    class FakeText(Widget):
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self.value = ""

    class Root:
        def __init__(self) -> None:
            self.destroyed = False
            self.callback: Any = None

        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, *_args: Any) -> None:
            pass

        def after(self, _delay: int, callback: Any) -> None:
            self.callback = callback

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def destroy(self) -> None:
            self.destroyed = True

    class Ttk:
        Frame = FakeFrame
        Label = FakeLabel
        Button = FakeButton

    class Tk:
        StringVar = Var
        Toplevel = FakeFrame
        Text = FakeText

    class Controller:
        paths = SimpleNamespace(runtime=SimpleNamespace(data_root=Path("/data")))

        def __init__(self) -> None:
            self.stopped = 0

        def start(self) -> str:
            return "http://127.0.0.1:4321/"

        def open_browser(self) -> bool:
            return True

        def log_tail(self, _lines: int = 40) -> str:
            return "log"

        def stop(self) -> None:
            self.stopped += 1

    root = Root()
    controller = Controller()
    window = control.ControlWindow(  # type: ignore[arg-type]
        root,
        controller,
        ttk=Ttk,
        tk=Tk,
        update_action=lambda: "release page opened",
    )
    window.start()
    assert "Running at" in window.status.value
    window.check_update()
    assert window.detail.value == "release page opened"
    assert root.callback is not None
    window.quit()
    assert controller.stopped == 1
    assert root.destroyed


def test_control_window_registers_macos_quit_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def grid(self, **_kwargs: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class Root:
        def __init__(self) -> None:
            self.destroyed = 0
            self.commands: dict[str, Any] = {}
            self.protocols: dict[str, Any] = {}

        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, name: str, callback: Any) -> None:
            self.protocols[name] = callback

        def createcommand(self, name: str, callback: Any) -> None:
            self.commands[name] = callback

        def after(self, _delay: int, _callback: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def destroy(self) -> None:
            self.destroyed += 1

    class Ttk:
        Frame = Widget
        Label = Widget
        Button = Widget

    class Tk:
        StringVar = Var
        Toplevel = Widget
        Text = Widget

    class Controller:
        paths = SimpleNamespace(runtime=SimpleNamespace(data_root=Path("/data")))

        def __init__(self) -> None:
            self.stopped = 0

        def stop(self) -> None:
            self.stopped += 1

    monkeypatch.setattr(control.sys, "platform", "darwin")
    root = Root()
    controller = Controller()
    window = control.ControlWindow(root, controller, ttk=Ttk, tk=Tk)  # type: ignore[arg-type]
    assert "tk::mac::Quit" in root.commands
    assert root.commands["tk::mac::Quit"] == window.quit
    assert "tk::mac::ReopenApplication" in root.commands
    assert root.commands["tk::mac::ReopenApplication"] == window.reopen
    assert root.protocols["WM_DELETE_WINDOW"] == window.quit
    root.commands["tk::mac::Quit"]()
    window.quit()
    assert controller.stopped == 1
    assert root.destroyed == 1


def test_control_window_starts_off_main_thread_and_closes_non_owning_duplicate() -> None:
    import threading
    from types import SimpleNamespace

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def grid(self, **_kwargs: Any) -> None:
            pass

        def configure(self, **_kwargs: Any) -> None:
            pass

        def delete(self, *_args: Any) -> None:
            pass

        def insert(self, *_args: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class Root:
        def __init__(self) -> None:
            self.destroyed = False
            self.callbacks: list[Any] = []
            self.reopened = 0

        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, *_args: Any) -> None:
            pass

        def after(self, _delay: int, callback: Any) -> None:
            self.callbacks.append(callback)

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def deiconify(self) -> None:
            self.reopened += 1

        def lift(self) -> None:
            self.reopened += 1

        def focus_force(self) -> None:
            self.reopened += 1

        def destroy(self) -> None:
            self.destroyed = True

    class Ttk:
        Frame = Widget
        Label = Widget
        Button = Widget

    class Tk:
        StringVar = Var
        Toplevel = Widget
        Text = Widget

    main_tid = threading.get_ident()
    seen_tids: list[int] = []

    class NonOwningController:
        paths = SimpleNamespace(runtime=SimpleNamespace(data_root=Path("/data")))
        owns_instance = False

        def start(self) -> str:
            seen_tids.append(threading.get_ident())
            return "http://127.0.0.1:4321/"

        def log_tail(self, _lines: int = 40) -> str:
            return ""

        def stop(self) -> None:
            pass

    root = Root()
    window = control.ControlWindow(
        root,
        NonOwningController(),
        ttk=Ttk,
        tk=Tk,  # type: ignore[arg-type]
    )
    window.reopen()
    assert root.reopened == 3
    # Trigger scheduled background start and join worker thread.
    assert len(root.callbacks) == 1
    root.callbacks.pop(0)()
    assert window._start_thread is not None
    window._start_thread.join(timeout=5)
    assert seen_tids and seen_tids[0] != main_tid
    # Flush marshaled UI callback posted via root.after(0, ...).
    assert len(root.callbacks) == 1
    root.callbacks.pop(0)()
    assert root.destroyed is True


def test_window_and_console_are_explicit_modes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from basseparate import launcher as launcher_module

    parser = launcher_module.build_parser()
    assert parser.parse_args(["--window"]).window is True
    assert parser.parse_args(["--console"]).console is True
    with pytest.raises(SystemExit):
        parser.parse_args(["--window", "--console"])

    called: list[tuple[LauncherPaths, int, bool]] = []

    def fake_control(paths: LauncherPaths, *, port: int = 0, open_browser: bool = True) -> int:
        called.append((paths, port, open_browser))
        return 0

    monkeypatch.setattr(control, "run_control", fake_control)
    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setenv("DISPLAY", ":0")
    assert (
        launcher_module.main(
            ["--window", "--port", "8765", "--no-browser", "--data-dir", str(tmp_path)]
        )
        == 0
    )
    assert len(called) == 1
    assert called[0][1:] == (8765, False)


def test_check_for_updates_opens_release_page(paths: LauncherPaths) -> None:
    (paths.runtime.app_root / "install.json").write_text(
        '{"channel":"linux-x86_64","version":"0.2.0","assets":{"linux-x86_64":'
        '{"url":"https://github.com/o/r/releases/download/v0.2.0/PALM.tar.gz"}}}'
    )
    opened: list[str] = []
    message = control.check_for_updates(paths, open_url=lambda url: opened.append(url) or True)
    assert opened == ["https://github.com/o/r/releases/tag/v0.2.0"]
    assert "Download" in message and "quit PALM" in message


def test_check_for_updates_macos_copy_and_dev_releases_url(paths: LauncherPaths) -> None:
    (paths.runtime.app_root / "install.json").write_text(
        '{"channel":"macos-arm64","version":"0.1.0-dev","assets":{"macos-arm64":'
        '{"url":"https://github.com/o/r/releases/download/v0.1.0-dev/PALM.zip"}}}'
    )
    opened: list[str] = []
    message = control.check_for_updates(paths, open_url=lambda url: opened.append(url) or True)
    assert opened == ["https://github.com/o/r/releases"]
    assert "replace PALM.app" in message
    assert "xattr -dr com.apple.quarantine" in message

    failed = control.check_for_updates(paths, open_url=lambda _url: False)
    assert "Could not open" in failed
    assert "https://github.com/o/r/releases" in failed


def test_check_for_updates_reports_metadata_error(paths: LauncherPaths) -> None:
    message = control.check_for_updates(paths, open_url=lambda _url: True)
    assert message.startswith("Update check failed")


def test_control_window_starts_real_launcher_off_main_thread(paths: LauncherPaths) -> None:
    """Regression for C1: real LauncherController.start() off main thread must not raise."""
    import threading
    import time

    from basseparate.launcher import Launcher

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def grid(self, **_kwargs: Any) -> None:
            pass

        def configure(self, **_kwargs: Any) -> None:
            pass

        def delete(self, *_args: Any) -> None:
            pass

        def insert(self, *_args: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class Root:
        def __init__(self) -> None:
            self.destroyed = False
            self.callbacks: list[Any] = []

        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, *_args: Any) -> None:
            pass

        def after(self, _delay: int, callback: Any) -> None:
            self.callbacks.append(callback)

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def destroy(self) -> None:
            self.destroyed = True

    class Ttk:
        Frame = Widget
        Label = Widget
        Button = Widget

    class Tk:
        StringVar = Var
        Toplevel = Widget
        Text = Widget

    class FakeStream:
        def __init__(self) -> None:
            self._lines = iter(["bootstrap: http://127.0.0.1:4321/\n"])

        def __iter__(self) -> FakeStream:
            return self

        def __next__(self) -> str:
            return next(self._lines)

        def close(self) -> None:
            pass

    class FakeProcess:
        pid = 9999

        def __init__(self) -> None:
            self.stdout = FakeStream()
            self.returncode: int | None = None
            self.terminated = False

        def poll(self) -> int | None:
            return self.returncode

        def send_signal(self, _signum: int) -> None:
            self.terminated = True
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            self.returncode = 0
            return 0

        def kill(self) -> None:
            self.terminated = True
            self.returncode = -9

    fake_process = FakeProcess()
    start_tids: list[int] = []

    def popen_factory(_command: list[str], **_kwargs: Any) -> FakeProcess:
        start_tids.append(threading.get_ident())
        return fake_process

    controller = LauncherController(
        paths,
        open_browser=False,
        launcher_factory=lambda p, **kw: Launcher(
            p,
            popen_factory=popen_factory,
            startup_timeout=2,
            state_timeout=0.5,
            **kw,
        ),
        health_check=lambda _url: True,
        health_timeout=2,
        sleep=lambda _: None,
    )
    root = Root()
    window = control.ControlWindow(root, controller, ttk=Ttk, tk=Tk)  # type: ignore[arg-type]
    # Run scheduled _start_in_background on main thread.
    root.callbacks.pop(0)()
    assert window._start_thread is not None
    window._start_thread.join(timeout=5)
    assert start_tids and start_tids[0] != threading.get_ident()
    # Drain main-thread poll queue.
    deadline = time.monotonic() + 2.0
    while root.callbacks and time.monotonic() < deadline and not window._started:
        root.callbacks.pop(0)()
    assert window._started is True
    assert "Running at http://127.0.0.1:4321/" in window.status.value
    assert paths.state_file.is_file()
    window.quit()
    assert fake_process.terminated is True
    assert not paths.state_file.exists()
    assert root.destroyed is True


def test_control_window_surfaces_unexpected_startup_error_and_handles_early_quit(
    paths: LauncherPaths,
) -> None:
    """Regression for C1/H4: unexpected errors surface in UI; early quit aborts startup."""
    import threading

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def grid(self, **_kwargs: Any) -> None:
            pass

        def configure(self, **_kwargs: Any) -> None:
            pass

        def delete(self, *_args: Any) -> None:
            pass

        def insert(self, *_args: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class Root:
        def __init__(self) -> None:
            self.destroyed = False
            self.callbacks: list[Any] = []

        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, *_args: Any) -> None:
            pass

        def after(self, _delay: int, callback: Any) -> None:
            self.callbacks.append(callback)

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def destroy(self) -> None:
            self.destroyed = True

    class Ttk:
        Frame = Widget
        Label = Widget
        Button = Widget

    class Tk:
        StringVar = Var
        Toplevel = Widget
        Text = Widget

    class ExplodingController:
        def __init__(self, launcher_paths: LauncherPaths) -> None:
            self.paths = launcher_paths
            self.owns_instance = True

        def start(self) -> str:
            raise ValueError("simulated unexpected failure")

        def log_tail(self, _lines: int = 40) -> str:
            return ""

        def stop(self) -> None:
            pass

    root = Root()
    window = control.ControlWindow(
        root,
        ExplodingController(paths),  # type: ignore[arg-type]
        ttk=Ttk,
        tk=Tk,
    )
    root.callbacks.pop(0)()
    assert window._start_thread is not None
    window._start_thread.join(timeout=5)
    root.callbacks.pop(0)()
    assert window.status.value == "PALM could not start"
    assert "simulated unexpected failure" in window.detail.value
    assert "simulated unexpected failure" in paths.launcher_log.read_text(encoding="utf-8")

    # Early quit while worker thread is blocked must stop and join cleanly.
    entered = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    class BlockingController:
        def __init__(self, launcher_paths: LauncherPaths) -> None:
            self.paths = launcher_paths
            self.owns_instance = True

        def start(self) -> str:
            entered.set()
            release.wait(timeout=5.0)
            return "http://127.0.0.1:4321/"

        def log_tail(self, _lines: int = 40) -> str:
            return ""

        def stop(self) -> None:
            stopped.set()
            release.set()

    root2 = Root()
    window2 = control.ControlWindow(
        root2,
        BlockingController(paths),  # type: ignore[arg-type]
        ttk=Ttk,
        tk=Tk,
    )
    root2.callbacks.pop(0)()
    assert entered.wait(timeout=2.0)
    window2.quit()
    assert stopped.is_set()
    assert root2.destroyed is True
    assert window2._start_thread is not None and not window2._start_thread.is_alive()


def test_control_window_prompts_on_active_jobs_and_stops_async_during_mainloop(
    paths: LauncherPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F11: active-job confirmation and non-blocking stop during mainloop."""
    import threading
    from tkinter import messagebox

    monkeypatch.delenv("PALM_NO_GUI_ALERT", raising=False)

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def grid(self, **_kwargs: Any) -> None:
            pass

        def configure(self, **_kwargs: Any) -> None:
            pass

        def delete(self, *_args: Any) -> None:
            pass

        def insert(self, *_args: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class Root:
        def __init__(self) -> None:
            self.destroyed = False
            self.callbacks: list[Any] = []

        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, _name: str, _callback: Any) -> None:
            pass

        def createcommand(self, _name: str, _callback: Any) -> None:
            pass

        def after(self, _delay: int, callback: Any) -> None:
            self.callbacks.append(callback)

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def destroy(self) -> None:
            self.destroyed = True

    class Ttk:
        Frame = Widget
        Label = Widget
        Button = Widget

    class Tk:
        StringVar = Var
        Toplevel = Widget
        Text = Widget

    stop_thread_ids: list[int] = []

    class FakeController:
        def __init__(self) -> None:
            self.paths = paths
            self.url = "http://127.0.0.1:8765"
            self.stopped = 0

        def stop(self) -> None:
            stop_thread_ids.append(threading.get_ident())
            self.stopped += 1

        def log_tail(self, _lines: int = 40) -> str:
            return ""

    prompts: list[str] = []
    answer = {"confirm": False}
    monkeypatch.setattr(
        messagebox,
        "askyesno",
        lambda title, msg, **_kwargs: prompts.append(f"{title}: {msg}") or answer["confirm"],
    )

    root = Root()
    controller = FakeController()
    window = control.ControlWindow(root, controller, ttk=Ttk, tk=Tk)  # type: ignore[arg-type]
    window._started = True
    window._mainloop_active = True
    monkeypatch.setattr(window, "_active_jobs_count", lambda: 1)

    # Declining the active-job prompt leaves PALM running and window visible.
    window.quit()
    assert len(prompts) == 1
    assert "1 background job is still running" in prompts[0]
    assert controller.stopped == 0
    assert root.destroyed is False

    # Accepting runs controller.stop() off the main thread and updates status to Stopping.
    answer["confirm"] = True
    root.callbacks.clear()
    window.quit()
    assert window.status.value == "Stopping…"
    assert window._stop_thread is not None
    window._stop_thread.join(timeout=2.0)
    assert controller.stopped == 1
    assert stop_thread_ids == [window._stop_thread.ident]
    assert stop_thread_ids[0] != threading.get_ident()
    # Polling callback destroys root once stop completes.
    while root.callbacks and not root.destroyed:
        root.callbacks.pop(0)()
    assert root.destroyed is True


def test_macos_packaging_guards_for_launcher_plist_and_shell_wrapper() -> None:
    """Regressions for F3, F8, and F11 in macOS launcher/plist/shell wrapper."""
    import plistlib

    repo = Path(__file__).resolve().parents[3]
    launcher_c = (repo / "packaging" / "macos" / "palm_launcher.c").read_text(encoding="utf-8")
    assert "dlerror()" in launcher_c
    assert "is_gatekeeper_dlerror" in launcher_c
    assert "xattr -dr com.apple.quarantine" in launcher_c
    assert "format_shell_path" in launcher_c
    assert "PYTHONNOUSERSITE" in launcher_c
    assert 'flag_s[] = "-s"' in launcher_c
    assert "PALM_GUI_ALERT_SHOWN" in launcher_c
    assert "/Volumes/" in launcher_c
    assert "/AppTranslocation/" in launcher_c

    plist = plistlib.loads(
        (repo / "packaging" / "macos" / "PALM.app" / "Contents" / "Info.plist").read_bytes()
    )
    assert plist.get("NSAppSleepDisabled") is True

    shell_launcher = (repo / "packaging" / "launcher" / "palm").read_text(encoding="utf-8")
    assert "Darwin" in shell_launcher
    assert "Library/Application Support/palm" in shell_launcher
    assert "PYTHONNOUSERSITE=1" in shell_launcher

    app_stub = (
        repo / "packaging" / "macos" / "PALM.app" / "Contents" / "MacOS" / "palm"
    ).read_text(encoding="utf-8")
    assert "PYTHONNOUSERSITE=1" in app_stub


def test_control_window_liveness_poll_reports_unexpected_server_exit(tmp_path: Path) -> None:
    """Regression for P2-5: control window detects when the backend server dies."""
    from types import SimpleNamespace

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def grid(self, **_kwargs: Any) -> None:
            pass

        def configure(self, **_kwargs: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def delete(self, *_args: Any) -> None:
            pass

        def insert(self, *_args: Any) -> None:
            pass

    class Root:
        def __init__(self) -> None:
            self.callbacks: list[tuple[int, Any]] = []

        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, *_args: Any) -> None:
            pass

        def createcommand(self, *_args: Any) -> None:
            pass

        def after(self, delay: int, callback: Any) -> None:
            self.callbacks.append((delay, callback))

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def destroy(self) -> None:
            pass

    class Ttk:
        Frame = Widget
        Label = Widget
        Button = Widget

    class Tk:
        StringVar = Var
        Toplevel = Widget
        Text = Widget

    class Controller:
        paths = SimpleNamespace(
            runtime=SimpleNamespace(data_root=tmp_path),
            server_log=tmp_path / "logs" / "server.log",
        )

        def __init__(self) -> None:
            self.alive = True
            self.url = "http://127.0.0.1:4321/"

        def is_alive(self) -> bool:
            return self.alive

        def stop(self) -> None:
            pass

        def log_tail(self, _lines: int = 40) -> str:
            return ""

    root = Root()
    controller = Controller()
    window = control.ControlWindow(root, controller, ttk=Ttk, tk=Tk)  # type: ignore[arg-type]
    window._started = True
    window._mainloop_active = True
    window.status.set("Running at http://127.0.0.1:4321/")

    # While alive, polling reschedules without changing status.
    window._poll_liveness()
    assert window.status.value == "Running at http://127.0.0.1:4321/"
    assert any(delay == 2000 for delay, _ in root.callbacks)

    # Once the server exits, status flips and detail points the user to server_log.
    root.callbacks.clear()
    controller.alive = False
    window._poll_liveness()
    assert window.status.value == "Server stopped unexpectedly"
    assert "server.log" in window.detail.value
    assert root.callbacks == []


def test_control_window_marks_hung_server_not_responding_and_recovers(tmp_path: Path) -> None:
    """Regression for F10: 3 failed background health probes report a hung server."""
    from types import SimpleNamespace

    class Var:
        def __init__(self, _root: Any, value: str = "") -> None:
            self.value = value

        def set(self, value: str) -> None:
            self.value = value

    class Widget:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def grid(self, **_kwargs: Any) -> None:
            pass

        def configure(self, **_kwargs: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    class Root:
        def title(self, _value: str) -> None:
            pass

        def minsize(self, *_args: Any) -> None:
            pass

        def protocol(self, *_args: Any) -> None:
            pass

        def createcommand(self, *_args: Any) -> None:
            pass

        def after(self, _delay: int, _callback: Any) -> None:
            pass

        def columnconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def rowconfigure(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def destroy(self) -> None:
            pass

    class Ttk:
        Frame = Widget
        Label = Widget
        Button = Widget

    class Tk:
        StringVar = Var
        Toplevel = Widget
        Text = Widget

    class Controller:
        paths = SimpleNamespace(
            runtime=SimpleNamespace(data_root=tmp_path),
            server_log=tmp_path / "logs" / "server.log",
        )
        url = "http://127.0.0.1:4321/"

        def is_alive(self) -> bool:
            return True

        def stop(self) -> None:
            pass

        def log_tail(self, _lines: int = 40) -> str:
            return ""

    window = control.ControlWindow(Root(), Controller(), ttk=Ttk, tk=Tk)  # type: ignore[arg-type]
    window._started = True
    window._mainloop_active = True
    window.status.set("Running at http://127.0.0.1:4321/")

    # Two failures do not false-alarm; the third marks the server unresponsive.
    for _ in range(2):
        window._health_queue.put(False)
        window._poll_liveness()
    assert window.status.value == "Running at http://127.0.0.1:4321/"

    window._health_queue.put(False)
    window._poll_liveness()
    assert window.status.value == "Server not responding"

    # A subsequent healthy probe restores Running status.
    window._health_queue.put(True)
    window._poll_liveness()
    assert window.status.value == "Running at http://127.0.0.1:4321/"
