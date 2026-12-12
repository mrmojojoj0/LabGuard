from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from .operations import StorageOperationError

CACHE_FILENAME = "storage-scan-cache.json"
CACHE_VERSION = 1
MAX_CACHE_BYTES = 32 * 1024 * 1024
MAX_CACHE_ENTRIES = 20_000
MAX_CACHED_FOLDERS = 32


def _cache_path(state_dir: Path) -> Path:
    return state_dir / CACHE_FILENAME


def _path_key(path: str) -> str:
    return path.replace("/", "\\").rstrip("\\").casefold()


def _is_same_or_child(path: str, root: str) -> bool:
    path_key = _path_key(path)
    root_key = _path_key(root)
    return path_key == root_key or path_key.startswith(root_key + "\\")


def _valid_count(value: object, *, nullable: bool = False) -> bool:
    return (nullable and value is None) or (
        isinstance(value, int) and not isinstance(value, bool)
        and 0 <= value <= 2**63 - 1
    )


def _validate_cache(data: object) -> dict:
    if (not isinstance(data, dict)
            or not isinstance(data.get("version"), int)
            or isinstance(data.get("version"), bool)
            or data.get("version") != CACHE_VERSION):
        raise StorageOperationError("storage_cache_invalid")
    collected_at = data.get("collected_at")
    volumes = data.get("volumes")
    entries = data.get("entries")
    scanned_paths = data.get("scanned_paths")
    if (not isinstance(collected_at, str) or not collected_at
            or len(collected_at) > 64
            or not isinstance(volumes, list) or len(volumes) > 64
            or not isinstance(entries, list) or len(entries) > MAX_CACHE_ENTRIES
            or not isinstance(scanned_paths, list)
            or len(scanned_paths) > MAX_CACHED_FOLDERS
            or not isinstance(data.get("truncated"), bool)
            or not isinstance(data.get("partial"), bool)
            or data.get("scan_approach") not in {"CURRENT", "OPTIMIZED"}
            or not _valid_count(data.get("duration_ms"), nullable=True)):
        raise StorageOperationError("storage_cache_invalid")
    try:
        if datetime.fromisoformat(collected_at.replace("Z", "+00:00")).tzinfo is None:
            raise ValueError("timestamp has no timezone")
    except ValueError as exc:
        raise StorageOperationError("storage_cache_invalid") from exc

    for volume in volumes:
        if (not isinstance(volume, dict)
                or set(volume) != {"root", "total_bytes", "used_bytes", "free_bytes"}
                or not isinstance(volume.get("root"), str)
                or not 1 <= len(volume["root"]) <= 1024
                or any(not _valid_count(volume.get(field), nullable=True)
                       for field in ("total_bytes", "used_bytes", "free_bytes"))):
            raise StorageOperationError("storage_cache_invalid")

    entry_paths = set()
    for entry in entries:
        if (not isinstance(entry, dict)
                or set(entry) != {"path", "parent_path", "volume_root", "name",
                                  "size_bytes", "depth", "kind", "quarantinable"}
                or any(not isinstance(entry.get(field), str)
                       or not 1 <= len(entry[field]) <= limit
                       for field, limit in (("path", 1024), ("parent_path", 1024),
                                            ("volume_root", 1024), ("name", 256)))
                or not _valid_count(entry.get("size_bytes"))
                or not isinstance(entry.get("depth"), int)
                or isinstance(entry.get("depth"), bool)
                or not 1 <= entry["depth"] <= 10
                or entry.get("kind") not in {"DIRECTORY", "FILE"}
                or not isinstance(entry.get("quarantinable"), bool)):
            raise StorageOperationError("storage_cache_invalid")
        path_key = _path_key(entry["path"])
        if path_key in entry_paths:
            raise StorageOperationError("storage_cache_invalid")
        entry_paths.add(path_key)

    if any(not isinstance(path, str) or not 1 <= len(path) <= 1024
           for path in scanned_paths):
        raise StorageOperationError("storage_cache_invalid")
    if len({_path_key(path) for path in scanned_paths}) != len(scanned_paths):
        raise StorageOperationError("storage_cache_invalid")
    return {
        "collected_at": collected_at,
        "volumes": volumes,
        "entries": entries,
        "scanned_paths": scanned_paths,
        "truncated": data["truncated"],
        "partial": data["partial"],
        "scan_approach": data["scan_approach"],
        "duration_ms": data["duration_ms"],
    }


def _read_cache(state_dir: Path, *, missing_ok: bool) -> dict | None:
    path = _cache_path(state_dir)
    try:
        if path.stat().st_size > MAX_CACHE_BYTES:
            raise StorageOperationError("storage_cache_invalid")
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if missing_ok:
            return None
        raise StorageOperationError("storage_cache_unavailable") from None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise StorageOperationError("storage_cache_invalid") from exc
    return _validate_cache(data)


def load_storage_scan_cache(state_dir: Path) -> dict:
    cache = _read_cache(state_dir, missing_ok=False)
    assert cache is not None
    return cache


def save_storage_scan_cache(
        state_dir: Path, scan: dict, *, folder_path: str | None = None) -> dict:
    previous = (_read_cache(state_dir, missing_ok=True)
                if folder_path is not None else None)
    if folder_path is None or previous is None:
        entries = list(scan["entries"])
        volumes = list(scan["volumes"])
        scanned_paths = [folder_path] if folder_path is not None else []
        truncated = bool(scan.get("truncated", False))
        partial = bool(scan.get("partial", False))
    else:
        entries = [entry for entry in previous["entries"]
                   if not _is_same_or_child(entry["path"], folder_path)]
        entries.extend(scan["entries"])
        volumes = list(previous["volumes"])
        for refreshed in scan["volumes"]:
            for index, volume in enumerate(volumes):
                if _path_key(volume["root"]) == _path_key(refreshed["root"]):
                    volumes[index] = refreshed
                    break
            else:
                volumes.append(refreshed)
        scanned_paths = list(previous["scanned_paths"])
        scanned_paths = [path for path in scanned_paths
                         if _path_key(path) != _path_key(folder_path)]
        scanned_paths.append(folder_path)
        scanned_paths = scanned_paths[-MAX_CACHED_FOLDERS:]
        truncated = previous["truncated"] or bool(scan.get("truncated", False))
        partial = previous["partial"] or bool(scan.get("partial", False))

    snapshot = _validate_cache({
        "version": CACHE_VERSION,
        "collected_at": scan["collected_at"],
        "volumes": volumes,
        "entries": entries,
        "scanned_paths": scanned_paths,
        "truncated": truncated,
        "partial": partial,
        "scan_approach": scan.get("scan_approach", "OPTIMIZED"),
        "duration_ms": scan.get("duration_ms"),
    })
    cache_file = _cache_path(state_dir)
    temp_path: Path | None = None
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=state_dir,
                prefix=".storage-scan-", suffix=".tmp", delete=False) as handle:
            json.dump({"version": CACHE_VERSION, **snapshot}, handle,
                      separators=(",", ":"), ensure_ascii=True)
            handle.flush()
            os.fsync(handle.fileno())
            temp_path = Path(handle.name)
        if temp_path.stat().st_size > MAX_CACHE_BYTES:
            raise StorageOperationError("storage_cache_write_failed")
        os.replace(temp_path, cache_file)
    except StorageOperationError:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise
    except OSError as exc:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise StorageOperationError("storage_cache_write_failed") from exc
    return snapshot
