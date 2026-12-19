"""Stem PCM HTTP Range semantics with a pre-built cache (no inference)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from basseparate.app import create_app
from basseparate.config import Settings
from basseparate.projects import ProjectStore, build_audio_info, build_project
from basseparate.stems import STEM_LABELS


def make_stem_workspace(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "data", web_dir=tmp_path / "dist")
    paths = settings.data_paths.ensure()
    store = ProjectStore(paths.projects)
    frames, channels, rate = 2_048, 2, 48_000
    asset_id = "range-asset"
    pcm_dir = paths.asset_dir(asset_id)
    pcm_dir.mkdir(parents=True)
    (pcm_dir / "pcm.f32").write_bytes(b"\0" * (frames * channels * 4))
    audio = build_audio_info(
        asset_id=asset_id,
        source_name="range.wav",
        source_format="wav",
        sample_rate=rate,
        channels=channels,
        frames=frames,
        content_sha256="c" * 64,
        peak_counts={},
    )
    project = store.create(build_project(audio, name="Range stems"))

    key = "b" * 64
    cache = paths.root / "stems" / key
    cache.mkdir(parents=True)
    expected: dict[str, bytes] = {}
    rows = []
    for index, label in enumerate(STEM_LABELS):
        t = np.arange(frames, dtype=np.float64) / rate
        tone = 0.4 * np.sin(2 * np.pi * (220 + index * 110) * t)
        data = np.stack([tone, -tone], axis=1).astype("<f4")
        expected[label] = data.tobytes()
        (cache / f"{label}.f32").write_bytes(expected[label])
        rows.append(
            {
                "label": label,
                "file": f"{label}.f32",
                "frames": frames,
                "channels": channels,
            }
        )
    (cache / "stems.json").write_text(
        json.dumps(
            {
                "version": 1,
                "key": key,
                "sample_rate": rate,
                "channels": channels,
                "frames": frames,
                "stems": rows,
                "device": "cpu",
                "elapsed_seconds": 0.1,
            }
        )
    )
    store.update(project.id, document={"stemCacheKey": key})
    project = store.get(project.id)
    client = TestClient(create_app(settings))
    return client, project, expected, frames, channels


def test_stem_pcm_honors_http_range_byte_exactly(tmp_path: Path) -> None:
    client, project, expected, frames, channels = make_stem_workspace(tmp_path)
    frame_size = channels * 4
    start, end = 512 * frame_size, 767 * frame_size + frame_size - 1
    with client:
        metadata = client.get(f"/api/projects/{project.id}/stems")
        assert metadata.status_code == 200
        # A v1 cache has no stemModel document field; the route recovers the
        # implicit Demucs model from the cache metadata.
        assert metadata.json()["model"] == "htdemucs_ft"
        assert metadata.json()["active_model"] == "htdemucs_ft"
        for label in STEM_LABELS:
            response = client.get(
                f"/api/projects/{project.id}/stems/{label}/pcm",
                headers={"Range": f"bytes={start}-{end}"},
            )
            assert response.status_code == 206, (label, response.text)
            assert response.content == expected[label][start : end + 1]
            assert response.headers["content-range"] == (
                f"bytes {start}-{end}/{frames * frame_size}"
            )
            assert response.headers["accept-ranges"] == "bytes"
            assert response.headers["x-frame-start"] == "512"
            assert response.headers["x-frame-end"] == "768"
            assert response.headers["x-frame-count"] == "256"
            assert response.headers["x-stem-label"] == label


def test_stem_pcm_416_and_no_range_and_query_paths(tmp_path: Path) -> None:
    client, project, expected, frames, channels = make_stem_workspace(tmp_path)
    frame_size = channels * 4
    total = frames * frame_size
    with client:
        unsatisfiable = client.get(
            f"/api/projects/{project.id}/stems/bass/pcm",
            headers={"Range": f"bytes={total}-{total + 10}"},
        )
        assert unsatisfiable.status_code == 416
        assert unsatisfiable.headers["content-range"] == f"bytes */{total}"
        assert unsatisfiable.headers["accept-ranges"] == "bytes"
        assert "outside" in unsatisfiable.json()["detail"]

        full = client.get(f"/api/projects/{project.id}/stems/bass/pcm")
        assert full.status_code == 200
        assert full.content == expected["bass"]
        assert "content-range" not in full.headers

        query = client.get(
            f"/api/projects/{project.id}/stems/bass/pcm",
            params={"start": 100, "end": 200},
        )
        assert query.status_code == 200
        assert query.content == expected["bass"][100 * frame_size : 200 * frame_size]
        assert query.headers["x-frame-count"] == "100"


def test_stem_pcm_cache_headers_require_matching_version_key(tmp_path: Path) -> None:
    """Regression for P1-1: unversioned or stale stem PCM requests must not be cached."""
    client, project, _expected, _frames, channels = make_stem_workspace(tmp_path)
    key = project.document["stemCacheKey"]
    frame_size = channels * 4
    range_header = {"Range": f"bytes=0-{16 * frame_size - 1}"}
    with client:
        metadata = client.get(f"/api/projects/{project.id}/stems")
        assert metadata.status_code == 200
        urls = [item["url"] for item in metadata.json()["stems"]]
        assert all(url.endswith(f"?v={key}") for url in urls)

        unversioned = client.get(
            f"/api/projects/{project.id}/stems/bass/pcm",
            headers=range_header,
        )
        assert unversioned.status_code == 206
        assert unversioned.headers["cache-control"] == "no-store"
        assert unversioned.headers["etag"] == f'"{key}"'

        stale = client.get(
            f"/api/projects/{project.id}/stems/bass/pcm",
            params={"v": "stale-key"},
            headers=range_header,
        )
        assert stale.status_code == 206
        assert stale.headers["cache-control"] == "no-store"

        versioned = client.get(
            f"/api/projects/{project.id}/stems/bass/pcm",
            params={"v": key},
            headers=range_header,
        )
        assert versioned.status_code == 206
        assert versioned.headers["cache-control"] == "private, max-age=3600, immutable"
        assert versioned.headers["etag"] == f'"{key}"'


def test_separation_slot_serializes_concurrent_jobs_and_honors_cancel() -> None:
    """Regression for P2-4: concurrent separation jobs wait their turn and cancel cleanly."""
    import threading
    import time

    from basseparate import stems
    from basseparate.jobs import JobCancelled

    class FakeContext:
        def __init__(self) -> None:
            self.cancelled = False
            self.stages: list[tuple[float, str]] = []

        def check_cancelled(self) -> None:
            if self.cancelled:
                raise JobCancelled("cancelled while waiting")

        def progress(self, fraction: float, stage: str) -> None:
            self.stages.append((fraction, stage))

    first = FakeContext()
    second = FakeContext()
    cancelled_ctx = FakeContext()
    events: list[str] = []
    first_entered = threading.Event()
    release_first = threading.Event()

    def run_first() -> None:
        stems._acquire_separation_slot(first)  # type: ignore[arg-type]
        try:
            events.append("first_in")
            first_entered.set()
            release_first.wait(timeout=5.0)
            events.append("first_out")
        finally:
            stems._SEPARATION_SERIAL_LOCK.release()

    def run_second() -> None:
        stems._acquire_separation_slot(second)  # type: ignore[arg-type]
        try:
            events.append("second_in")
        finally:
            stems._SEPARATION_SERIAL_LOCK.release()

    t1 = threading.Thread(target=run_first)
    t1.start()
    assert first_entered.wait(timeout=2.0)

    t2 = threading.Thread(target=run_second)
    t2.start()

    # While first holds the lock, a third job that gets cancelled raises JobCancelled.
    def cancel_soon() -> None:
        time.sleep(0.15)
        cancelled_ctx.cancelled = True

    canceller = threading.Thread(target=cancel_soon)
    canceller.start()
    try:
        try:
            stems._acquire_separation_slot(cancelled_ctx)  # type: ignore[arg-type]
            stems._SEPARATION_SERIAL_LOCK.release()
            raise AssertionError("cancelled waiter should not acquire separation slot")
        except JobCancelled:
            pass
    finally:
        canceller.join(timeout=2.0)
        release_first.set()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

    assert events == ["first_in", "first_out", "second_in"]
    assert any("waiting" in stage for _, stage in second.stages)
