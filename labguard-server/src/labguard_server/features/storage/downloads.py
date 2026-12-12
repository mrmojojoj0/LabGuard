from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import math
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from labguard_server.features.screenshots.service import _storage_root

MAX_STORAGE_DOWNLOAD_BYTES = 25 * 1024 * 1024 * 1024
STORAGE_DOWNLOAD_CHUNK_BYTES = 512 * 1024
STORAGE_DOWNLOAD_TIMEOUT_SECONDS = 2 * 60 * 60
MAX_ACTIVE_STORAGE_DOWNLOADS = 8
MAX_STORAGE_FOLDER_BYTES = 5 * 1024 * 1024 * 1024
MAX_STORAGE_FOLDER_ZIP_BYTES = MAX_STORAGE_FOLDER_BYTES + 128 * 1024 * 1024
STORAGE_FOLDER_CHUNK_BYTES = 512 * 1024
STORAGE_FOLDER_MAX_CHUNKS = math.ceil(
    MAX_STORAGE_FOLDER_ZIP_BYTES / STORAGE_FOLDER_CHUNK_BYTES)
STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS = 2 * 60 * 60
STORAGE_FOLDER_FAILED_RETENTION_SECONDS = 5 * 60


@dataclass
class StorageDownloadTransfer:
    request_id: UUID
    device_id: UUID
    administrator_id: UUID
    expected_size: int
    path: Path
    output: object
    future: object
    created_at: float
    expected_chunks: int
    chunk_count: int | None = None
    next_chunk_index: int = 0
    received_bytes: int = 0
    digest: object | None = None
    completed: bool = False


@dataclass
class StorageFolderDownloadTransfer:
    request_id: UUID
    device_id: UUID
    administrator_id: UUID
    filename: str
    output: object
    created_at: float
    finished: asyncio.Future
    next_chunk_index: int = 0
    received_bytes: int = 0
    digest: object | None = None
    started: bool = False
    consumed: bool = False
    completed: bool = False
    expiry_task: asyncio.Task | None = None


def _download_root(settings) -> Path:
    configured_dir = getattr(settings, "storage_download_dir", None)
    if not configured_dir:
        return _storage_root(settings)
    root = Path(configured_dir).expanduser().resolve()
    if root == Path(root.anchor):
        raise RuntimeError("Storage download directory must be a subdirectory, not a volume root")
    return _storage_root(settings, root)


def create_storage_download(application, settings, request_id: UUID, device_id: UUID,
                            administrator_id: UUID, expected_size: int) -> StorageDownloadTransfer:
    downloads = application.state.storage_downloads
    if len(downloads) >= MAX_ACTIVE_STORAGE_DOWNLOADS:
        raise RuntimeError("Storage download service is busy")
    root = _download_root(settings)
    wall_time = time.time()
    active_paths = {
        transfer.path for transfer in downloads.values()
        if isinstance(transfer, StorageDownloadTransfer)
    }
    for stale in root.glob("*.part"):
        try:
            if (stale not in active_paths
                    and wall_time - stale.stat().st_mtime > STORAGE_DOWNLOAD_TIMEOUT_SECONDS + 3600):
                stale.unlink(missing_ok=True)
        except OSError:
            continue
    path = root / f"{request_id}.part"
    output = path.open("xb")
    transfer = StorageDownloadTransfer(
        request_id=request_id,
        device_id=device_id,
        administrator_id=administrator_id,
        expected_size=expected_size,
        path=path,
        output=output,
        future=asyncio.get_running_loop().create_future(),
        created_at=time.monotonic(),
        expected_chunks=math.ceil(expected_size / STORAGE_DOWNLOAD_CHUNK_BYTES),
        digest=hashlib.sha256(),
    )
    downloads[str(request_id)] = transfer
    return transfer


def create_storage_folder_download(application, settings, request_id: UUID, device_id: UUID,
                                   administrator_id: UUID,
                                   filename: str) -> StorageFolderDownloadTransfer:
    downloads = application.state.storage_downloads
    if len(downloads) >= MAX_ACTIVE_STORAGE_DOWNLOADS:
        raise RuntimeError("Storage download service is busy")
    loop = asyncio.get_running_loop()
    transfer = StorageFolderDownloadTransfer(
        request_id=request_id,
        device_id=device_id,
        administrator_id=administrator_id,
        filename=filename,
        # Keep the ZIP off the HTTP response until the endpoint has finished it.
        output=tempfile.TemporaryFile(mode="w+b", dir=_download_root(settings)),
        created_at=time.monotonic(),
        finished=loop.create_future(),
    )
    downloads[str(request_id)] = transfer
    transfer.expiry_task = loop.create_task(
        _expire_storage_folder_download(application, request_id))
    return transfer


async def _expire_storage_folder_download(application, request_id: UUID) -> None:
    await asyncio.sleep(STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS)
    transfer = application.state.storage_downloads.get(str(request_id))
    if isinstance(transfer, StorageFolderDownloadTransfer):
        fail_storage_folder_download(
            application, transfer.device_id, request_id, "request_expired")
        remove_storage_folder_download(application, request_id)
        application.state.storage_requests.pop(str(request_id), None)


async def _expire_failed_storage_folder_download(application,
                                                 request_id: UUID) -> None:
    await asyncio.sleep(STORAGE_FOLDER_FAILED_RETENTION_SECONDS)
    transfer = application.state.storage_downloads.get(str(request_id))
    if isinstance(transfer, StorageFolderDownloadTransfer) and transfer.completed:
        remove_storage_folder_download(application, request_id)
        application.state.storage_requests.pop(str(request_id), None)


async def _expire_completed_storage_folder_download(application,
                                                    request_id: UUID) -> None:
    await asyncio.sleep(STORAGE_FOLDER_FAILED_RETENTION_SECONDS)
    transfer = application.state.storage_downloads.get(str(request_id))
    if (isinstance(transfer, StorageFolderDownloadTransfer)
            and transfer.completed and not transfer.consumed):
        remove_storage_folder_download(application, request_id)
        application.state.storage_requests.pop(str(request_id), None)


def _get_folder_transfer(application, device_id: UUID,
                         request_id: UUID) -> StorageFolderDownloadTransfer | None:
    transfer = application.state.storage_downloads.get(str(request_id))
    if (not isinstance(transfer, StorageFolderDownloadTransfer)
            or transfer.device_id != device_id or transfer.completed
            or time.monotonic() - transfer.created_at > STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS):
        return None
    return transfer


def start_storage_folder_download(application, device_id: UUID, payload) -> dict:
    transfer = _get_folder_transfer(application, device_id, payload.request_id)
    if transfer is None:
        return {"accepted": False, "reason": "download_not_found_or_expired"}
    if (transfer.started or payload.uncompressed_size > MAX_STORAGE_FOLDER_BYTES
            or payload.file_count > 100_000):
        reason = (
            "folder_too_large" if payload.uncompressed_size > MAX_STORAGE_FOLDER_BYTES
            else "folder_too_many_files" if payload.file_count > 100_000
            else "storage_operation_failed")
        fail_storage_folder_download(
            application, device_id, payload.request_id, reason)
        return {"accepted": False, "reason": reason}
    transfer.started = True
    return {"accepted": True}


async def receive_storage_folder_download_chunk(application, device_id: UUID,
                                                payload) -> dict:
    transfer = _get_folder_transfer(application, device_id, payload.request_id)
    if transfer is None or not transfer.started:
        return {"accepted": False, "reason": "download_not_found_or_expired"}
    if (payload.chunk_index != transfer.next_chunk_index
            or payload.chunk_index >= STORAGE_FOLDER_MAX_CHUNKS):
        return fail_storage_folder_download(
            application, device_id, payload.request_id, "storage_operation_failed")
    try:
        chunk = base64.b64decode(payload.data, validate=True)
    except (ValueError, TypeError):
        return fail_storage_folder_download(
            application, device_id, payload.request_id, "storage_operation_failed")
    if (not chunk or len(chunk) > STORAGE_FOLDER_CHUNK_BYTES
            or transfer.received_bytes + len(chunk) > MAX_STORAGE_FOLDER_ZIP_BYTES):
        return fail_storage_folder_download(
            application, device_id, payload.request_id, "storage_operation_failed")
    try:
        written = await asyncio.to_thread(transfer.output.write, chunk)
        if written != len(chunk):
            raise OSError("Incomplete temporary storage write")
    except (OSError, ValueError):
        return fail_storage_folder_download(
            application, device_id, payload.request_id, "storage_operation_failed")
    if transfer.completed:
        return {"accepted": False, "reason": "download_cancelled"}
    if transfer.digest is None:
        transfer.digest = hashlib.sha256()
    transfer.digest.update(chunk)
    transfer.received_bytes += len(chunk)
    transfer.next_chunk_index += 1
    return {"accepted": True, "next_chunk_index": transfer.next_chunk_index}


async def complete_storage_folder_download(application, device_id: UUID, payload) -> dict:
    transfer = _get_folder_transfer(application, device_id, payload.request_id)
    if transfer is None or not transfer.started:
        return {"accepted": False, "reason": "download_not_found_or_expired"}
    expected_digest = transfer.digest.hexdigest() if transfer.digest is not None else hashlib.sha256().hexdigest()
    if (payload.chunk_count != transfer.next_chunk_index
            or payload.size_bytes != transfer.received_bytes
            or payload.sha256 != expected_digest):
        return fail_storage_folder_download(
            application, device_id, payload.request_id, "storage_operation_failed")
    def finalize_output() -> None:
        transfer.output.flush()
        os.fsync(transfer.output.fileno())
        transfer.output.seek(0)

    try:
        await asyncio.to_thread(finalize_output)
    except (OSError, ValueError):
        return fail_storage_folder_download(
            application, device_id, payload.request_id, "storage_operation_failed")
    transfer.completed = True
    if not transfer.finished.done():
        transfer.finished.set_result({"accepted": True})
    if transfer.expiry_task is not None:
        transfer.expiry_task.cancel()
    if not transfer.consumed:
        transfer.expiry_task = asyncio.get_running_loop().create_task(
            _expire_completed_storage_folder_download(
                application, payload.request_id))
    else:
        transfer.expiry_task = None
    return {"accepted": True}


def fail_storage_folder_download(application, device_id: UUID,
                                 request_id: UUID, error_code: str) -> dict:
    transfer = _get_folder_transfer(application, device_id, request_id)
    if transfer is None:
        return {"accepted": False, "reason": "download_not_found_or_expired"}
    logging.getLogger("labguard_server.features.storage.downloads").warning(
        "Endpoint reported folder download failure request_id=%s code=%s started=%s",
        request_id, error_code, transfer.started,
    )
    transfer.completed = True
    result = {"accepted": False, "error_code": error_code}
    if not transfer.finished.done():
        transfer.finished.set_result(result)
    return {"accepted": True}


def remove_storage_folder_download(application, request_id: UUID) -> None:
    transfer = application.state.storage_downloads.pop(str(request_id), None)
    if not isinstance(transfer, StorageFolderDownloadTransfer):
        return
    transfer.completed = True
    if transfer.expiry_task is not None:
        current = asyncio.current_task()
        if transfer.expiry_task is not current:
            transfer.expiry_task.cancel()
    if not transfer.output.closed:
        try:
            transfer.output.close()
        except OSError:
            pass
    cancelled = {"accepted": False, "error_code": "request_expired"}
    if not transfer.finished.done():
        transfer.finished.set_result(cancelled)


async def iter_storage_folder_download(transfer: StorageFolderDownloadTransfer):
    result = transfer.finished.result()
    if not result.get("accepted"):
        raise RuntimeError(result.get("error_code", "storage_operation_failed"))
    while True:
        chunk = await asyncio.to_thread(transfer.output.read, STORAGE_FOLDER_CHUNK_BYTES)
        if not chunk:
            return
        yield chunk


def _get_transfer(application, device_id: UUID, request_id: UUID) -> StorageDownloadTransfer | None:
    transfer = application.state.storage_downloads.get(str(request_id))
    if (transfer is None or transfer.device_id != device_id or transfer.completed
            or time.monotonic() - transfer.created_at > STORAGE_DOWNLOAD_TIMEOUT_SECONDS):
        return None
    return transfer


def _reject_transfer(transfer: StorageDownloadTransfer, reason: str) -> dict:
    transfer.completed = True
    if not transfer.future.done():
        transfer.future.set_result({
            "accepted": False,
            "error_code": "storage_operation_failed",
        })
    return {"accepted": False, "reason": reason}


def receive_storage_download_chunk(application, device_id: UUID, payload) -> dict:
    transfer = _get_transfer(application, device_id, payload.request_id)
    if transfer is None:
        return {"accepted": False, "reason": "download_not_found_or_expired"}
    if payload.chunk_count != transfer.expected_chunks:
        return _reject_transfer(transfer, "download_chunk_count_mismatch")
    if transfer.chunk_count is not None and transfer.chunk_count != payload.chunk_count:
        return _reject_transfer(transfer, "download_chunk_count_mismatch")
    transfer.chunk_count = payload.chunk_count
    if payload.chunk_index != transfer.next_chunk_index:
        return _reject_transfer(transfer, "download_chunk_out_of_order")
    if payload.chunk_index >= transfer.expected_chunks:
        return _reject_transfer(transfer, "download_chunk_index_invalid")
    try:
        chunk = base64.b64decode(payload.data, validate=True)
    except (ValueError, TypeError):
        return _reject_transfer(transfer, "download_chunk_invalid")
    expected_length = min(
        STORAGE_DOWNLOAD_CHUNK_BYTES,
        transfer.expected_size - transfer.received_bytes,
    )
    if not chunk or len(chunk) != expected_length:
        return _reject_transfer(transfer, "download_chunk_size_invalid")
    try:
        transfer.output.write(chunk)
    except OSError:
        return _reject_transfer(transfer, "download_storage_failed")
    transfer.digest.update(chunk)
    transfer.received_bytes += len(chunk)
    transfer.next_chunk_index += 1
    return {"accepted": True, "next_chunk_index": transfer.next_chunk_index}


def complete_storage_download(application, device_id: UUID, payload) -> dict:
    transfer = _get_transfer(application, device_id, payload.request_id)
    if transfer is None:
        return {"accepted": False, "reason": "download_not_found_or_expired"}
    if (payload.chunk_count != transfer.expected_chunks
            or transfer.next_chunk_index != transfer.expected_chunks
            or transfer.received_bytes != transfer.expected_size
            or payload.size_bytes != transfer.expected_size
            or payload.sha256 != transfer.digest.hexdigest()):
        return _reject_transfer(transfer, "download_integrity_check_failed")
    try:
        transfer.output.flush()
        os.fsync(transfer.output.fileno())
        transfer.output.close()
    except OSError:
        return _reject_transfer(transfer, "download_storage_failed")
    transfer.completed = True
    if not transfer.future.done():
        transfer.future.set_result({"accepted": True, "sha256": payload.sha256})
    return {"accepted": True}


def fail_storage_download(application, device_id: UUID, payload) -> dict:
    transfer = _get_transfer(application, device_id, payload.request_id)
    if transfer is None:
        return {"accepted": False, "reason": "download_not_found_or_expired"}
    transfer.completed = True
    if not transfer.future.done():
        transfer.future.set_result({"accepted": False, "error_code": payload.error_code})
    return {"accepted": True}


def disconnect_storage_downloads(application, device_id: UUID) -> None:
    logger = logging.getLogger("labguard_server.features.storage.downloads")
    for transfer in list(application.state.storage_downloads.values()):
        if isinstance(transfer, StorageFolderDownloadTransfer):
            if transfer.device_id == device_id and not transfer.completed:
                fail_storage_folder_download(
                    application, device_id, transfer.request_id,
                    "storage_operation_failed")
                application.state.storage_requests.pop(str(transfer.request_id), None)
                if transfer.expiry_task is not None:
                    transfer.expiry_task.cancel()
                transfer.expiry_task = asyncio.create_task(
                    _expire_failed_storage_folder_download(
                        application, transfer.request_id))
                logger.warning(
                    "Endpoint disconnected during folder download request_id=%s device_id=%s",
                    transfer.request_id, device_id,
                )
            continue
        if transfer.device_id != device_id or transfer.completed:
            continue
        transfer.completed = True
        if not transfer.future.done():
            transfer.future.set_result({
                "accepted": False,
                "error_code": "storage_operation_failed",
            })


def remove_storage_download(application, request_id: UUID, *, delete_file: bool) -> Path | None:
    transfer = application.state.storage_downloads.pop(str(request_id), None)
    if transfer is None:
        return None
    if not transfer.output.closed:
        try:
            transfer.output.close()
        except OSError:
            pass
    path = transfer.path
    if delete_file:
        delete_storage_download_file(path)
    return path


def delete_storage_download_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
