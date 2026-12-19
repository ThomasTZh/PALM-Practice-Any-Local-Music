"""Unit coverage for setup checks, downloads, models and environments."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from basseparate.config import RuntimePaths
from basseparate.model_registry import load_registry
from basseparate.setup.checks import system_checks
from basseparate.setup.download import download_verified
from basseparate.setup.environments import (
    available_env_variants,
    create_environment,
    environment_spec,
)
from basseparate.setup.errors import DownloadError, SetupCancelled
from basseparate.setup.models import install_model
from basseparate.setup.service import SetupService
from basseparate.setup.state import SetupStateStore
from basseparate.setup.tools import install_tools, tools_status

PAYLOAD = b"fake model bytes"
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def make_runtime(tmp_path: Path) -> RuntimePaths:
    app = tmp_path / "app"
    data = tmp_path / "data"
    (app / "analysis").mkdir(parents=True)
    for variant in ("cpu", "cuda", "cpu-macos", "cpu-windows", "msst-macos", "msst-windows"):
        (app / "analysis" / "envs" / variant).mkdir(parents=True)
    (app / "analysis-models").mkdir(parents=True)
    (app / "scripts").mkdir(parents=True)
    return RuntimePaths.from_environment(mode="packaged", app_root=app, data_root=data)


def write_registry(runtime: RuntimePaths, *, files: int = 1) -> None:
    entries = []
    for index in range(files):
        name = f"model-{index}.ckpt"
        entries.append(
            {
                "id": "fake-model" if index == 0 else f"fake-model-{index}",
                "name": f"Fake {index}",
                "engine": "msst",
                "engine_command": "echo",
                "labels": ["bass", "other"],
                "sample_rate": 44100,
                "size_bytes": len(PAYLOAD),
                "source_url": "https://example.invalid/model",
                "license": "test licence",
                "install_dir": "models/fake",
                "files": [
                    {
                        "role": "checkpoint",
                        "name": name,
                        "url": f"https://example.invalid/{name}",
                        "size_bytes": len(PAYLOAD),
                        "sha256": PAYLOAD_SHA,
                    }
                ],
            }
        )
    (runtime.registry_path).write_text(
        json.dumps({"schema_version": 2, "models": entries}), encoding="utf-8"
    )


def fake_fetch(mapping: dict[str, bytes]):
    def fetch(url: str, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(mapping[url])

    return fetch


def test_download_stages_verifies_and_publishes(tmp_path: Path) -> None:
    destination = tmp_path / "artifact.bin"
    fetch = fake_fetch({"https://example.invalid/a": PAYLOAD})
    download_verified(
        "https://example.invalid/a",
        destination,
        size_bytes=len(PAYLOAD),
        sha256=PAYLOAD_SHA,
        fetch=fetch,
    )
    assert destination.read_bytes() == PAYLOAD
    assert not destination.with_name(destination.name + ".part").exists()


def test_download_rejects_bad_checksum_and_cleans_part(tmp_path: Path) -> None:
    destination = tmp_path / "artifact.bin"
    fetch = fake_fetch({"https://example.invalid/a": b"x" * len(PAYLOAD)})
    with pytest.raises(DownloadError, match="sha256 mismatch"):
        download_verified(
            "https://example.invalid/a",
            destination,
            size_bytes=len(PAYLOAD),
            sha256=PAYLOAD_SHA,
            fetch=fetch,
        )
    assert not destination.exists()
    assert not destination.with_name(destination.name + ".part").exists()


def test_download_cancel_removes_part(tmp_path: Path) -> None:
    destination = tmp_path / "artifact.bin"
    with pytest.raises(SetupCancelled):
        download_verified(
            "https://example.invalid/a",
            destination,
            size_bytes=len(PAYLOAD),
            sha256=PAYLOAD_SHA,
            fetch=fake_fetch({"https://example.invalid/a": PAYLOAD}),
            cancel=lambda: True,
        )
    assert not destination.exists()


def test_checks_report_disk_and_ffmpeg_without_network(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    checks = system_checks(
        runtime,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
        which=lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    assert checks["disk"]["ok"] is True
    assert checks["ffmpeg"]["ok"] is True
    assert checks["glibc"]["ok"] is True


def test_model_install_is_atomic_and_idempotent(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    registry = load_registry(runtime.registry_path)
    entry = registry.get("fake-model")
    fetch = fake_fetch({"https://example.invalid/model-0.ckpt": PAYLOAD})
    state = install_model(entry, runtime=runtime, fetch=fetch)
    assert state.installed
    target = runtime.models_root / "models/fake/model-0.ckpt"
    assert target.read_bytes() == PAYLOAD
    assert not list((runtime.models_root / "models").glob(".fake*"))

    def no_fetch(url: str, destination: Path) -> None:
        raise AssertionError("installed model must not download")

    assert install_model(entry, runtime=runtime, fetch=no_fetch).installed


def test_model_install_checksum_failure_leaves_nothing(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    entry = load_registry(runtime.registry_path).get("fake-model")
    with pytest.raises(DownloadError):
        install_model(
            entry,
            runtime=runtime,
            fetch=fake_fetch({"https://example.invalid/model-0.ckpt": b"bad"}),
        )
    assert not (runtime.models_root / "models/fake").exists()


def test_model_install_retry_after_failure(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    entry = load_registry(runtime.registry_path).get("fake-model")
    attempts = {"count": 0}

    def flaky(url: str, destination: Path) -> None:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise DownloadError("network unavailable")
        destination.write_bytes(PAYLOAD)

    with pytest.raises(DownloadError):
        install_model(entry, runtime=runtime, fetch=flaky)
    assert install_model(entry, runtime=runtime, fetch=flaky).installed
    assert attempts["count"] == 2


def test_environment_uses_uv_project_environment_under_data_root(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    calls: list[tuple[list[str], dict[str, str], Path]] = []

    def run_uv(command: list[str], env: dict[str, str], cwd: Path) -> None:
        calls.append((command, env, cwd))
        target = Path(env["UV_PROJECT_ENVIRONMENT"])
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "python").write_text("python", encoding="utf-8")

    result = create_environment("cpu", runtime=runtime, run_uv=run_uv)
    assert result["installed"] is True
    command, env, cwd = calls[0]
    assert command[0] == str(runtime.uv)
    assert "--frozen" in command
    assert "--no-install-project" in command
    assert "--no-config" in command
    assert "--system-certs" in command
    assert "--offline" not in command
    assert "--index-url" not in command
    assert "UV_INDEX_URL" not in env
    assert "UV_CONFIG_FILE" not in env
    assert Path(env["UV_PROJECT_ENVIRONMENT"]).is_relative_to(runtime.data_root)
    assert Path(env["UV_PROJECT_ENVIRONMENT"]).name.startswith(".cpu.staging-")
    assert Path(env["UV_CACHE_DIR"]).is_relative_to(runtime.data_root)
    assert cwd == environment_spec("cpu", runtime).project_dir
    assert not list((runtime.data_root / "environments").glob(".cpu.staging-*"))


def test_environment_failure_and_cancel_remove_staging(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    seen: list[Path] = []

    def fail_uv(command: list[str], env: dict[str, str], cwd: Path) -> None:
        seen.append(Path(env["UV_PROJECT_ENVIRONMENT"]))
        raise RuntimeError("disk full")

    with pytest.raises(RuntimeError, match="disk full"):
        create_environment("cpu", runtime=runtime, run_uv=fail_uv)
    assert seen and not seen[0].exists()
    assert not list((runtime.data_root / "environments").glob(".cpu.staging-*"))
    with pytest.raises(SetupCancelled):
        create_environment("cpu", runtime=runtime, run_uv=fail_uv, cancel=lambda: True)
    assert not list((runtime.data_root / "environments").glob(".cpu.staging-*"))


def write_fake_environment(root: Path, modules: tuple[str, ...]) -> None:
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "python").write_text("python", encoding="utf-8")
    site_packages = root / "lib" / "python3.11" / "site-packages"
    for module in modules:
        (site_packages / module).mkdir(parents=True)
        (site_packages / module / "__init__.py").write_text("", encoding="utf-8")


def test_incomplete_environment_is_rebuilt_by_setup(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    target = runtime.data_path("environments", "cpu")
    write_fake_environment(target, ("msst",))
    calls: list[list[str]] = []

    def run_uv(command: list[str], env: dict[str, str], cwd: Path) -> None:
        calls.append(command)
        write_fake_environment(Path(env["UV_PROJECT_ENVIRONMENT"]), ("demucs", "msst", "psutil"))

    status = create_environment("cpu", runtime=runtime, run_uv=run_uv)
    assert calls, "the environment without demucs was not rebuilt"
    assert status["installed"] is True
    assert status["modules"] == {"demucs": True, "msst": True, "psutil": True}


def test_environment_missing_psutil_is_rebuilt(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    target = runtime.data_path("environments", "cpu")
    write_fake_environment(target, ("demucs", "msst"))
    calls: list[list[str]] = []

    def run_uv(command: list[str], env: dict[str, str], cwd: Path) -> None:
        calls.append(command)
        write_fake_environment(Path(env["UV_PROJECT_ENVIRONMENT"]), ("demucs", "msst", "psutil"))

    status = create_environment("cpu", runtime=runtime, run_uv=run_uv)
    assert calls, "the environment without psutil was not rebuilt"
    assert status["modules"] == {"demucs": True, "msst": True, "psutil": True}


def test_complete_environment_is_not_rebuilt(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_fake_environment(runtime.data_path("environments", "cpu"), ("demucs", "msst", "psutil"))

    def run_uv(command: list[str], env: dict[str, str], cwd: Path) -> None:
        raise AssertionError("a complete environment must not be rebuilt")

    status = create_environment("cpu", runtime=runtime, run_uv=run_uv)
    assert status["installed"] is True
    assert status["modules"] == {"demucs": True, "msst": True, "psutil": True}


def test_tools_create_the_tools_root_on_a_fresh_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from basseparate.setup import tools as tools_mod

    monkeypatch.setattr(tools_mod, "platform_name", lambda: "linux")
    monkeypatch.setattr(tools_mod, "plugin_suffix", lambda: ".so")
    runtime = make_runtime(tmp_path)
    assert not runtime.tools_root.exists()

    def installer(active: RuntimePaths, progress, cancel) -> None:
        assert active.tools_root.is_dir()
        (active.tools_root / "sv/squashfs-root/usr/bin").mkdir(parents=True)
        (active.tools_root / "sv/squashfs-root/usr/bin/piper-vamp-simple-server").write_text("p")
        (active.tools_root / "vamp-plugins").mkdir(parents=True)
        (active.tools_root / "vamp-plugins/qm-vamp-plugins.so").write_text("p")

    result = install_tools(runtime, installer=installer)
    assert all(item["installed"] for item in result.values())


def test_tools_accept_an_injected_installer_and_status_is_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from basseparate.setup import tools as tools_mod

    monkeypatch.setattr(tools_mod, "platform_name", lambda: "linux")
    monkeypatch.setattr(tools_mod, "plugin_suffix", lambda: ".so")
    runtime = make_runtime(tmp_path)

    def installer(active: RuntimePaths, progress, cancel) -> None:
        (active.tools_root / "sv/squashfs-root/usr/bin").mkdir(parents=True)
        (active.tools_root / "sv/squashfs-root/usr/bin/piper-vamp-simple-server").write_text("p")
        (active.tools_root / "vamp-plugins").mkdir(parents=True)
        (active.tools_root / "vamp-plugins/qm-vamp-plugins.so").write_text("p")

    result = install_tools(runtime, installer=installer)
    assert all(item["installed"] for item in result.values())
    assert all(item["installed"] for item in tools_status(runtime).values())


def test_setup_state_persists_skip_under_data_root(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    store = SetupStateStore(runtime)
    assert store.load() == {}
    store.skip(True)
    assert store.path.is_relative_to(runtime.data_root)
    assert store.load()["skipped"] is True


def test_setup_service_reports_models_environments_and_readiness(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    service = SetupService(
        runtime,
        which=lambda name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )
    status = service.status()
    assert status["mode"] == "packaged"
    assert status["roots"]["models_root"] == str(runtime.data_root)
    assert set(status["environments"]) == set(available_env_variants())
    assert [model["id"] for model in status["models"]] == ["fake-model"]
    assert status["readiness"]["requires_model_choice"] is True
    assert status["readiness"]["ready"] is False
    assert status["skipped"] is False


def test_setup_status_recognizes_the_installed_shared_runtime(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_fake_environment(runtime.data_path("environments", "cpu"), ("demucs", "msst", "psutil"))
    service = SetupService(
        runtime,
        which=lambda name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )
    status = service.status()
    cpu = status["environments"]["cpu"]
    assert cpu["installed"] is True
    assert cpu["complete"] is True
    assert cpu["modules"] == {"demucs": True, "msst": True, "psutil": True}
    assert status["readiness"]["environment_ready"] is True
    assert status["readiness"]["requires_environment_repair"] is False


def test_stale_legacy_environment_is_not_ready_and_requires_repair(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    # The v0.1.0-dev managed environment had MSST but neither Demucs nor psutil.
    write_fake_environment(runtime.data_path("environments", "cpu"), ("msst",))
    state = SetupStateStore(runtime)
    state.record("environments", installed={"cpu": {"installed": True}})
    state.record("models", installed=[])
    service = SetupService(
        runtime,
        which=lambda name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )
    status = service.status()
    cpu = status["environments"]["cpu"]
    assert cpu["installed"] is True
    assert cpu["complete"] is False
    assert status["readiness"]["environment_ready"] is False
    assert status["readiness"]["environment_installed"] is True
    assert status["readiness"]["requires_environment_repair"] is True
    assert status["ready"] is False
    assert status["setup_complete"] is False


def test_complete_environment_keeps_setup_complete(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_fake_environment(runtime.data_path("environments", "cpu"), ("demucs", "msst", "psutil"))
    state = SetupStateStore(runtime)
    state.record("environments", installed={"cpu": {"installed": True}})
    state.record("models", installed=[])
    service = SetupService(
        runtime,
        which=lambda name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )
    status = service.status()
    assert status["readiness"]["environment_ready"] is True
    assert status["readiness"]["requires_environment_repair"] is False
    assert status["setup_complete"] is True


def test_environment_cancel_after_uv_removes_staging(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    state = {"cancelled": False}

    def run_uv(command: list[str], env: dict[str, str], cwd: Path) -> None:
        target = Path(env["UV_PROJECT_ENVIRONMENT"])
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "python").write_text("python", encoding="utf-8")
        state["cancelled"] = True

    with pytest.raises(SetupCancelled):
        create_environment("cpu", runtime=runtime, run_uv=run_uv, cancel=lambda: state["cancelled"])
    assert not (runtime.data_root / "environments/cpu").exists()
    assert not list((runtime.data_root / "environments").glob(".cpu.staging-*"))


def test_model_install_cancel_after_fetch_cleans_staging(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    entry = load_registry(runtime.registry_path).get("fake-model")
    state = {"cancelled": False}

    def fetch(url: str, destination: Path) -> None:
        destination.write_bytes(PAYLOAD)
        state["cancelled"] = True

    with pytest.raises(SetupCancelled):
        install_model(entry, runtime=runtime, fetch=fetch, cancel=lambda: state["cancelled"])
    assert not (runtime.models_root / "models/fake").exists()
    assert not list((runtime.models_root / "models").glob(".fake-model.staging-*"))


def test_download_resumes_an_existing_part(tmp_path: Path) -> None:
    destination = tmp_path / "artifact.bin"
    part = destination.with_name(destination.name + ".part")
    part.write_bytes(PAYLOAD[:4])
    calls: list[int] = []

    def resume(url: str, target: Path) -> None:
        offset = target.stat().st_size
        calls.append(offset)
        target.write_bytes(PAYLOAD[:offset] + PAYLOAD[offset:])

    download_verified(
        "https://example.invalid/a",
        destination,
        size_bytes=len(PAYLOAD),
        sha256=PAYLOAD_SHA,
        fetch=resume,
    )
    assert calls == [4]
    assert destination.read_bytes() == PAYLOAD


def test_checks_report_low_disk_as_not_ready(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    checks = system_checks(
        runtime,
        disk_probe=lambda _root: type("Usage", (), {"free": 1024})(),
        which=lambda _name: None,
    )
    assert checks["disk"]["ok"] is False
    assert checks["ffmpeg"]["ok"] is False


def test_download_mid_transfer_cancel_preserves_part_and_reports_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from basseparate.setup import download as download_module

    class Response:
        status = 200
        headers = {"Content-Length": "4"}

        def __init__(self) -> None:
            self.chunks = [b"ab", b"cd"]

        def read(self, _size: int) -> bytes:
            return self.chunks.pop(0) if self.chunks else b""

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

    monkeypatch.setattr(download_module.urllib.request, "urlopen", lambda *a, **k: Response())
    part = tmp_path / "artifact.part"
    progress_calls: list[tuple[int, int]] = []
    state = {"cancel": False}

    def progress(done: int, total: int) -> None:
        progress_calls.append((done, total))
        state["cancel"] = True

    with pytest.raises(SetupCancelled):
        download_module.download_file(
            "https://example.invalid/a",
            part,
            progress=progress,
            cancel=lambda: state["cancel"],
        )
    assert progress_calls == [(2, 4)]
    assert part.read_bytes() == b"ab"


def test_environment_uses_real_subprocess_runner_from_empty_root(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        'mkdir -p "$UV_PROJECT_ENVIRONMENT/bin"\n'
        'printf python > "$UV_PROJECT_ENVIRONMENT/bin/python"\n',
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)
    result = create_environment("cpu", runtime=runtime, uv=fake_uv)
    assert result["installed"] is True
    assert (runtime.data_root / "environments/cpu/bin/python").is_file()


def test_environment_mid_uv_cancel_terminates_subprocess(tmp_path: Path) -> None:
    import threading

    runtime = make_runtime(tmp_path)
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        "#!/bin/sh\n"
        'mkdir -p "$UV_PROJECT_ENVIRONMENT/bin"\n'
        'printf python > "$UV_PROJECT_ENVIRONMENT/bin/python"\n'
        "sleep 5\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)
    stop = threading.Event()
    timer = threading.Timer(0.15, stop.set)
    timer.start()
    try:
        with pytest.raises(SetupCancelled):
            create_environment("cpu", runtime=runtime, uv=fake_uv, cancel=stop.is_set)
    finally:
        timer.cancel()
    assert not (runtime.data_root / "environments/cpu").exists()
    assert not list((runtime.data_root / "environments").glob(".cpu.staging-*"))


def test_model_retry_resumes_stable_part(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    entry = load_registry(runtime.registry_path).get("fake-model")
    attempts: list[int] = []

    def fetch(url: str, destination: Path) -> None:
        offset = destination.stat().st_size if destination.exists() else 0
        attempts.append(offset)
        if len(attempts) == 1:
            destination.write_bytes(PAYLOAD[:4])
            raise DownloadError("network interrupted")
        destination.write_bytes(PAYLOAD[:offset] + PAYLOAD[offset:])

    with pytest.raises(DownloadError):
        install_model(entry, runtime=runtime, fetch=fetch)
    assert attempts == [0]
    assert install_model(entry, runtime=runtime, fetch=fetch).installed
    assert attempts == [0, 4]
    assert not (runtime.models_root / "models/.fake-model.parts").exists()


def test_default_run_uv_hides_windows_console_and_keeps_failure_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from basseparate.setup import environments

    captured: dict[str, object] = {}

    class FakeProcess:
        returncode = 1

        def __init__(self, *_args: object, **kwargs: object) -> None:
            captured.update(kwargs)
            stdout = kwargs["stdout"]
            stderr = kwargs["stderr"]
            stdout.write("uv stdout\n")  # type: ignore[union-attr]
            stderr.write("uv stderr\n")  # type: ignore[union-attr]
            stdout.flush()  # type: ignore[union-attr]
            stderr.flush()  # type: ignore[union-attr]

        def poll(self) -> int:
            return 1

        def wait(self, timeout: float | None = None) -> int:
            return 1

    sentinel = object()
    monkeypatch.setattr(
        environments,
        "hidden_process_kwargs",
        lambda: {
            "creationflags": 0x08000000,
            "startupinfo": sentinel,
        },
    )
    monkeypatch.setattr(environments.subprocess, "Popen", FakeProcess)
    with pytest.raises(Exception, match="uv stderr"):
        environments._default_run_uv(["uv", "sync"], {}, tmp_path, cancel=None, progress=None)
    assert captured["creationflags"] == 0x08000000
    assert captured["startupinfo"] is sentinel


def test_default_run_uv_cancel_terminates_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from basseparate.setup import environments

    class FakeProcess:
        returncode = 0
        terminated = False

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            if not self.terminated:
                raise environments.subprocess.TimeoutExpired("uv", 0.1)
            return 0

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.terminated = True

    state = {"cancel": False}

    def cancel() -> bool:
        state["cancel"] = True
        return True

    monkeypatch.setattr(environments.subprocess, "Popen", FakeProcess)
    with pytest.raises(SetupCancelled):
        environments._default_run_uv(["uv", "sync"], {}, tmp_path, cancel=cancel)


def test_environment_status_repairs_dangling_symlink_after_relocation(tmp_path: Path) -> None:
    from basseparate.setup import environments

    runtime = make_runtime(tmp_path)
    bundled = runtime.app_root / "python" / "bin" / "python3.11"
    bundled.parent.mkdir(parents=True, exist_ok=True)
    bundled.write_text("#!/bin/sh\n", encoding="utf-8")
    bundled.chmod(0o755)

    target = runtime.data_path("environments", "cpu")
    (target / "bin").mkdir(parents=True)
    gone = tmp_path / "Volumes" / "PALM" / "python" / "bin" / "python3.11"
    (target / "bin" / "python").symlink_to(gone)
    (target / "bin" / "python3").symlink_to(gone)
    (target / "pyvenv.cfg").write_text(
        f"home = {gone.parent}\nversion_info = 3.11.15\n", encoding="utf-8"
    )
    site_packages = target / "lib" / "python3.11" / "site-packages"
    for mod in ("demucs", "msst", "psutil"):
        (site_packages / mod).mkdir(parents=True)
        (site_packages / mod / "__init__.py").write_text("", encoding="utf-8")

    status = environments.environment_status("cpu", runtime)
    assert status["installed"] is True
    assert status["complete"] is True
    assert (target / "bin" / "python").resolve() == bundled.resolve()
    assert f"home = {bundled.parent}" in (target / "pyvenv.cfg").read_text(encoding="utf-8")


def test_environment_status_marks_unrepairable_dangling_symlink_incomplete(
    tmp_path: Path,
) -> None:
    from basseparate.setup import environments

    runtime = make_runtime(tmp_path)
    bundled = runtime.app_root / "python" / "bin" / "python3.11"
    bundled.parent.mkdir(parents=True, exist_ok=True)
    bundled.write_text("#!/bin/sh\n", encoding="utf-8")

    target = runtime.data_path("environments", "cpu")
    (target / "bin").mkdir(parents=True)
    gone = tmp_path / "old-app" / "python" / "bin" / "python3.10"
    (target / "bin" / "python").symlink_to(gone)
    (target / "pyvenv.cfg").write_text(
        f"home = {gone.parent}\nversion_info = 3.10.14\n", encoding="utf-8"
    )

    status = environments.environment_status("cpu", runtime)
    assert status["installed"] is True
    assert status["complete"] is False


def test_environment_status_repairs_symlink_while_old_bundle_still_exists(
    tmp_path: Path,
) -> None:
    """Regression for F7: relocating PALM.app while an old copy exists still repoints venv."""
    from basseparate.setup import environments

    runtime = make_runtime(tmp_path)
    bundled = runtime.app_root / "python" / "bin" / "python3.11"
    bundled.parent.mkdir(parents=True, exist_ok=True)
    bundled.write_text("#!/bin/sh\n", encoding="utf-8")
    bundled.chmod(0o755)

    old_dmg_python = tmp_path / "Volumes" / "PALM" / "python" / "bin" / "python3.11"
    old_dmg_python.parent.mkdir(parents=True, exist_ok=True)
    old_dmg_python.write_text("#!/bin/sh\n", encoding="utf-8")
    old_dmg_python.chmod(0o755)

    target = runtime.data_path("environments", "cpu")
    (target / "bin").mkdir(parents=True)
    (target / "bin" / "python3.11").symlink_to(old_dmg_python)
    (target / "bin" / "python3").symlink_to("python3.11")
    (target / "bin" / "python").symlink_to("python3")
    (target / "pyvenv.cfg").write_text(
        f"home = {old_dmg_python.parent}\nversion_info = 3.11.15\n", encoding="utf-8"
    )
    site_packages = target / "lib" / "python3.11" / "site-packages"
    for mod in ("demucs", "msst", "psutil"):
        (site_packages / mod).mkdir(parents=True)
        (site_packages / mod / "__init__.py").write_text("", encoding="utf-8")

    # Even while old_dmg_python still exists on disk, repair must repoint to bundled.
    status = environments.environment_status("cpu", runtime)
    assert status["installed"] is True
    assert status["complete"] is True
    for name in ("python", "python3", "python3.11"):
        assert (target / "bin" / name).resolve() == bundled.resolve()
    assert f"home = {bundled.parent}" in (target / "pyvenv.cfg").read_text(encoding="utf-8")
    # Second call is a clean idempotent no-op.
    assert environments.repair_relocated_venv(target, bundled) is False


def test_post_setup_low_disk_keeps_ready_true_while_reporting_disk_warning(
    tmp_path: Path,
) -> None:
    """Regression for F4: dropping below 5 GiB after setup must not reopen Setup Wizard."""
    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    write_fake_environment(runtime.data_path("environments", "cpu"), ("demucs", "msst", "psutil"))
    entry = load_registry(runtime.registry_path).get("fake-model")
    install_model(
        entry,
        runtime=runtime,
        fetch=fake_fetch({"https://example.invalid/model-0.ckpt": PAYLOAD}),
    )
    service = SetupService(
        runtime,
        which=lambda name: f"/usr/bin/{name}" if name in {"ffmpeg", "ffprobe"} else None,
        disk_probe=lambda _root: type("Usage", (), {"free": 2 * 1024**3})(),
    )
    status = service.status()
    assert status["checks"]["disk"]["ok"] is False
    assert status["readiness"]["checks_ok"] is False
    assert status["readiness"]["environment_ready"] is True
    assert status["readiness"]["model_ready"] is True
    assert status["ready"] is True
    assert status["readiness"]["ready"] is True


def test_download_verified_discards_corrupt_or_oversize_part_before_fetch(
    tmp_path: Path,
) -> None:
    """Regression for P3-4: stale full-size or oversize .part recovers in one call."""
    destination = tmp_path / "model.ckpt"
    part = destination.with_name("model.ckpt.part")

    # Case 1: full-size .part with wrong hash.
    part.write_bytes(b"X" * len(PAYLOAD))
    seen_exists: list[bool] = []

    def fetch_once(_url: str, target: Path) -> None:
        seen_exists.append(target.exists())
        target.write_bytes(PAYLOAD)

    result = download_verified(
        "https://example.invalid/model.ckpt",
        destination,
        size_bytes=len(PAYLOAD),
        sha256=PAYLOAD_SHA,
        fetch=fetch_once,
    )
    assert result == destination
    assert seen_exists == [False]
    assert destination.read_bytes() == PAYLOAD

    # Case 2: oversize .part is also removed before fetch.
    destination.unlink()
    part.write_bytes(PAYLOAD + b"extra")
    seen_exists.clear()
    download_verified(
        "https://example.invalid/model.ckpt",
        destination,
        size_bytes=len(PAYLOAD),
        sha256=PAYLOAD_SHA,
        fetch=fetch_once,
    )
    assert seen_exists == [False]
    assert destination.read_bytes() == PAYLOAD


def test_download_file_restarts_cleanly_on_http_416(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for P3-4: download_file retries from offset 0 when Range returns 416."""
    import io
    import urllib.error
    import urllib.request

    from basseparate.setup import download as download_mod

    part = tmp_path / "model.ckpt.part"
    part.write_bytes(b"stale-partial-bytes")
    seen_ranges: list[str | None] = []

    class FakeResponse(io.BytesIO):
        status = 200
        headers = {"Content-Length": str(len(PAYLOAD))}

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            self.close()

    def fake_urlopen(request: urllib.request.Request, **_kwargs: object) -> FakeResponse:
        rng = request.get_header("Range")
        seen_ranges.append(rng)
        if rng is not None:
            raise urllib.error.HTTPError(
                request.full_url,
                416,
                "Range Not Satisfiable",
                hdrs={},
                fp=None,  # type: ignore[arg-type]
            )
        return FakeResponse(PAYLOAD)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    download_mod.download_file("https://example.invalid/model.ckpt", part)
    assert seen_ranges == [f"bytes={len(b'stale-partial-bytes')}-", None]
    assert part.read_bytes() == PAYLOAD


def test_packaged_macos_install_tools_refuses_unverified_dmg_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Packaged macOS builds must use bundled Sonic/Vamp and never mount unverified DMGs."""
    from basseparate.setup import tools as tools_mod
    from basseparate.setup.errors import SetupInstallError

    runtime = make_runtime(tmp_path)
    monkeypatch.setattr(tools_mod, "platform_name", lambda: "macos")
    monkeypatch.setattr(
        tools_mod,
        "install_platform_tools",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("packaged macOS must not invoke DMG download fallback")
        ),
    )
    with pytest.raises(SetupInstallError, match="bundled arm64 Sonic Annotator"):
        install_tools(runtime)


def test_download_file_retries_with_system_truststore_on_tls_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F5 & M5: native OS truststore SSLContext fallback handles custom CAs."""
    import io
    import ssl
    import urllib.error
    import urllib.request

    import truststore

    from basseparate.setup import download as download_mod

    # Real _system_ssl_context returns a truststore.SSLContext (no raw security dump).
    monkeypatch.setattr(download_mod, "_SYSTEM_SSL_PROBED", False)
    monkeypatch.setattr(download_mod, "_SYSTEM_SSL_CONTEXT", None)
    real_ctx = download_mod._system_ssl_context()
    assert isinstance(real_ctx, truststore.SSLContext)

    fake_ctx = ssl.create_default_context()
    seen_contexts: list[object] = []

    class FakeResponse(io.BytesIO):
        status = 200
        headers = {"Content-Length": str(len(PAYLOAD))}

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            self.close()

    def fake_urlopen(_request: urllib.request.Request, **kwargs: object) -> FakeResponse:
        ctx = kwargs.get("context")
        seen_contexts.append(ctx)
        if ctx is None:
            raise urllib.error.URLError(ssl.SSLCertVerificationError("UnknownIssuer"))
        return FakeResponse(PAYLOAD)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(download_mod, "_system_ssl_context", lambda: fake_ctx)
    part = tmp_path / "model.ckpt.part"
    download_mod.download_file("https://example.invalid/model.ckpt", part)
    assert seen_contexts == [None, fake_ctx]
    assert part.read_bytes() == PAYLOAD

    # When no system certs help, surface an actionable Keychain / SSL_CERT_FILE message.
    monkeypatch.setattr(download_mod, "_system_ssl_context", lambda: None)
    with pytest.raises(DownloadError, match="Keychain Access"):
        download_mod.download_file("https://example.invalid/model.ckpt", tmp_path / "fail.part")


def test_cleanup_abandoned_staging_removes_staging_and_restores_orphan_backup(
    tmp_path: Path,
) -> None:
    """Regression for F6 & M2: cleans real packaged models/<id> staging and restores backups."""
    from basseparate.setup.recovery import cleanup_abandoned_staging

    runtime = make_runtime(tmp_path)
    env_staging = runtime.environments_root / ".cpu.staging-deadbeef"
    env_staging.mkdir(parents=True)
    (env_staging / "file.bin").write_bytes(b"123")

    # Real packaged models live under <data_root>/models/<id> (runtime.models_root == data_root).
    real_models_dir = runtime.models_root / "models"
    model_staging = real_models_dir / ".htdemucs_ft.staging-abc"
    model_staging.mkdir(parents=True)

    # Orphaned backup whose real target is missing must be restored under models/<id>.
    orphan_backup = real_models_dir / ".bs-roformer-sw.backup-4242"
    orphan_backup.mkdir(parents=True)
    (orphan_backup / "weights.ckpt").write_bytes(b"model-data")

    # Redundant backup whose real target already exists must be removed.
    existing_target = real_models_dir / "scnet-xl-ihf"
    existing_target.mkdir(parents=True)
    (existing_target / "weights.ckpt").write_bytes(b"new-model")
    redundant_backup = real_models_dir / ".scnet-xl-ihf.backup-4242"
    redundant_backup.mkdir(parents=True)

    # Hidden stem staging dir removed, valid stem cache preserved.
    stem_staging = runtime.data_root / "stems" / ".deadbeef.tmp"
    stem_staging.mkdir(parents=True)
    valid_stem = runtime.data_root / "stems" / "deadbeef"
    valid_stem.mkdir(parents=True)
    (valid_stem / "stems.json").write_text("{}", encoding="utf-8")

    # Resumable model .part file preserved.
    resumable_part = runtime.caches_root / "model-parts" / "fake" / "w.ckpt.part"
    resumable_part.parent.mkdir(parents=True)
    resumable_part.write_bytes(b"partial")

    counts = cleanup_abandoned_staging(runtime)
    assert counts == {
        "removed_env_staging": 1,
        "removed_model_staging": 1,
        "restored_model_backups": 1,
        "removed_model_backups": 1,
        "removed_stem_staging": 1,
    }
    assert not env_staging.exists()
    assert not model_staging.exists()
    assert not orphan_backup.exists()
    assert (real_models_dir / "bs-roformer-sw" / "weights.ckpt").read_bytes() == b"model-data"
    assert not redundant_backup.exists()
    assert (existing_target / "weights.ckpt").read_bytes() == b"new-model"
    assert not stem_staging.exists()
    assert (valid_stem / "stems.json").is_file()
    assert resumable_part.read_bytes() == b"partial"


def test_create_environment_pins_macos_12_target_on_apple_silicon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for L1: macOS arm64 inference envs pin MACOSX_DEPLOYMENT_TARGET=12.0."""
    from basseparate.setup import environments as env_mod

    runtime = make_runtime(tmp_path)
    (runtime.analysis_dir / "envs" / "cpu-macos").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(env_mod, "MACOS", True)
    monkeypatch.setattr(env_mod.platform, "machine", lambda: "arm64")

    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake_uv(command: list[str], env: dict[str, str], _cwd: Path) -> None:
        seen.append((command, env))
        target = Path(env["UV_PROJECT_ENVIRONMENT"])
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "python").write_text("python", encoding="utf-8")

    create_environment("cpu", runtime=runtime, run_uv=fake_uv)
    assert len(seen) == 1
    cmd, env = seen[0]
    assert env["MACOSX_DEPLOYMENT_TARGET"] == "12.0"
    assert "--python-platform" in cmd
    assert cmd[cmd.index("--python-platform") + 1] == "aarch64-apple-darwin"


def test_setup_routes_deduplicate_active_jobs_by_kind(tmp_path: Path) -> None:
    """Regression for M3: concurrent setup requests reuse the active job instead of duplicating."""
    import threading

    from fastapi.testclient import TestClient

    from basseparate.app import create_app
    from basseparate.config import Settings

    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    started = threading.Event()
    release = threading.Event()
    calls: list[int] = []

    service = SetupService(
        runtime,
        which=lambda _name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )

    def slow_env_job(_context: object, _params: object) -> dict[str, object]:
        calls.append(1)
        started.set()
        release.wait(timeout=5.0)
        return {"ok": True}

    service.install_environments_job = slow_env_job  # type: ignore[method-assign]
    settings = Settings(data_dir=runtime.data_root, web_dir=tmp_path / "dist")
    app = create_app(settings, setup_service=service)
    try:
        with TestClient(app) as client:
            first = client.post(
                "/api/setup/environments",
                json={"variant": "cpu", "accept_licenses": True},
            )
            assert first.status_code == 202
            assert started.wait(timeout=2.0)

            second = client.post(
                "/api/setup/environments",
                json={"variant": "cpu", "accept_licenses": True},
            )
            assert second.status_code == 202
            assert second.json()["id"] == first.json()["id"]
            assert len(calls) == 1

            # Differing parameters for the same active job kind return 409 Conflict (F4).
            conflict = client.post(
                "/api/setup/environments",
                json={"variant": "cpu", "offline": True, "accept_licenses": True},
            )
            assert conflict.status_code == 409
            assert "already in progress" in conflict.json()["detail"].lower()
    finally:
        release.set()


def test_setup_models_route_rejects_conflicting_model_selection_with_409(tmp_path: Path) -> None:
    """Regression for F4: second window selecting a different model gets 409, not silent attach."""
    import threading

    from fastapi.testclient import TestClient

    from basseparate.app import create_app
    from basseparate.config import Settings

    runtime = make_runtime(tmp_path)
    write_registry(runtime, files=2)
    started = threading.Event()
    release = threading.Event()

    service = SetupService(
        runtime,
        which=lambda _name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )

    def slow_models_job(_context: object, _params: object) -> dict[str, object]:
        started.set()
        release.wait(timeout=5.0)
        return {"ok": True}

    service.install_models_job = slow_models_job  # type: ignore[method-assign]
    settings = Settings(data_dir=runtime.data_root, web_dir=tmp_path / "dist")
    app = create_app(settings, setup_service=service)
    try:
        with TestClient(app) as client:
            first = client.post(
                "/api/setup/models",
                json={
                    "model_ids": ["fake-model"],
                    "accepted_model_ids": ["fake-model"],
                    "accept_licenses": True,
                },
            )
            assert first.status_code == 202
            assert started.wait(timeout=2.0)

            same = client.post(
                "/api/setup/models",
                json={
                    "model_ids": ["fake-model"],
                    "accepted_model_ids": ["fake-model"],
                    "accept_licenses": True,
                },
            )
            assert same.status_code == 202
            assert same.json()["id"] == first.json()["id"]

            different = client.post(
                "/api/setup/models",
                json={
                    "model_ids": ["fake-model-1"],
                    "accepted_model_ids": ["fake-model-1"],
                    "accept_licenses": True,
                },
            )
            assert different.status_code == 409
            assert "already in progress" in different.json()["detail"].lower()
    finally:
        release.set()


def test_source_mode_separation_falls_back_to_setup_managed_env(tmp_path: Path) -> None:
    """Regression for F2: source-mode demucs/msst resolve Setup-managed <data_root>/environments."""
    from basseparate.stems import separation_setup_problem

    app = tmp_path / "app"
    data = tmp_path / "data"
    (app / "analysis").mkdir(parents=True)
    (app / "analysis" / "separate_track.py").write_text("# worker\n", encoding="utf-8")
    (app / "analysis" / "separate_msst.py").write_text("# worker\n", encoding="utf-8")
    runtime = RuntimePaths.from_environment(mode="source", app_root=app, data_root=data)
    write_registry(runtime)
    managed = runtime.data_path("environments", "cpu")
    write_fake_environment(managed, ("demucs", "msst", "psutil"))
    managed_python = managed / "bin" / "python"
    managed_python.chmod(0o755)

    assert runtime.demucs_python == managed_python
    assert runtime.msst_python == managed_python
    entry = load_registry(runtime.registry_path).get("fake-model")
    assert separation_setup_problem(runtime, entry) is None


def test_intel_macos_rejected_for_managed_env_and_media_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F2: Intel x86_64 Macs get an explicit Apple Silicon error."""
    from basseparate import platform_support
    from basseparate.setup import environments as env_mod
    from basseparate.setup import media_tools
    from basseparate.setup.errors import SetupInstallError

    runtime = make_runtime(tmp_path)
    monkeypatch.setattr(env_mod, "MACOS", True)
    monkeypatch.setattr(env_mod.platform, "machine", lambda: "x86_64")
    with pytest.raises(SetupInstallError, match="Apple Silicon"):
        create_environment("cpu", runtime=runtime)

    monkeypatch.setattr(platform_support, "MACOS", True)
    monkeypatch.setattr(media_tools.platform_module, "machine", lambda: "x86_64")
    with pytest.raises(SetupInstallError, match="Apple Silicon"):
        media_tools.install_media_tools(runtime, platform="macos")


def test_default_run_uv_includes_quarantine_hint_and_multiline_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F3: uv Popen OSError and -9 failures include xattr hint and full error."""
    from basseparate import platform_support
    from basseparate.setup import environments as env_mod
    from basseparate.setup.errors import SetupInstallError

    monkeypatch.setattr(platform_support, "MACOS", True)

    def raise_perm(*_args: object, **_kwargs: object) -> object:
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(env_mod.subprocess, "Popen", raise_perm)
    with pytest.raises(SetupInstallError, match="xattr -dr com.apple.quarantine"):
        env_mod._default_run_uv(
            ["/Applications/PALM.app/Contents/Resources/app/bin/uv"], {}, tmp_path
        )

    class KilledProcess:
        returncode = -9

        def __init__(self, *_args: object, **kwargs: object) -> None:
            stderr = kwargs["stderr"]
            stderr.write("error: Failed to resolve\n  Caused by: tls handshake failed\n")  # type: ignore[union-attr]
            stderr.flush()  # type: ignore[union-attr]

        def poll(self) -> int:
            return -9

        def wait(self, timeout: float | None = None) -> int:
            return -9

    monkeypatch.setattr(env_mod.subprocess, "Popen", KilledProcess)
    with pytest.raises(SetupInstallError) as exc_info:
        env_mod._default_run_uv(
            ["/Applications/PALM.app/Contents/Resources/app/bin/uv", "sync"], {}, tmp_path
        )
    message = str(exc_info.value)
    assert "error: Failed to resolve" in message
    assert "Caused by: tls handshake failed" in message
    assert "xattr -dr com.apple.quarantine" in message


def test_setup_routes_reject_reattach_to_cancelling_job_with_409(tmp_path: Path) -> None:
    """Regression for F4: submitting while an active job is cancelling returns 409, not 202."""
    import threading

    from fastapi.testclient import TestClient

    from basseparate.app import create_app
    from basseparate.config import Settings

    runtime = make_runtime(tmp_path)
    write_registry(runtime)
    started = threading.Event()
    release = threading.Event()

    service = SetupService(
        runtime,
        which=lambda _name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )

    def slow_models_job(_context: object, _params: object) -> dict[str, object]:
        started.set()
        release.wait(timeout=5.0)
        return {"ok": True}

    service.install_models_job = slow_models_job  # type: ignore[method-assign]
    settings = Settings(data_dir=runtime.data_root, web_dir=tmp_path / "dist")
    app = create_app(settings, setup_service=service)
    payload = {
        "model_ids": ["fake-model"],
        "accepted_model_ids": ["fake-model"],
        "accept_licenses": True,
    }
    try:
        with TestClient(app) as client:
            first = client.post("/api/setup/models", json=payload)
            assert first.status_code == 202
            job_id = first.json()["id"]
            assert started.wait(timeout=2.0)

            cancel = client.post(f"/api/jobs/{job_id}/cancel")
            assert cancel.status_code == 200

            # Even with identical parameters, retrying during teardown must not attach to dying job.
            retry = client.post("/api/setup/models", json=payload)
            assert retry.status_code == 409
            assert "cancelling" in retry.json()["detail"].lower()
    finally:
        release.set()


def test_checks_and_separation_honor_explicit_data_root_without_env_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F3: --data-root is respected without BASSEPARATE_DATA_DIR/PALM_DATA_DIR."""
    from basseparate import stems

    monkeypatch.delenv("BASSEPARATE_DATA_DIR", raising=False)
    monkeypatch.delenv("PALM_DATA_DIR", raising=False)
    monkeypatch.delenv("PALM_FFMPEG", raising=False)
    monkeypatch.delenv("BASSEPARATE_FFMPEG", raising=False)
    monkeypatch.delenv("PALM_FFPROBE", raising=False)
    monkeypatch.delenv("BASSEPARATE_FFPROBE", raising=False)

    app = tmp_path / "app"
    data = tmp_path / "custom-data"
    (app / "analysis").mkdir(parents=True)
    (app / "analysis" / "separate_track.py").write_text("# worker\n", encoding="utf-8")
    (app / "analysis" / "separate_msst.py").write_text("# worker\n", encoding="utf-8")
    runtime = RuntimePaths.from_environment(mode="source", app_root=app, data_root=data)

    # Managed FFmpeg/FFprobe inside custom data_root are detected by system_checks without PATH.
    media_dir = data / "tools" / "ffmpeg"
    media_dir.mkdir(parents=True)
    for tool in ("ffmpeg", "ffprobe"):
        binary = media_dir / tool
        binary.write_text("#!/bin/sh\n", encoding="utf-8")
        binary.chmod(0o755)
    checks = system_checks(
        runtime,
        which=lambda _name: None,
        disk_probe=lambda _root: type("Usage", (), {"free": 10 * 1024**3})(),
    )
    assert checks["ffmpeg"]["ok"] is True
    assert checks["ffmpeg"]["path"] == str(media_dir / "ffmpeg")
    assert checks["ffprobe"]["ok"] is True
    assert checks["ffprobe"]["path"] == str(media_dir / "ffprobe")

    # worker_command with explicit runtime uses <data_root>/environments/cpu without env vars.
    write_registry(runtime)
    managed = runtime.data_path("environments", "cpu")
    write_fake_environment(managed, ("demucs", "msst", "psutil"))
    managed_py = managed / "bin" / "python"
    managed_py.chmod(0o755)
    entry = load_registry(runtime.registry_path).get("fake-model")
    cmd = stems.worker_command(
        entry,
        pcm_path=tmp_path / "in.f32",
        stage=tmp_path / "stage",
        sample_rate=48000,
        channels=2,
        device="cpu",
        cancel_path=tmp_path / "cancel.flag",
        runtime=runtime,
    )
    assert cmd[0] == str(managed_py)
