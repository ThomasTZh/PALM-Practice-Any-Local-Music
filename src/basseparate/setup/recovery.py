"""Startup recovery for staging and backup directories left by abrupt crashes."""

from __future__ import annotations

import contextlib
import shutil
from pathlib import Path

from basseparate.config import RuntimePaths


def _remove_tree(path: Path) -> bool:
    if not path.exists():
        return False
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def cleanup_abandoned_staging(runtime: RuntimePaths) -> dict[str, int]:
    """Clean hidden staging dirs and restore orphaned model backups on startup.

    Must only be called while the single-instance launcher lock is held and no
    live server owns ``runtime.data_root``. Never touches resumable download
    ``.part`` files under ``cache/model-parts/`` or valid cache entries.
    """
    counts = {
        "removed_env_staging": 0,
        "removed_model_staging": 0,
        "restored_model_backups": 0,
        "removed_model_backups": 0,
        "removed_stem_staging": 0,
    }

    env_root = runtime.environments_root
    if env_root.is_dir():
        for entry in list(env_root.iterdir()):
            if (
                entry.is_dir()
                and entry.name.startswith(".")
                and ".staging-" in entry.name
                and _remove_tree(entry)
            ):
                counts["removed_env_staging"] += 1

    model_dirs: list[Path] = []
    for candidate in (runtime.models_root / "models", runtime.models_root):
        if candidate.is_dir() and candidate not in model_dirs:
            model_dirs.append(candidate)
    for directory in model_dirs:
        for entry in list(directory.iterdir()):
            if not entry.is_dir() or not entry.name.startswith("."):
                continue
            if ".staging-" in entry.name:
                if _remove_tree(entry):
                    counts["removed_model_staging"] += 1
            elif ".backup-" in entry.name:
                model_id = entry.name[1:].split(".backup-", 1)[0]
                target = directory / model_id if model_id else None
                if target is not None and not target.exists():
                    with contextlib.suppress(OSError):
                        entry.replace(target)
                        counts["restored_model_backups"] += 1
                        continue
                if _remove_tree(entry):
                    counts["removed_model_backups"] += 1

    stems_root = runtime.data_root / "stems"
    if stems_root.is_dir():
        for entry in list(stems_root.iterdir()):
            if entry.is_dir() and entry.name.startswith(".") and _remove_tree(entry):
                counts["removed_stem_staging"] += 1

    return counts
