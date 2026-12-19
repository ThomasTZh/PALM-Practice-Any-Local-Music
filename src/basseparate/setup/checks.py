"""Read-only system checks for the first-run screen."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
from collections.abc import Callable
from pathlib import Path

from basseparate.config import RuntimePaths
from basseparate.platform_support import MACOS, WINDOWS, ffmpeg_binary, ffprobe_binary

DiskProbe = Callable[[Path], object]
Which = Callable[[str], str | None]
REQUIRED_FREE_BYTES = 5 * 1024**3


def _macos_important_available_bytes(path: Path) -> int | None:
    """Query APFS available capacity including macOS purgeable space.

    On macOS APFS volumes with Time Machine local snapshots or iCloud Optimize
    Storage, ``statvfs`` (``shutil.disk_usage``) excludes purgeable space that
    macOS automatically reclaims on write. ``CoreFoundation`` exposes the same
    ``kCFURLVolumeAvailableCapacityForImportantUsageKey`` metric Finder uses.
    """
    if not MACOS:
        return None
    target = path
    while not target.exists() and target.parent != target:
        target = target.parent
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFURLCreateFromFileSystemRepresentation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_long,
            ctypes.c_bool,
        ]
        cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
        cf.CFURLCopyResourcePropertyForKey.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        cf.CFURLCopyResourcePropertyForKey.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None

        key_ptr = ctypes.c_void_p.in_dll(cf, "kCFURLVolumeAvailableCapacityForImportantUsageKey")
        if not key_ptr.value:
            return None
        encoded = os.fsencode(str(target))
        url = cf.CFURLCreateFromFileSystemRepresentation(None, encoded, len(encoded), True)
        if not url:
            return None
        value_ref = ctypes.c_void_p()
        error_ref = ctypes.c_void_p()
        try:
            ok = cf.CFURLCopyResourcePropertyForKey(
                url, key_ptr, ctypes.byref(value_ref), ctypes.byref(error_ref)
            )
            if error_ref.value:
                cf.CFRelease(error_ref)
            if not ok or not value_ref.value:
                return None
            # kCFNumberSInt64Type == 4
            capacity = ctypes.c_int64(0)
            if cf.CFNumberGetValue(value_ref, 4, ctypes.byref(capacity)) and capacity.value > 0:
                return int(capacity.value)
            return None
        finally:
            if value_ref.value:
                cf.CFRelease(value_ref)
            cf.CFRelease(url)
    except (OSError, AttributeError, ValueError):
        return None


def system_checks(
    runtime: RuntimePaths,
    *,
    disk_probe: DiskProbe | None = None,
    which: Which | None = None,
) -> dict[str, dict[str, object]]:
    """Report glibc, free disk and ffmpeg without touching the network."""
    probe = disk_probe if disk_probe is not None else shutil.disk_usage
    find = which if which is not None else shutil.which
    try:
        usage = probe(runtime.data_root)
        free_value = getattr(usage, "free", None)
        if free_value is None and isinstance(usage, tuple) and len(usage) >= 3:
            free_value = usage[2]
        free = int(free_value or 0)
        if disk_probe is None and MACOS:
            important_free = _macos_important_available_bytes(runtime.data_root)
            if important_free is not None:
                free = max(free, important_free)
        disk_ok = free >= REQUIRED_FREE_BYTES
        disk_detail = f"{free // (1024**2)} MiB free; 5120 MiB required"
    except OSError as error:
        free = 0
        disk_ok = False
        disk_detail = f"cannot inspect {runtime.data_root}: {error}"
    libc_name, libc_version = platform.libc_ver()
    if WINDOWS or MACOS:
        glibc_ok = True
        libc_detail = f"not required on {'Windows' if WINDOWS else 'macOS'}"
    else:
        glibc_ok = bool(libc_version)
        version_parts = tuple(int(part) for part in libc_version.split(".") if part.isdigit())
        if len(version_parts) >= 2 and version_parts < (2, 31):
            glibc_ok = False
        libc_detail = f"{libc_name or 'libc'} {libc_version or 'unknown'}"
    resolved_ffmpeg = ffmpeg_binary(which=find, runtime=runtime)
    ffmpeg = resolved_ffmpeg if resolved_ffmpeg != "ffmpeg" else None
    resolved_ffprobe = ffprobe_binary(which=find, runtime=runtime)
    ffprobe = resolved_ffprobe if resolved_ffprobe != "ffprobe" else None
    return {
        "glibc": {
            "ok": glibc_ok,
            "status": "ok" if glibc_ok else "missing",
            "detail": libc_detail,
        },
        "disk": {
            "ok": disk_ok,
            "status": "ok" if disk_ok else "missing",
            "free_bytes": free,
            "required_bytes": REQUIRED_FREE_BYTES,
            "detail": disk_detail,
        },
        "ffmpeg": {
            "ok": ffmpeg is not None,
            "status": "ok" if ffmpeg is not None else "missing",
            "path": ffmpeg,
            "detail": ffmpeg or "ffmpeg is not managed or on PATH",
        },
        "ffprobe": {
            "ok": ffprobe is not None,
            "status": "ok" if ffprobe is not None else "missing",
            "path": ffprobe,
            "detail": ffprobe or "ffprobe is not managed or on PATH",
        },
    }
