"""Storage and retention for administrator uploaded installer files."""
from __future__ import annotations

import os
import re
import hashlib
import json
import shutil
import threading
import zlib
import zipfile
from datetime import datetime, timedelta, timezone
from email.parser import Parser
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version
from pathlib import Path
from typing import Iterable
from uuid import UUID, uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from labguard_server.core.models import Administrator, FileDelivery, FileUpload, now_utc
from labguard_server.core.services import audit

ALLOWED_EXTENSIONS = {".exe", ".msi", ".msix", ".appx", ".zip", ".whl"}
MAX_BULK_FILES = 50
RETENTION = timedelta(hours=24)
CHUNK_SIZE = 8 * 1024 * 1024
UPLOAD_SESSION_RETENTION = timedelta(hours=24)
_STORED_FILENAME = re.compile(r"^[0-9a-f]{32}\.(?:exe|msi|msix|appx|zip)$")
_UPLOAD_DIRECTORY = re.compile(r"^[0-9a-f]{32}$")
_UPLOAD_SESSIONS_DIRECTORY = ".upload-sessions"
_upload_session_locks: dict[str, threading.Lock] = {}
_upload_session_locks_guard = threading.Lock()


def storage_root() -> Path:
    user_profile = os.environ.get("USERPROFILE") or str(Path.home())
    root = (Path(user_profile) / "Downloads" / "LabGuard").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _stored_path(stored_filename: str, original_filename: str | None = None) -> Path:
    root = storage_root()
    if _UPLOAD_DIRECTORY.fullmatch(stored_filename):
        if original_filename is None or _filename_error(original_filename):
            raise ValueError("Invalid original file name")
        directory = root / stored_filename
        path = directory / original_filename
        if (directory.parent != root or path.parent != directory
                or directory.is_symlink()):
            raise ValueError("Invalid stored file path")
        return path
    # Keep uploads made before original-name storage readable until retention
    # cleanup removes their legacy UUID-named files.
    if not _STORED_FILENAME.fullmatch(stored_filename):
        raise ValueError("Invalid stored file name")
    path = root / stored_filename
    if path.parent != root:
        raise ValueError("Invalid stored file path")
    return path


def _remove_stored_path(path: Path) -> None:
    path.unlink(missing_ok=True)
    root = storage_root()
    if path.parent != root and path.parent.parent == root:
        path.parent.rmdir()


def _upload_session_root() -> Path:
    storage = storage_root()
    root = storage / _UPLOAD_SESSIONS_DIRECTORY
    if root.is_symlink():
        raise OSError("Upload session storage cannot be a symbolic link")
    root.mkdir(exist_ok=True)
    if root.resolve().parent != storage:
        raise OSError("Invalid upload session storage path")
    return root


def _upload_session_path(session_id: UUID) -> Path:
    root = _upload_session_root()
    directory = root / session_id.hex
    if directory.parent != root or directory.is_symlink():
        raise ValueError("Invalid upload session path")
    return directory


def _upload_session_lock(session_id: UUID) -> threading.Lock:
    key = session_id.hex
    with _upload_session_locks_guard:
        return _upload_session_locks.setdefault(key, threading.Lock())


def _write_upload_session_metadata(path: Path, metadata: dict) -> None:
    temporary = path / "metadata.tmp"
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(metadata, stream, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path / "metadata.json")


def _read_upload_session(session_id: UUID, admin_id: UUID) -> tuple[Path, dict]:
    try:
        path = _upload_session_path(session_id)
        metadata_path = path / "metadata.json"
        if path.is_symlink() or not path.is_dir() or metadata_path.is_symlink():
            raise ValueError("Invalid upload session path")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            raise ValueError("Invalid upload session metadata")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=404, detail={
            "code": "upload_session_not_found", "message": "Upload session not found."
        }) from exc
    if metadata.get("admin_id") != str(admin_id):
        raise HTTPException(status_code=404, detail={
            "code": "upload_session_not_found", "message": "Upload session not found."
        })
    try:
        expires_at = datetime.fromisoformat(metadata["expires_at"])
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail={
            "code": "upload_session_not_found", "message": "Upload session not found."
        }) from exc
    if expires_at <= now_utc():
        _remove_upload_session(session_id)
        raise HTTPException(status_code=410, detail={
            "code": "upload_session_expired", "message": "The upload session expired."
        })
    return path, metadata


def _remove_upload_session(session_id: UUID) -> None:
    try:
        path = _upload_session_path(session_id)
        if path.exists() and not path.is_symlink() and path.parent == _upload_session_root():
            shutil.rmtree(path)
    finally:
        with _upload_session_locks_guard:
            _upload_session_locks.pop(session_id.hex, None)


def create_upload_session(settings, filename: str, file_size: int, admin_id: UUID) -> dict:
    invalid = _filename_error(filename)
    if invalid:
        return _upload_result(filename=filename or "Unnamed file", status="FAILED",
                              error_code=invalid[0], message=invalid[1])
    if file_size == 0:
        return _upload_result(filename=filename, status="FAILED",
                              error_code="empty_file", message="Empty files cannot be uploaded.")
    if file_size > settings.file_upload_max_size_mb * 1024 * 1024:
        return _upload_result(filename=filename, status="FAILED",
            error_code="file_too_large",
            message=f"The file exceeds the {settings.file_upload_max_size_mb} MiB limit.")

    session_id = uuid4()
    try:
        path = _upload_session_path(session_id)
        path.mkdir()
        _write_upload_session_metadata(path, {
            "admin_id": str(admin_id),
            "filename": filename,
            "file_size": file_size,
            "next_chunk_index": 0,
            "created_at": now_utc().isoformat(),
            "expires_at": (now_utc() + UPLOAD_SESSION_RETENTION).isoformat(),
        })
    except OSError as exc:
        if "path" in locals() and path.exists() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        raise HTTPException(status_code=500, detail={
            "code": "upload_session_create_failed",
            "message": "The server could not start this upload.",
        }) from exc
    return {"upload_id": str(session_id), "chunk_size": CHUNK_SIZE}


def accept_upload_chunk(session_id: UUID, admin_id: UUID, chunk_index: int, chunk: bytes) -> dict:
    with _upload_session_lock(session_id):
        path, metadata = _read_upload_session(session_id, admin_id)
        file_size = metadata.get("file_size")
        next_chunk_index = metadata.get("next_chunk_index")
        if (not isinstance(file_size, int) or isinstance(file_size, bool)
                or not isinstance(next_chunk_index, int) or isinstance(next_chunk_index, bool)):
            raise HTTPException(status_code=404, detail={
                "code": "upload_session_not_found", "message": "Upload session not found."
            })
        chunk_count = (file_size + CHUNK_SIZE - 1) // CHUNK_SIZE
        if chunk_index < 0 or chunk_index >= chunk_count:
            raise HTTPException(status_code=400, detail={
                "code": "upload_chunk_index_invalid", "message": "The upload chunk index is invalid."
            })
        expected_size = min(CHUNK_SIZE, file_size - chunk_index * CHUNK_SIZE)
        if len(chunk) != expected_size:
            raise HTTPException(status_code=400, detail={
                "code": "upload_chunk_size_invalid", "message": "The upload chunk has an unexpected size."
            })
        chunk_path = path / f"chunk-{chunk_index:08d}.part"
        if chunk_index < next_chunk_index:
            try:
                duplicate_matches = (
                    not chunk_path.is_symlink()
                    and chunk_path.is_file()
                    and chunk_path.read_bytes() == chunk
                )
            except OSError:
                duplicate_matches = False
            if not duplicate_matches:
                raise HTTPException(status_code=409, detail={
                    "code": "upload_chunk_conflict", "message": "This upload chunk was already received with different data."
                })
            return {"accepted": True, "next_chunk_index": next_chunk_index, "duplicate": True}
        if chunk_index != next_chunk_index:
            raise HTTPException(status_code=409, detail={
                "code": "upload_chunk_out_of_order", "message": "Upload chunks must be sent in order."
            })
        if chunk_path.exists():
            try:
                duplicate_matches = not chunk_path.is_symlink() and chunk_path.read_bytes() == chunk
            except OSError:
                duplicate_matches = False
            if not duplicate_matches:
                raise HTTPException(status_code=409, detail={
                    "code": "upload_chunk_conflict", "message": "This upload chunk was already received with different data."
                })
            metadata["next_chunk_index"] = chunk_index + 1
            metadata["expires_at"] = (now_utc() + UPLOAD_SESSION_RETENTION).isoformat()
            _write_upload_session_metadata(path, metadata)
            return {"accepted": True, "next_chunk_index": chunk_index + 1, "duplicate": True}
        temporary = path / f"chunk-{chunk_index:08d}.tmp"
        try:
            with temporary.open("xb") as stream:
                stream.write(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(chunk_path)
            metadata["next_chunk_index"] = chunk_index + 1
            metadata["expires_at"] = (now_utc() + UPLOAD_SESSION_RETENTION).isoformat()
            _write_upload_session_metadata(path, metadata)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            raise HTTPException(status_code=500, detail={
                "code": "upload_chunk_store_failed", "message": "The server could not store this upload chunk."
            }) from exc
        return {"accepted": True, "next_chunk_index": chunk_index + 1, "duplicate": False}


def cleanup_expired_upload_sessions() -> int:
    root = _upload_session_root()
    now = now_utc()
    removed = 0
    for path in root.iterdir():
        if (not _UPLOAD_DIRECTORY.fullmatch(path.name) or path.is_symlink()
                or not path.is_dir() or path.parent != root):
            continue
        try:
            metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
            expires_at = datetime.fromisoformat(metadata["expires_at"])
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= now:
                shutil.rmtree(path)
                removed += 1
                with _upload_session_locks_guard:
                    _upload_session_locks.pop(path.name, None)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
    return removed


def _filename_error(filename: str | None) -> tuple[str, str] | None:
    if not filename:
        return "invalid_filename", "The file must have a name."
    if (len(filename) > 255 or filename in {".", ".."}
            or any(char in filename for char in ("/", "\\", ":", "\x00", "<", ">", '"', "|", "?", "*"))
            or any(ord(char) < 32 or ord(char) == 127 for char in filename)
            or filename.endswith((".", " "))):
        return "invalid_filename", "The filename is invalid or contains a path."
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        return "unsupported_file_type", "Allowed file types are EXE, MSI, MSIX, APPX, ZIP, and LabGuard client WHL."
    if Path(filename).stem.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        return "invalid_filename", "The filename is reserved by Windows."
    return None


def _upload_result(*, filename: str, status: str, file_id: UUID | None = None,
                   size: int | None = None, uploaded_at=None, expires_at=None,
                   error_code: str | None = None, message: str | None = None,
                   agent_version: str | None = None) -> dict:
    return {
        "id": str(file_id) if file_id else None,
        "original_filename": filename,
        "file_size": size,
        "uploaded_at": uploaded_at.isoformat() if uploaded_at else None,
        "expires_at": expires_at.isoformat() if expires_at else None,
        "agent_version": agent_version,
        "status": status,
        "error_code": error_code,
        "message": message,
    }


def _store_upload_chunks(db: Session, settings, filename: str, chunks: Iterable[bytes],
                         admin_id: UUID, file_id: UUID) -> dict:
    invalid = _filename_error(filename)
    if invalid:
        return _upload_result(filename=filename or "Unnamed file", status="FAILED",
                              error_code=invalid[0], message=invalid[1])

    max_bytes = settings.file_upload_max_size_mb * 1024 * 1024
    stored_filename = file_id.hex
    target: Path | None = None
    storage_directory_created = False
    try:
        target = _stored_path(stored_filename, filename)
        target.parent.mkdir(exist_ok=False)
        storage_directory_created = True
        size = 0
        sha256 = hashlib.sha256()
        with target.open("xb") as output:
            for chunk in chunks:
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    output.close()
                    _remove_stored_path(target)
                    return _upload_result(filename=filename, status="FAILED",
                        error_code="file_too_large", message=f"The file exceeds the {settings.file_upload_max_size_mb} MiB limit.")
                output.write(chunk)
                sha256.update(chunk)
        if size == 0:
            _remove_stored_path(target)
            return _upload_result(filename=filename, status="FAILED",
                                  error_code="empty_file", message="Empty files cannot be uploaded.")
    except (OSError, ValueError):
        try:
            if target is not None and storage_directory_created:
                _remove_stored_path(target)
        except OSError:
            pass
        return _upload_result(filename=filename, status="FAILED",
                              error_code="storage_failed", message="The server could not store this file.")

    agent_version = None
    if Path(filename).suffix.casefold() == ".whl":
        try:
            agent_version = _agent_wheel_version(target, filename)
        except (OSError, ValueError, RuntimeError, zlib.error, zipfile.BadZipFile, UnicodeDecodeError):
            _remove_stored_path(target)
            return _upload_result(filename=filename, status="FAILED",
                error_code="invalid_agent_wheel",
                message="The wheel must contain valid LabGuard client package metadata.")

    uploaded_at = now_utc()
    row = FileUpload(id=file_id, original_filename=filename,
        stored_filename=stored_filename, file_size=size, uploaded_at=uploaded_at,
        sha256=sha256.hexdigest(), agent_version=agent_version,
        expires_at=uploaded_at + RETENTION,
        uploaded_by=admin_id, status="UPLOADED")
    db.add(row)
    audit(db, admin_id, "file.uploaded", "file_upload", str(row.id), {
        "original_filename": filename, "file_size": size,
    })
    try:
        db.commit()
    except Exception:
        db.rollback()
        try:
            if storage_directory_created:
                _remove_stored_path(target)
        except OSError:
            pass
        return _upload_result(filename=filename, status="FAILED",
                              error_code="database_failed", message="The server could not record this upload.")
    return _upload_result(filename=filename, status="UPLOADED", file_id=row.id,
                          size=size, uploaded_at=uploaded_at, expires_at=row.expires_at,
                          agent_version=agent_version)


def store_upload(db: Session, settings, upload: UploadFile, admin_id: UUID) -> dict:
    def chunks():
        while chunk := upload.file.read(CHUNK_SIZE):
            yield chunk

    return _store_upload_chunks(db, settings, upload.filename or "", chunks(), admin_id, uuid4())


def complete_upload_session(db: Session, settings, session_id: UUID, admin_id: UUID) -> dict:
    with _upload_session_lock(session_id):
        stored_filename = session_id.hex
        existing = db.scalar(select(FileUpload).where(FileUpload.stored_filename == stored_filename))
        if existing is not None:
            if existing.uploaded_by != admin_id:
                raise HTTPException(status_code=404, detail={
                    "code": "upload_session_not_found", "message": "Upload session not found."
                })
            result = _upload_result(filename=existing.original_filename, status=existing.status,
                file_id=existing.id, size=existing.file_size, uploaded_at=existing.uploaded_at,
                expires_at=existing.expires_at, agent_version=existing.agent_version)
            _remove_upload_session(session_id)
            return result
        path, metadata = _read_upload_session(session_id, admin_id)
        filename = metadata.get("filename")
        file_size = metadata.get("file_size")
        if (not isinstance(filename, str) or not isinstance(file_size, int)
                or isinstance(file_size, bool) or file_size <= 0):
            raise HTTPException(status_code=404, detail={
                "code": "upload_session_not_found", "message": "Upload session not found."
            })
        chunk_count = (file_size + CHUNK_SIZE - 1) // CHUNK_SIZE
        if metadata.get("next_chunk_index") != chunk_count:
            raise HTTPException(status_code=409, detail={
                "code": "upload_incomplete", "message": "The upload is missing one or more chunks."
            })
        for chunk_index in range(chunk_count):
            chunk_path = path / f"chunk-{chunk_index:08d}.part"
            expected_size = min(CHUNK_SIZE, file_size - chunk_index * CHUNK_SIZE)
            if (chunk_path.is_symlink() or not chunk_path.is_file()
                    or chunk_path.stat().st_size != expected_size):
                raise HTTPException(status_code=409, detail={
                    "code": "upload_incomplete", "message": "The upload is missing one or more chunks."
                })

        def chunks():
            for chunk_index in range(chunk_count):
                chunk_path = path / f"chunk-{chunk_index:08d}.part"
                if chunk_path.is_symlink() or not chunk_path.is_file():
                    raise OSError("Upload chunk is missing")
                with chunk_path.open("rb") as stream:
                    while chunk := stream.read(CHUNK_SIZE):
                        yield chunk

        result = _store_upload_chunks(db, settings, filename, chunks(), admin_id, session_id)
        if result["status"] == "UPLOADED" or result["error_code"] in {
            "file_too_large", "empty_file", "invalid_filename", "unsupported_file_type", "invalid_agent_wheel",
        }:
            _remove_upload_session(session_id)
        return result


def _agent_wheel_version(path: Path, filename: str) -> str:
    """Read bounded wheel metadata without extracting or executing the upload."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            metadata_names = [name for name in names
                              if re.fullmatch(r"labguard_client-[^/]+\.dist-info/METADATA", name)]
            if len(metadata_names) != 1 or len(names) > 10000:
                raise ValueError("Invalid LabGuard wheel metadata")
            metadata_info = archive.getinfo(metadata_names[0])
            if metadata_info.file_size > 1024 * 1024:
                raise ValueError("Wheel metadata is too large")
            metadata = Parser().parsestr(archive.read(metadata_info).decode("utf-8"))
    except (OSError, RuntimeError, zlib.error, zipfile.BadZipFile, UnicodeDecodeError) as exc:
        raise ValueError("Invalid LabGuard wheel metadata") from exc
    normalized_name = re.sub(r"[-_.]+", "-", (metadata.get("Name") or "").strip()).casefold()
    version = (metadata.get("Version") or "").strip()
    if normalized_name != "labguard-client" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.!+_-]{0,49}", version):
        raise ValueError("Wheel is not a supported LabGuard client package")
    try:
        metadata_version = Version(version)
    except InvalidVersion as exc:
        raise ValueError("Wheel version is invalid") from exc
    try:
        distribution, wheel_version, _build, _tags = parse_wheel_filename(filename)
    except InvalidWheelFilename as exc:
        raise ValueError("Wheel filename is invalid") from exc
    if canonicalize_name(distribution) != "labguard-client" or wheel_version != metadata_version:
        raise ValueError("Wheel filename does not match LabGuard metadata")
    return str(metadata_version)


def file_upload_out(row: FileUpload, uploaded_by: str | None = None) -> dict:
    return {
        "id": str(row.id),
        "original_filename": row.original_filename,
        "file_size": row.file_size,
        "uploaded_at": row.uploaded_at.isoformat(),
        "expires_at": row.expires_at.isoformat(),
        "uploaded_by": uploaded_by,
        "agent_version": row.agent_version,
        "status": row.status,
        "error_code": None,
        "message": None,
    }


def list_file_uploads(db: Session, limit: int = 500) -> list[dict]:
    rows = db.execute(select(FileUpload, Administrator.username)
        .outerjoin(Administrator, Administrator.id == FileUpload.uploaded_by)
        .order_by(FileUpload.uploaded_at.desc()).limit(limit)).all()
    return [file_upload_out(row, username) for row, username in rows]


def download_file(db: Session, file_id: UUID) -> tuple[Path, str]:
    row = db.get(FileUpload, file_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "file_not_found", "message": "File not found."})
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if row.status != "UPLOADED" or expires_at <= now_utc():
        raise HTTPException(status_code=410, detail={"code": "file_expired", "message": "This file is no longer available."})
    try:
        path = _stored_path(row.stored_filename, row.original_filename)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail={"code": "file_not_found", "message": "File not found."}) from exc
    if path.is_symlink() or not path.is_file():
        raise HTTPException(status_code=404, detail={"code": "file_not_found", "message": "File not found."})
    return path, row.original_filename


def delete_file_upload(db: Session, file_id: UUID, admin_id: UUID) -> None:
    row = db.scalar(select(FileUpload).where(FileUpload.id == file_id).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "file_not_found", "message": "File not found."})
    if row.status == "DELETED":
        return
    try:
        _remove_stored_path(_stored_path(row.stored_filename, row.original_filename))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail={"code": "file_delete_failed", "message": "The server could not delete this file."}) from exc
    row.status = "DELETED"
    db.query(FileDelivery).filter(
        FileDelivery.file_upload_id == row.id,
        FileDelivery.status.in_(("PENDING", "TRANSFERRING")),
    ).update({"status": "FAILED", "result_code": "source_file_deleted", "capability_hash": None},
             synchronize_session=False)
    audit(db, admin_id, "file.deleted", "file_upload", str(row.id), {
        "original_filename": row.original_filename,
    })
    db.commit()


def cleanup_expired_files(db: Session) -> int:
    rows = db.scalars(select(FileUpload).where(
        FileUpload.status == "UPLOADED", FileUpload.expires_at <= now_utc()).with_for_update()).all()
    expired = 0
    for row in rows:
        try:
            _remove_stored_path(_stored_path(row.stored_filename, row.original_filename))
        except (OSError, ValueError):
            continue
        row.status = "EXPIRED"
        db.query(FileDelivery).filter(
            FileDelivery.file_upload_id == row.id,
            FileDelivery.status.in_(("PENDING", "TRANSFERRING")),
        ).update({"status": "EXPIRED", "result_code": "source_file_expired", "capability_hash": None},
                 synchronize_session=False)
        expired += 1
    expired_deliveries = db.query(FileDelivery).filter(
        FileDelivery.status.in_(("PENDING", "TRANSFERRING")),
        FileDelivery.expires_at <= now_utc(),
    ).update({"status": "EXPIRED", "result_code": "delivery_expired", "capability_hash": None},
             synchronize_session=False)
    if expired or expired_deliveries:
        db.commit()
    return expired


async def file_upload_retention_monitor(application) -> None:
    import asyncio
    import logging

    while True:
        try:
            def cleanup():
                with application.state.session_factory() as db:
                    cleanup_expired_files(db)
                cleanup_expired_upload_sessions()
            await asyncio.to_thread(cleanup)
        except Exception:
            logging.getLogger("labguard_server.uploads").exception("Uploaded file cleanup failed")
        await asyncio.sleep(60)
