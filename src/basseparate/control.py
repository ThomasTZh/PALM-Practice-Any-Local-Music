"""Small Tk control window for the packaged PALM launcher.

The window is a thin client over ``LauncherController``: process, health, state
and logging behavior is shared with the native Windows/macOS wrappers. It keeps
Open browser, View logs and Quit, and Check for updates opens the matching
release/download page with manual replacement instructions. PALM does not
replace itself and has no custom uninstaller; remove the app with the OS tools
and keep the data root.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shlex
import signal
import sys
import threading
import traceback
from collections.abc import Callable
from types import FrameType
from typing import Any

from basseparate.launcher import (
    DEFAULT_PORT,
    LauncherController,
    LauncherError,
    LauncherPaths,
    health_url,
    loopback_urlopen,
    open_url_in_browser,
)
from basseparate.platform_support import macos_app_bundle_path


def _load_tk() -> Any:
    import tkinter as tk
    from tkinter import ttk

    return tk, ttk


class ControlWindow:
    """Status window with Open browser, View logs, Quit and Check for updates.

    Check for updates reads ``install.json`` and opens the release/download page
    in a browser with manual instructions. It never downloads, swaps or restarts
    anything. Uninstall is an OS-level action: remove the app bundle/folder or
    use the OS uninstaller; projects, models and tools live below the data root
    and are preserved unless the user removes that directory explicitly.
    """

    def __init__(
        self,
        root: Any,
        controller: LauncherController,
        *,
        ttk: Any,
        tk: Any,
        update_action: Callable[[], str] | None = None,
    ) -> None:
        self.root = root
        self.controller = controller
        self._ttk = ttk
        self._tk = tk
        self._started = False
        self._starting = False
        self._quitting = False
        self._mainloop_active = False
        self._start_thread: threading.Thread | None = None
        self._stop_thread: threading.Thread | None = None
        self._start_queue: queue.Queue[tuple[str | None, Exception | None]] = queue.Queue()
        self._health_queue: queue.Queue[bool] = queue.Queue()
        self._health_probe_in_flight = False
        self._health_failures = 0
        self._liveness_ticks = 0
        self._stop_done = threading.Event()
        self._log_window: Any | None = None
        self._update_action = update_action
        root.title("PALM — Practice Any Local Music")
        root.minsize(520, 340)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        if sys.platform == "darwin" and hasattr(root, "createcommand"):
            root.createcommand("tk::mac::Quit", self.quit)
            root.createcommand("tk::mac::ReopenApplication", self.reopen)
        self.status = tk.StringVar(root, value="Starting…")
        self.detail = tk.StringVar(root, value="Preparing the local server")
        self._build()
        root.after(50, self._start_in_background)

    def _build(self) -> None:
        ttk = self._ttk
        frame = ttk.Frame(self.root, padding=16)
        frame.grid(row=0, column=0, sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        ttk.Label(frame, text="PALM", font=("TkDefaultFont", 18, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(frame, textvariable=self.status, font=("TkDefaultFont", 12)).grid(
            row=1, column=0, sticky="w", pady=(12, 2)
        )
        ttk.Label(frame, textvariable=self.detail, wraplength=470).grid(
            row=2, column=0, sticky="w", pady=(0, 12)
        )
        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, sticky="ew")
        for column in range(3):
            buttons.columnconfigure(column, weight=1)
        ttk.Button(buttons, text="Open browser", command=self.open_browser).grid(
            row=0, column=0, padx=3, pady=3, sticky="ew"
        )
        ttk.Button(buttons, text="View logs", command=self.view_logs).grid(
            row=0, column=1, padx=3, pady=3, sticky="ew"
        )
        ttk.Button(buttons, text="Quit", command=self.quit).grid(
            row=0, column=2, padx=3, pady=3, sticky="ew"
        )
        ttk.Button(buttons, text="Check for updates", command=self.check_update).grid(
            row=1, column=0, padx=3, pady=3, sticky="ew"
        )
        self.log = self._tk.Text(frame, height=8, wrap="none", state="disabled")
        self.log.grid(row=4, column=0, sticky="nsew", pady=(12, 0))
        frame.rowconfigure(4, weight=1)
        frame.columnconfigure(0, weight=1)

    def reopen(self) -> None:
        """Restore and focus the window when the macOS Dock icon is clicked."""
        if self._quitting:
            return
        with contextlib.suppress(Exception):
            self.root.deiconify()
        with contextlib.suppress(Exception):
            self.root.lift()
        with contextlib.suppress(Exception):
            self.root.focus_force()

    def _start_in_background(self) -> None:
        """Run server boot off the Tk main thread so the window stays responsive."""
        if self._started or self._starting or self._quitting:
            return
        self._starting = True

        def worker() -> None:
            url: str | None = None
            error: Exception | None = None
            try:
                url = self.controller.start()
            except (LauncherError, OSError) as exc:
                error = exc
            except Exception as exc:  # noqa: BLE001 - surface unexpected boot errors in UI
                error = exc
                paths = getattr(self.controller, "paths", None)
                if isinstance(paths, LauncherPaths):
                    _log_control_error(
                        paths,
                        f"palm: unexpected startup failure: {exc}\n{traceback.format_exc()}",
                    )
            if self._quitting:
                if url is not None and getattr(self.controller, "owns_instance", True):
                    with contextlib.suppress(Exception):
                        self.controller.stop()
                return
            self._start_queue.put((url, error))

        thread = threading.Thread(target=worker, name="palm-control-start", daemon=True)
        self._start_thread = thread
        thread.start()
        with contextlib.suppress(Exception):
            self.root.after(50, self._poll_start_queue)

    def _poll_start_queue(self) -> None:
        """Drain background startup results strictly on the Tk main thread."""
        if self._quitting:
            return
        try:
            url, error = self._start_queue.get_nowait()
        except queue.Empty:
            if self._starting and not self._quitting:
                with contextlib.suppress(Exception):
                    self.root.after(50, self._poll_start_queue)
            return
        self._finish_start(url, error)

    def _finish_start(self, url: str | None, error: Exception | None) -> None:
        self._starting = False
        if self._quitting:
            if url is not None and getattr(self.controller, "owns_instance", True):
                with contextlib.suppress(Exception):
                    self.controller.stop()
            return
        if error is not None or url is None:
            message = str(error) if error is not None else "Server startup failed"
            self.status.set("PALM could not start")
            self.detail.set(message)
            self._append_log(message)
            return
        if not getattr(self.controller, "owns_instance", True):
            # Another PALM instance already owns the server and its browser tab
            # was opened; close this duplicate non-owning control window.
            self._quitting = True
            self.root.destroy()
            return
        self._started = True
        self.status.set(f"Running at {url}")
        self.detail.set(f"Data: {self.controller.paths.runtime.data_root}")
        self.refresh_logs()
        if self._mainloop_active:
            self._schedule_liveness_poll()

    def _schedule_liveness_poll(self) -> None:
        if not self._started or self._quitting or not self._mainloop_active:
            return
        with contextlib.suppress(Exception):
            self.root.after(2000, self._poll_liveness)

    def _poll_liveness(self) -> None:
        if not self._started or self._quitting:
            return
        is_alive = getattr(self.controller, "is_alive", None)
        if callable(is_alive) and not is_alive():
            self._started = False
            self.status.set("Server stopped unexpectedly")
            self.detail.set(f"See {self.controller.paths.server_log}")
            self.refresh_logs()
            return
        while True:
            try:
                healthy = self._health_queue.get_nowait()
            except queue.Empty:
                break
            self._health_probe_in_flight = False
            if healthy:
                if self._health_failures >= 3 and self.controller.url:
                    self.status.set(f"Running at {self.controller.url}")
                    self.detail.set(f"Data: {self.controller.paths.runtime.data_root}")
                self._health_failures = 0
            else:
                self._health_failures += 1
                if self._health_failures >= 3:
                    self.status.set("Server not responding")
                    self.detail.set(f"Check {self.controller.paths.server_log} or click Quit")
        self._liveness_ticks += 1
        url = getattr(self.controller, "url", None)
        if url and self._liveness_ticks % 3 == 0 and not self._health_probe_in_flight:
            self._health_probe_in_flight = True
            threading.Thread(
                target=self._run_health_probe,
                args=(url,),
                name="palm-control-health",
                daemon=True,
            ).start()
        self._schedule_liveness_poll()

    def _run_health_probe(self, url: str) -> None:
        healthy = False
        with contextlib.suppress(Exception):
            healthy = bool(health_url(url, timeout=2.0))
        self._health_queue.put(healthy)

    def start(self) -> None:
        if self._started or self._starting or self._quitting:
            return
        self._starting = True
        try:
            url = self.controller.start()
        except (LauncherError, OSError) as error:
            self._finish_start(None, error)
            return
        self._finish_start(url, None)

    def check_update(self) -> None:
        if self._update_action is None:
            self.detail.set("Update information is unavailable for this install.")
            return
        try:
            self.detail.set(self._update_action())
        except Exception as error:  # user-facing helper errors must not crash Tk
            self.detail.set(f"Update check failed: {error}")

    def open_browser(self) -> None:
        if not self.controller.open_browser():
            self.detail.set("Open the URL shown above once the server is running.")

    def view_logs(self) -> None:
        self.refresh_logs()
        if self._log_window is not None and self._log_window.winfo_exists():
            self._log_window.lift()
            return
        window = self._tk.Toplevel(self.root)
        window.title("PALM server log")
        window.geometry("760x460")
        text = self._tk.Text(window, wrap="none", state="disabled")
        text.pack(fill="both", expand=True)
        text.configure(state="normal")
        text.insert("1.0", self.controller.log_tail(120))
        text.configure(state="disabled")
        self._log_window = window

    def refresh_logs(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("end", self.controller.log_tail(40))
        self.log.configure(state="disabled")

    def _append_log(self, message: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.configure(state="disabled")

    def _active_jobs_count(self) -> int:
        """Query the local loopback server for running/queued jobs (bounded, best-effort)."""
        if not self._started:
            return 0
        url = getattr(self.controller, "url", None)
        if not isinstance(url, str) or not url:
            return 0
        try:
            with loopback_urlopen(url.rstrip("/") + "/api/jobs", timeout=0.35) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return 0
        jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
        if not isinstance(jobs, list):
            return 0
        return sum(
            1
            for item in jobs
            if isinstance(item, dict) and item.get("state") in {"queued", "running"}
        )

    def _confirm_quit_if_busy(self) -> bool:
        """Ask before cancelling active separation/analysis jobs on interactive close."""
        if os.environ.get("PALM_NO_GUI_ALERT"):
            return True
        active = self._active_jobs_count()
        if active <= 0:
            return True
        askyesno = None
        try:
            from tkinter import messagebox

            askyesno = messagebox.askyesno
        except Exception:  # noqa: BLE001
            return True
        noun = "job is" if active == 1 else "jobs are"
        try:
            return bool(
                askyesno(
                    "Quit PALM?",
                    f"{active} background {noun} still running and will be cancelled.\n\n"
                    "Quit PALM and stop the local server?",
                    parent=self.root,
                )
            )
        except Exception:  # noqa: BLE001 - fake/headless Tk roots
            return True

    def _stop_controller(self) -> None:
        start_thread = self._start_thread
        was_starting = (
            start_thread is not None
            and start_thread.is_alive()
            and start_thread is not threading.current_thread()
        )
        self.controller.stop()
        if was_starting and start_thread is not None:
            start_thread.join(timeout=2.0)
            if getattr(self.controller, "owns_instance", False):
                self.controller.stop()

    def _poll_stop_done(self) -> None:
        if self._stop_done.is_set():
            with contextlib.suppress(Exception):
                self.root.destroy()
            return
        with contextlib.suppress(Exception):
            self.root.after(50, self._poll_stop_done)

    def quit(self, *, force: bool = False) -> None:
        if self._quitting:
            return
        if not force and not self._confirm_quit_if_busy():
            return
        self._quitting = True
        if self._mainloop_active:
            with contextlib.suppress(Exception):
                self.status.set("Stopping…")
                self.detail.set("Shutting down the local server and active jobs")
            self._stop_done.clear()

            def stopper() -> None:
                try:
                    self._stop_controller()
                finally:
                    self._stop_done.set()

            thread = threading.Thread(target=stopper, name="palm-control-stop", daemon=True)
            self._stop_thread = thread
            thread.start()
            with contextlib.suppress(Exception):
                self.root.after(50, self._poll_stop_done)
            return
        try:
            self._stop_controller()
        finally:
            self.root.destroy()


def release_page(paths: LauncherPaths) -> tuple[str, str, str]:
    """Return (page_url, channel, version) from install.json."""
    path = paths.runtime.app_root / "install.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read install metadata {path}: {error}") from error
    channel = payload.get("channel")
    version = payload.get("version")
    assets = payload.get("assets")
    if not isinstance(channel, str) or not channel or not isinstance(version, str):
        raise ValueError("install metadata needs channel and version")
    raw = assets.get(channel, {}) if isinstance(assets, dict) else {}
    asset_url = str(raw.get("url", "")) if isinstance(raw, dict) else ""
    marker = "/releases/download/"
    is_dev = version.endswith("-dev")
    suffix = "/releases" if is_dev else f"/releases/tag/v{version}"
    if marker in asset_url:
        page = asset_url.split(marker, 1)[0] + suffix
    elif asset_url:
        page = asset_url
    else:
        page = f"https://github.com/ThomasTZh/PALM-Practice-Any-Local-Music{suffix}"
    return page, channel, version


def check_for_updates(
    paths: LauncherPaths,
    *,
    open_url: Callable[[str], Any] = open_url_in_browser,
) -> str:
    """Open the matching release page; never download or replace the app."""
    try:
        page, channel, version = release_page(paths)
        opened = open_url(page)
    except (ValueError, OSError) as error:
        return f"Update check failed: {error}"
    if opened is False:
        return (
            f"Could not open the {channel} {version} release page automatically. "
            f"Visit {page} in your browser."
        )
    is_macos = sys.platform == "darwin" or channel.startswith("macos")
    replace_target = "PALM.app" if is_macos else "the app folder"
    extra = ""
    if is_macos:
        bundle = macos_app_bundle_path(paths.runtime.app_root)
        target = shlex.quote(str(bundle)) if bundle is not None else "/Applications/PALM.app"
        extra = (
            " On macOS 15+, clear quarantine on the replacement app once "
            f"(xattr -dr com.apple.quarantine {target}) before opening."
        )
    return (
        f"Opened the {channel} {version} release page. Download the matching "
        f"asset and SHA256SUMS, quit PALM, then replace {replace_target}. Your "
        f"data root (projects, models and tools) is preserved.{extra}"
    )


def run_control(
    paths: LauncherPaths,
    *,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    root_factory: Callable[[], Any] | None = None,
    controller_factory: Callable[[LauncherPaths], LauncherController] | None = None,
) -> int | None:
    """Open the control window; return None when Tk/display is unavailable."""
    try:
        tk, ttk = _load_tk()
        root = root_factory() if root_factory is not None else tk.Tk()
    except (ImportError, OSError) as error:
        message = (
            f"palm: control window unavailable ({error}); using headless/terminal mode. "
            f"Logs: {paths.server_log}"
        )
        print(message, file=sys.stderr)
        _log_control_error(paths, message)
        return None
    except Exception as error:  # tkinter.TclError without a display
        message = (
            f"palm: no graphical display for the control window ({error}); "
            f"using headless/terminal mode. Logs: {paths.server_log}"
        )
        print(message, file=sys.stderr)
        _log_control_error(paths, message)
        return None
    try:
        controller = (
            controller_factory(paths)
            if controller_factory is not None
            else LauncherController(paths, port=port, open_browser=open_browser)
        )

        def update_action() -> str:
            return check_for_updates(paths)

        window = ControlWindow(
            root,
            controller,
            ttk=ttk,
            tk=tk,
            update_action=update_action,
        )
        shutdown_event = threading.Event()
        previous_handlers: dict[int, Any] = {}
        if threading.current_thread() is threading.main_thread():

            def _handle_shutdown(_signum: int, _frame: FrameType | None) -> None:
                shutdown_event.set()

            for sig_name in ("SIGTERM", "SIGINT"):
                signum = getattr(signal, sig_name, None)
                if signum is not None:
                    previous_handlers[signum] = signal.signal(signum, _handle_shutdown)

            def _poll_shutdown() -> None:
                if window._quitting:
                    return
                if shutdown_event.is_set():
                    window.quit(force=True)
                    return
                with contextlib.suppress(Exception):
                    root.after(100, _poll_shutdown)

            with contextlib.suppress(Exception):
                root.after(100, _poll_shutdown)
        try:
            window._mainloop_active = True
            if window._started:
                window._schedule_liveness_poll()
            root.mainloop()
        finally:
            window._mainloop_active = False
            if window._stop_thread is not None and window._stop_thread.is_alive():
                window._stop_thread.join(timeout=12.0)
            if threading.current_thread() is threading.main_thread():
                for signum, previous in previous_handlers.items():
                    if previous is not None:
                        signal.signal(signum, previous)
            if not window._quitting:
                with contextlib.suppress(Exception):
                    controller.stop()
        return 0
    except Exception as error:
        message = f"palm: control window failed: {error}; Logs: {paths.server_log}"
        print(message, file=sys.stderr)
        _log_control_error(paths, message)
        return None


def _log_control_error(paths: LauncherPaths, message: str) -> None:
    try:
        paths.ensure()
        with paths.launcher_log.open("a", encoding="utf-8") as handle:
            handle.write(f"{message}\n")
    except OSError:
        pass
