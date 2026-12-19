#!/usr/bin/env python3
"""Verify the live packaged macOS PALM.app pipeline end to end over HTTP.

Runs against an already-started packaged PALM server:
1. Import ``tests/fixtures/audio/progression_120.wav`` via bundled FFmpeg and
   verify waveform peaks.
2. Run feature analysis via bundled Sonic Annotator + Vamp and verify C major,
   ~120 BPM, 8 bars, and C/Am/F/G chords.
3. Install the ``cpu-macos`` inference environment via ``/api/setup/environments``
   and verify exact pinned imports in ``data/environments/cpu/bin/python``.
4. Install the requested separation model via ``/api/setup/models``.
5. Synthesise a 2-second 44.1 kHz stereo WAV fixture, import it, separate it on
   CPU, verify all expected stem labels/sizes/PCM endpoints, and confirm KiB
   ``peak_rss_kb`` on MSST models.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import wave
from array import array
from pathlib import Path
from typing import Any

EXPECTED_MODEL_LABELS: dict[str, tuple[str, ...]] = {
    "htdemucs_ft": ("drums", "bass", "other", "vocals"),
    "scnet-xl-ihf": ("drums", "bass", "other", "vocals"),
    "bs-roformer-sw": ("bass", "drums", "other", "vocals", "guitar", "piano"),
}
MSST_MODELS = {"scnet-xl-ihf", "bs-roformer-sw"}
MIN_RSS_KB = 10_000  # 10 MiB
MAX_RSS_KB = 32_000_000  # 32 GiB (bytes on macOS would exceed ~500_000_000+)


def api_request(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 120.0,
) -> tuple[int, bytes]:
    url = base_url.rstrip("/") + path
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"} if body is not None else {}
    request = urllib.request.Request(url, data=body, headers=headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method} {path} failed with HTTP {error.code}: {detail}") from error


def api_json(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    expected_statuses: tuple[int, ...] = (200, 201, 202),
    timeout: float = 120.0,
) -> dict[str, Any]:
    status, raw = api_request(base_url, method, path, payload, timeout=timeout)
    if status not in expected_statuses:
        raise RuntimeError(f"{method} {path} returned unexpected HTTP {status}: {raw[:400]!r}")
    parsed = json.loads(raw.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise RuntimeError(f"{method} {path} returned non-object JSON: {type(parsed).__name__}")
    return parsed


def wait_for_job(
    base_url: str, job_id: str, *, timeout_seconds: float, label: str
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last_message = ""
    while time.monotonic() < deadline:
        job = api_json(base_url, "GET", f"/api/jobs/{job_id}", expected_statuses=(200,))
        state = str(job.get("state") or job.get("status") or "")
        message = str(job.get("message", ""))
        progress = float(job.get("progress", 0.0) or 0.0)
        if message != last_message:
            print(f"[{label}] state={state} progress={progress:.2f} {message}", flush=True)
            last_message = message
        if state == "succeeded":
            return job
        if state in {"failed", "cancelled"}:
            raise RuntimeError(f"{label} job {job_id} {state}: {job.get('error')}")
        time.sleep(1.0)
    raise RuntimeError(f"{label} job {job_id} timed out after {timeout_seconds:.0f}s")


def synth_stereo_wav(path: Path, *, seconds: float = 2.0, sample_rate: int = 44_100) -> int:
    """Write a deterministic 2-second stereo 16-bit PCM WAV with bass + lead notes."""
    frames = int(round(seconds * sample_rate))
    samples = array("h")
    for index in range(frames):
        t = index / sample_rate
        left = 0.25 * math.sin(2.0 * math.pi * 110.0 * t) + 0.15 * math.sin(
            2.0 * math.pi * 440.0 * t
        )
        right = 0.25 * math.sin(2.0 * math.pi * 110.0 * t) + 0.15 * math.sin(
            2.0 * math.pi * 554.37 * t
        )
        samples.append(int(round(max(-1.0, min(1.0, left)) * 32767.0)))
        samples.append(int(round(max(-1.0, min(1.0, right)) * 32767.0)))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(samples.tobytes())
    path.write_bytes(buffer.getvalue())
    return frames


def verify_import_and_analysis(base_url: str, fixture: Path) -> None:
    print(f"1. Importing {fixture} via bundled FFmpeg...", flush=True)
    imported = api_json(
        base_url,
        "POST",
        "/api/imports",
        {"path": str(fixture.resolve()), "name": "macos-pipeline-progression"},
        expected_statuses=(201,),
    )
    project_id = str(imported["id"])
    audio = imported["audio"]
    assert int(audio["frames"]) > 0, f"invalid frame count: {audio}"
    assert int(audio["sample_rate"]) == 44_100, f"unexpected sample rate: {audio}"

    peaks_status, peaks_bytes = api_request(
        base_url, "GET", f"/api/projects/{project_id}/peaks/1024"
    )
    assert peaks_status == 200 and len(peaks_bytes) > 16, "missing waveform peaks"
    print(
        f"   import ok: id={project_id} frames={audio['frames']} rate={audio['sample_rate']} "
        f"peaks={len(peaks_bytes)}B",
        flush=True,
    )

    print("2. Running analysis via bundled Sonic Annotator + Vamp...", flush=True)
    analysis_job = api_json(
        base_url,
        "POST",
        "/api/jobs",
        {"kind": "analysis", "params": {"project_id": project_id, "bpb": 4}},
        expected_statuses=(202,),
    )
    done = wait_for_job(base_url, str(analysis_job["id"]), timeout_seconds=180.0, label="analysis")
    result = done["result"]
    assert result["key"] == "C major", f"unexpected key: {result['key']!r}"
    bpm = float(result["bpm"])
    assert abs(bpm - 120.0) <= 0.5, f"unexpected BPM: {bpm}"
    bars = result["bars"]
    assert len(bars) == 8, f"expected 8 bars, got {len(bars)}"
    non_n = [str(chord["label"]) for chord in result["chords"] if chord["label"] != "N"]
    assert non_n == ["C", "Am", "F", "G"], f"unexpected chords: {non_n!r}"
    print(
        f"   analysis ok: key={result['key']} bpm={bpm:.2f} bars={len(bars)} chords={non_n}",
        flush=True,
    )


def verify_cpu_environment(base_url: str, data_dir: Path) -> None:
    print("3. Installing cpu-macos environment via /api/setup/environments...", flush=True)
    env_job = api_json(
        base_url,
        "POST",
        "/api/setup/environments",
        {"variant": "cpu", "accept_licenses": True},
        expected_statuses=(202,),
    )
    wait_for_job(base_url, str(env_job["id"]), timeout_seconds=900.0, label="cpu-env")
    env_python = data_dir / "environments" / "cpu" / "bin" / "python"
    assert env_python.is_file(), f"missing CPU environment interpreter at {env_python}"
    probe = subprocess.run(
        [
            str(env_python),
            "-c",
            (
                "import importlib.metadata as m, torch, demucs, msst, psutil; "
                "versions = {p: m.version(p) for p in ('torch', 'demucs', 'msst', 'psutil')}; "
                "print(versions); "
                "assert versions['torch'].startswith('2.9.1'), versions; "
                "assert versions['demucs'] == '4.1.0', versions; "
                "assert versions['msst'] == '0.1.0', versions; "
                "assert versions['psutil'] == '7.2.2', versions"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    print(f"   cpu-macos imports ok: {probe.stdout.strip()}", flush=True)


def verify_model_separation(
    base_url: str, data_dir: Path, model_id: str, *, sample_rate: int = 44_100
) -> None:
    expected_labels = EXPECTED_MODEL_LABELS[model_id]
    print(f"4. Installing separation model {model_id} via /api/setup/models...", flush=True)
    model_job = api_json(
        base_url,
        "POST",
        "/api/setup/models",
        {
            "model_ids": [model_id],
            "accepted_model_ids": [model_id],
            "accept_licenses": True,
        },
        expected_statuses=(202,),
    )
    wait_for_job(base_url, str(model_job["id"]), timeout_seconds=900.0, label=f"model:{model_id}")

    with tempfile.TemporaryDirectory(prefix="palm-sep-clip-") as tmp_dir:
        clip_path = Path(tmp_dir) / f"clip_{model_id}_{sample_rate}.wav"
        clip_frames = synth_stereo_wav(clip_path, seconds=2.0, sample_rate=sample_rate)
        imported = api_json(
            base_url,
            "POST",
            "/api/imports",
            {"path": str(clip_path), "name": f"sep-{model_id}-{sample_rate}"},
            expected_statuses=(201,),
        )
    project_id = str(imported["id"])
    frames = int(imported["audio"]["frames"])
    actual_rate = int(imported["audio"]["sample_rate"])
    assert actual_rate == sample_rate, f"expected {sample_rate} Hz, got {actual_rate}"
    assert frames == clip_frames, f"expected {clip_frames} frames, got {frames}"

    print(
        f"5. Separating 2s {sample_rate} Hz stereo fixture with {model_id} on CPU...",
        flush=True,
    )
    sep_job = api_json(
        base_url,
        "POST",
        "/api/separate",
        {"project_id": project_id, "model_id": model_id, "device": "cpu"},
        expected_statuses=(202,),
    )
    done = wait_for_job(
        base_url, str(sep_job["id"]), timeout_seconds=1200.0, label=f"separate:{model_id}"
    )
    result = done["result"]
    actual_labels = tuple(result["labels"])
    assert actual_labels == expected_labels, (
        f"{model_id}: expected labels {expected_labels}, got {actual_labels}"
    )
    assert int(result["frames"]) == frames, (
        f"{model_id}: frame mismatch {result['frames']} != {frames}"
    )
    assert int(result["sample_rate"]) == sample_rate, (
        f"{model_id}: sample rate mismatch {result['sample_rate']} != {sample_rate}"
    )

    stems_resp = api_json(
        base_url, "GET", f"/api/projects/{project_id}/stems", expected_statuses=(200,)
    )
    assert stems_resp["model_id"] == model_id
    assert len(stems_resp["stems"]) == len(expected_labels)

    cache_key = str(result["key"])
    cache_dir = data_dir / "stems" / cache_key
    expected_bytes = frames * 2 * 4
    for label in expected_labels:
        stem_file = cache_dir / f"{label}.f32"
        assert stem_file.is_file(), f"missing cached stem {stem_file}"
        assert stem_file.stat().st_size == expected_bytes, (
            f"{label}: expected {expected_bytes} bytes, got {stem_file.stat().st_size}"
        )
        pcm_status, pcm_bytes = api_request(
            base_url, "GET", f"/api/projects/{project_id}/stems/{label}/pcm"
        )
        assert pcm_status == 200 and len(pcm_bytes) == expected_bytes, (
            f"{label}: PCM route returned HTTP {pcm_status}, {len(pcm_bytes)} bytes"
        )

    if model_id in MSST_MODELS:
        stems_meta = json.loads((cache_dir / "stems.json").read_text(encoding="utf-8"))
        worker_meta = stems_meta.get("worker", {})
        peak_rss_kb = worker_meta.get("peak_rss_kb")
        assert isinstance(peak_rss_kb, int) and not isinstance(peak_rss_kb, bool), (
            f"{model_id}: missing integer peak_rss_kb in {worker_meta!r}"
        )
        assert MIN_RSS_KB <= peak_rss_kb <= MAX_RSS_KB, (
            f"{model_id}: peak_rss_kb={peak_rss_kb} out of sane KiB bounds "
            f"[{MIN_RSS_KB}, {MAX_RSS_KB}] (macOS ru_maxrss bytes leak?)"
        )
        print(
            f"   separation ok: {model_id} stems={list(actual_labels)} "
            f"peak_rss_kb={peak_rss_kb} ({peak_rss_kb / 1024:.1f} MiB)",
            flush=True,
        )
    else:
        print(f"   separation ok: {model_id} stems={list(actual_labels)}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify packaged macOS PALM.app pipeline.")
    parser.add_argument("--base-url", required=True, help="Running PALM server URL")
    parser.add_argument("--data-dir", type=Path, required=True, help="PALM_DATA_DIR path")
    parser.add_argument(
        "--fixture",
        type=Path,
        default=Path("tests/fixtures/audio/progression_120.wav"),
        help="Path to progression_120.wav fixture",
    )
    parser.add_argument(
        "--model",
        choices=sorted(EXPECTED_MODEL_LABELS),
        default=None,
        help="Separation model id to install and run (required unless --install-cpu-only)",
    )
    parser.add_argument(
        "--sample-rate",
        type=int,
        default=44_100,
        choices=(44_100, 48_000),
        help="Sample rate for the synthetic separation clip (default: 44100)",
    )
    parser.add_argument(
        "--install-cpu-only",
        action="store_true",
        help="Only install and verify the cpu-macos inference environment, then exit",
    )
    args = parser.parse_args()

    if args.install_cpu_only:
        verify_cpu_environment(args.base_url, args.data_dir)
        print("macos cpu-macos environment ready", flush=True)
        return 0
    if args.model is None:
        parser.error("--model is required unless --install-cpu-only is set")

    verify_import_and_analysis(args.base_url, args.fixture)
    verify_cpu_environment(args.base_url, args.data_dir)
    verify_model_separation(args.base_url, args.data_dir, args.model, sample_rate=args.sample_rate)
    print(
        f"macos packaged pipeline verification passed ({args.model}, {args.sample_rate} Hz)",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
