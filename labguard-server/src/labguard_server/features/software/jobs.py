from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from labguard_server.core.models import (Device, DeviceCredential, DeviceStatus, SoftwareCatalogPackage,
                                   FileDelivery, FileUpload, SoftwareJob, now_utc)
from labguard_server.core.schemas import SoftwareJobCreate, SoftwareJobEventIn
from labguard_server.features.files.deliveries import create_software_job_delivery
from labguard_server.features.software.discovery import PACKAGE_ID_RE

ACTIVE_JOB_STATES = ("PENDING", "DISPATCHED", "RUNNING")
TERMINAL_JOB_STATES = ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED")


def _is_expired(value, now) -> bool:
    # SQLite returns timezone-aware columns as naive datetimes even when the
    # schema was declared timezone=True. Normalize at the Python comparison.
    if value.tzinfo is None:
        value = value.replace(tzinfo=now.tzinfo)
    return value < now


def catalog_out(package: SoftwareCatalogPackage) -> dict:
    return {
        "id": str(package.id), "display_name": package.display_name, "package_id": package.package_id,
        "package_manager": package.package_manager, "publisher": package.publisher,
        "description": package.description, "version_policy": package.version_policy,
        "approved_version": package.approved_version, "supported_scopes": package.supported_scopes,
        "source": package.source, "approved": package.approved,
        "approval_status": package.approval_status,
        "created_at": package.created_at.isoformat(),
        "approved_at": package.approved_at.isoformat() if package.approved_at else None,
        "installer_file_id": str(package.installer_file_id) if package.installer_file_id else None,
    }


def job_out(job: SoftwareJob) -> dict:
    return {
        "id": str(job.id), "device_id": str(job.device_id),
        "catalog_package_id": str(job.catalog_package_id) if job.catalog_package_id else None,
        "requested_by": str(job.requested_by) if job.requested_by else None,
        "action": job.action, "package_id": job.package_id, "package_manager": job.package_manager,
        "requested_version": job.requested_version, "installation_scope": job.installation_scope,
        "source": job.source, "status": job.status, "progress_percent": job.progress_percent,
        "progress_message": job.progress_message, "result_code": job.result_code,
        "result_summary": job.result_summary, "error_message": job.error_message,
        "created_at": job.created_at.isoformat(), "expires_at": job.expires_at.isoformat(),
        "dispatched_at": job.dispatched_at.isoformat() if job.dispatched_at else None,
        "accepted_at": job.accepted_at.isoformat() if job.accepted_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "gui_target": json.loads(job.gui_target_json) if job.gui_target_json else None,
    }


def clear_terminal_software_jobs(db: Session, *, device_id: UUID | None = None) -> int:
    """Delete completed job history only; active jobs are never cleared."""
    statement = delete(SoftwareJob).where(SoftwareJob.status.in_(TERMINAL_JOB_STATES))
    if device_id is not None:
        statement = statement.where(SoftwareJob.device_id == device_id)
    result = db.execute(statement)
    return max(0, result.rowcount or 0)


def cancel_software_job(db: Session, job_id: UUID) -> SoftwareJob:
    job = db.scalar(select(SoftwareJob).where(
        SoftwareJob.id == job_id,
    ).with_for_update())
    if job is None:
        raise HTTPException(status_code=404, detail={
            "code": "not_found", "message": "Software job not found",
        })
    if job.status not in ACTIVE_JOB_STATES:
        raise HTTPException(status_code=409, detail={
            "code": "software_job_not_active",
            "message": "Only pending, dispatched, or running software jobs can be cancelled.",
        })
    job.status = "CANCELLED"
    job.completed_at = now_utc()
    job.progress_message = "Cancellation requested"
    job.result_code = "cancelled_by_admin"
    job.result_summary = "Cancellation was requested by an administrator."
    job.error_message = "Software operation cancelled."
    db.flush()
    return job


def create_software_job(db: Session, device_id: UUID, requested_by: UUID, body: SoftwareJobCreate,
                        *, direct_winget: dict | None = None,
                        live_inventory_item=None) -> SoftwareJob:
    status = db.scalar(select(DeviceStatus).where(DeviceStatus.device_id == device_id).with_for_update())
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    if status is None or not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=409, detail={"code": "device_unavailable", "message": "Device is not approved and enabled"})
    package = db.get(SoftwareCatalogPackage, body.catalog_package_id) if body.catalog_package_id else None
    version = None
    inventory_item = None
    installer_upload = None
    gui_target = None
    if body.action == "INSTALL":
        if package is not None:
            if not package.approved:
                raise HTTPException(status_code=409, detail={"code": "package_not_approved", "message": "Select an approved catalog package"})
            if package.package_manager == "GUI":
                if body.installation_scope not in package.supported_scopes:
                    raise HTTPException(status_code=422, detail={"code": "unsupported_scope", "message": "Package does not support that installation scope"})
                if package.version_policy == "PINNED":
                    if body.version is not None and body.version != package.approved_version:
                        raise HTTPException(status_code=422, detail={"code": "version_not_approved", "message": "Only the approved package version can be installed"})
                    version = package.approved_version
                elif package.version_policy == "SELECTABLE":
                    if body.version is None:
                        raise HTTPException(status_code=422, detail={"code": "version_required", "message": "Choose a package version"})
                    version = body.version
                elif body.version is not None:
                    raise HTTPException(status_code=422, detail={"code": "version_not_selectable", "message": "This package is configured to use its latest version"})
                if package.installer_file_id is None:
                    raise HTTPException(status_code=409, detail={"code": "installer_file_unavailable", "message": "The catalog installer file is unavailable"})
                installer_upload = db.get(FileUpload, package.installer_file_id)
                if installer_upload is None:
                    raise HTTPException(status_code=409, detail={"code": "installer_file_unavailable", "message": "The catalog installer file is unavailable"})
                package_id, manager, source = package.package_id, "GUI", "UPLOADED_INSTALLER"
            else:
                if package.package_manager != "WINGET":
                    raise HTTPException(status_code=409, detail={"code": "unsupported_package_manager",
                        "message": "Only WinGet packages can be installed through the catalog."})
                if body.installation_scope not in package.supported_scopes:
                    raise HTTPException(status_code=422, detail={"code": "unsupported_scope", "message": "Package does not support that installation scope"})
                if package.version_policy == "PINNED":
                    if body.version is not None and body.version != package.approved_version:
                        raise HTTPException(status_code=422, detail={"code": "version_not_approved", "message": "Only the approved package version can be installed"})
                    version = package.approved_version
                elif package.version_policy == "SELECTABLE":
                    if body.version is None:
                        raise HTTPException(status_code=422, detail={"code": "version_required", "message": "Choose a package version"})
                    version = body.version
                elif body.version is not None:
                    raise HTTPException(status_code=422, detail={"code": "version_not_selectable", "message": "This package is configured to use its latest version"})
                package_id, manager, source = package.package_id, package.package_manager, package.source
        elif body.installer_file_id is not None:
            installer_upload = db.get(FileUpload, body.installer_file_id)
            if installer_upload is None:
                raise HTTPException(status_code=409, detail={"code": "installer_file_unavailable", "message": "The uploaded installer is unavailable"})
            package_id, manager, source = str(installer_upload.id), "GUI", "UPLOADED_INSTALLER"
        else:
            if direct_winget is None or body.package_manager != "WINGET" or not body.package_id or not body.source:
                raise HTTPException(status_code=422, detail={"code": "invalid_direct_package", "message": "A validated WinGet search result is required"})
            if body.source.casefold() != "winget" or not PACKAGE_ID_RE.fullmatch(body.package_id):
                raise HTTPException(status_code=422, detail={"code": "invalid_direct_package", "message": "WinGet package ID or source is invalid"})
            if direct_winget.get("package_id", "").casefold() != body.package_id.casefold():
                raise HTTPException(status_code=422, detail={"code": "package_identity_mismatch", "message": "WinGet package identity could not be verified"})
            verified_version = direct_winget.get("version")
            if body.version is not None and (not verified_version or body.version != verified_version):
                raise HTTPException(status_code=422, detail={"code": "version_not_found", "message": "The selected version could not be verified from WinGet"})
            version = body.version
            if body.installation_scope not in {"MACHINE", "USER"}:
                raise HTTPException(status_code=422, detail={"code": "unsupported_scope", "message": "WinGet scope is invalid"})
            package_id, manager, source = body.package_id, "WINGET", "WINGET_COMMUNITY"
    else:
        inventory_item = live_inventory_item
        if (inventory_item is None or inventory_item.get("id") != str(body.inventory_item_id)
                or inventory_item.get("device_id") != str(device_id)):
            raise HTTPException(status_code=409, detail={"code": "installation_unavailable", "message": "The selected installation is no longer present on this device"})
        item_source = inventory_item["source"]
        discovery_sources = inventory_item.get("discovery_sources") or [item_source]
        has_registry_entry = item_source == "WINDOWS_REGISTRY" or "WINDOWS_REGISTRY" in discovery_sources
        has_registry_uninstaller = (
            has_registry_entry
            and inventory_item.get("uninstaller_type") in {"MSI", "EXE"}
            and inventory_item.get("installation_scope") in {"MACHINE", "USER"}
        )
        has_silent_uninstaller = (
            has_registry_uninstaller
            and inventory_item.get("installation_scope") == "MACHINE"
            and inventory_item.get("silent_uninstaller_available") is True
        )
        package_id_value = inventory_item.get("package_id")
        has_exact_winget_id = (
            item_source == "WINGET"
            and isinstance(package_id_value, str)
            and PACKAGE_ID_RE.fullmatch(package_id_value) is not None
        )
        uninstall_method = body.uninstall_method
        if uninstall_method is None:
            uninstall_method = "GUI" if has_registry_uninstaller else "WINGET"
        if uninstall_method == "WINGET":
            if not has_exact_winget_id:
                raise HTTPException(status_code=409, detail={"code": "uninstall_unsupported",
                    "message": "This inventory entry has no exact WinGet package identity."})
            manager = "WINGET"
            package_id = package_id_value
            source = "WINGET_COMMUNITY"
        elif uninstall_method in {"SILENT", "GUI"}:
            if uninstall_method == "SILENT" and not has_silent_uninstaller:
                raise HTTPException(status_code=409, detail={"code": "silent_uninstall_unavailable",
                    "message": "This installation has no supported silent registry uninstaller."})
            if uninstall_method == "GUI" and not has_registry_uninstaller:
                raise HTTPException(status_code=409, detail={"code": "gui_uninstall_unavailable",
                    "message": "This installation has no supported interactive registry uninstaller."})
            manager = "GUI"
            package_id = inventory_item["entry_key"]
            source = "REGISTRY_SILENT" if uninstall_method == "SILENT" else "REGISTRY_GUI"
            gui_target = {
                "entry_key": inventory_item["entry_key"],
                "name": inventory_item["name"],
                "publisher": inventory_item.get("publisher"),
                "version": inventory_item.get("version"),
                "architecture": inventory_item["architecture"],
                "installation_scope": inventory_item["installation_scope"],
                "uninstaller_type": inventory_item["uninstaller_type"],
            }
        else:
            raise HTTPException(status_code=422, detail={"code": "invalid_uninstall_method",
                "message": "The requested uninstall method is not supported."})
        installation_scope = inventory_item["installation_scope"]
        if manager in {"WINGET", "GUI"} and installation_scope not in {"MACHINE", "USER"}:
            raise HTTPException(status_code=409, detail={"code": "uninstall_unsupported", "message": "This installed scope is not supported by the package manager"})
        if package is not None:
            if not package.approved or package.package_manager != manager:
                raise HTTPException(status_code=409, detail={"code": "package_not_approved", "message": "The selected catalog package is not available"})
            if package.package_id.casefold() != package_id.casefold():
                raise HTTPException(status_code=409, detail={"code": "catalog_identity_mismatch", "message": "Installed package does not match the catalog identity"})
            if installation_scope not in package.supported_scopes:
                raise HTTPException(status_code=409, detail={"code": "unsupported_scope", "message": "This installed scope is not supported by the catalog package"})

    active = db.scalar(select(SoftwareJob.id).where(
        SoftwareJob.device_id == device_id, SoftwareJob.status.in_(ACTIVE_JOB_STATES),
    ).with_for_update().limit(1))
    if active is not None:
        raise HTTPException(status_code=409, detail={"code": "device_job_active", "message": "This device already has an active software job"})

    now = now_utc()
    job = SoftwareJob(
        device_id=device_id, catalog_package_id=package.id if package else None, requested_by=requested_by,
        action=body.action, package_id=package_id, package_manager=manager,
        installer_file_id=installer_upload.id if installer_upload else None,
        requested_version=version,
        installation_scope=inventory_item["installation_scope"] if inventory_item else body.installation_scope,
        source=source, status="PENDING", progress_percent=0,
        expires_at=now + timedelta(seconds=body.expires_in_seconds),
        gui_target_json=json.dumps(gui_target, separators=(",", ":"), sort_keys=True)
            if gui_target is not None else None,
    )
    db.add(job)
    db.flush()
    if installer_upload is not None:
        delivery = create_software_job_delivery(
            db, installer_upload.id, device_id, requested_by, job.id)
        job.expires_at = min(job.expires_at, delivery.expires_at)
    return job


def record_software_job_event(db: Session, device_id: UUID, sequence: int, event_type: str,
                              payload: SoftwareJobEventIn) -> tuple[dict, bool]:
    status = db.scalar(select(DeviceStatus).where(DeviceStatus.device_id == device_id).with_for_update())
    device = db.get(Device, device_id)
    credential = db.scalar(select(DeviceCredential).where(DeviceCredential.device_id == device_id))
    if (status is None or device is None or credential is None or credential.revoked_at is not None
            or not device.enabled or device.enrollment_state != "APPROVED"):
        raise HTTPException(status_code=401, detail={"code": "device_unavailable", "message": "Device is no longer authorized"})
    if sequence <= status.last_sequence:
        return {"accepted": False, "reason": "replayed_sequence"}, False
    status.last_sequence = sequence
    job = db.scalar(select(SoftwareJob).where(
        SoftwareJob.id == payload.job_id, SoftwareJob.device_id == device_id,
    ).with_for_update())
    if job is None:
        db.commit()
        return {"accepted": False, "reason": "job_not_found"}, False
    now = now_utc()
    if job.status in TERMINAL_JOB_STATES:
        db.commit()
        return {"accepted": False, "reason": "job_already_terminal", "status": job.status}, False
    if _is_expired(job.expires_at, now) and job.status in ("PENDING", "DISPATCHED"):
        job.status = "EXPIRED"
        job.completed_at = now
        job.error_message = "Job expired before it began"
        db.commit()
        return {"accepted": False, "reason": "job_expired", "status": job.status}, False

    if event_type == "client.job.accepted":
        if job.status != "DISPATCHED":
            db.commit()
            return {"accepted": False, "reason": "invalid_job_state", "status": job.status}, False
        job.accepted_at = job.accepted_at or now
    elif event_type == "client.job.started":
        if job.status != "DISPATCHED":
            db.commit()
            return {"accepted": False, "reason": "invalid_job_state", "status": job.status}, False
        job.status = "RUNNING"
        job.started_at = now
        job.progress_percent = max(job.progress_percent, 1)
        job.progress_message = "Running approved package operation"
    elif event_type == "client.job.progress":
        if job.status != "RUNNING":
            db.commit()
            return {"accepted": False, "reason": "invalid_job_state", "status": job.status}, False
        if payload.progress_percent is not None:
            job.progress_percent = max(job.progress_percent, payload.progress_percent)
        if payload.progress_message is not None:
            job.progress_message = payload.progress_message
    elif event_type == "client.job.completed":
        if job.status != "RUNNING":
            db.commit()
            return {"accepted": False, "reason": "invalid_job_state", "status": job.status}, False
        job.status = "SUCCEEDED" if payload.result_code in {
            "verified_success", "verified_success_reboot_required", "ui_completed",
        } else "FAILED"
        job.completed_at = now
        job.progress_percent = 100 if job.status == "SUCCEEDED" else job.progress_percent
        job.result_code = payload.result_code
        job.result_summary = payload.result_summary
        job.error_message = payload.error_message
    elif event_type == "client.job.failed":
        if job.status not in {"DISPATCHED", "RUNNING"}:
            db.commit()
            return {"accepted": False, "reason": "invalid_job_state", "status": job.status}, False
        job.status = "FAILED"
        job.completed_at = now
        job.result_code = payload.result_code or "execution_failed"
        job.result_summary = payload.result_summary
        job.error_message = payload.error_message
    else:
        db.commit()
        return {"accepted": False, "reason": "unsupported_job_event"}, False
    db.commit()
    return {"accepted": True, "status": job.status}, job.status in TERMINAL_JOB_STATES


def software_job_allows_inventory(db: Session, device_id: UUID, job_id: UUID) -> bool:
    return db.scalar(select(SoftwareJob.id).where(
        SoftwareJob.id == job_id, SoftwareJob.device_id == device_id,
        SoftwareJob.status == "RUNNING",
    )) is not None


def expire_software_jobs(db: Session) -> int:
    now = now_utc()
    jobs = db.scalars(select(SoftwareJob).where(
        SoftwareJob.status.in_(("PENDING", "DISPATCHED")), SoftwareJob.expires_at < now,
    )).all()
    for job in jobs:
        job.status = "EXPIRED"
        job.completed_at = now
        job.error_message = "Job expired before it began"
    if jobs:
        db.commit()
    return len(jobs)


def job_offer_payload(job: SoftwareJob, application, db: Session | None = None) -> dict:
    settings = application.state.settings
    if job.package_manager not in {"WINGET", "GUI"}:
        raise HTTPException(status_code=409, detail={"code": "unsupported_package_manager",
            "message": "This package manager is no longer supported."})
    payload = {
        "job_id": str(job.id), "action": job.action, "package_id": job.package_id,
        "package_manager": job.package_manager, "version": job.requested_version,
        "installation_scope": job.installation_scope, "source": job.source,
        "source_url": None, "expires_at": job.expires_at.isoformat(),
        "timeout_seconds": settings.software_job_max_runtime_seconds,
    }
    if job.package_manager == "GUI":
        if job.action == "INSTALL":
            upload = db.get(FileUpload, job.installer_file_id) if db and job.installer_file_id else None
            if upload is None or not upload.sha256:
                raise HTTPException(status_code=409, detail={
                    "code": "installer_file_unavailable",
                    "message": "The installer file is no longer available.",
                })
            package = db.get(SoftwareCatalogPackage, job.catalog_package_id) if db and job.catalog_package_id else None
            identity = {
                "display_name": package.display_name if package else Path(upload.original_filename).stem[:256],
                "publisher": package.publisher if package else None,
                "verify_inventory": package is not None,
            }
            payload.update({
                "installer_filename": upload.original_filename,
                "installer_sha256": upload.sha256,
                "gui_package_identity": identity,
            })
        else:
            target = json.loads(job.gui_target_json) if job.gui_target_json else None
            if not isinstance(target, dict) or target.get("entry_key") != job.package_id:
                raise HTTPException(status_code=409, detail={
                    "code": "registry_uninstall_target_unavailable",
                    "message": "The selected registry uninstall target is unavailable.",
                })
            payload.update({
                "gui_package_identity": {
                    "operation": "UNINSTALL",
                    "package_id": job.package_id,
                    "entry_key": target["entry_key"],
                    "display_name": target["name"],
                    "publisher": target.get("publisher"),
                    "version": target.get("version"),
                    "architecture": target["architecture"],
                    "installation_scope": target["installation_scope"],
                    "uninstaller_type": target["uninstaller_type"],
                },
                "gui_target": target,
            })
    return payload


async def dispatch_software_job(application, job_id: UUID) -> bool:
    with application.state.session_factory() as db:
        job = db.scalar(select(SoftwareJob).where(SoftwareJob.id == job_id).with_for_update())
        if job is None or job.status in TERMINAL_JOB_STATES:
            return False
        if job.package_manager not in {"WINGET", "GUI"}:
            job.status = "FAILED"
            job.completed_at = now_utc()
            job.result_code = "unsupported_package_manager"
            job.result_summary = "The package manager is no longer supported; this job was not delivered."
            job.error_message = "Unsupported package manager."
            db.commit()
            return False
        if job.package_manager == "GUI" and job.action == "INSTALL":
            delivery = db.scalar(select(FileDelivery).where(
                FileDelivery.software_job_id == job.id,
            ).with_for_update())
            if delivery is None or job.installer_file_id is None:
                job.status = "FAILED"
                job.completed_at = now_utc()
                job.result_code = "installer_delivery_missing"
                job.result_summary = "The uploaded installer was not available for delivery."
                job.error_message = "The installer delivery record is missing."
                db.commit()
                return False
            if delivery.status in {"FAILED", "EXPIRED"}:
                job.status = "FAILED"
                job.completed_at = now_utc()
                job.result_code = "installer_delivery_failed"
                job.result_summary = "The uploaded installer could not be delivered to the device."
                job.error_message = delivery.result_code or "installer_delivery_failed"
                db.commit()
                return False
            if delivery.status != "DELIVERED":
                return False
        if application.state.active_devices.get(job.device_id) is None:
            return False
        if _is_expired(job.expires_at, now_utc()) and job.status in ("PENDING", "DISPATCHED"):
            job.status = "EXPIRED"
            job.completed_at = now_utc()
            job.error_message = "Job expired before it began"
            db.commit()
            return False
        if job.status not in ("PENDING", "DISPATCHED", "RUNNING"):
            return False
        if job.status == "PENDING":
            job.status = "DISPATCHED"
            job.dispatched_at = now_utc()
        payload = job_offer_payload(job, application, db)
        device_id = job.device_id
        db.commit()
    websocket = application.state.active_devices.get(device_id)
    if websocket is None:
        return False
    from labguard_server.api.websocket import send_software_job_offer
    return await send_software_job_offer(application, device_id, payload)


async def dispatch_pending_software_jobs(application, device_id: UUID) -> None:
    with application.state.session_factory() as db:
        expire_software_jobs(db)
        ids = db.scalars(select(SoftwareJob.id).where(
            SoftwareJob.device_id == device_id,
            SoftwareJob.status.in_(("PENDING", "DISPATCHED", "RUNNING")),
            SoftwareJob.expires_at > now_utc(),
        ).order_by(SoftwareJob.created_at)).all()
    for job_id in ids:
        if not await dispatch_software_job(application, job_id):
            with application.state.session_factory() as db:
                job = db.get(SoftwareJob, job_id)
                terminal = job is None or job.status in TERMINAL_JOB_STATES
            if not terminal:
                break


async def software_job_monitor(application) -> None:
    while True:
        with application.state.session_factory() as db:
            expiring = db.scalars(select(SoftwareJob).where(
                SoftwareJob.status.in_(("PENDING", "DISPATCHED")),
                SoftwareJob.expires_at < now_utc(),
            )).all()
            expired = expire_software_jobs(db)
            running = db.scalars(select(SoftwareJob).where(
                SoftwareJob.status == "RUNNING",
                SoftwareJob.started_at < now_utc() - timedelta(seconds=application.state.settings.software_job_max_runtime_seconds + 30),
            )).all()
            for job in running:
                job.status = "FAILED"
                job.completed_at = now_utc()
                job.result_code = "server_timeout"
                job.error_message = "Agent did not report a result before the job timeout"
            if running:
                db.commit()
            if expired or running:
                for job in [*expiring, *running]:
                    application.state.admin_events.publish({"type": "software.job", "job_id": str(job.id),
                        "device_id": str(job.device_id), "status": job.status})
        await asyncio.sleep(10)
