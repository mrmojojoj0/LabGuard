from __future__ import annotations

import ctypes
import errno
import json
import os
import platform
import psutil
import shutil
import stat
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

MAX_SCAN_DEPTH = 10
MAX_SCAN_ENTRIES = 1500
MAX_SCAN_SECONDS = 30
MAX_STORAGE_VOLUMES = 64
MAX_STORAGE_DOWNLOAD_BYTES = 25 * 1024 * 1024 * 1024
MAX_STORAGE_FOLDER_BYTES = 5 * 1024 * 1024 * 1024
MAX_STORAGE_FOLDER_ENTRIES = 100_000
MAX_STORAGE_FOLDER_DEPTH = 64
MAX_STORAGE_FOLDER_NAME_BYTES = 64 * 1024 * 1024
QUARANTINE_DIRECTORY = ".labguard-quarantine"
LEGACY_PROFILE_EXCLUSIONS = {"all users", "default", "default user", "public", "defaultuser0"}
LEGACY_USER_DATA_DIRECTORIES = ("Desktop", "Documents", "Downloads", "Users")


class StorageOperationError(ValueError):
    def __init__(self, code: str, diagnostic: str | None = None):
        super().__init__(code)
        self.code = code
        self.diagnostic = diagnostic


def _storage_os_error_code(exc: OSError) -> str:
    if isinstance(exc, FileNotFoundError) or getattr(exc, "winerror", None) in {2, 3}:
        return "file_changed"
    if getattr(exc, "winerror", None) in {32, 33}:
        return "storage_file_busy"
    if (isinstance(exc, PermissionError)
            or getattr(exc, "winerror", None) == 5
            or exc.errno in {errno.EACCES, errno.EPERM}):
        return "storage_access_denied"
    return "storage_operation_failed"


def _windows_logical_drive_roots(drive_types: set[int]) -> list[Path]:
    try:
        kernel32 = ctypes.windll.kernel32
        drive_mask = kernel32.GetLogicalDrives()
    except (AttributeError, OSError):
        return []

    roots = []
    for index in range(26):
        if not drive_mask & (1 << index):
            continue
        root = Path(f"{chr(ord('A') + index)}:\\")
        try:
            if kernel32.GetDriveTypeW(str(root)) in drive_types:
                roots.append(root)
        except (AttributeError, OSError):
            continue
    return roots


def _fixed_volume_roots() -> list[Path]:
    roots: list[Path] = []
    try:
        partitions = psutil.disk_partitions(all=False)
    except (OSError, psutil.Error):
        partitions = []
    for partition in partitions[:64]:
        root = Path(partition.mountpoint)
        if platform.system() == "Windows":
            if not root.drive or root.drive.startswith("\\\\"):
                continue
            try:
                if ctypes.windll.kernel32.GetDriveTypeW(str(root)) != 3:
                    continue
            except (AttributeError, OSError):
                continue
        elif root.as_posix() != "/":
            continue
        if root not in roots:
            roots.append(root)
    if platform.system() == "Windows":
        for root in _windows_logical_drive_roots({3}):
            if root not in roots:
                roots.append(root)
    return roots


def _mounted_volume_roots() -> list[Path]:
    roots: list[Path] = []

    def add_root(root: Path) -> None:
        if root.is_absolute() and root not in roots and len(roots) < MAX_STORAGE_VOLUMES:
            roots.append(root)

    if platform.system() == "Windows":
        for root in _fixed_volume_roots():
            add_root(root)
        for root in _windows_logical_drive_roots({0, 2, 3, 4, 5, 6}):
            add_root(root)
    try:
        partitions = psutil.disk_partitions(all=True)
    except (OSError, psutil.Error):
        partitions = []
    for partition in partitions:
        add_root(Path(partition.mountpoint))
    return roots


def _is_reparse_or_link(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        stat = entry.stat(follow_symlinks=False)
    except OSError:
        return True
    return bool(getattr(stat, "st_file_attributes", 0) & 0x400)


def _is_path_reparse(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except OSError:
        return True
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & 0x400)


def _has_reparse_component(path: Path, root: Path) -> bool:
    try:
        components = path.relative_to(root).parts
    except ValueError:
        return True
    current = root
    for component in components:
        current = current / component
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        if stat.S_ISLNK(metadata.st_mode) or bool(
                getattr(metadata, "st_file_attributes", 0) & 0x400):
            return True
    return False


def _legacy_user_roots(volume_roots: list[Path]) -> list[Path]:
    """Roots used by the older user-data-only quarantine layout."""
    allowed: list[Path] = []
    for volume_root in volume_roots:
        users = volume_root / "Users"
        try:
            profiles = []
            with os.scandir(users) as profile_entries:
                for profile in profile_entries:
                    if len(profiles) >= 256:
                        break
                    profiles.append(profile)
        except OSError:
            continue
        for profile in profiles:
            if (profile.name.casefold() in LEGACY_PROFILE_EXCLUSIONS
                    or not profile.is_dir(follow_symlinks=False)
                    or _is_reparse_or_link(profile)):
                continue
            profile_path = Path(profile.path)
            for name in LEGACY_USER_DATA_DIRECTORIES:
                candidate = profile_path / name
                if candidate.is_dir() and not _is_path_reparse(candidate):
                    allowed.append(candidate)
            temp = profile_path / "AppData" / "Local" / "Temp"
            if temp.is_dir() and not any(
                    _is_path_reparse(parent)
                    for parent in (profile_path / "AppData",
                                   profile_path / "AppData" / "Local", temp)):
                allowed.append(temp)
    return allowed


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_quarantinable(path: Path, volume_roots: list[Path]) -> bool:
    try:
        lexical = Path(os.path.abspath(path))
        resolved = lexical.resolve(strict=True)
    except OSError:
        return False
    for root in volume_roots:
        try:
            lexical_root = Path(os.path.abspath(root))
            resolved_root = lexical_root.resolve(strict=True)
        except OSError:
            continue
        if (lexical != lexical_root and _is_within(lexical, lexical_root)
                and not _has_reparse_component(lexical, lexical_root)
                and resolved != resolved_root and _is_within(resolved, resolved_root)):
            return True
    return False


def _find_scan_target(path_text: str, volume_roots: list[Path]) -> tuple[Path, Path]:
    candidate = Path(path_text)
    if not candidate.is_absolute():
        raise StorageOperationError("path_not_allowed")
    try:
        lexical = Path(os.path.abspath(candidate))
        target = lexical.resolve(strict=True)
    except OSError as exc:
        raise StorageOperationError("path_not_found") from exc
    for root in volume_roots:
        try:
            lexical_root = Path(os.path.abspath(root))
            resolved_root = lexical_root.resolve(strict=True)
        except OSError:
            continue
        if (_is_within(lexical, lexical_root)
                and not _has_reparse_component(lexical, lexical_root)
                and _is_within(target, resolved_root)
                and target.is_dir()):
            return target, root
    raise StorageOperationError("path_not_allowed")


def _scan_storage(
        path: str | None,
        volume_scanner: Callable[..., tuple[list[dict], bool]]) -> dict:
    roots = _mounted_volume_roots()
    if not roots:
        raise StorageOperationError("no_mounted_volumes")
    deadline = time.monotonic() + MAX_SCAN_SECONDS if path is None else None
    entry_budget = [MAX_SCAN_ENTRIES] if path is None else None
    volumes: list[dict] = []
    entries: list[dict] = []
    partial = False
    if path is not None:
        scan_root, volume_root = _find_scan_target(path, roots)
        try:
            usage = psutil.disk_usage(str(volume_root))
            volume = {
                "root": str(volume_root),
                "total_bytes": int(usage.total),
                "used_bytes": int(usage.used),
                "free_bytes": int(usage.free),
            }
        except (OSError, psutil.Error):
            partial = True
            volume = {
                "root": str(volume_root),
                "total_bytes": None,
                "used_bytes": None,
                "free_bytes": None,
            }
        volumes.append(volume)
        folder_entries, folder_partial = volume_scanner(
            volume_root, roots, deadline, entry_budget,
            scan_root=scan_root, include_files=True, base_depth=1,
            max_depth=None)
        entries.extend(folder_entries)
        partial = partial or folder_partial
        entries.sort(key=lambda item: (
            str(item["parent_path"]).casefold(),
            item["kind"] != "DIRECTORY",
            -item["size_bytes"],
            str(item["path"]).casefold(),
        ))
        return {
            "collected_at": datetime.now(UTC).isoformat(),
            "volumes": volumes,
            "entries": entries,
            "truncated": (
                entry_budget is not None and entry_budget[0] <= 0
                or deadline is not None and time.monotonic() >= deadline
            ),
            "partial": partial,
        }

    for root in roots:
        try:
            usage = psutil.disk_usage(str(root))
            volumes.append({
                "root": str(root),
                "total_bytes": int(usage.total),
                "used_bytes": int(usage.used),
                "free_bytes": int(usage.free),
            })
        except (OSError, psutil.Error):
            partial = True
            volumes.append({
                "root": str(root),
                "total_bytes": None,
                "used_bytes": None,
                "free_bytes": None,
            })

    for root in roots:
        if time.monotonic() >= deadline:
            partial = True
            break
        volume_entries, volume_partial = volume_scanner(
            root, roots, deadline, entry_budget, include_files=True)
        entries.extend(volume_entries)
        partial = partial or volume_partial
        if (time.monotonic() >= deadline or entry_budget[0] <= 0):
            partial = True
            break
    entries.sort(key=lambda item: (
        str(item["volume_root"]).casefold(),
        item["depth"],
        str(item["parent_path"]).casefold(),
        -item["size_bytes"],
    ))
    return {
        "collected_at": datetime.now(UTC).isoformat(),
        "volumes": volumes,
        "entries": entries,
        "truncated": entry_budget[0] <= 0 or time.monotonic() >= deadline,
        "partial": partial,
    }


def _index_path(state_dir: Path) -> Path:
    return state_dir / "storage-quarantine.json"


def _load_quarantine_index(state_dir: Path) -> list[dict]:
    path = _index_path(state_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise StorageOperationError("quarantine_index_unavailable") from exc
    if not isinstance(data, list) or len(data) > 1024:
        raise StorageOperationError("quarantine_index_invalid")
    valid = []
    for item in data:
        legacy_keys = {"quarantine_id", "request_id", "original_path",
                       "quarantine_path", "size_bytes", "quarantined_at"}
        current_keys = legacy_keys | {"kind"}
        if (not isinstance(item, dict)
                or set(item) not in (legacy_keys, current_keys)
                or not isinstance(item["quarantine_id"], str)
                or not isinstance(item["request_id"], str)
                or not isinstance(item["original_path"], str)
                or not isinstance(item["quarantine_path"], str)
                or not isinstance(item["size_bytes"], int)
                or isinstance(item["size_bytes"], bool)
                or item["size_bytes"] < 0
                or not isinstance(item["quarantined_at"], str)):
            raise StorageOperationError("quarantine_index_invalid")
        item.setdefault("kind", "DIRECTORY")
        if item["kind"] not in {"DIRECTORY", "FILE"}:
            raise StorageOperationError("quarantine_index_invalid")
        try:
            UUID(item["quarantine_id"])
            UUID(item["request_id"])
        except ValueError as exc:
            raise StorageOperationError("quarantine_index_invalid") from exc
        valid.append(item)
    return valid


def _save_quarantine_index(state_dir: Path, items: list[dict]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = _index_path(state_dir)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=state_dir,
                prefix=".storage-quarantine-", suffix=".tmp", delete=False) as handle:
            json.dump(items, handle, separators=(",", ":"), ensure_ascii=True)
            handle.flush()
            os.fsync(handle.fileno())
            temp_path = Path(handle.name)
        os.replace(temp_path, path)
    except OSError as exc:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError as cleanup_error:
                raise StorageOperationError("quarantine_index_temp_cleanup_failed") from cleanup_error
        raise StorageOperationError("quarantine_index_write_failed") from exc


def _find_storage_target(path_text: str) -> tuple[Path, Path]:
    candidate = Path(path_text)
    if not candidate.is_absolute():
        raise StorageOperationError("path_not_allowed", "relative_path")
    try:
        lexical = Path(os.path.abspath(candidate))
        target = lexical.resolve(strict=True)
    except OSError as exc:
        raise StorageOperationError(_storage_os_error_code(exc)) from exc
    roots = _mounted_volume_roots()
    saw_volume_root = False
    saw_reparse_component = False
    saw_outside_target = False
    for root in roots:
        try:
            lexical_root = Path(os.path.abspath(root))
            resolved_root = lexical_root.resolve(strict=True)
        except OSError:
            continue
        if lexical == lexical_root or target == resolved_root:
            saw_volume_root = True
            continue
        if not _is_within(lexical, lexical_root):
            continue
        if _has_reparse_component(lexical, lexical_root):
            saw_reparse_component = True
            continue
        if not _is_within(target, resolved_root):
            saw_outside_target = True
            continue
        if not target.is_dir() and not target.is_file():
            raise StorageOperationError("not_a_regular_file_or_directory")
        return target, resolved_root
    reason = (
        "reparse_component" if saw_reparse_component
        else "volume_root" if saw_volume_root
        else "resolved_outside_volume" if saw_outside_target
        else "no_matching_mounted_volume"
    )
    raise StorageOperationError("path_not_allowed", reason)


def open_storage_file(path_text: str, expected_size: int):
    if (not isinstance(path_text, str) or not path_text
            or type(expected_size) is not int or expected_size < 0):
        raise StorageOperationError("invalid_request")
    if expected_size > MAX_STORAGE_DOWNLOAD_BYTES:
        raise StorageOperationError("file_too_large")
    target, _volume_root = _find_storage_target(path_text)
    if not target.is_file() or any(
            part.casefold() == QUARANTINE_DIRECTORY.casefold()
            for part in target.parts):
        raise StorageOperationError("not_a_regular_file_or_directory")
    stream = None
    try:
        stream = target.open("rb")
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise StorageOperationError("not_a_regular_file_or_directory")
        if metadata.st_size != expected_size:
            raise StorageOperationError("file_changed")
        return stream, metadata
    except StorageOperationError:
        if stream is not None:
            stream.close()
        raise
    except OSError as exc:
        if stream is not None:
            stream.close()
        raise StorageOperationError(_storage_os_error_code(exc)) from exc


def read_storage_file_chunk(stream, chunk_bytes: int) -> bytes:
    try:
        return stream.read(chunk_bytes)
    except OSError as exc:
        raise StorageOperationError(_storage_os_error_code(exc)) from exc


def verify_storage_file_unchanged(stream, expected_size: int, bytes_read: int,
                                  initial_metadata) -> None:
    try:
        final_metadata = os.fstat(stream.fileno())
    except OSError as exc:
        raise StorageOperationError(_storage_os_error_code(exc)) from exc
    if (bytes_read != expected_size
            or final_metadata.st_size != initial_metadata.st_size
            or final_metadata.st_mtime_ns != initial_metadata.st_mtime_ns):
        raise StorageOperationError("file_changed")


def read_storage_file(path_text: str, expected_size: int) -> bytes:
    """Read a scanned file with bounded per-read allocations for callers needing bytes."""
    stream, metadata = open_storage_file(path_text, expected_size)
    content = bytearray()
    try:
        while len(content) < expected_size:
            chunk = read_storage_file_chunk(
                stream, min(512 * 1024, expected_size - len(content)))
            if not chunk:
                break
            content.extend(chunk)
        verify_storage_file_unchanged(stream, expected_size, len(content), metadata)
    finally:
        stream.close()
    return bytes(content)


def prepare_storage_folder_zip(path_text: str) -> tuple[Path, Path, list[tuple[Path, str, bool, int, int]], int]:
    if not isinstance(path_text, str) or not path_text:
        raise StorageOperationError("path_not_allowed")
    target, volume_root = _find_storage_target(path_text)
    if not target.is_dir() or any(
            part.casefold() == QUARANTINE_DIRECTORY.casefold()
            for part in target.parts):
        raise StorageOperationError("not_a_regular_file_or_directory")

    entries: list[tuple[Path, str, bool, int, int]] = []
    total_bytes = 0
    total_entries = 0
    total_name_bytes = len(f"{target.name}/".encode("utf-8", errors="replace"))
    try:
        root_metadata = target.lstat()
    except OSError as exc:
        raise StorageOperationError(_storage_os_error_code(exc)) from exc
    if (not stat.S_ISDIR(root_metadata.st_mode)
            or getattr(root_metadata, "st_file_attributes", 0) & 0x400):
        raise StorageOperationError("path_not_allowed")
    entries.append((target, f"{target.name}/", True, 0, root_metadata.st_mtime_ns))
    pending: list[tuple[Path, str, int]] = [(target, "", 0)]

    while pending:
        directory, relative_directory, depth = pending.pop()
        try:
            with os.scandir(directory) as iterator:
                children = list(iterator)
        except OSError as exc:
            raise StorageOperationError(_storage_os_error_code(exc)) from exc
        for child in children:
            if child.name.casefold() == QUARANTINE_DIRECTORY.casefold():
                continue
            relative = f"{relative_directory}/{child.name}" if relative_directory else child.name
            archive_name = f"{target.name}/{relative}"
            name_bytes = len(archive_name.encode("utf-8", errors="replace"))
            total_name_bytes += name_bytes
            if name_bytes > 4096 or total_name_bytes > MAX_STORAGE_FOLDER_NAME_BYTES:
                raise StorageOperationError("folder_too_many_files")
            child_path = Path(child.path)
            try:
                metadata = child.stat(follow_symlinks=False)
            except OSError as exc:
                raise StorageOperationError(_storage_os_error_code(exc)) from exc
            if (stat.S_ISLNK(metadata.st_mode)
                    or getattr(metadata, "st_file_attributes", 0) & 0x400):
                raise StorageOperationError("path_not_allowed")
            total_entries += 1
            if total_entries > MAX_STORAGE_FOLDER_ENTRIES:
                raise StorageOperationError("folder_too_many_files")
            if stat.S_ISDIR(metadata.st_mode):
                if depth >= MAX_STORAGE_FOLDER_DEPTH:
                    raise StorageOperationError("folder_too_many_files")
                entries.append((child_path, f"{archive_name}/", True,
                                0, metadata.st_mtime_ns))
                pending.append((child_path, relative, depth + 1))
            elif stat.S_ISREG(metadata.st_mode):
                size_bytes = max(0, metadata.st_size)
                total_bytes += size_bytes
                if total_bytes > MAX_STORAGE_FOLDER_BYTES:
                    raise StorageOperationError("folder_too_large")
                entries.append((child_path, archive_name, False,
                                size_bytes, metadata.st_mtime_ns))
            else:
                raise StorageOperationError("path_not_allowed")

    return target, volume_root, entries, total_bytes


def write_storage_folder_zip(volume_root: Path,
                             entries: list[tuple[Path, str, bool, int, int]],
                             output) -> None:
    import zipfile

    try:
        if not output.seekable():
            raise StorageOperationError("storage_operation_failed")
        with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6, allowZip64=True) as archive:
            for path, archive_name, is_directory, size_bytes, modified_ns in entries:
                if _has_reparse_component(path, volume_root):
                    raise StorageOperationError("path_not_allowed")
                try:
                    metadata = path.lstat()
                except OSError as exc:
                    raise StorageOperationError(_storage_os_error_code(exc)) from exc
                if (getattr(metadata, "st_file_attributes", 0) & 0x400
                        or is_directory and not stat.S_ISDIR(metadata.st_mode)
                        or not is_directory and (
                            not stat.S_ISREG(metadata.st_mode)
                            or metadata.st_size != size_bytes
                            or metadata.st_mtime_ns != modified_ns)):
                    raise StorageOperationError("file_changed")
                if is_directory:
                    archive.writestr(archive_name, b"")
                    continue
                try:
                    with path.open("rb") as source, archive.open(
                            archive_name, "w",
                            force_zip64=size_bytes >= zipfile.ZIP64_LIMIT) as destination:
                        opened = os.fstat(source.fileno())
                        if (not stat.S_ISREG(opened.st_mode)
                                or opened.st_size != size_bytes
                                or opened.st_mtime_ns != modified_ns):
                            raise StorageOperationError("file_changed")
                        remaining = size_bytes
                        while remaining:
                            block = source.read(min(1024 * 1024, remaining))
                            if not block:
                                raise StorageOperationError("file_changed")
                            destination.write(block)
                            remaining -= len(block)
                        if source.read(1):
                            raise StorageOperationError("file_changed")
                        final_metadata = os.fstat(source.fileno())
                        if (final_metadata.st_size != size_bytes
                                or final_metadata.st_mtime_ns != modified_ns):
                            raise StorageOperationError("file_changed")
                except StorageOperationError:
                    raise
                except OSError as exc:
                    raise StorageOperationError(_storage_os_error_code(exc)) from exc
        output.flush()
        output.seek(0)
        with zipfile.ZipFile(output, mode="r", allowZip64=True) as verification:
            for info in verification.infolist():
                with verification.open(info):
                    pass
        output.seek(0, os.SEEK_END)
    except StorageOperationError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise StorageOperationError("storage_operation_failed") from exc


def quarantine_path(path: str, request_id: str, size_bytes: int,
                    expected_kind: str, state_dir: Path) -> dict:
    if expected_kind not in {"DIRECTORY", "FILE"}:
        raise StorageOperationError("invalid_request")
    try:
        request_uuid = UUID(request_id)
    except (TypeError, ValueError) as exc:
        raise StorageOperationError("invalid_request") from exc
    items = _load_quarantine_index(state_dir)
    existing = next((item for item in items if item["request_id"] == str(request_uuid)), None)
    if existing is not None:
        return {
            "quarantine_id": existing["quarantine_id"],
            "original_path": existing["original_path"],
            "size_bytes": existing["size_bytes"],
            "kind": existing["kind"],
            "quarantined_at": existing["quarantined_at"],
        }

    target, volume_root = _find_storage_target(path)
    target_kind = "DIRECTORY" if target.is_dir() else "FILE"
    if expected_kind != target_kind:
        raise StorageOperationError("path_type_changed")
    if QUARANTINE_DIRECTORY.casefold() in {part.casefold() for part in target.parts}:
        raise StorageOperationError("path_not_allowed")
    quarantine_id = str(UUID(request_id))
    quarantine_root = volume_root / QUARANTINE_DIRECTORY
    destination = quarantine_root / quarantine_id
    try:
        if quarantine_root.exists():
            resolved_quarantine_root = quarantine_root.resolve(strict=True)
            if (not quarantine_root.is_dir()
                    or _is_path_reparse(quarantine_root)
                    or not _is_within(resolved_quarantine_root, volume_root)):
                raise StorageOperationError("quarantine_path_invalid")
        else:
            quarantine_root.mkdir()
        if destination.exists() or destination.is_symlink():
            raise StorageOperationError("quarantine_destination_exists")
        item = {
            "quarantine_id": quarantine_id,
            "request_id": str(request_uuid),
            "original_path": str(target),
            "quarantine_path": str(destination),
            "size_bytes": max(0, size_bytes),
            "kind": target_kind,
            "quarantined_at": datetime.now(UTC).isoformat(),
        }
        items.append(item)
        _save_quarantine_index(state_dir, items)
        os.replace(target, destination)
    except StorageOperationError:
        items = [item for item in items if item["quarantine_id"] != quarantine_id]
        _save_quarantine_index(state_dir, items)
        raise
    except OSError as exc:
        items = [item for item in items if item["quarantine_id"] != quarantine_id]
        _save_quarantine_index(state_dir, items)
        raise StorageOperationError("quarantine_failed") from exc
    return {
        "quarantine_id": quarantine_id,
        "original_path": str(target),
        "size_bytes": max(0, size_bytes),
        "kind": item["kind"],
        "quarantined_at": item["quarantined_at"],
    }


def list_quarantined(state_dir: Path) -> list[dict]:
    items = _load_quarantine_index(state_dir)
    result: list[dict] = []
    changed = False
    for item in items:
        quarantine_path = Path(item["quarantine_path"])
        if not os.path.lexists(quarantine_path):
            changed = True
            continue
        is_directory = item["kind"] == "DIRECTORY" and quarantine_path.is_dir()
        is_file = item["kind"] == "FILE" and quarantine_path.is_file()
        if ((is_directory or is_file)
                and not _is_path_reparse(quarantine_path)):
            result.append({
                "quarantine_id": item["quarantine_id"],
                "original_path": item["original_path"],
                "size_bytes": item["size_bytes"],
                "kind": item["kind"],
                "quarantined_at": item["quarantined_at"],
            })
        else:
            result.append({
                "quarantine_id": item["quarantine_id"],
                "original_path": item["original_path"],
                "size_bytes": item["size_bytes"],
                "kind": item["kind"],
                "quarantined_at": item["quarantined_at"],
            })
    if changed:
        retained = {item["quarantine_id"] for item in result}
        _save_quarantine_index(
            state_dir, [item for item in items if item["quarantine_id"] in retained])
    return result


def restore_quarantined(quarantine_id: str, state_dir: Path) -> dict:
    try:
        target_id = str(UUID(quarantine_id))
    except (TypeError, ValueError) as exc:
        raise StorageOperationError("quarantine_not_found") from exc
    items = _load_quarantine_index(state_dir)
    item = next((value for value in items if value["quarantine_id"] == target_id), None)
    if item is None:
        raise StorageOperationError("quarantine_not_found")
    original, quarantine_locations = _quarantine_location_options(
        item["original_path"], target_id)
    quarantine_path = Path(item["quarantine_path"])
    quarantine_root = next((root for root, expected in quarantine_locations
                            if quarantine_path == expected), None)
    quarantine_kind_matches = (
        quarantine_path.is_dir() if item["kind"] == "DIRECTORY"
        else quarantine_path.is_file()
    )
    if (quarantine_root is None or not quarantine_kind_matches
            or _is_path_reparse(quarantine_path)
            or _has_reparse_component(quarantine_path, quarantine_root)):
        raise StorageOperationError("quarantine_not_found")
    if os.path.lexists(original):
        raise StorageOperationError("restore_target_exists")
    try:
        original.parent.mkdir(parents=True, exist_ok=True)
        os.replace(quarantine_path, original)
    except OSError as exc:
        raise StorageOperationError("restore_failed") from exc
    _save_quarantine_index(
        state_dir, [value for value in items if value["quarantine_id"] != target_id])
    return {
        "quarantine_id": target_id,
        "original_path": str(original),
        "size_bytes": item["size_bytes"],
        "kind": item["kind"],
    }


def _clear_readonly_file(path: Path) -> None:
    metadata = path.lstat()
    attributes = getattr(metadata, "st_file_attributes", 0)
    if (stat.S_ISLNK(metadata.st_mode) or attributes & 0x400
            or not stat.S_ISREG(metadata.st_mode)):
        raise StorageOperationError("quarantine_path_invalid")
    if os.name == "nt":
        if attributes & 0x1:
            if not ctypes.windll.kernel32.SetFileAttributesW(str(path), attributes & ~0x1):
                raise OSError("Could not clear the read-only attribute")
    else:
        mode = stat.S_IMODE(metadata.st_mode)
        if not mode & stat.S_IWUSR:
            os.chmod(path, mode | stat.S_IWUSR, follow_symlinks=False)


def _retry_readonly_delete(function, path, error) -> None:
    if not isinstance(error, PermissionError):
        raise error
    _clear_readonly_file(Path(path))
    function(path)


def _purge_quarantine_item(item: dict) -> None:
    _, quarantine_locations = _quarantine_location_options(
        item["original_path"], item["quarantine_id"])
    quarantine_path = Path(item["quarantine_path"])
    quarantine_root = next((root for root, expected in quarantine_locations
                            if quarantine_path == expected), None)
    if quarantine_root is None:
        raise StorageOperationError("quarantine_path_invalid")
    if not os.path.lexists(quarantine_path):
        raise StorageOperationError("quarantine_not_found")
    if (_is_path_reparse(quarantine_path)
            or _has_reparse_component(quarantine_path, quarantine_root)):
        raise StorageOperationError("quarantine_path_invalid")
    if item["kind"] == "DIRECTORY":
        if not quarantine_path.is_dir():
            raise StorageOperationError("quarantine_not_found")
        shutil.rmtree(quarantine_path, onexc=_retry_readonly_delete)
    else:
        if not quarantine_path.is_file():
            raise StorageOperationError("quarantine_not_found")
        _clear_readonly_file(quarantine_path)
        quarantine_path.unlink()


def purge_quarantined(quarantine_ids: list[str], state_dir: Path,
                      expires_at: datetime | None = None) -> list[dict]:
    if (not isinstance(quarantine_ids, list) or not quarantine_ids
            or len(quarantine_ids) > 1024):
        raise StorageOperationError("invalid_request")
    parsed_ids: list[str] = []
    try:
        for quarantine_id in quarantine_ids:
            if not isinstance(quarantine_id, str):
                raise ValueError("invalid quarantine ID")
            parsed_ids.append(str(UUID(quarantine_id)))
    except ValueError as exc:
        raise StorageOperationError("invalid_request") from exc
    if len(set(parsed_ids)) != len(parsed_ids):
        raise StorageOperationError("invalid_request")

    remaining_items = _load_quarantine_index(state_dir)
    index_changed = False
    results: list[dict] = []
    for quarantine_id in parsed_ids:
        if expires_at is not None and datetime.now(UTC) >= expires_at:
            results.extend({
                "quarantine_id": pending_id,
                "status": "FAILED",
                "result_code": "request_expired",
            } for pending_id in parsed_ids[len(results):])
            break
        item = next((value for value in remaining_items
                     if value["quarantine_id"] == quarantine_id), None)
        if item is None:
            results.append({
                "quarantine_id": quarantine_id,
                "status": "FAILED",
                "result_code": "quarantine_not_found",
            })
            continue
        try:
            _purge_quarantine_item(item)
            remaining_items = [value for value in remaining_items
                               if value["quarantine_id"] != quarantine_id]
            index_changed = True
            results.append({
                "quarantine_id": quarantine_id,
                "status": "PURGED",
                "result_code": None,
            })
        except StorageOperationError as exc:
            results.append({
                "quarantine_id": quarantine_id,
                "status": "FAILED",
                "result_code": exc.code,
            })
        except OSError:
            results.append({
                "quarantine_id": quarantine_id,
                "status": "FAILED",
                "result_code": "quarantine_purge_failed",
            })
    if index_changed:
        try:
            _save_quarantine_index(state_dir, remaining_items)
        except StorageOperationError as exc:
            for result in results:
                if result["status"] == "PURGED":
                    result["status"] = "FAILED"
                    result["result_code"] = exc.code
    return results


def _find_storage_target_parent(path_text: str) -> tuple[Path, Path]:
    candidate = Path(path_text)
    if not candidate.is_absolute():
        raise StorageOperationError("path_not_allowed")
    lexical = Path(os.path.abspath(candidate))
    roots = _mounted_volume_roots()
    for root in roots:
        try:
            lexical_root = Path(os.path.abspath(root))
            resolved_root = lexical_root.resolve(strict=True)
            resolved_target = lexical.resolve(strict=False)
        except OSError:
            continue
        parent = lexical.parent
        if (lexical != lexical_root and _is_within(lexical, lexical_root)
                and not _has_reparse_component(parent, lexical_root)
                and resolved_target != resolved_root
                and _is_within(resolved_target, resolved_root)):
            return lexical, resolved_root
    raise StorageOperationError("path_not_allowed")


def _quarantine_location_options(
        original_path: str, quarantine_id: str) -> tuple[Path, list[tuple[Path, Path]]]:
    original, volume_root = _find_storage_target_parent(original_path)
    locations = [(volume_root, volume_root / QUARANTINE_DIRECTORY / quarantine_id)]
    for legacy_root in _legacy_user_roots(_fixed_volume_roots()):
        lexical_root = Path(os.path.abspath(legacy_root))
        if not _is_within(original, lexical_root):
            continue
        try:
            resolved_root = lexical_root.resolve(strict=True)
        except OSError:
            continue
        if not any(root == resolved_root for root, _ in locations):
            locations.append((resolved_root, resolved_root / QUARANTINE_DIRECTORY / quarantine_id))
    return original, locations
