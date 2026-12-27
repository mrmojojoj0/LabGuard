"""Audited, non-executing delivery of uploaded files to selected endpoints."""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException
from packaging.version import InvalidVersion, Version
from sqlalchemy import select
from sqlalchemy.orm import Session

from labguard_server.features.files.uploads import _stored_path
from labguard_server.core.models import Device, FileDelivery, FileUpload, SoftwareJob, now_utc
from labguard_server.core.services import audit

DELIVERY_TTL = timedelta(hours=24)
MINIMUM_OTA_CLIENT_VERSION = Version("0.1.1")


def _upload_sha256(upload: FileUpload) -> str | None:
    if upload.sha256:
        return upload.sha256
    try:
        path = _stored_path(upload.stored_filename, upload.original_filename)
        if path.is_symlink() or not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
        upload.sha256 = digest.hexdigest()
        return upload.sha256
    except (OSError, ValueError):
        return None


def delivery_out(row: FileDelivery, device_name: str) -> dict:
    return {
        "id": row.id, "file_upload_id": row.file_upload_id, "device_id": row.device_id,
        "device_name": device_name, "purpose": row.purpose,
        "target_version": row.target_version,
        "status": row.status, "attempts": row.attempts,
        "result_code": row.result_code, "target_path": row.target_path,
        "created_at": row.created_at, "expires_at": row.expires_at,
        "completed_at": row.completed_at,
    }


def list_deliveries(db: Session, upload_id: UUID, delivery_ids: list[UUID] | None = None) -> list[dict]:
    query = (select(FileDelivery, Device.assigned_name, Device.hostname)
        .join(Device, Device.id == FileDelivery.device_id)
        .where(FileDelivery.file_upload_id == upload_id))
    if delivery_ids is not None:
        query = query.where(FileDelivery.id.in_(delivery_ids))
    rows = db.execute(query.order_by(FileDelivery.created_at.desc())).all()
    return [delivery_out(row, assigned_name or hostname) for row, assigned_name, hostname in rows]


def create_deliveries(db: Session, upload_id: UUID, device_ids: list[UUID], admin_id: UUID,
                      purpose: str = "FILE") -> list[FileDelivery]:
    if purpose not in {"FILE", "AGENT_UPDATE"}:
        raise HTTPException(status_code=422, detail={
            "code": "invalid_delivery_purpose", "message": "Unsupported delivery purpose.",
        })
    upload = db.scalar(select(FileUpload).where(FileUpload.id == upload_id).with_for_update())
    upload_expires = upload.expires_at if upload else now_utc()
    if upload_expires.tzinfo is None:
        upload_expires = upload_expires.replace(tzinfo=timezone.utc)
    if upload is None or upload.status != "UPLOADED" or upload_expires <= now_utc():
        raise HTTPException(status_code=409, detail={"code": "file_unavailable", "message": "This uploaded file is no longer available."})
    if purpose == "AGENT_UPDATE" and (
            Path(upload.original_filename).suffix.casefold() != ".whl"
            or not upload.agent_version):
        raise HTTPException(status_code=409, detail={
            "code": "agent_wheel_unavailable",
            "message": "Select a validated LabGuard client wheel to deploy an update.",
        })
    if purpose == "FILE" and Path(upload.original_filename).suffix.casefold() == ".whl":
        raise HTTPException(status_code=409, detail={
            "code": "wheel_requires_agent_update",
            "message": "Client wheels can only be sent through the agent update action.",
        })
    devices = db.scalars(select(Device).where(Device.id.in_(device_ids)).with_for_update()).all()
    by_id = {device.id: device for device in devices}
    unavailable = [str(device_id) for device_id in device_ids
                   if device_id not in by_id or not by_id[device_id].enabled
                   or by_id[device_id].enrollment_state != "APPROVED"]
    if unavailable:
        raise HTTPException(status_code=409, detail={"code": "device_unavailable", "message": "Every selected device must be approved and enabled.", "device_ids": unavailable})
    if purpose == "AGENT_UPDATE":
        try:
            target_version = Version(upload.agent_version)
        except InvalidVersion as exc:
            raise HTTPException(status_code=409, detail={
                "code": "agent_wheel_unavailable",
                "message": "The uploaded wheel has invalid client version metadata.",
            }) from exc
        unsupported: list[str] = []
        not_newer: list[str] = []
        for device_id in device_ids:
            device = by_id[device_id]
            try:
                current_version = Version(device.agent_version or "")
            except InvalidVersion:
                unsupported.append(str(device_id))
                continue
            if current_version < MINIMUM_OTA_CLIENT_VERSION:
                unsupported.append(str(device_id))
            elif target_version <= current_version:
                not_newer.append(str(device_id))
        if unsupported:
            raise HTTPException(status_code=409, detail={
                "code": "agent_update_client_too_old",
                "message": "Some selected devices need the one-time wheel installer before OTA updates are supported.",
                "device_ids": unsupported,
            })
        if not_newer:
            raise HTTPException(status_code=409, detail={
                "code": "agent_update_not_newer",
                "message": "The selected wheel must be newer than every selected device version.",
                "device_ids": not_newer,
            })
    active = db.scalars(select(FileDelivery.device_id).where(
        FileDelivery.file_upload_id == upload_id,
        FileDelivery.device_id.in_(device_ids),
        FileDelivery.status.in_(("PENDING", "TRANSFERRING")),
    ).with_for_update()).all()
    if active:
        raise HTTPException(status_code=409, detail={"code": "delivery_already_active", "message": "A delivery is already pending or running for one or more selected devices."})
    if purpose == "AGENT_UPDATE":
        active_updates = db.scalars(select(FileDelivery.device_id).where(
            FileDelivery.device_id.in_(device_ids),
            FileDelivery.purpose == "AGENT_UPDATE",
            FileDelivery.status.in_(("PENDING", "TRANSFERRING")),
        ).with_for_update()).all()
        if active_updates:
            raise HTTPException(status_code=409, detail={
                "code": "agent_update_already_active",
                "message": "One or more selected devices already have a client update queued.",
                "device_ids": [str(value) for value in active_updates],
            })
        active_software_jobs = db.scalars(select(SoftwareJob.device_id).where(
            SoftwareJob.device_id.in_(device_ids),
            SoftwareJob.status.in_(("PENDING", "DISPATCHED", "RUNNING")),
        ).with_for_update()).all()
        if active_software_jobs:
            raise HTTPException(status_code=409, detail={
                "code": "agent_update_device_busy",
                "message": "Finish active software jobs before restarting the agent for an update.",
                "device_ids": [str(value) for value in active_software_jobs],
            })
    now = now_utc()
    rows = [FileDelivery(id=uuid4(), file_upload_id=upload_id, device_id=device_id,
        requested_by=admin_id, status="PENDING", attempts=0,
        purpose=purpose,
        target_version=upload.agent_version if purpose == "AGENT_UPDATE" else None,
        created_at=now, expires_at=min(upload_expires, now + DELIVERY_TTL))
        for device_id in device_ids]
    db.add_all(rows)
    audit(db, admin_id,
        "client_update.requested" if purpose == "AGENT_UPDATE" else "file.delivery_requested",
        "file_upload", str(upload_id), {
        "delivery_ids": [str(row.id) for row in rows], "device_ids": [str(value) for value in device_ids],
        "purpose": purpose,
        "target_version": upload.agent_version if purpose == "AGENT_UPDATE" else None,
    })
    db.commit()
    return rows


def create_software_job_delivery(db: Session, upload_id: UUID, device_id: UUID,
                                 admin_id: UUID, software_job_id: UUID) -> FileDelivery:
    upload = db.scalar(select(FileUpload).where(
        FileUpload.id == upload_id,
    ).with_for_update())
    upload_expires = upload.expires_at if upload else now_utc()
    if upload_expires.tzinfo is None:
        upload_expires = upload_expires.replace(tzinfo=timezone.utc)
    if (upload is None or upload.status != "UPLOADED"
            or upload_expires <= now_utc()
            or Path(upload.original_filename).suffix.casefold() not in {".exe", ".msi", ".msix"}
            or _upload_sha256(upload) is None):
        raise HTTPException(status_code=409, detail={
            "code": "installer_file_unavailable",
            "message": "The uploaded installer is no longer available.",
        })
    active = db.scalar(select(FileDelivery.id).where(
        FileDelivery.file_upload_id == upload_id,
        FileDelivery.device_id == device_id,
        FileDelivery.status.in_(("PENDING", "TRANSFERRING")),
    ).with_for_update().limit(1))
    if active is not None:
        raise HTTPException(status_code=409, detail={
            "code": "delivery_already_active",
            "message": "This installer is already being delivered to the device.",
        })
    now = now_utc()
    row = FileDelivery(
        id=uuid4(),
        file_upload_id=upload_id,
        device_id=device_id,
        requested_by=admin_id,
        software_job_id=software_job_id,
        status="PENDING",
        attempts=0,
        created_at=now,
        expires_at=min(upload_expires, now + DELIVERY_TTL),
    )
    db.add(row)
    return row


def _delivery_offer(db: Session, delivery_id: UUID, device_id: UUID) -> dict | None:
    row = db.scalar(select(FileDelivery).where(FileDelivery.id == delivery_id,
        FileDelivery.device_id == device_id).with_for_update())
    if row is None or row.status not in {"PENDING", "TRANSFERRING"}:
        return None
    now = now_utc()
    expires_at = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        row.status = "EXPIRED"
        row.capability_hash = None
        db.commit()
        return None
    upload = db.get(FileUpload, row.file_upload_id)
    if upload is None or upload.status != "UPLOADED":
        row.status = "FAILED"
        row.result_code = "source_file_unavailable"
        row.capability_hash = None
        db.commit()
        return None
    sha256 = _upload_sha256(upload)
    if sha256 is None:
        row.status = "FAILED"
        row.result_code = "source_file_unavailable"
        row.capability_hash = None
        db.commit()
        return None
    capability = secrets.token_urlsafe(32)
    row.capability_hash = hashlib.sha256(capability.encode("ascii")).hexdigest()
    row.status = "PENDING"
    row.attempts += 1
    db.commit()
    payload = {
        "delivery_id": str(row.id), "filename": upload.original_filename,
        "file_size": upload.file_size, "sha256": sha256,
        "capability": capability, "expires_at": row.expires_at.isoformat(),
    }
    if row.purpose == "AGENT_UPDATE":
        payload.update({"purpose": row.purpose, "target_version": row.target_version})
    return payload


async def dispatch_pending_deliveries(application, device_id: UUID) -> None:
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return
    from labguard_server.api.websocket import _send
    factory = application.state.session_factory
    with factory() as db:
        ids = db.scalars(select(FileDelivery.id).where(
            FileDelivery.device_id == device_id,
            FileDelivery.status.in_(("PENDING", "TRANSFERRING")),
            FileDelivery.expires_at > now_utc()).order_by(FileDelivery.created_at).limit(4)).all()
    for delivery_id in ids:
        with factory() as db:
            payload = _delivery_offer(db, delivery_id, device_id)
        if payload is None:
            continue
        try:
            await _send(websocket, device_id, "server.file.delivery.offer", payload)
        except Exception:
            # The hashed capability is replaced on reconnect; no raw token is persisted.
            return


async def dispatch_deliveries(application, delivery_ids: list[UUID]) -> None:
    with application.state.session_factory() as db:
        device_ids = db.scalars(select(FileDelivery.device_id).where(
            FileDelivery.id.in_(delivery_ids)).distinct()).all()
    for device_id in device_ids:
        await dispatch_pending_deliveries(application, device_id)


def download_delivery(db: Session, capability: str) -> tuple[FileDelivery, FileUpload, object]:
    if not capability or len(capability) > 128:
        raise HTTPException(status_code=401, detail="Invalid delivery capability")
    hashed = hashlib.sha256(capability.encode("ascii", "ignore")).hexdigest()
    row = db.scalar(select(FileDelivery).where(FileDelivery.capability_hash == hashed).with_for_update())
    if row is None or row.status not in {"PENDING", "TRANSFERRING"}:
        raise HTTPException(status_code=401, detail="Invalid delivery capability")
    now = now_utc()
    expires_at = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        row.status = "EXPIRED"
        row.capability_hash = None
        db.commit()
        raise HTTPException(status_code=410, detail="Delivery expired")
    upload = db.get(FileUpload, row.file_upload_id)
    if upload is None or upload.status != "UPLOADED":
        raise HTTPException(status_code=410, detail="Source file expired")
    try:
        path = _stored_path(upload.stored_filename, upload.original_filename)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Source file unavailable") from exc
    if path.is_symlink() or not path.is_file():
        raise HTTPException(status_code=404, detail="Source file unavailable")
    row.status = "TRANSFERRING"
    db.commit()
    return row, upload, path


def record_delivery_result(db: Session, device_id: UUID, payload: dict) -> bool:
    row = db.scalar(select(FileDelivery).where(
        FileDelivery.id == UUID(payload["delivery_id"]), FileDelivery.device_id == device_id).with_for_update())
    if row is None or row.status in {"DELIVERED", "FAILED", "EXPIRED"}:
        return False
    success = payload["status"] == "DELIVERED"
    row.status = "DELIVERED" if success else "FAILED"
    row.result_code = payload.get("result_code")
    if success:
        upload = db.get(FileUpload, row.file_upload_id)
        if row.purpose == "AGENT_UPDATE":
            row.target_path = f"LabGuard Agent {row.target_version}" if row.target_version else "LabGuard Agent updated"
        else:
            row.target_path = f"Downloads/LabGuard/{upload.original_filename}" if upload else None
    else:
        row.target_path = None
    row.completed_at = now_utc()
    row.capability_hash = None
    if row.purpose == "AGENT_UPDATE":
        audit(db, None,
            "client_update.completed" if success else "client_update.failed",
            "file_delivery", str(row.id), {
                "device_id": str(device_id), "target_version": row.target_version,
                "result_code": row.result_code,
            }, actor_type="DEVICE")
    db.commit()
    return True
