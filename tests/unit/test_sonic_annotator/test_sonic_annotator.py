"""Sonic Annotator discovery, CSV parsing, process control and path handling."""

from __future__ import annotations

import json
import stat
import struct
import threading
from pathlib import Path

import numpy as np
import pytest

from basseparate import features, sonic_annotator
from basseparate.config import RuntimePaths
from basseparate.sonic_annotator import (
    SonicAnnotatorBackend,
    SonicAnnotatorUnavailable,
    SonicCancelled,
    SonicCommandError,
    SonicParseError,
    SonicPluginError,
    SonicTimeout,
    parse_csv_features,
    write_float_wav,
)

FAKE = """#!/usr/bin/env python3
import json
import os
import struct
import sys
import time

args = sys.argv[1:]
if "--list" in args:
    print("vamp:embed-07-8888130:chordino:simplechord")
    print("vamp:qm-vamp-plugins:qm-keydetector:key")
    print("vamp:qm-vamp-plugins:qm-keydetector:tonic")
    print("vamp:qm-vamp-plugins:qm-keydetector:mode")
    print("vamp:qm-vamp-plugins:qm-barbeattracker:beats")
    print("vamp:qm-vamp-plugins:qm-barbeattracker:bars")
    print("vamp:embed-12-10378903:qm-barbeattracker:beats")
    print("vamp:embed-12-10378903:qm-barbeattracker:bars")
    if os.environ.get("FAKE_MISSING"):
        sys.exit(0)
    sys.exit(0)

if "-s" in args:
    target_transform = args[args.index("-s") + 1]
    print("vamp:plugin_version " + chr(34) * 3 + "5" + chr(34) * 3)
    if "qm-barbeattracker" in target_transform:
        output_id = target_transform.rsplit(":", 1)[-1]
        print(':transform_plugin a vamp:Plugin ; vamp:identifier "qm-barbeattracker" .')
        print(
            'vamp:parameter_binding [ vamp:parameter [ vamp:identifier "bpb" ] ; '
            'vamp:value "4"^^xsd:float ; ] ;'
        )
        print(f'vamp:output [ vamp:identifier "{output_id}" ] .')
    else:
        print(':transform_plugin a vamp:Plugin ; vamp:identifier "chordino" .')
        print('vamp:parameter [ vamp:identifier "boostn" ] ;')
        print('vamp:value "0.1"^^xsd:float ;')
    sys.exit(0)
output = args[args.index("--csv-one-file") + 1]
if "-t" in args:
    ttl = __import__("pathlib").Path(args[args.index("-t") + 1]).read_text(encoding="utf-8")
    if "chordino" in ttl:
        transform = "custom:simplechord"
    elif 'vamp:identifier "bars"' in ttl:
        transform = "custom:bars"
    elif 'vamp:identifier "beats"' in ttl:
        transform = "custom:beats"
    else:
        transform = "custom"
else:
    transform = args[args.index("-d") + 1]
audio = args[-1]
with open(audio, "rb") as handle:
    header = handle.read(44)
wave_format, channels, rate, _, _, bits = struct.unpack("<HHIIHH", header[20:36])
frames = (os.path.getsize(audio) - 44) // max(1, channels * bits // 8)
log = os.environ.get("FAKE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "args": args,
            "transform": transform,
            "ttl": ttl if "-t" in args else None,
            "audio": audio,
            "frames": frames,
            "format": wave_format,
            "bits": bits,
            "channels": channels,
        }) + "\\n")
if os.environ.get("FAKE_SLEEP"):
    time.sleep(float(os.environ["FAKE_SLEEP"]))
if os.environ.get("FAKE_BAD"):
    Path = __import__("pathlib").Path
    Path(output).write_text("not,a,valid,row\\n", encoding="utf-8")
    sys.exit(0)
if transform.endswith(":simplechord"):
    text = '0.0,"N"\\n0.5,"C"\\n'
elif transform.endswith(":key"):
    text = '0.0,1,"C major"\\n'
elif transform.endswith(":tonic"):
    text = '0.0,1,"C"\\n'
elif transform.endswith(":mode"):
    text = '0.0,0,"Major"\\n'
elif transform.endswith(":beats"):
    text = '0.5,"1"\\n1.0,"2"\\n'
elif transform.endswith(":bars"):
    text = '0.5,"1"\\n'
else:
    text = ""
Path = __import__("pathlib").Path
Path(output).write_text(text, encoding="utf-8")
"""


def fake_binary(tmp_path: Path, name: str = "sonic") -> Path:
    binary = tmp_path / name
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_text(FAKE, encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


def test_chordino_transform_calibrates_host_skeleton() -> None:
    from basseparate.sonic_annotator import _chordino_transform

    skeleton = (
        ":transform a vamp:Transform ;\n"
        "    vamp:plugin <http://vamp-plugins.org/rdf/plugins/nnls-chroma#chordino> ;\n"
        "    vamp:parameter_binding [\n"
        '        vamp:parameter [ vamp:identifier "boostn" ] ;\n'
        '        vamp:value "0.1"^^xsd:float ;\n'
        "    ] ;\n"
        "    vamp:output <http://vamp-plugins.org/rdf/plugins/"
        "nnls-chroma#chordino_output_simplechord> .\n"
    )
    ttl = _chordino_transform(skeleton)
    assert 'vamp:value "0.2"^^xsd:float' in ttl
    assert "nnls-chroma#chordino>" in ttl
    assert "nnls-chroma#chordino_output_simplechord>" in ttl


def test_float_wav_header_is_ieee_float_32_mono(tmp_path: Path) -> None:
    path = tmp_path / "x.wav"
    write_float_wav(path, np.zeros(4, dtype=np.float32), 48000)
    data = path.read_bytes()
    assert data[:4] == b"RIFF"
    assert struct.unpack("<H", data[20:22])[0] == 3
    assert struct.unpack("<H", data[22:24])[0] == 1
    assert struct.unpack("<I", data[24:28])[0] == 48000
    assert struct.unpack("<H", data[34:36])[0] == 32
    assert len(data) == 44 + 4 * 4


def test_discovery_resolves_semantic_plugins_not_library_filenames(tmp_path: Path) -> None:
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))
    plugins = backend.discover_plugins()
    assert plugins.chord.transform == "vamp:embed-07-8888130:chordino:simplechord"
    assert plugins.key.transform == "vamp:qm-vamp-plugins:qm-keydetector:key"
    assert plugins.beats.transform == "vamp:qm-vamp-plugins:qm-barbeattracker:beats"
    assert plugins.bars.transform == "vamp:qm-vamp-plugins:qm-barbeattracker:bars"


def test_analyze_pads_only_with_lead_and_writes_csv_arguments(tmp_path: Path) -> None:
    binary = fake_binary(tmp_path)
    backend = SonicAnnotatorBackend(binary=binary, plugin_paths=(tmp_path,))
    result = backend.analyze(
        np.arange(100, dtype=np.float32),
        sample_rate=10,
        bpb=4,
        lead_in_seconds=0.5,
        specs=features.plugin_specs(4),
    )
    assert set(result.features) == {
        features.CHORD_PLUGIN,
        features.KEY_PLUGIN,
        features.BEAT_PLUGIN,
    }
    assert result.features[features.CHORD_PLUGIN][features.CHORD_OUTPUT][0]["label"] == "N"
    assert result.features[features.BEAT_PLUGIN][features.BARS_OUTPUT][0]["label"] == "1"
    # Frames and format are asserted in the logged run below.


def test_analyze_uses_lead_and_tail_padding_for_beats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    binary = fake_binary(tmp_path)
    backend = SonicAnnotatorBackend(binary=binary, plugin_paths=(tmp_path,))
    backend.analyze(
        np.zeros(100, dtype=np.float32),
        sample_rate=10,
        bpb=4,
        lead_in_seconds=0.5,
        specs=features.plugin_specs(4),
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    by_transform = {call["transform"].rsplit(":", 1)[-1]: call for call in calls}
    assert by_transform["simplechord"]["frames"] == 100
    assert by_transform["key"]["frames"] == 100
    assert by_transform["tonic"]["frames"] == 100
    assert by_transform["mode"]["frames"] == 100
    assert by_transform["beats"]["frames"] == 100 + 5 + 20
    assert by_transform["bars"]["frames"] == 100 + 5 + 20
    assert by_transform["simplechord"]["format"] == 3
    assert by_transform["simplechord"]["bits"] == 32
    assert by_transform["simplechord"]["channels"] == 1


def test_no_lead_means_no_tail_padding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))
    backend.analyze(
        np.zeros(100, dtype=np.float32),
        sample_rate=10,
        bpb=4,
        lead_in_seconds=0.0,
        specs=features.plugin_specs(4),
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert next(call for call in calls if call["transform"].endswith(":beats"))["frames"] == 100


def test_header_and_headerless_csv_parsing(tmp_path: Path) -> None:
    header = tmp_path / "header.csv"
    header.write_text("time,values,label\n1.25,1,C major\n", encoding="utf-8")
    rows = parse_csv_features(header, default_columns=("time", "values", "label"))
    assert rows[0].time_seconds == 1.25
    assert rows[0].values == (1.0,)
    assert rows[0].label == "C major"
    headerless = tmp_path / "plain.csv"
    headerless.write_text('2.0,"C"\n', encoding="utf-8")
    rows = parse_csv_features(headerless, default_columns=("time", "label"))
    assert rows[0].label == "C"
    with pytest.raises(SonicParseError, match="expected 2 columns"):
        bad = tmp_path / "bad.csv"
        bad.write_text("1.0,2.0,3.0,4.0\n", encoding="utf-8")
        parse_csv_features(bad, default_columns=("time", "label"))


def test_platform_binary_and_plugins_resolve_under_writable_tools_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    assert sonic_annotator is not None
    for platform, executable_name in (
        ("win32", "sonic-annotator.exe"),
        ("darwin", "sonic-annotator"),
    ):
        data = tmp_path / platform / "data"
        app = tmp_path / platform / "app"
        if platform == "win32":
            executable = app / "tools" / "sonic-annotator" / executable_name
            plugins = app / "tools" / "vamp-plugins"
        else:
            executable = data / "tools" / "sonic-annotator-1.7.0" / executable_name
            plugins = data / "tools" / "vamp-plugins"
        executable.parent.mkdir(parents=True)
        executable.write_text("binary", encoding="utf-8")
        executable.chmod(0o755)
        runtime = RuntimePaths(mode="packaged", app_root=app, data_root=data)
        monkeypatch.setattr(sonic_annotator, "runtime_paths", lambda runtime=runtime: runtime)
        monkeypatch.setattr(sonic_annotator, "sys", SimpleNamespace(platform=platform))
        backend = SonicAnnotatorBackend()
        try:
            assert backend.binary == executable
            assert plugins in backend.plugin_paths
            assert backend.tools_root == data / "tools"
            from basseparate.setup.tools import tool_paths

            setup_binary, setup_plugin = tool_paths(
                runtime, platform="windows" if platform == "win32" else "macos"
            )
            assert backend.binary == setup_binary
            assert setup_plugin.parent in backend.plugin_paths
        finally:
            backend.close()


def test_missing_bundled_windows_tools_are_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    runtime = RuntimePaths(mode="packaged", app_root=app, data_root=data)
    monkeypatch.setattr(sonic_annotator, "runtime_paths", lambda runtime=runtime: runtime)
    monkeypatch.setattr(
        sonic_annotator, "sys", __import__("types").SimpleNamespace(platform="win32")
    )
    backend = SonicAnnotatorBackend()
    try:
        assert backend.binary == data / "tools" / "sonic-annotator-1.7.0" / "sonic-annotator.exe"
        assert not backend.binary.exists()
        assert backend.plugin_paths[0] == app / "tools" / "vamp-plugins"
        with pytest.raises(SonicAnnotatorUnavailable, match="not installed.*PALM Setup"):
            backend.discover_plugins()
    finally:
        backend.close()


def test_missing_plugins_and_binary_are_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))
    monkeypatch.setenv("FAKE_MISSING", "1")
    # The fake list still has all plugins; this test verifies the missing binary path.
    backend.binary = tmp_path / "does-not-exist"
    with pytest.raises(SonicAnnotatorUnavailable, match="not installed.*PALM Setup"):
        backend.discover_plugins()
    binary = fake_binary(tmp_path / "other")
    missing = SonicAnnotatorBackend(binary=binary, plugin_paths=(tmp_path,))
    missing._resolved = None
    # Replace the list output by running a small wrapper is overkill; use a
    # backend whose binary is a shell script printing only one plugin.
    only = tmp_path / "only.sh"
    only.write_text(
        '#!/bin/sh\nprintf "vamp:qm-vamp-plugins:qm-keydetector:key\\n"\n', encoding="utf-8"
    )
    only.chmod(0o755)
    with pytest.raises(SonicPluginError, match="Vamp Plugin Pack"):
        SonicAnnotatorBackend(binary=only, plugin_paths=(tmp_path,)).discover_plugins()


def test_malformed_csv_raises_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_BAD", "1")
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))
    with pytest.raises(SonicParseError, match="unrecognized header|expected"):
        backend.analyze(
            np.zeros(100, dtype=np.float32),
            sample_rate=10,
            bpb=4,
            lead_in_seconds=0.0,
            specs=features.plugin_specs(4),
        )


def test_timeout_terminates_the_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_SLEEP", "5")
    backend = SonicAnnotatorBackend(
        binary=fake_binary(tmp_path), plugin_paths=(tmp_path,), timeout_seconds=0.1
    )
    with pytest.raises(SonicTimeout, match="timed out"):
        backend.analyze(
            np.zeros(100, dtype=np.float32),
            sample_rate=10,
            bpb=4,
            lead_in_seconds=0.0,
            specs=features.plugin_specs(4),
        )


def test_cancellation_terminates_the_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_SLEEP", "5")
    cancelled = threading.Event()
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))

    def progress(fraction: float, message: str) -> None:
        if fraction >= 0.2:
            cancelled.set()

    with pytest.raises(SonicCancelled, match="cancelled"):
        backend.analyze(
            np.zeros(100, dtype=np.float32),
            sample_rate=10,
            bpb=4,
            lead_in_seconds=0.0,
            specs=features.plugin_specs(4),
            is_cancelled=cancelled.is_set,
            on_progress=progress,
        )


def test_paths_with_spaces_and_non_ascii_are_argument_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "with space" / "café"
    root.mkdir(parents=True)
    binary = fake_binary(root, "sonic annotator")
    log = root / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    backend = SonicAnnotatorBackend(binary=binary, plugin_paths=(root,), tmp_root=root)
    result = backend.analyze(
        np.zeros(12, dtype=np.float32),
        sample_rate=12,
        bpb=4,
        lead_in_seconds=0.0,
        specs=features.plugin_specs(4),
    )
    assert result.features[features.KEY_PLUGIN][features.KEY_OUTPUT][0]["label"] == "C major"
    assert log.read_text(encoding="utf-8").count("audio") == 6


WINDOWS_CREATE_NO_WINDOW = 0x08000000
WINDOWS_STARTF_USESHOWWINDOW = 0x00000001


def windows_subprocess_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, list[str], dict]]:
    """Fake Windows process flags and record every Sonic subprocess call.

    Tests run on POSIX, so the recorded creationflags/startupinfo are stripped
    before delegating to the real subprocess call.
    """
    import subprocess
    from types import SimpleNamespace

    from basseparate import platform_support

    calls: list[tuple[str, list[str], dict]] = []

    class StartupInfo:
        def __init__(self) -> None:
            self.dwFlags = 0

    monkeypatch.setattr(platform_support, "WINDOWS", True)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", WINDOWS_CREATE_NO_WINDOW, raising=False)
    monkeypatch.setattr(
        subprocess, "STARTF_USESHOWWINDOW", WINDOWS_STARTF_USESHOWWINDOW, raising=False
    )
    monkeypatch.setattr(subprocess, "STARTUPINFO", StartupInfo, raising=False)

    def hidden(kwargs: dict) -> dict:
        return {
            key: value
            for key, value in kwargs.items()
            if key not in {"creationflags", "startupinfo"}
        }

    def run_spy(command: list[str], **kwargs: object) -> object:
        calls.append(("run", [str(item) for item in command], dict(kwargs)))
        return subprocess.run(command, **hidden(kwargs))

    def popen_spy(command: list[str], **kwargs: object) -> object:
        calls.append(("popen", [str(item) for item in command], dict(kwargs)))
        return subprocess.Popen(command, **hidden(kwargs))

    monkeypatch.setattr(
        sonic_annotator,
        "subprocess",
        SimpleNamespace(
            run=run_spy,
            Popen=popen_spy,
            TimeoutExpired=subprocess.TimeoutExpired,
        ),
    )
    return calls


def assert_hidden_process_flags(calls: list[tuple[str, list[str], dict]]) -> None:
    assert calls
    for kind, command, kwargs in calls:
        assert kwargs.get("creationflags") == WINDOWS_CREATE_NO_WINDOW, (kind, command)
        startupinfo = kwargs.get("startupinfo")
        assert startupinfo is not None, (kind, command)
        assert startupinfo.dwFlags & WINDOWS_STARTF_USESHOWWINDOW, (kind, command)


def test_windows_flags_hide_list_skeleton_version_and_transform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = windows_subprocess_calls(monkeypatch)
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))
    plugins = backend.discover_plugins()
    backend.plugin_skeleton(plugins.key)
    backend.plugin_version(plugins.key)
    result = backend.analyze(
        np.zeros(100, dtype=np.float32),
        sample_rate=10,
        bpb=4,
        lead_in_seconds=0.0,
        specs=features.plugin_specs(4),
    )

    assert result.features[features.CHORD_PLUGIN]
    assert_hidden_process_flags(calls)
    runs = [call for call in calls if call[0] == "run"]
    popens = [call for call in calls if call[0] == "popen"]
    assert any("--list" in call[1] for call in runs)
    assert any("-s" in call[1] for call in runs)
    assert len(popens) >= 4
    assert all("--csv-one-file" in " ".join(call[1]) for call in popens)
    assert all(call[2].get("capture_output") is True for call in runs)
    assert all(call[2].get("text") is True for call in runs)
    assert all(call[2].get("stdout") is not None for call in popens)
    assert all(call[2].get("stderr") is not None for call in popens)


def test_windows_flags_keep_failure_stdout_and_stderr_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = windows_subprocess_calls(monkeypatch)
    binary = tmp_path / "sonic-fail"
    binary.write_text(
        "#!/usr/bin/env python3\nimport sys\nsys.stderr.write('boom failure\\n')\nsys.exit(3)\n",
        encoding="utf-8",
    )
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    backend = SonicAnnotatorBackend(binary=binary, plugin_paths=(tmp_path,))

    with pytest.raises(SonicCommandError, match="boom failure"):
        backend.discover_plugins()

    assert_hidden_process_flags(calls)
    kind, command, kwargs = calls[0]
    assert kind == "run"
    assert "--list" in command
    assert kwargs.get("capture_output") is True
    assert kwargs.get("text") is True


def test_windows_flags_keep_timeout_behaviour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_SLEEP", "5")
    calls = windows_subprocess_calls(monkeypatch)
    backend = SonicAnnotatorBackend(
        binary=fake_binary(tmp_path), plugin_paths=(tmp_path,), timeout_seconds=0.1
    )

    with pytest.raises(SonicTimeout, match="timed out"):
        backend.analyze(
            np.zeros(100, dtype=np.float32),
            sample_rate=10,
            bpb=4,
            lead_in_seconds=0.0,
            specs=features.plugin_specs(4),
        )

    assert_hidden_process_flags(calls)
    assert any(call[0] == "popen" for call in calls)


def test_windows_flags_keep_cancellation_behaviour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_SLEEP", "5")
    calls = windows_subprocess_calls(monkeypatch)
    cancelled = threading.Event()
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))

    def progress(fraction: float, message: str) -> None:
        if fraction >= 0.2:
            cancelled.set()

    with pytest.raises(SonicCancelled, match="cancelled"):
        backend.analyze(
            np.zeros(100, dtype=np.float32),
            sample_rate=10,
            bpb=4,
            lead_in_seconds=0.0,
            specs=features.plugin_specs(4),
            is_cancelled=cancelled.is_set,
            on_progress=progress,
        )

    assert_hidden_process_flags(calls)
    assert any(call[0] == "popen" for call in calls)


def test_bpb_transform_rewrites_parameter_and_passes_ttl_for_non_four(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for M1: non-4/4 meters pass bpb via Transform RDF to qm-barbeattracker."""
    from basseparate.sonic_annotator import _bpb_transform

    skeleton = (
        ":transform a vamp:Transform ;\n"
        "    vamp:parameter_binding [\n"
        '        vamp:parameter [ vamp:identifier "bpb" ] ;\n'
        '        vamp:value "4"^^xsd:float ;\n'
        "    ] ;\n"
        '    vamp:output [ vamp:identifier "bars" ] .\n'
    )
    rewritten = _bpb_transform(skeleton, 3)
    assert 'vamp:value "3"^^xsd:float' in rewritten
    assert 'vamp:value "4"^^xsd:float' not in rewritten

    log_path = tmp_path / "sonic.log"
    monkeypatch.setenv("FAKE_LOG", str(log_path))
    backend = SonicAnnotatorBackend(binary=fake_binary(tmp_path), plugin_paths=(tmp_path,))
    result = backend.analyze(
        np.zeros(100, dtype=np.float32),
        sample_rate=10,
        bpb=3,
        lead_in_seconds=0.0,
        specs=features.plugin_specs(3),
    )
    assert result.plugins[-1].parameters["bpb"] == 3.0
    entries = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    beat_entry = next(e for e in entries if e["transform"] == "custom:beats")
    bar_entry = next(e for e in entries if e["transform"] == "custom:bars")
    assert "-t" in beat_entry["args"] and "-d" not in beat_entry["args"]
    assert "-t" in bar_entry["args"] and "-d" not in bar_entry["args"]
    assert 'vamp:value "3"^^xsd:float' in beat_entry["ttl"]
    assert 'vamp:value "3"^^xsd:float' in bar_entry["ttl"]


def test_discover_plugins_includes_stderr_and_quarantine_hint_on_empty_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for F3: signed sonic-annotator exiting 0 on quarantined dylibs surfaces xattr."""
    from basseparate import platform_support

    monkeypatch.setattr(platform_support, "MACOS", True)
    app_root = tmp_path / "PALM.app" / "Contents" / "Resources" / "app"
    plugins_dir = app_root / "tools" / "vamp-plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "qm-vamp-plugins.dylib").write_bytes(b"dylib")
    binary = app_root / "tools" / "sonic-annotator" / "sonic-annotator"
    binary.parent.mkdir(parents=True)
    binary.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "sys.stderr.write('dlopen failed: code signature in qm-vamp-plugins.dylib not valid\\n')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)

    backend = SonicAnnotatorBackend(binary=binary, plugin_paths=(plugins_dir,))
    with pytest.raises(SonicPluginError) as exc_info:
        backend.discover_plugins()
    message = str(exc_info.value)
    assert "code signature" in message
    assert "xattr -dr com.apple.quarantine" in message
    assert "PALM.app" in message
