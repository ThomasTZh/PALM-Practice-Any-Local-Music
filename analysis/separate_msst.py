#!/usr/bin/env python3
"""Run MSST SCNet/RoFormer separation and write project-rate stems.

This worker mirrors ``analysis/separate_track.py`` for the MSST engines. It runs
only in ``analysis-models/.venv`` and is launched by the application as a child
process; the application environment never imports torch or msst.

Contract:
* read interleaved float32 PCM at the project rate and convert it to
  channels-first float32;
* construct ``msst.inference.Separator`` for the requested registry model,
  forcing CPU when CUDA is unavailable;
* validate ``separator.instruments`` against ``analysis/models.json``;
* resample every output stem back to the project rate, then trim/pad each stem
  to the source frame count;
* write interleaved f32 stems atomically and write ``meta.json`` last;
* emit JSONL progress on stdout; library chatter goes to stderr;
* cancellation is by killing this child; a SIGTERM handler removes the
  staging directory so no partial final stem set appears (installed where the
  platform supports those signals);
* peak memory is reported where the Unix ``resource`` module exists and
  omitted on Windows;
* failures exit non-zero with the reason on stderr (the parent keeps a tail).

Progress is deliberately stage-based when MSST does not expose callbacks:
loading, separating, resampling, writing. A tqdm line, if MSST emits one, is
mirrored as a progress event by the parent's stderr tail rather than parsed
here because the library owns that stream.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np

try:  # Unix-only; Windows has no ``resource`` module, so memory reporting is optional.
    import resource
except ImportError:  # pragma: no cover - exercised by the packaged Windows worker
    resource = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from basseparate.model_registry import (  # noqa: E402
    ModelEntry,
    ModelRegistryError,
    load_registry,
    model_directory,
)

MSST_MODEL_TYPES = {
    "scnet-xl-ihf": "scnet",
    "bs-roformer-sw": "bs_roformer",
}
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CANCELLED = 2


class MsstError(RuntimeError):
    """A clear, user-facing MSST worker failure."""


class Terminated(Exception):
    """SIGTERM/SIGINT arrived while the model was running."""


def peak_rss_kb() -> int | None:
    """Peak resident set in KiB where the platform reports it; None on Windows."""
    if resource is None:
        return None
    try:
        raw = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (OSError, ValueError):  # pragma: no cover - defensive
        return None
    return raw // 1024 if sys.platform == "darwin" else raw


def install_termination_handlers(handler: Any) -> list[tuple[int, Any]]:
    """Install SIGTERM/SIGINT handlers where the platform supports them.

    Windows defines both signals, but ``signal.signal`` refuses to run outside
    the main thread; unsupported signals are skipped so startup still works.
    """
    installed: list[tuple[int, Any]] = []
    for name in ("SIGTERM", "SIGINT"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            previous = signal.signal(signum, handler)
        except (OSError, RuntimeError, ValueError):
            continue
        installed.append((signum, previous))
    return installed


def restore_termination_handlers(installed: list[tuple[int, Any]]) -> None:
    for signum, previous in installed:
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            signal.signal(signum, previous)


def emit(event: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def resolve_device(requested: str, *, cuda_available: bool) -> str:
    if requested == "auto":
        return "cuda" if cuda_available else "cpu"
    if requested == "cuda":
        if not cuda_available:
            raise MsstError("cuda was requested but torch reports CUDA unavailable")
        return "cuda"
    if requested == "cpu":
        return "cpu"
    raise MsstError(f"unknown device {requested!r}; choose auto, cpu or cuda")


def cuda_available() -> bool:
    try:
        import torch
    except Exception:  # noqa: BLE001 - main environment may not have torch
        return False
    try:
        return bool(torch.cuda.is_available())
    except Exception:  # noqa: BLE001
        return False


def resample_audio(samples: np.ndarray, from_rate: int, to_rate: int) -> np.ndarray:
    """Resample ``(channels, frames)`` to the project rate.

    The production environment uses librosa's soxr-backed resampler. The numpy
    band-limited-enough linear fallback keeps the worker testable in the main
    environment, which deliberately has neither librosa nor scipy.
    """
    if from_rate == to_rate:
        return samples
    if from_rate <= 0 or to_rate <= 0:
        raise MsstError("sample rates must be positive")
    try:
        import librosa

        return np.asarray(
            librosa.resample(samples, orig_sr=from_rate, target_sr=to_rate, axis=-1),
            dtype=np.float32,
        )
    except ImportError:
        old_frames = int(samples.shape[-1])
        new_frames = max(1, int(round(old_frames * to_rate / from_rate)))
        old_positions = np.arange(old_frames, dtype=np.float64)
        new_positions = np.linspace(0.0, old_frames - 1.0, new_frames, dtype=np.float64)
        return np.asarray(
            [np.interp(new_positions, old_positions, row) for row in samples],
            dtype=np.float32,
        )


def fit_frames(samples: np.ndarray, frames: int) -> np.ndarray:
    """Trim or zero-pad ``(channels, frames)`` to the source frame count."""
    current = int(samples.shape[-1])
    if current == frames:
        return np.ascontiguousarray(samples, dtype=np.float32)
    if current > frames:
        return np.ascontiguousarray(samples[:, :frames], dtype=np.float32)
    pad = frames - current
    return np.ascontiguousarray(np.pad(samples, ((0, 0), (0, pad))), dtype=np.float32)


def validate_instruments(entry: ModelEntry, instruments: tuple[str, ...]) -> None:
    expected = tuple(entry.labels)
    if tuple(instruments) != expected:
        raise MsstError(
            f"{entry.id}: separator.instruments {tuple(instruments)!r} does not match "
            f"analysis/models.json labels {expected!r}"
        )


def _interleaved(stem: np.ndarray) -> bytes:
    if stem.ndim != 2:
        raise MsstError(f"stem has shape {stem.shape}; expected (channels, frames)")
    return np.ascontiguousarray(stem.T, dtype="<f4").tobytes()


def _write_stem(path: Path, stem: np.ndarray) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("wb") as handle:
        handle.write(_interleaved(stem))
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def _model_files(entry: ModelEntry, models_root: Path) -> tuple[Path, Path]:
    model_dir = model_directory(entry, models_root)
    checkpoint: Path | None = None
    config: Path | None = None
    for item in entry.files:
        path = model_dir / item.name
        if not path.is_file():
            raise MsstError(f"{entry.id}: installed file is missing: {path}")
        if item.role == "checkpoint":
            checkpoint = path
        elif item.role in {"config", "yaml"}:
            config = path
    if checkpoint is None or config is None:
        raise MsstError(f"{entry.id}: registry lacks a checkpoint/config pair")
    return checkpoint, config


def _entry(model_id: str, registry_path: Path) -> ModelEntry:
    try:
        registry = load_registry(registry_path)
    except ModelRegistryError as error:
        raise MsstError(str(error)) from error
    entry = registry.get(model_id)
    if entry.engine != "msst":
        raise MsstError(f"{model_id} uses engine {entry.engine!r}, not msst")
    return entry


CPU_WINDOW_SECONDS = 30.0
CPU_OVERLAP_SECONDS = 4.0
MEMMAP_NORMALIZE_CHUNK_FRAMES = 524_288


def _env_positive_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _close_memmap(array: object) -> None:
    if isinstance(array, np.memmap):
        with contextlib.suppress(Exception):
            array.flush()
        handle = getattr(array, "_mmap", None)
        if handle is not None:
            with contextlib.suppress(Exception):
                handle.close()


def window_schedule(
    total_frames: int, window_frames: int, overlap_frames: int
) -> list[tuple[int, int]]:
    """Cover ``total_frames`` with overlapping windows, ending exactly at ``total_frames``."""
    if total_frames <= 0:
        return []
    if window_frames <= 0 or total_frames <= window_frames:
        return [(0, total_frames)]
    overlap = max(0, min(overlap_frames, window_frames // 2))
    step = window_frames - overlap
    windows: list[tuple[int, int]] = []
    start = 0
    while start < total_frames:
        end = min(total_frames, start + window_frames)
        windows.append((start, end))
        if end >= total_frames:
            break
        start += step
    return windows


def _window_weights(
    length: int, overlap_frames: int, *, fade_in: bool, fade_out: bool
) -> np.ndarray:
    """Raised-cosine edge crossfade weights whose overlaps sum to unity."""
    weights = np.ones(length, dtype=np.float32)
    if fade_in and overlap_frames > 0:
        n = min(overlap_frames, length)
        ramp = 0.5 * (1.0 - np.cos(np.pi * (np.arange(n, dtype=np.float32) + 0.5) / n))
        weights[:n] *= ramp
    if fade_out and overlap_frames > 0:
        n = min(overlap_frames, length)
        ramp = 0.5 * (1.0 + np.cos(np.pi * (np.arange(n, dtype=np.float32) + 0.5) / n))
        weights[length - n :] *= ramp
    return weights


def _normalize_stem(
    raw_stem: object, label: str, model_sr: int, target_sr: int, target_frames: int
) -> np.ndarray:
    stem = np.asarray(raw_stem, dtype=np.float32)
    if stem.ndim == 1:
        stem = stem[None, :]
    if stem.shape[0] == 1:
        stem = np.repeat(stem, 2, axis=0)
    if stem.shape[0] != 2:
        raise MsstError(f"{label}: expected stereo output, got shape {stem.shape}")
    stem = resample_audio(stem, model_sr, target_sr)
    return fit_frames(stem, target_frames)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="MSST SCNet/RoFormer separation worker")
    parser.add_argument("--input", type=Path, required=True, help="interleaved f32le PCM")
    parser.add_argument("--out", type=Path, required=True, help="staging output directory")
    parser.add_argument("--model-id", required=True)
    parser.add_argument("--sample-rate", type=int, required=True)
    parser.add_argument("--channels", type=int, required=True)
    parser.add_argument(
        "--models-root",
        type=Path,
        default=ROOT,
        help="repository root containing models/ (default: repo root)",
    )
    parser.add_argument("--registry", type=Path, default=ROOT / "analysis" / "models.json")
    parser.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    out_dir = Path(args.out)
    stage = out_dir / f".msst-stage-{os.getpid()}"
    started = time.monotonic()

    def _terminate(signum: int, frame: object) -> None:
        raise Terminated(f"signal {signum}")

    handlers = install_termination_handlers(_terminate)
    try:
        entry = _entry(args.model_id, args.registry)
        model_type = MSST_MODEL_TYPES.get(entry.id)
        if model_type is None:
            raise MsstError(f"{entry.id}: no MSST model_type mapping")
        checkpoint, config = _model_files(entry, args.models_root)
        if args.sample_rate <= 0 or args.channels not in (1, 2):
            raise MsstError(
                f"invalid project layout: {args.sample_rate} Hz, {args.channels} channels"
            )
        input_path = Path(args.input)
        if not input_path.is_file():
            raise MsstError(f"input PCM is missing: {input_path}")
        input_bytes = input_path.stat().st_size
        frame_bytes = args.channels * 4
        if input_bytes == 0 or input_bytes % frame_bytes:
            raise MsstError(f"input PCM is empty or not aligned to {args.channels} channels")
        source_frames = input_bytes // frame_bytes
        input_mm = np.memmap(
            input_path, dtype="<f4", mode="r", shape=(source_frames, args.channels)
        )
        try:
            device = resolve_device(args.device, cuda_available=cuda_available())
            emit({"type": "progress", "stage": "loading", "fraction": 0.05, "model_id": entry.id})

            try:
                from msst.inference import Separator
            except ImportError as error:
                raise MsstError(
                    "msst is not importable; run `uv sync --directory analysis-models --offline`"
                ) from error

            # MSST prints model-load chatter on stdout; keep stdout JSONL-only.
            with contextlib.redirect_stdout(sys.stderr):
                separator = Separator(
                    config_path=config,
                    checkpoint_path=checkpoint,
                    model_type=model_type,
                    force_cpu=device == "cpu",
                    detailed_progress=False,
                )
            try:
                instruments = tuple(separator.instruments)
                validate_instruments(entry, instruments)
                window_seconds = _env_positive_float(
                    "PALM_MSST_CPU_WINDOW_SECONDS", CPU_WINDOW_SECONDS
                )
                overlap_seconds = _env_positive_float(
                    "PALM_MSST_CPU_OVERLAP_SECONDS", CPU_OVERLAP_SECONDS
                )
                window_frames = int(round(window_seconds * args.sample_rate))
                overlap_frames = int(round(overlap_seconds * args.sample_rate))
                stage.mkdir(parents=True, exist_ok=True)
                if device == "cpu" and source_frames > window_frames:
                    windows = window_schedule(source_frames, window_frames, overlap_frames)
                    # Back CPU overlap-add accumulators directly by staged
                    # interleaved .f32 memmaps so 6-stem full-length songs do
                    # not pin ~1.4+ GB of anonymous RAM on 8 GB Macs.
                    accum: dict[str, np.memmap[Any, Any]] = {}
                    try:
                        for label in entry.labels:
                            stem_path = stage / f"{label}.f32"
                            stem_path.unlink(missing_ok=True)
                            accum[label] = np.memmap(
                                stem_path, dtype="<f4", mode="w+", shape=(source_frames, 2)
                            )
                        weight_sum = np.zeros(source_frames, dtype=np.float32)
                        for idx, (start, end) in enumerate(windows, start=1):
                            frac = 0.2 + 0.65 * ((idx - 1) / len(windows))
                            emit(
                                {
                                    "type": "progress",
                                    "stage": "separating",
                                    "fraction": round(frac, 4),
                                    "model_id": entry.id,
                                    "device": device,
                                    "window": idx,
                                    "windows": len(windows),
                                }
                            )
                            window_audio = np.ascontiguousarray(
                                input_mm[start:end].T, dtype=np.float32
                            )
                            with contextlib.redirect_stdout(sys.stderr):
                                win_outputs = separator.separate(
                                    window_audio,
                                    sample_rate=args.sample_rate,
                                    channels_first=True,
                                )
                            del window_audio
                            w = _window_weights(
                                end - start,
                                overlap_frames,
                                fade_in=start > 0,
                                fade_out=end < source_frames,
                            )
                            for label in entry.labels:
                                if label not in win_outputs:
                                    raise MsstError(
                                        f"{entry.id}: separator returned {sorted(win_outputs)} "
                                        f"but no {label!r} stem"
                                    )
                                stem_win = _normalize_stem(
                                    win_outputs[label],
                                    label,
                                    separator.sample_rate,
                                    args.sample_rate,
                                    end - start,
                                )
                                accum[label][start:end, :] += (stem_win * w[None, :]).T
                                del stem_win
                            weight_sum[start:end] += w
                            del win_outputs
                        emit({"type": "progress", "stage": "resampling", "fraction": 0.85})
                        safe_weights = np.maximum(weight_sum, 1e-6)
                        del weight_sum
                        emit({"type": "progress", "stage": "writing", "fraction": 0.9})
                        for label in entry.labels:
                            mm = accum[label]
                            for offset in range(0, source_frames, MEMMAP_NORMALIZE_CHUNK_FRAMES):
                                stop = min(source_frames, offset + MEMMAP_NORMALIZE_CHUNK_FRAMES)
                                mm[offset:stop, :] /= safe_weights[offset:stop, None]
                            mm.flush()
                        del safe_weights
                    finally:
                        for mm in accum.values():
                            _close_memmap(mm)
                        accum.clear()
                else:
                    emit(
                        {
                            "type": "progress",
                            "stage": "separating",
                            "fraction": 0.2,
                            "model_id": entry.id,
                            "device": device,
                        }
                    )
                    audio = np.ascontiguousarray(input_mm.T, dtype=np.float32)
                    with contextlib.redirect_stdout(sys.stderr):
                        outputs = separator.separate(
                            audio,
                            sample_rate=args.sample_rate,
                            channels_first=True,
                        )
                    del audio
                    for label in entry.labels:
                        if label not in outputs:
                            raise MsstError(
                                f"{entry.id}: separator returned {sorted(outputs)} "
                                f"but no {label!r} stem"
                            )
                    emit({"type": "progress", "stage": "resampling", "fraction": 0.85})
                    emit({"type": "progress", "stage": "writing", "fraction": 0.9})
                    for label in entry.labels:
                        stem = _normalize_stem(
                            outputs.pop(label),
                            label,
                            separator.sample_rate,
                            args.sample_rate,
                            source_frames,
                        )
                        _write_stem(stage / f"{label}.f32", stem)
                        del stem
                    del outputs
                elapsed = time.monotonic() - started
                peak_rss = peak_rss_kb()
                meta = {
                    "status": "complete",
                    "model_id": entry.id,
                    "labels": list(entry.labels),
                    "frames": source_frames,
                    "sample_rate": args.sample_rate,
                    "channels": 2,
                    "device": device,
                    "elapsed_seconds": round(elapsed, 3),
                    "peak_rss_kb": peak_rss,
                    "engine": "msst",
                    "model_type": model_type,
                }
                (stage / "meta.json").write_text(
                    json.dumps(meta, indent=2) + "\n", encoding="utf-8"
                )
                out_dir.mkdir(parents=True, exist_ok=True)
                for label in entry.labels:
                    (stage / f"{label}.f32").replace(out_dir / f"{label}.f32")
                (stage / "meta.json").replace(out_dir / "meta.json")
                stage.rmdir()
                emit({"type": "done", **meta})
                return EXIT_OK
            finally:
                with contextlib.suppress(Exception):
                    separator.close()
        finally:
            _close_memmap(input_mm)
    except Terminated as error:
        with contextlib.suppress(Exception):
            import shutil

            shutil.rmtree(stage, ignore_errors=True)
        print(f"separation cancelled: {error}", file=sys.stderr, flush=True)
        emit({"type": "cancelled"})
        return EXIT_CANCELLED
    except Exception as error:  # noqa: BLE001 - the worker reports, never crashes bare
        with contextlib.suppress(Exception):
            import shutil

            shutil.rmtree(stage, ignore_errors=True)
        traceback.print_exc()
        emit({"type": "failed", "error": f"{type(error).__name__}: {error}"})
        return EXIT_ERROR
    finally:
        restore_termination_handlers(handlers)


if __name__ == "__main__":
    raise SystemExit(main())
