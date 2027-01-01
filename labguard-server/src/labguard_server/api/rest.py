from uuid import UUID, uuid4
from time import monotonic
from datetime import timedelta
import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, File, HTTPException, Path, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask
from sqlalchemy import delete, distinct, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from labguard_server.core.db import get_db
from labguard_server.core.models import (AuditEvent, Device, DeviceAuthChallenge, DeviceCredential, DevicePosition,
                                    DeviceProcessRequest, DeviceStatus, DeviceStatusEvent, RdpAccessRequest, Room,
                                    SoftwareCatalogPackage, SoftwareJob, ScreenshotCapture, Exam, ExamViolation,
                                    LabCamera, LabCameraDetection, FileUpload, FileDelivery,
                                    GuiInteractionRequest, now_utc)
from labguard_server.core.schemas import (DeviceApproval, DeviceChallengeRequest, DeviceOut, DeviceRename, DeviceTicketRequest, EnrollmentCodeOut, EnrollmentRequestIn,
                                     LayoutOut, LoginRequest, RoomCreate, RoomLayout, RoomOut, RoomPatch,
                                     RdpAccessRequestOut, SoftwareCatalogPackageCreate, SoftwareJobCreate,
                                     ProcessRequestCreate, ProcessRequestOut, WingetCatalogImport,
                                     LiveNetworkInterfacesOut, StorageFolderScanCreateIn,
                                     StorageScanCreateIn,
                                     StorageDownloadCreateIn,
                                     StoragePurgeCreateIn, StorageQuarantineCreateIn,
                                     StorageRestoreIn)
from labguard_server.core.schemas import (
    DeviceShutdownOut, DeviceRestartOut, DeviceLockOut, DeviceUnlockOut,
)
from labguard_server.core.schemas import FileUploadOut, FileUploadSessionCreate, FileDeliveryCreate, FileDeliveryOut
from labguard_server.core.schemas import FileDeliveryResultIn
from labguard_server.core.schemas import ExamCreate
from labguard_server.core.schemas import LabCameraCreate, LabCameraPatch
from labguard_server.core.schemas import GuiActionKnowledgeUpdateIn, GuiInteractionDecisionIn
from labguard_server.core.security import csrf_protected, digest, require_role
from labguard_server.core.services import (approve_device, audit, authenticate, create_enrollment_code, create_room,
                                      create_device_challenge, delete_device, issue_device_ticket, save_layout, submit_enrollment,
                                      update_room)
from labguard_server.features.telemetry.service import (clear_live_telemetry, latest_telemetry,
    telemetry_history, telemetry_summary)
from labguard_server.features.peripherals.activity import (clear_live_peripherals,
    peripheral_activity as get_peripheral_activity)
from labguard_server.features.network.activity import network_activity
from labguard_server.features.network.wfp import wfp_activity
from labguard_server.features.network.activity import _is_public_ip, _lookup_ipinfo
from labguard_server.features.software.live_inventory import (
    clear_device as clear_live_software_inventory,
    query_aggregates as query_live_software_aggregates,
    query_installations as query_live_software_installations,
    query_items as query_live_software_items,
    status as live_software_status,
    summary as live_software_summary,
)
from labguard_server.api.websocket import request_software_inventory_refresh
from labguard_server.api.websocket import send_rdp_access_request
from labguard_server.api.websocket import (
    clear_transient_gui_decision,
    request_software_discovery,
    send_gui_action,
    send_software_job_cancel,
    store_transient_gui_decision,
)
from labguard_server.features.remote_access.access import create_rdp_access_request, expire_rdp_request, rdp_request_out
from labguard_server.features.software.jobs import (catalog_out, create_software_job, dispatch_software_job,
                                           job_out, clear_terminal_software_jobs,
                                           cancel_software_job)
from labguard_server.features.processes.management import (create_process_request, expire_process_request,
                                                process_request_out)
from labguard_server.api.websocket import send_process_request
from labguard_server.api.websocket import send_screenshot_request
from labguard_server.api.websocket import (send_live_network_interfaces_request,
    send_device_shutdown_request, send_device_restart_request, send_device_lock_request,
    send_device_unlock_request, send_storage_request)
from labguard_server.features.storage.downloads import (
    MAX_STORAGE_FOLDER_BYTES,
    MAX_STORAGE_DOWNLOAD_BYTES,
    STORAGE_DOWNLOAD_TIMEOUT_SECONDS,
    STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS,
    StorageFolderDownloadTransfer,
    create_storage_download,
    create_storage_folder_download,
    delete_storage_download_file,
    iter_storage_folder_download,
    remove_storage_download,
    remove_storage_folder_download,
)
from labguard_server.features.screenshots.service import (capture_out, create_capture, delete_capture,
    expired_at, list_captures, REQUEST_TTL)
from pathlib import Path as FilePath
from urllib.parse import quote
from labguard_server.features.software.discovery import (
    WingetDiscoveryError,
    parse_search_output,
    parse_show_output,
    validate_source,
)
from labguard_server.features.software.remote_discovery import (
    discovered_package,
    store_search_results,
)
from labguard_server.features.exams.management import cancel_exam, create_exam, exam_out, list_exams
from labguard_server.features.cameras.monitoring import (camera_evidence_file,
    delete_camera, delete_camera_evidence, delete_unreferenced_camera_evidence,
    list_cameras, list_detections)
from labguard_server.features.files.uploads import (CHUNK_SIZE, MAX_BULK_FILES, accept_upload_chunk,
    complete_upload_session, create_upload_session,
    delete_file_upload, download_file, list_file_uploads, store_upload)
from labguard_server.features.files.deliveries import (create_deliveries,
    dispatch_deliveries, dispatch_pending_deliveries, download_delivery, list_deliveries,
    record_delivery_result)
from labguard_server.features.software.gui_interactions import (
    clear_gui_action_knowledge, delete_gui_action_knowledge,
    interaction_request_out, list_gui_action_knowledge,
    list_interaction_requests,
    reset_transient_decision, submit_decision, update_gui_action_knowledge,
)

router = APIRouter(prefix="/api/v1")
_login_failures: dict[str, list[float]] = {}
_enrollment_attempts: dict[str, list[float]] = {}
_device_auth_attempts: dict[str, list[float]] = {}


@router.get("/exams")
def get_exams(_admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    return list_exams(db)


@router.post("/exams", status_code=201)
def post_exam(body: ExamCreate, request: Request, admin=Depends(require_role("LAB_ADMIN", csrf=True)),
              db: Session = Depends(get_db)):
    row = create_exam(db, admin.id, body)
    result = exam_out(db, row)
    request.app.state.admin_events.publish({"type": "exam.updated", "exam_id": str(row.id), "status": row.status})
    return result


@router.post("/exams/{exam_id}/cancel")
def post_exam_cancel(exam_id: UUID, request: Request,
                     admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    row = db.get(Exam, exam_id)
    if row is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "Exam not found."})
    cancel_exam(db, admin.id, row)
    request.app.state.admin_events.publish({"type": "exam.updated", "exam_id": str(row.id), "status": row.status})
    return exam_out(db, row)


@router.get("/exams/{exam_id}/report")
def get_exam_report(exam_id: UUID, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "Exam not found."})
    room = db.get(Room, exam.room_id)
    positions = {row.device_id: row for row in db.scalars(select(DevicePosition).where(
        DevicePosition.room_id == exam.room_id)).all()}
    devices = []
    for device_id_text in exam.device_ids:
        device_id = UUID(device_id_text)
        device, state = db.get(Device, device_id), db.get(DeviceStatus, device_id)
        if device is None:
            continue
        violations = db.scalar(select(func.count(ExamViolation.id)).where(
            ExamViolation.exam_id == exam.id, ExamViolation.device_id == device_id)) or 0
        position = positions.get(device_id)
        devices.append({"device_id": str(device_id), "device_name": device.assigned_name or device.hostname,
            "agent_state": state.agent_state if state else "NEVER_CONNECTED",
            "last_heartbeat_at": state.last_heartbeat_at if state else None,
            "violation_count": violations,
            "row": position.row_index if position else None,
            "column": position.column_index if position else None})
    alerts = db.scalars(select(ExamViolation).where(ExamViolation.exam_id == exam.id)
        .order_by(ExamViolation.occurred_at.desc()).limit(1000)).all()
    return {"exam": exam_out(db, exam),
        "room_grid": {"name": room.name, "rows": room.grid_rows, "columns": room.grid_columns} if room else None,
        "devices": devices,
        "violations": [{"id": str(item.id), "device_id": str(item.device_id), "kind": item.kind,
            "severity": item.severity, "occurred_at": item.occurred_at, "details": item.details} for item in alerts],
        "generated_at": now_utc()}


@router.post("/auth/login")
def login(body: LoginRequest, response: Response, request: Request, db: Session = Depends(get_db)):
    key = (request.client.host if request.client else "unknown")
    now = monotonic()
    recent = [stamp for stamp in _login_failures.get(key, []) if now - stamp < 300]
    if len(recent) >= 5:
        raise HTTPException(status_code=429, detail={"code": "login_rate_limited", "message": "Too many login attempts"}, headers={"Retry-After": "300"})
    try:
        admin, token, csrf, session = authenticate(db, body.username, body.password, request.app.state.settings)
    except HTTPException:
        recent.append(now)
        _login_failures[key] = recent
        raise
    _login_failures.pop(key, None)
    response.set_cookie("labguard_session", token, httponly=True, secure=request.app.state.settings.cookie_secure,
                        samesite="strict", max_age=int(request.app.state.settings.session_ttl_hours * 3600), path="/")
    return {"administrator": {"id": str(admin.id), "username": admin.username, "role": admin.role}, "csrf_token": csrf,
            "expires_at": session.expires_at.isoformat()}


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, auth=Depends(csrf_protected), db: Session = Depends(get_db)):
    _admin, session_row = auth
    session_row.revoked_at = now_utc()
    audit(db, _admin.id, "auth.logout", "administrator", str(_admin.id))
    db.commit()
    response.delete_cookie("labguard_session", path="/", httponly=True, secure=request.app.state.settings.cookie_secure,
                           samesite="strict")
    response.status_code = 204
    return response


@router.get("/auth/me")
def me(admin=Depends(require_role("VIEWER"))):
    return {"id": str(admin.id), "username": admin.username, "role": admin.role}


@router.post("/enrollment-codes", response_model=EnrollmentCodeOut)
def make_enrollment_code(request: Request, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    row, raw = create_enrollment_code(db, admin.id, request.app.state.settings)
    return EnrollmentCodeOut(id=row.id, code=raw, expires_at=row.expires_at)


@router.post("/enrollment/request", response_model=DeviceOut, status_code=201)
def enrollment_request(request: Request, body: EnrollmentRequestIn, db: Session = Depends(get_db)):
    # Bound unauthenticated code-guess attempts per source address in this single-instance MVP.
    key = request.client.host if request.client else "unknown"
    now = monotonic()
    recent = [stamp for stamp in _enrollment_attempts.get(key, []) if now - stamp < 300]
    if len(recent) >= 20:
        raise HTTPException(status_code=429, detail={"code": "enrollment_rate_limited", "message": "Too many enrollment attempts"}, headers={"Retry-After": "300"})
    recent.append(now)
    _enrollment_attempts[key] = recent
    return submit_enrollment(db, body.enrollment_code, body.device_id, body.public_key, body.hostname, body.agent_version)


@router.get("/enrollment/requests", response_model=list[DeviceOut])
def pending_enrollments(_admin=Depends(require_role("LAB_ADMIN")), db: Session = Depends(get_db)):
    return db.scalars(select(Device).where(Device.enrollment_state == "PENDING").order_by(Device.created_at)).all()


@router.post("/enrollment/requests/{device_id}/approve", response_model=DeviceOut)
def approve_enrollment(device_id: UUID, body: DeviceApproval, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    return approve_device(db, admin.id, device, body.assigned_name)


@router.post("/enrollment/requests/{device_id}/reject", response_model=DeviceOut)
def reject_enrollment(device_id: UUID, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    if device.enrollment_state != "PENDING":
        raise HTTPException(status_code=409, detail={"code": "invalid_device_state", "message": "Only pending devices can be rejected"})
    device.enrollment_state = "REJECTED"
    audit(db, admin.id, "device.reject", "device", str(device.id))
    db.commit()
    return device


@router.post("/devices/{device_id}/credential/revoke")
async def revoke_device_credential(device_id: UUID, request: Request, admin=Depends(require_role("SUPER_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    credential = db.scalar(select(DeviceCredential).where(DeviceCredential.device_id == device_id))
    if credential is None:
        raise HTTPException(status_code=404, detail={"code": "credential_not_found", "message": "Device credential not found"})
    if credential.revoked_at is None:
        credential.revoked_at = now_utc()
        status_row = db.get(DeviceStatus, device_id)
        if status_row is not None and status_row.agent_state != "QUARANTINED":
            previous = status_row.agent_state
            status_row.agent_state = "QUARANTINED"
            status_row.changed_at = now_utc()
            db.add(DeviceStatusEvent(device_id=device_id, previous_state=previous, new_state="QUARANTINED",
                                     reason="credential_revoked", occurred_at=status_row.changed_at))
        audit(db, admin.id, "device.credential_revoke", "device", str(device_id), {"fingerprint": credential.fingerprint})
        db.commit()
        request.app.state.admin_events.publish({"type": "device.status", "device_id": str(device_id),
            "agent_state": "QUARANTINED", "changed_at": status_row.changed_at.isoformat() if status_row else now_utc().isoformat()})
        active = request.app.state.active_devices.get(device_id)
        if active is not None:
            await active.close(code=4401, reason="credential_revoked")
    return {"device_id": str(device_id), "revoked": True}


@router.get("/admin/events")
async def administrator_events(request: Request, _admin=Depends(require_role("VIEWER"))):
    hub = request.app.state.admin_events

    async def stream():
        async for event in hub.subscribe():
            if event is None:
                yield ": keep-alive\n\n"
                continue
            yield f"event: {event['type']}\ndata: {json.dumps(event, separators=(',', ':'))}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@router.get("/devices/{device_id}/status")
def device_status(device_id: UUID, request: Request, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    status_row = db.get(DeviceStatus, device_id)
    device = db.get(Device, device_id)
    if status_row is None or device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device status not found"})
    return {"device_id": str(device_id), "agent_state": status_row.agent_state, "network_state": status_row.network_state,
            "last_heartbeat_at": status_row.last_heartbeat_at.isoformat() if status_row.last_heartbeat_at else None,
            "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
            "changed_at": status_row.changed_at.isoformat(),
            "connected": device_id in request.app.state.active_devices}


@router.post("/devices/{device_id}/network-interfaces/live", response_model=LiveNetworkInterfacesOut)
async def refresh_live_network_interfaces(device_id: UUID, request: Request,
                                          _admin=Depends(require_role("LAB_ADMIN", csrf=True))):
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online for a live network interface check"})
    request_id = uuid4()
    future = asyncio.get_running_loop().create_future()
    request.app.state.live_network_interface_requests[str(request_id)] = {
        "device_id": str(device_id), "future": future,
    }
    try:
        if not await send_live_network_interfaces_request(request.app, device_id, request_id):
            raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device disconnected before the live check started"})
        try:
            result = await asyncio.wait_for(future, timeout=20)
        except asyncio.TimeoutError as exc:
            raise HTTPException(status_code=504, detail={"code": "live_status_timeout", "message": "The device did not return live network interface status in time"}) from exc
        return result
    finally:
        request.app.state.live_network_interface_requests.pop(str(request_id), None)


def _prune_storage_scans(application) -> None:
    scans = application.state.storage_scans
    while len(scans) > 8:
        scans.pop(next(iter(scans)))


def _storage_path_is_same_or_child(path: str, root: str) -> bool:
    normalized_path = path.replace("/", "\\").rstrip("\\").casefold()
    normalized_root = root.replace("/", "\\").rstrip("\\").casefold()
    return normalized_path == normalized_root or normalized_path.startswith(
        normalized_root + "\\")


STORAGE_FOLDER_SCAN_TIMEOUT_SECONDS = 60 * 60


async def _request_storage_operation(
        device_id: UUID, request: Request, admin, db: Session,
        action: str, extra_payload: dict | None = None) -> dict:
    source_scan = None
    if action == "SCAN_FOLDER" and extra_payload is not None:
        source_scan = request.app.state.storage_scans.get(
            str(extra_payload.get("scan_id")))
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={
            "code": "device_not_found", "message": "Device not found"})
    if not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=409, detail={
            "code": "device_not_authorized",
            "message": "The device must be enabled and approved"})
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={
            "code": "device_offline", "message": "The device must be online"})
    if any(item["device_id"] == str(device_id)
           for item in request.app.state.storage_requests.values()):
        raise HTTPException(status_code=409, detail={
            "code": "storage_request_pending",
            "message": "A storage request is already in progress for this device"})
    if len(request.app.state.storage_requests) >= 64:
        raise HTTPException(status_code=503, detail={
            "code": "storage_service_busy",
            "message": "Too many storage requests are currently in progress"})

    request_id = uuid4()
    is_selected_path_scan = (
        action == "SCAN_FOLDER"
        or action == "SCAN" and extra_payload is not None and "path" in extra_payload
    )
    request_timeout = (
        600 if action == "PURGE"
        else STORAGE_FOLDER_SCAN_TIMEOUT_SECONDS if is_selected_path_scan
        else 60 if action == "SCAN" and (extra_payload or {}).get("load_cache")
        else 100
    )
    expires_at = now_utc() + timedelta(seconds=request_timeout + 20)
    future = asyncio.get_running_loop().create_future()
    request.app.state.storage_requests[str(request_id)] = {
        "device_id": str(device_id),
        "action": action,
        "future": future,
        "batch_count": None,
        "batches": {},
    }
    audit(db, admin.id, f"device.storage.{action.lower()}.requested",
          "storage_request", str(request_id), {
              "device_id": str(device_id),
              **({"scan_id": str(extra_payload["scan_id"])}
                 if extra_payload and extra_payload.get("scan_id") else {}),
              **({"quarantine_ids": extra_payload["quarantine_ids"]}
                 if action == "PURGE" and extra_payload else {}),
          })
    db.commit()
    payload = {
        "request_id": str(request_id),
        "action": action,
        "expires_at": expires_at.isoformat(),
        **({key: value for key, value in (extra_payload or {}).items()
            if key != "scan_id"}),
    }
    if not await send_storage_request(request.app, device_id, payload):
        request.app.state.storage_requests.pop(str(request_id), None)
        audit(db, admin.id, "device.storage.dispatch_failed",
              "storage_request", str(request_id), {
                  "device_id": str(device_id), "action": action,
              })
        db.commit()
        raise HTTPException(status_code=409, detail={
            "code": "device_disconnected",
            "message": "The device disconnected before the storage request started"})

    try:
        try:
            result = await asyncio.wait_for(future, timeout=request_timeout)
        except asyncio.TimeoutError as exc:
            audit(db, admin.id, "device.storage.timed_out",
                  "storage_request", str(request_id), {
                      "device_id": str(device_id), "action": action,
                  })
            db.commit()
            raise HTTPException(status_code=504, detail={
                "code": "storage_request_timeout",
                "message": "The device did not complete the storage request in time"}) from exc
    finally:
        request.app.state.storage_requests.pop(str(request_id), None)

    audit(db, admin.id, f"device.storage.{action.lower()}.completed",
          "storage_request", str(request_id), {
              "device_id": str(device_id),
              "status": result["status"],
              "result_code": result["result_code"],
              **({"purged": sum(item["status"] == "PURGED"
                                 for item in result["purge_results"]),
                  "purge_failed": sum(item["status"] == "FAILED"
                                      for item in result["purge_results"])}
                 if action == "PURGE" else {}),
          })
    db.commit()
    if action in {"SCAN", "SCAN_FOLDER"} and result["status"] == "COMPLETE":
        _prune_storage_scans(request.app)
        entries = {}
        if action == "SCAN_FOLDER" and source_scan is not None:
            target_path = extra_payload["path"]
            entries.update({
                path: item for path, item in source_scan["entries"].items()
                if not _storage_path_is_same_or_child(path, target_path)
            })
        entries.update({item["path"]: item for item in result["entries"]})
        volumes = list(source_scan["volumes"] if action == "SCAN_FOLDER"
                       and source_scan is not None else result["volumes"])
        if action == "SCAN_FOLDER" and source_scan is not None:
            for refreshed in result["volumes"]:
                for index, volume in enumerate(volumes):
                    if volume["root"].casefold() == refreshed["root"].casefold():
                        volumes[index] = refreshed
                        break
                else:
                    volumes.append(refreshed)
        scanned_paths = []
        candidate_paths = (
            list(source_scan.get("scanned_paths", []))
            if action == "SCAN_FOLDER" and source_scan is not None else [])
        candidate_paths += result.get("scanned_paths", [])
        if action == "SCAN_FOLDER" and extra_payload is not None:
            candidate_paths.append(extra_payload["path"])
        seen_paths = set()
        for path in candidate_paths:
            path_key = path.replace("/", "\\").rstrip("\\").casefold()
            if path_key not in seen_paths:
                seen_paths.add(path_key)
                scanned_paths.append(path)
        result["scanned_paths"] = scanned_paths[-32:]
        for previous_id, previous in list(request.app.state.storage_scans.items()):
            if (previous["device_id"] == str(device_id)
                    and previous["administrator_id"] == str(admin.id)):
                request.app.state.storage_scans.pop(previous_id, None)
        request.app.state.storage_scans[str(request_id)] = {
            "device_id": str(device_id),
            "administrator_id": str(admin.id),
            "entries": entries,
            "volumes": volumes,
            "scanned_paths": result["scanned_paths"],
        }
        _prune_storage_scans(request.app)
    return {
        **result,
        "device_id": str(device_id),
        **({"scan_id": str(request_id)}
           if action in {"SCAN", "SCAN_FOLDER"} else {}),
    }


@router.post("/devices/{device_id}/storage/scans")
async def scan_device_storage(device_id: UUID, request: Request,
                              body: StorageScanCreateIn | None = None,
                              admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                              db: Session = Depends(get_db)):
    scan_options = {"scan_approach": "OPTIMIZED"}
    if body is not None and body.path is not None:
        scan_options["path"] = body.path
    return await _request_storage_operation(
        device_id, request, admin, db, "SCAN", scan_options)


@router.post("/devices/{device_id}/storage/scans/latest")
async def load_device_storage_scan(device_id: UUID, request: Request,
                                   admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                   db: Session = Depends(get_db)):
    return await _request_storage_operation(
        device_id, request, admin, db, "SCAN", {
            "scan_approach": "OPTIMIZED",
            "load_cache": True,
        })


@router.post("/devices/{device_id}/storage/scans/folder")
async def scan_device_storage_folder(device_id: UUID, body: StorageFolderScanCreateIn,
                                     request: Request,
                                     admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                     db: Session = Depends(get_db)):
    _prune_storage_scans(request.app)
    scan = request.app.state.storage_scans.get(str(body.scan_id))
    if (scan is None or scan["device_id"] != str(device_id)
            or scan["administrator_id"] != str(admin.id)):
        raise HTTPException(status_code=404, detail={
            "code": "storage_scan_not_found",
            "message": "Scan was replaced or is unavailable; load the saved scan or refresh the device"})
    entry = scan["entries"].get(body.path)
    is_volume_root = any(volume["root"] == body.path for volume in scan["volumes"])
    if not is_volume_root and (entry is None or entry["kind"] != "DIRECTORY"):
        raise HTTPException(status_code=403, detail={
            "code": "storage_folder_not_found",
            "message": "Folder scans must target a directory from a recent scan"})
    payload = {
        "path": body.path,
        "scan_id": str(body.scan_id),
        "scan_approach": "OPTIMIZED",
    }
    return await _request_storage_operation(
        device_id, request, admin, db, "SCAN_FOLDER", payload)


@router.post("/devices/{device_id}/storage/download")
async def download_device_storage_file(device_id: UUID, body: StorageDownloadCreateIn,
                                       request: Request,
                                       admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                       db: Session = Depends(get_db)):
    _prune_storage_scans(request.app)
    scan = request.app.state.storage_scans.get(str(body.scan_id))
    if (scan is None or scan["device_id"] != str(device_id)
            or scan["administrator_id"] != str(admin.id)):
        raise HTTPException(status_code=404, detail={
            "code": "storage_scan_not_found",
            "message": "Scan was replaced or is unavailable; load the saved scan or refresh the device"})
    entry = scan["entries"].get(body.path)
    if entry is None or entry["kind"] != "FILE" or not entry["quarantinable"]:
        raise HTTPException(status_code=403, detail={
            "code": "storage_file_not_allowed",
            "message": "Only regular files from the current scan can be downloaded"})
    size_bytes = entry["size_bytes"]
    if size_bytes > MAX_STORAGE_DOWNLOAD_BYTES:
        raise HTTPException(status_code=413, detail={
            "code": "file_too_large",
            "message": "Files larger than 25 GiB cannot be downloaded from Storage Explorer"})

    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={
            "code": "device_not_found", "message": "Device not found"})
    if not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=409, detail={
            "code": "device_not_authorized",
            "message": "The device must be enabled and approved"})
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={
            "code": "device_offline", "message": "The device must be online"})
    if any(item["device_id"] == str(device_id)
           for item in request.app.state.storage_requests.values()):
        raise HTTPException(status_code=409, detail={
            "code": "storage_request_pending",
            "message": "A storage request is already in progress for this device"})
    if len(request.app.state.storage_requests) >= 64:
        raise HTTPException(status_code=503, detail={
            "code": "storage_service_busy",
            "message": "Too many storage requests are currently in progress"})

    request_id = uuid4()
    expires_at = now_utc() + timedelta(seconds=STORAGE_DOWNLOAD_TIMEOUT_SECONDS + 20)
    try:
        transfer = create_storage_download(
            request.app, request.app.state.settings, request_id, device_id,
            admin.id, size_bytes)
    except (OSError, RuntimeError):
        raise HTTPException(status_code=503, detail={
            "code": "storage_download_unavailable",
            "message": "The server could not prepare a secure temporary download"})

    request.app.state.storage_requests[str(request_id)] = {
        "device_id": str(device_id),
        "action": "DOWNLOAD",
        "future": transfer.future,
        "batch_count": None,
        "batches": {},
    }
    try:
        audit(db, admin.id, "device.storage.download.requested",
              "storage_request", str(request_id), {
                  "device_id": str(device_id),
                  "scan_id": str(body.scan_id),
                  "path": entry["path"],
                  "size_bytes": size_bytes,
              })
        db.commit()
    except Exception:
        request.app.state.storage_requests.pop(str(request_id), None)
        remove_storage_download(request.app, request_id, delete_file=True)
        db.rollback()
        raise
    payload = {
        "request_id": str(request_id),
        "action": "DOWNLOAD",
        "expires_at": expires_at.isoformat(),
        "path": entry["path"],
        "size_bytes": size_bytes,
    }
    file_path = None
    try:
        if not await send_storage_request(request.app, device_id, payload):
            audit(db, admin.id, "device.storage.download.dispatch_failed",
                  "storage_request", str(request_id), {"device_id": str(device_id)})
            db.commit()
            raise HTTPException(status_code=409, detail={
                "code": "device_disconnected",
                "message": "The device disconnected before the download started"})
        try:
            result = await asyncio.wait_for(
                transfer.future, timeout=STORAGE_DOWNLOAD_TIMEOUT_SECONDS)
        except asyncio.TimeoutError as exc:
            audit(db, admin.id, "device.storage.download.timed_out",
                  "storage_request", str(request_id), {
                      "device_id": str(device_id), "path": entry["path"],
                  })
            db.commit()
            raise HTTPException(status_code=504, detail={
                "code": "storage_download_timeout",
                "message": "The device did not finish the download in time"}) from exc
        if not result.get("accepted"):
            error_code = result.get("error_code", "storage_operation_failed")
            audit(db, admin.id, "device.storage.download.failed",
                  "storage_request", str(request_id), {
                      "device_id": str(device_id),
                      "path": entry["path"],
                      "result_code": error_code,
                  })
            db.commit()
            if error_code == "file_changed":
                status_code = 409
                message = "The file changed after it was scanned. Refresh the folder and try again."
            elif error_code == "storage_access_denied":
                status_code = 403
                message = "The endpoint account cannot read this file. Check its Windows permissions."
            elif error_code == "storage_file_busy":
                status_code = 409
                message = "The file is locked or changing. Close the application using it and retry."
            else:
                status_code = 400
                message = f"The endpoint could not download this file ({error_code})"
            raise HTTPException(status_code=status_code, detail={
                "code": error_code, "message": message})

        audit(db, admin.id, "device.storage.download.completed",
              "storage_request", str(request_id), {
                  "device_id": str(device_id),
                  "path": entry["path"],
                  "size_bytes": size_bytes,
                  "sha256": result["sha256"],
              })
        db.commit()
        file_path = remove_storage_download(request.app, request_id, delete_file=False)
        if file_path is None:
            raise HTTPException(status_code=500, detail={
                "code": "storage_download_unavailable",
                "message": "The temporary download is unavailable"})
        filename = entry["name"]
        filename = filename.replace("/", "_").replace("\\", "_")
        if (not filename or filename in {".", ".."}
                or any(ord(character) < 32 or ord(character) == 127
                       for character in filename)):
            filename = f"download-{request_id}"
        return FileResponse(
            file_path,
            media_type="application/octet-stream",
            filename=filename,
            background=BackgroundTask(delete_storage_download_file, file_path),
        )
    finally:
        request.app.state.storage_requests.pop(str(request_id), None)
        if file_path is None:
            remove_storage_download(request.app, request_id, delete_file=True)


@router.post("/devices/{device_id}/storage/download-folder")
async def start_device_storage_folder_download(
        device_id: UUID, body: StorageDownloadCreateIn, request: Request,
        admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
        db: Session = Depends(get_db)):
    _prune_storage_scans(request.app)
    scan = request.app.state.storage_scans.get(str(body.scan_id))
    if (scan is None or scan["device_id"] != str(device_id)
            or scan["administrator_id"] != str(admin.id)):
        raise HTTPException(status_code=404, detail={
            "code": "storage_scan_not_found",
            "message": "Scan not found or expired; scan the device again"})
    entry = scan["entries"].get(body.path)
    if entry is None or entry["kind"] != "DIRECTORY" or not entry["quarantinable"]:
        raise HTTPException(status_code=403, detail={
            "code": "storage_folder_not_allowed",
            "message": "Only folders from the current scan can be downloaded"})
    if entry["size_bytes"] > MAX_STORAGE_FOLDER_BYTES:
        raise HTTPException(status_code=413, detail={
            "code": "folder_too_large",
            "message": "Folders larger than 5 GiB cannot be downloaded as a ZIP"})

    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={
            "code": "device_not_found", "message": "Device not found"})
    if not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=409, detail={
            "code": "device_not_authorized",
            "message": "The device must be enabled and approved"})
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={
            "code": "device_offline", "message": "The device must be online"})
    if any(item["device_id"] == str(device_id)
           for item in request.app.state.storage_requests.values()):
        raise HTTPException(status_code=409, detail={
            "code": "storage_request_pending",
            "message": "A storage request is already in progress for this device"})
    if len(request.app.state.storage_requests) >= 64:
        raise HTTPException(status_code=503, detail={
            "code": "storage_service_busy",
            "message": "Too many storage requests are currently in progress"})

    request_id = uuid4()
    expires_at = now_utc() + timedelta(
        seconds=STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS + 20)
    try:
        transfer = create_storage_folder_download(
            request.app, request.app.state.settings, request_id,
            device_id, admin.id, entry["name"])
    except (OSError, RuntimeError):
        raise HTTPException(status_code=503, detail={
            "code": "storage_download_unavailable",
            "message": "The server cannot stage another storage download"})
    request.app.state.storage_requests[str(request_id)] = {
        "device_id": str(device_id),
        "action": "DOWNLOAD_FOLDER",
        "future": transfer.finished,
        "batch_count": None,
        "batches": {},
    }
    try:
        audit(db, admin.id, "device.storage.folder_download.requested",
              "storage_request", str(request_id), {
                  "device_id": str(device_id),
                  "scan_id": str(body.scan_id),
                  "path": entry["path"],
                  "uncompressed_size_bytes": entry["size_bytes"],
              })
        db.commit()
    except Exception:
        request.app.state.storage_requests.pop(str(request_id), None)
        remove_storage_folder_download(request.app, request_id)
        db.rollback()
        raise

    payload = {
        "request_id": str(request_id),
        "action": "DOWNLOAD_FOLDER",
        "expires_at": expires_at.isoformat(),
        "path": entry["path"],
    }
    if not await send_storage_request(request.app, device_id, payload):
        request.app.state.storage_requests.pop(str(request_id), None)
        remove_storage_folder_download(request.app, request_id)
        audit(db, admin.id, "device.storage.folder_download.dispatch_failed",
              "storage_request", str(request_id), {"device_id": str(device_id)})
        db.commit()
        raise HTTPException(status_code=409, detail={
            "code": "device_disconnected",
            "message": "The device disconnected before the folder download started"})
    return {
        "request_id": str(request_id),
        "download_url": f"/devices/{device_id}/storage/downloads/{request_id}",
    }


@router.get("/devices/{device_id}/storage/downloads/{request_id}")
async def stream_device_storage_folder_download(
        device_id: UUID, request_id: UUID, request: Request,
        admin=Depends(require_role("SUPER_ADMIN"))):
    transfer = request.app.state.storage_downloads.get(str(request_id))
    rejection_reason = None
    if not isinstance(transfer, StorageFolderDownloadTransfer):
        rejection_reason = "missing_or_expired"
    elif transfer.device_id != device_id:
        rejection_reason = "device_mismatch"
    elif transfer.administrator_id != admin.id:
        rejection_reason = "administrator_mismatch"
    elif transfer.consumed:
        rejection_reason = "already_consumed"
    if rejection_reason is not None:
        logging.getLogger("labguard_server.api.rest").warning(
            "Rejected storage folder download request_id=%s device_id=%s reason=%s",
            request_id, device_id, rejection_reason,
        )
        raise HTTPException(status_code=404, detail={
            "code": "storage_download_not_found",
            "message": "The folder download is unavailable or expired"})
    transfer.consumed = True
    try:
        # Validate the complete staged ZIP before sending response headers.
        result = await asyncio.wait_for(
            asyncio.shield(transfer.finished),
            timeout=STORAGE_FOLDER_DOWNLOAD_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        remove_storage_folder_download(request.app, request_id)
        request.app.state.storage_requests.pop(str(request_id), None)
        raise
    except asyncio.TimeoutError as exc:
        remove_storage_folder_download(request.app, request_id)
        request.app.state.storage_requests.pop(str(request_id), None)
        raise HTTPException(status_code=504, detail={
            "code": "storage_download_timeout",
            "message": "The endpoint could not finish the folder ZIP in time",
            "details": {"storage_request_id": str(request_id)}}) from exc
    if not result.get("accepted"):
        remove_storage_folder_download(request.app, request_id)
        request.app.state.storage_requests.pop(str(request_id), None)
        error_code = result.get("error_code", "storage_operation_failed")
        if error_code == "folder_too_large":
            status_code = 413
            message = "Folders larger than 5 GiB cannot be downloaded as a ZIP"
        elif error_code == "folder_too_many_files":
            status_code = 413
            message = "This folder contains too many entries to package safely"
        elif error_code == "path_not_found":
            status_code = 409
            message = "The folder changed or is no longer available. Scan it again."
        elif error_code == "path_not_allowed":
            status_code = 403
            message = "The folder is outside the scanned storage area"
        elif error_code == "file_changed":
            status_code = 409
            message = "The folder contents changed after scanning. Scan it again and retry."
        elif error_code == "not_a_regular_file_or_directory":
            status_code = 409
            message = "The selected path is no longer a regular folder. Scan it again."
        elif error_code == "storage_access_denied":
            status_code = 403
            message = "The endpoint account cannot read part of this folder. Check Windows permissions."
        elif error_code == "storage_file_busy":
            status_code = 409
            message = "A file is locked or changing. Close the application using it and retry."
        else:
            status_code = 409
            message = "The endpoint could not prepare this folder ZIP"
        raise HTTPException(status_code=status_code, detail={
            "code": error_code, "message": message,
            "details": {"storage_request_id": str(request_id)}})

    ascii_name = "".join(
        character if (character.isascii() and character.isalnum())
        or character in " ._-" else "_"
        for character in transfer.filename).strip(" .") or "folder"
    filename = f"{ascii_name}.zip"
    encoded_filename = quote(
        f"{transfer.filename}.zip", safe="", encoding="utf-8", errors="replace")
    headers = {
        "Content-Disposition": (
            f'attachment; filename="{filename}"; '
            f"filename*=UTF-8''{encoded_filename}"),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Length": str(transfer.received_bytes),
    }

    async def body_stream():
        try:
            async for chunk in iter_storage_folder_download(transfer):
                yield chunk
        finally:
            remove_storage_folder_download(request.app, request_id)
            request.app.state.storage_requests.pop(str(request_id), None)

    return StreamingResponse(body_stream(), media_type="application/zip", headers=headers)


@router.post("/devices/{device_id}/storage/quarantine")
async def quarantine_device_entry(device_id: UUID, body: StorageQuarantineCreateIn,
                                   request: Request,
                                   admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                   db: Session = Depends(get_db)):
    _prune_storage_scans(request.app)
    scan = request.app.state.storage_scans.get(str(body.scan_id))
    if (scan is None or scan["device_id"] != str(device_id)
            or scan["administrator_id"] != str(admin.id)):
        raise HTTPException(status_code=404, detail={
            "code": "storage_scan_not_found",
            "message": "Scan not found or expired; scan the device again"})
    entry = scan["entries"].get(body.path)
    if entry is None or not entry["quarantinable"]:
        raise HTTPException(status_code=403, detail={
            "code": "storage_path_not_allowed",
            "message": "Only files or folders beneath mounted volumes can be quarantined"})
    return await _request_storage_operation(
        device_id, request, admin, db, "QUARANTINE", {
            "path": entry["path"],
            "size_bytes": entry["size_bytes"],
            "kind": entry["kind"],
            "scan_id": str(body.scan_id),
        })


@router.post("/devices/{device_id}/storage/quarantine/list")
async def list_device_quarantine(device_id: UUID, request: Request,
                                 admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                 db: Session = Depends(get_db)):
    return await _request_storage_operation(
        device_id, request, admin, db, "LIST_QUARANTINE")


@router.post("/devices/{device_id}/storage/quarantine/restore")
async def restore_device_quarantine(device_id: UUID, body: StorageRestoreIn,
                                    request: Request,
                                    admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                    db: Session = Depends(get_db)):
    return await _request_storage_operation(
        device_id, request, admin, db, "RESTORE", {
            "quarantine_id": str(body.quarantine_id),
        })


@router.post("/devices/{device_id}/storage/quarantine/purge")
async def purge_device_quarantine(device_id: UUID, body: StoragePurgeCreateIn,
                                      request: Request,
                                      admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                      db: Session = Depends(get_db)):
    return await _request_storage_operation(
            device_id, request, admin, db, "PURGE", {
                "quarantine_ids": [str(quarantine_id)
                                   for quarantine_id in body.quarantine_ids],
            })


@router.post("/devices/{device_id}/shutdown", response_model=DeviceShutdownOut)
async def request_device_shutdown(device_id: UUID, request: Request,
                                  admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                  db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    if not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=409, detail={"code": "device_not_authorized", "message": "The device must be enabled and approved"})
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to request shutdown"})

    request_id = uuid4()
    scheduled_for = now_utc() + timedelta(seconds=60)
    future = asyncio.get_running_loop().create_future()
    request.app.state.device_shutdown_requests[str(request_id)] = {
        "device_id": str(device_id), "future": future, "scheduled_for": scheduled_for,
    }
    audit(db, admin.id, "device.shutdown.requested", "device", str(device_id), {
        "request_id": str(request_id), "delay_seconds": 60,
    })
    db.commit()
    try:
        if not await send_device_shutdown_request(request.app, device_id, request_id):
            audit(db, admin.id, "device.shutdown.dispatch_failed", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device disconnected before the shutdown request was sent"})
        try:
            result = await asyncio.wait_for(future, timeout=12)
        except asyncio.TimeoutError as exc:
            audit(db, admin.id, "device.shutdown.ack_timeout", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=504, detail={"code": "shutdown_ack_timeout", "message": "The device did not confirm whether shutdown was scheduled"}) from exc
        audit(db, admin.id,
              "device.shutdown.accepted" if result["status"] == "ACCEPTED" else "device.shutdown.failed",
              "device", str(device_id), {"request_id": str(request_id), "error_code": result["error_code"]})
        db.commit()
        return result
    finally:
        request.app.state.device_shutdown_requests.pop(str(request_id), None)


@router.post("/devices/{device_id}/restart", response_model=DeviceRestartOut)
async def request_device_restart(device_id: UUID, request: Request,
                                 admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                 db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    if not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=409, detail={"code": "device_not_authorized", "message": "The device must be enabled and approved"})
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to request restart"})

    request_id = uuid4()
    scheduled_for = now_utc() + timedelta(seconds=60)
    future = asyncio.get_running_loop().create_future()
    request.app.state.device_restart_requests[str(request_id)] = {
        "device_id": str(device_id), "future": future, "scheduled_for": scheduled_for,
    }
    audit(db, admin.id, "device.restart.requested", "device", str(device_id), {
        "request_id": str(request_id), "delay_seconds": 60,
    })
    db.commit()
    try:
        if not await send_device_restart_request(request.app, device_id, request_id):
            audit(db, admin.id, "device.restart.dispatch_failed", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device disconnected before the restart request was sent"})
        try:
            result = await asyncio.wait_for(future, timeout=12)
        except asyncio.TimeoutError as exc:
            audit(db, admin.id, "device.restart.ack_timeout", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=504, detail={"code": "restart_ack_timeout", "message": "The device did not confirm whether restart was scheduled"}) from exc
        audit(db, admin.id,
              "device.restart.accepted" if result["status"] == "ACCEPTED" else "device.restart.failed",
              "device", str(device_id), {"request_id": str(request_id), "error_code": result["error_code"]})
        db.commit()
        return result
    finally:
        request.app.state.device_restart_requests.pop(str(request_id), None)


@router.post("/devices/{device_id}/lock", response_model=DeviceLockOut)
async def request_device_lock(device_id: UUID, request: Request,
                              admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                              db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    if device_id not in request.app.state.active_devices:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to request lock"})

    request_id = uuid4()
    future = asyncio.get_running_loop().create_future()
    request.app.state.device_lock_requests[str(request_id)] = {
        "device_id": str(device_id), "future": future,
    }
    audit(db, admin.id, "device.lock.requested", "device", str(device_id), {
        "request_id": str(request_id),
    })
    db.commit()
    try:
        if not await send_device_lock_request(request.app, device_id, request_id):
            audit(db, admin.id, "device.lock.dispatch_failed", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device disconnected before the lock request was sent"})
        try:
            result = await asyncio.wait_for(future, timeout=12)
        except asyncio.TimeoutError as exc:
            audit(db, admin.id, "device.lock.ack_timeout", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=504, detail={"code": "lock_ack_timeout", "message": "The device did not confirm whether it was locked"}) from exc
        audit(db, admin.id,
              "device.lock.accepted" if result["status"] == "ACCEPTED" else "device.lock.failed",
              "device", str(device_id), {"request_id": str(request_id), "error_code": result["error_code"]})
        db.commit()
        return result
    finally:
        request.app.state.device_lock_requests.pop(str(request_id), None)


@router.post("/devices/{device_id}/unlock", response_model=DeviceUnlockOut)
async def request_device_unlock(device_id: UUID, request: Request,
                                admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    if device_id not in request.app.state.active_devices:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to request unlock"})

    request_id = uuid4()
    future = asyncio.get_running_loop().create_future()
    request.app.state.device_unlock_requests[str(request_id)] = {
        "device_id": str(device_id), "future": future,
    }
    audit(db, admin.id, "device.unlock.requested", "device", str(device_id), {
        "request_id": str(request_id),
    })
    db.commit()
    try:
        if not await send_device_unlock_request(request.app, device_id, request_id):
            audit(db, admin.id, "device.unlock.dispatch_failed", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device disconnected before the unlock request was sent"})
        try:
            result = await asyncio.wait_for(future, timeout=12)
        except asyncio.TimeoutError as exc:
            audit(db, admin.id, "device.unlock.ack_timeout", "device", str(device_id), {
                "request_id": str(request_id),
            })
            db.commit()
            raise HTTPException(status_code=504, detail={"code": "unlock_ack_timeout", "message": "The device did not confirm whether it was unlocked"}) from exc
        audit(db, admin.id,
              "device.unlock.accepted" if result["status"] == "ACCEPTED" else "device.unlock.failed",
              "device", str(device_id), {"request_id": str(request_id), "error_code": result["error_code"]})
        db.commit()
        return result
    finally:
        request.app.state.device_unlock_requests.pop(str(request_id), None)


@router.post("/devices/{device_id}/rdp/requests", response_model=RdpAccessRequestOut, status_code=202)
async def request_device_rdp(device_id: UUID, request: Request,
                             admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                             db: Session = Depends(get_db)):
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to prepare RDP"})
    access_request = create_rdp_access_request(db, device_id, admin.id)
    sent = await send_rdp_access_request(request.app, device_id, {
        "request_id": str(access_request.id),
        "expires_at": access_request.expires_at.isoformat(),
        "access_expires_at": access_request.access_expires_at.isoformat(),
    })
    if not sent:
        current = db.get(RdpAccessRequest, access_request.id)
        if current is not None and current.status == "PENDING":
            current.status = "FAILED"
            current.error_code = "agent_unavailable"
            db.commit()
            db.refresh(current)
        access_request = current or access_request
    else:
        request.app.state.admin_events.publish({"type": "rdp.access", "request_id": str(access_request.id),
            "device_id": str(device_id), "status": "PENDING"})
    return rdp_request_out(access_request)


@router.get("/devices/{device_id}/rdp/requests/{request_id}", response_model=RdpAccessRequestOut)
def get_device_rdp_request(device_id: UUID, request_id: UUID,
                           _admin=Depends(require_role("LAB_ADMIN")), db: Session = Depends(get_db)):
    access_request = db.scalar(select(RdpAccessRequest).where(
        RdpAccessRequest.id == request_id, RdpAccessRequest.device_id == device_id))
    if access_request is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "RDP request not found"})
    return rdp_request_out(expire_rdp_request(db, access_request))


@router.post("/devices/{device_id}/process-requests", response_model=ProcessRequestOut, status_code=202)
async def request_device_process_operation(device_id: UUID, body: ProcessRequestCreate, request: Request,
                                           admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                           db: Session = Depends(get_db)):
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to inspect or manage processes"})
    process_request = create_process_request(db, device_id, admin.id, body)
    sent = await send_process_request(request.app, device_id, {
        "request_id": str(process_request.id), "operation": process_request.operation,
        "target_pid": process_request.target_pid,
        "target_created_at_us": process_request.target_created_at_us,
        "expires_at": process_request.expires_at.isoformat(),
    })
    if not sent:
        process_request.status = "FAILED"
        process_request.result_code = "agent_unavailable"
        process_request.completed_at = now_utc()
        db.commit()
        db.refresh(process_request)
    return process_request_out(process_request)


@router.get("/devices/{device_id}/process-requests/{request_id}", response_model=ProcessRequestOut)
def get_device_process_request(device_id: UUID, request_id: UUID,
                              _admin=Depends(require_role("LAB_ADMIN")), db: Session = Depends(get_db)):
    process_request = db.scalar(select(DeviceProcessRequest).where(
        DeviceProcessRequest.id == request_id,
        DeviceProcessRequest.device_id == device_id,
    ))
    if process_request is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Process request not found"})
    return process_request_out(expire_process_request(db, process_request))


@router.post("/devices/{device_id}/screenshots", status_code=202)
async def request_device_screenshot(device_id: UUID, request: Request,
                                    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                    db: Session = Depends(get_db)):
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to capture a screenshot"})
    capture = create_capture(db, device_id, admin.id)
    sent = await send_screenshot_request(request.app, device_id, {
        "capture_id": str(capture.id), "expires_at": (capture.created_at + REQUEST_TTL).isoformat()})
    if not sent:
        capture.status, capture.error_code = "FAILED", "agent_unavailable"
        db.commit()
        db.refresh(capture)
    request.app.state.admin_events.publish({"type": "device.screenshot", "capture_id": str(capture.id),
        "device_id": str(device_id), "status": capture.status})
    return capture_out(capture)


@router.get("/screenshots")
def get_screenshots(device_id: UUID | None = None, limit: int = Query(default=100, ge=1, le=200),
                    _admin=Depends(require_role("LAB_ADMIN")), db: Session = Depends(get_db)):
    return list_captures(db, device_id=device_id, limit=limit)


@router.get("/screenshots/{capture_id}/image")
def get_screenshot_image(capture_id: UUID, request: Request,
                         admin=Depends(require_role("LAB_ADMIN")), db: Session = Depends(get_db)):
    capture = db.get(ScreenshotCapture, capture_id)
    if capture is None or capture.status != "READY" or expired_at(capture.expires_at) or not capture.image_path:
        raise HTTPException(status_code=404, detail={"code": "screenshot_not_found", "message": "Screenshot is unavailable or expired"})
    expected_path = (FilePath(request.app.state.settings.screenshot_storage_dir).expanduser().resolve()
                     / f"{capture.id}.jpg")
    if FilePath(capture.image_path).resolve() != expected_path or not expected_path.is_file():
        raise HTTPException(status_code=404, detail={"code": "screenshot_not_found", "message": "Screenshot image is unavailable"})
    audit(db, admin.id, "device.screenshot.viewed", "screenshot_capture", str(capture.id),
          {"device_id": str(capture.device_id)})
    db.commit()
    return FileResponse(expected_path, media_type="image/jpeg", filename=f"LabGuard-{capture.id}.jpg",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.delete("/screenshots/{capture_id}", status_code=204)
def remove_screenshot(capture_id: UUID, request: Request,
                      admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    capture = db.get(ScreenshotCapture, capture_id)
    if capture is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Screenshot not found"})
    device_id = str(capture.device_id)
    delete_capture(db, request.app.state.settings, capture, admin.id)
    request.app.state.admin_events.publish({"type": "device.screenshot", "capture_id": str(capture_id),
        "device_id": device_id, "status": "DELETED"})
    return Response(status_code=204)


@router.get("/files", response_model=list[FileUploadOut])
def get_files(limit: int = Query(default=500, ge=1, le=1000),
              _admin=Depends(require_role("LAB_ADMIN")), db: Session = Depends(get_db)):
    return list_file_uploads(db, limit)


@router.post("/files/upload-sessions")
def start_file_upload(body: FileUploadSessionCreate,
                      request: Request,
                      admin=Depends(require_role("LAB_ADMIN", csrf=True))):
    if body.filename.casefold().endswith(".whl") and admin.role != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail={
            "code": "super_admin_required",
            "message": "Only a Super Admin can upload LabGuard client wheels.",
        })
    return create_upload_session(request.app.state.settings, body.filename, body.file_size, admin.id)


@router.put("/files/upload-sessions/{session_id}/chunks/{chunk_index}")
async def put_file_upload_chunk(session_id: UUID, chunk_index: int, request: Request,
                                admin=Depends(require_role("LAB_ADMIN", csrf=True))):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > CHUNK_SIZE:
                raise HTTPException(status_code=413, detail={
                    "code": "upload_chunk_too_large",
                    "message": f"Upload chunks must not exceed {CHUNK_SIZE} bytes.",
                })
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={
                "code": "invalid_content_length", "message": "The upload chunk length is invalid."
            }) from exc
    chunk = bytearray()
    async for part in request.stream():
        if len(chunk) + len(part) > CHUNK_SIZE:
            raise HTTPException(status_code=413, detail={
                "code": "upload_chunk_too_large",
                "message": f"Upload chunks must not exceed {CHUNK_SIZE} bytes.",
            })
        chunk.extend(part)
    return accept_upload_chunk(session_id, admin.id, chunk_index, bytes(chunk))


@router.post("/files/upload-sessions/{session_id}/complete", response_model=FileUploadOut)
def finish_file_upload(session_id: UUID, request: Request,
                       admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    return complete_upload_session(db, request.app.state.settings, session_id, admin.id)


@router.post("/files/upload", response_model=list[FileUploadOut])
def upload_files(request: Request, files: list[UploadFile] = File(...),
                 admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    if len(files) > MAX_BULK_FILES:
        raise HTTPException(status_code=413, detail={"code": "too_many_files", "message": f"Upload up to {MAX_BULK_FILES} files at a time."})
    if admin.role != "SUPER_ADMIN" and any(
            (upload.filename or "").casefold().endswith(".whl") for upload in files):
        raise HTTPException(status_code=403, detail={
            "code": "super_admin_required",
            "message": "Only a Super Admin can upload LabGuard client wheels.",
        })
    return [store_upload(db, request.app.state.settings, upload, admin.id) for upload in files]


@router.get("/files/{file_id}/download")
def get_file_download(file_id: UUID, admin=Depends(require_role("LAB_ADMIN")),
                      db: Session = Depends(get_db)):
    path, original_filename = download_file(db, file_id)
    audit(db, admin.id, "file.downloaded", "file_upload", str(file_id))
    db.commit()
    return FileResponse(path, media_type="application/octet-stream", filename=original_filename,
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.delete("/files/{file_id}", status_code=204)
def remove_file(file_id: UUID, admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                db: Session = Depends(get_db)):
    delete_file_upload(db, file_id, admin.id)
    return Response(status_code=204)


@router.get("/files/{file_id}/deliveries", response_model=list[FileDeliveryOut])
def get_file_deliveries(file_id: UUID, _admin=Depends(require_role("LAB_ADMIN")), db: Session = Depends(get_db)):
    if db.get(FileUpload, file_id) is None:
        raise HTTPException(status_code=404, detail={"code": "file_not_found", "message": "File not found."})
    return list_deliveries(db, file_id)


@router.post("/files/{file_id}/deliveries", response_model=list[FileDeliveryOut], status_code=201)
async def post_file_deliveries(file_id: UUID, body: FileDeliveryCreate, request: Request,
                               admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    if body.purpose == "AGENT_UPDATE" and admin.role != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail={
            "code": "super_admin_required",
            "message": "Only a Super Admin can deploy LabGuard client updates.",
        })
    rows = create_deliveries(db, file_id, body.device_ids, admin.id, body.purpose)
    await dispatch_deliveries(request.app, [row.id for row in rows])
    with request.app.state.session_factory() as result_db:
        return list_deliveries(result_db, file_id, [row.id for row in rows])


@router.get("/agent/file-delivery/download")
def get_agent_file_delivery(request: Request, db: Session = Depends(get_db)):
    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Delivery capability required")
    _delivery, upload, path = download_delivery(db, token)
    return FileResponse(path, media_type="application/octet-stream",
        headers={"Content-Length": str(upload.file_size), "Cache-Control": "no-store",
                 "X-Content-Type-Options": "nosniff"})


@router.get("/devices/{device_id}/telemetry")
def device_telemetry(device_id: UUID, request: Request, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    if db.get(Device, device_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    return latest_telemetry(request.app.state.live_telemetry, device_id,
        online=device_id in request.app.state.active_devices,
        stale_after_seconds=request.app.state.settings.telemetry_stale_after_seconds)


@router.get("/devices/{device_id}/telemetry/history")
def device_telemetry_history(device_id: UUID, request: Request, limit: int = Query(default=120, ge=1, le=120),
                             _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    if db.get(Device, device_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    return {"device_id": str(device_id), "samples": telemetry_history(
        request.app.state.live_telemetry, device_id,
        online=device_id in request.app.state.active_devices, limit=limit)}


@router.get("/devices/{device_id}/peripherals")
def device_peripherals(device_id: UUID, request: Request,
                       limit: int = Query(default=100, ge=1, le=500),
                       _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    if db.get(Device, device_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    return get_peripheral_activity(request.app.state.live_peripherals, device_id,
        online=device_id in request.app.state.active_devices, limit=limit)


@router.get("/telemetry/summary")
def telemetry_overview(request: Request, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    return telemetry_summary(request.app.state.live_telemetry,
        set(request.app.state.active_devices), request.app.state.settings.telemetry_stale_after_seconds)


@router.get("/network/connections")
def network_connections(request: Request, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    active_ids = set(request.app.state.active_devices)
    devices = db.scalars(select(Device).where(Device.id.in_(active_ids))).all() if active_ids else []
    devices_by_id = {str(device.id): {"assigned_name": device.assigned_name,
                                     "hostname": device.hostname} for device in devices}
    return network_activity(request.app.state.live_telemetry, active_ids,
        request.app.state.settings.ipinfo_token, devices_by_id)


@router.get("/network/events")
def network_events(request: Request, limit: int = Query(default=100, ge=1, le=500),
                   offset: int = Query(default=0, ge=0, le=1_000_000),
                   since_seconds: int | None = Query(default=None, ge=1, le=2_592_000),
                   device_id: UUID | None = None,
                   event_kind: str | None = Query(default=None, pattern=r"^(CONNECTION_ALLOWED|CONNECTION_BLOCKED|PACKET_BLOCKED)$"),
                   show_full_info: bool = False,
                   _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    result = wfp_activity(db, limit=limit, offset=offset, device_id=device_id,
                          event_kind=event_kind, public_only=not show_full_info,
                          since_seconds=since_seconds)
    token = request.app.state.settings.ipinfo_token
    addresses = list(dict.fromkeys(event["remote_ip"] for event in result["events"]
                                   if _is_public_ip(event["remote_ip"])))
    organizations = {}
    if token and addresses:
        with ThreadPoolExecutor(max_workers=min(20, len(addresses))) as pool:
            organizations.update(zip(addresses[:40], pool.map(lambda address: _lookup_ipinfo(address, token), addresses[:40])))
    for event in result["events"]:
        event["organization"] = organizations.get(event["remote_ip"])
    result["show_full_info"] = show_full_info
    result["lookups_enabled"] = bool(token)
    return result


@router.get("/rooms/{room_id}/layout", response_model=LayoutOut)
def get_room_layout(room_id: UUID, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    room = db.get(Room, room_id)
    if room is None or room.archived_at is not None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Room not found"})
    positions = db.scalars(select(DevicePosition).where(DevicePosition.room_id == room.id)
                           .order_by(DevicePosition.row_index, DevicePosition.column_index)).all()
    return LayoutOut(room=room, assignments=[{"device_id": p.device_id, "row": p.row_index, "column": p.column_index}
                                             for p in positions])


@router.post("/agent/challenge")
def agent_challenge(body: DeviceChallengeRequest, request: Request, db: Session = Depends(get_db)):
    device_id = body.device_id
    key = request.client.host if request.client else "unknown"
    recent = [stamp for stamp in _device_auth_attempts.get(key, []) if monotonic() - stamp < 300]
    if len(recent) >= 30:
        raise HTTPException(status_code=429, detail={"code": "device_auth_rate_limited", "message": "Too many device authentication attempts"}, headers={"Retry-After": "300"})
    recent.append(monotonic())
    _device_auth_attempts[key] = recent
    challenge, nonce = create_device_challenge(db, device_id, request.app.state.settings.device_challenge_ttl_seconds)
    return {"challenge_id": str(challenge.id), "nonce": nonce, "expires_at": challenge.expires_at.isoformat()}


@router.post("/agent/ticket")
def agent_ticket(body: DeviceTicketRequest, request: Request, db: Session = Depends(get_db)):
    token = issue_device_ticket(db, body.challenge_id, body.device_id, body.signature, request.app.state.settings.device_ticket_ttl_seconds)
    return {"ticket": token, "expires_in_seconds": request.app.state.settings.device_ticket_ttl_seconds}


@router.get("/devices", response_model=list[DeviceOut])
def list_devices(_admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    return db.scalars(select(Device).order_by(Device.created_at)).all()


@router.patch("/devices/{device_id}", response_model=DeviceOut)
def rename_device(device_id: UUID, body: DeviceRename, request: Request,
                  admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    device = db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    previous_name = device.assigned_name
    device.assigned_name = body.assigned_name
    audit(db, admin.id, "device.rename", "device", str(device.id),
          {"previous_name": previous_name, "assigned_name": device.assigned_name})
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail={"code": "device_name_conflict", "message": "That PC name is already in use."}) from exc
    db.refresh(device)
    request.app.state.admin_events.publish({"type": "device.renamed", "device_id": str(device.id),
        "assigned_name": device.assigned_name})
    return device


@router.get("/devices/{device_id}/software")
def device_software(device_id: UUID, request: Request, search: str | None = Query(default=None, max_length=128),
                    publisher: str | None = Query(default=None, max_length=128),
                    source: str | None = Query(default=None, pattern=r"^(WINDOWS_REGISTRY|WINGET|CHOCO)$"),
                    installation_scope: str | None = Query(default=None, pattern=r"^(MACHINE|USER|UNKNOWN)$"),
                    version: str | None = Query(default=None, max_length=128),
                    offset: int = Query(default=0, ge=0, le=1_000_000), limit: int = Query(default=100, ge=1, le=200),
                    _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    if db.get(Device, device_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    online = device_id in request.app.state.active_devices
    live_inventory = request.app.state.live_software_inventory if online else {}
    items, total = query_live_software_items(live_inventory, device_id,
        search=search, publisher=publisher, source=source,
        installation_scope=installation_scope, version=version, offset=offset, limit=limit)
    return {"device_id": str(device_id), "collection": live_software_status(live_inventory, device_id,
            request.app.state.settings.software_inventory_stale_after_seconds),
            "items": items, "total": total, "offset": offset, "limit": limit}


@router.post("/devices/{device_id}/software/refresh", status_code=202)
async def refresh_device_software(device_id: UUID, request: Request,
                                  admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    if db.get(Device, device_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    pending_refresh = request.app.state.software_refresh_requests.get(device_id)
    now = monotonic()
    cooldown = request.app.state.settings.software_inventory_refresh_cooldown_seconds
    if pending_refresh is not None and now - pending_refresh["requested_at"] < cooldown:
        retry = max(1, int(cooldown - (now - pending_refresh["requested_at"])))
        raise HTTPException(status_code=429, detail={"code": "refresh_rate_limited", "message": "Inventory refresh is on cooldown"},
                            headers={"Retry-After": str(retry)})
    request_id = uuid4()
    request.app.state.software_refresh_requests[device_id] = {
        "requested_at": now, "request_id": str(request_id),
    }
    if not await request_software_inventory_refresh(request.app, device_id, request_id):
        request.app.state.software_refresh_requests.pop(device_id, None)
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "Device is offline or unavailable"})
    audit(db, admin.id, "software.inventory_refresh", "device", str(device_id), {"request_id": str(request_id)})
    db.commit()
    return {"device_id": str(device_id), "request_id": str(request_id), "status": "requested"}


@router.get("/software")
def list_software(request: Request, search: str | None = Query(default=None, max_length=128), device_id: UUID | None = None,
                  publisher: str | None = Query(default=None, max_length=128),
                  source: str | None = Query(default=None, pattern=r"^(WINDOWS_REGISTRY|WINGET|CHOCO)$"),
                  installation_scope: str | None = Query(default=None, pattern=r"^(MACHINE|USER|UNKNOWN)$"),
                  version: str | None = Query(default=None, max_length=128),
                  offset: int = Query(default=0, ge=0, le=1_000_000), limit: int = Query(default=50, ge=1, le=200),
                  _admin=Depends(require_role("VIEWER"))):
    items, total = query_live_software_aggregates(request.app.state.live_software_inventory,
        set(request.app.state.active_devices), search=search, device_id=device_id,
        publisher=publisher, source=source, installation_scope=installation_scope,
        version=version, offset=offset, limit=limit)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.get("/software/summary")
def software_inventory_overview(request: Request, _admin=Depends(require_role("VIEWER"))):
    return live_software_summary(request.app.state.live_software_inventory,
        set(request.app.state.active_devices),
        request.app.state.settings.software_inventory_stale_after_seconds)


@router.post("/software/commands/preview")
def preview_software_command_route(_body: dict,
                                   _admin=Depends(require_role("LAB_ADMIN", csrf=True))):
    raise HTTPException(status_code=410, detail={"code": "llm_assistance_deprecated",
        "message": "LLM software command assistance is temporarily disabled."})


@router.post("/software/commands/{command_id}/execute", status_code=202)
def execute_software_command(command_id: UUID,
                             _admin=Depends(require_role("LAB_ADMIN", csrf=True))):
    raise HTTPException(status_code=410, detail={"code": "llm_assistance_deprecated",
        "message": "LLM software command assistance is temporarily disabled."})


@router.get("/software/knowledge/stats")
def software_knowledge_statistics(_admin=Depends(require_role("VIEWER"))):
    raise HTTPException(status_code=410, detail={"code": "llm_assistance_deprecated",
        "message": "LLM software assistance statistics are temporarily unavailable."})


@router.get("/software/catalog")
def list_software_catalog(search: str | None = Query(default=None, max_length=128),
                          package_manager: str | None = Query(default=None, pattern=r"^(WINGET|GUI)$"),
                          approved: bool | None = None, admin=Depends(require_role("VIEWER")),
                          db: Session = Depends(get_db)):
    query = select(SoftwareCatalogPackage)
    if search:
        term = f"%{search.strip()}%"
        query = query.where(func.lower(SoftwareCatalogPackage.display_name).like(term.lower())
                            | func.lower(SoftwareCatalogPackage.package_id).like(term.lower())
                            | func.lower(SoftwareCatalogPackage.publisher).like(term.lower()))
    if package_manager:
        query = query.where(SoftwareCatalogPackage.package_manager == package_manager)
    if admin.role != "SUPER_ADMIN":
        query = query.where(SoftwareCatalogPackage.approved.is_(True),
                            SoftwareCatalogPackage.package_manager != "CHOCO")
    elif approved is not None:
        query = query.where(SoftwareCatalogPackage.approved.is_(approved))
        if approved:
            query = query.where(SoftwareCatalogPackage.package_manager != "CHOCO")
    return [catalog_out(row) for row in db.scalars(query.order_by(SoftwareCatalogPackage.display_name)).all()]


def _winget_discovery_http_error(exc: WingetDiscoveryError) -> HTTPException:
    if exc.code.startswith("invalid_") or exc.code.endswith("_mismatch") or exc.code == "version_not_found":
        status = 422
    elif exc.code == "winget_timeout":
        status = 504
    elif exc.code == "winget_client_offline":
        status = 409
    else:
        status = 503
    return HTTPException(status_code=status, detail={"code": exc.code, "message": exc.message})


async def _remote_winget_metadata(request: Request, package_id: str, source: str,
                                  version: str | None = None,
                                  device_id: UUID | None = None) -> dict[str, str | None]:
    validate_source(source)
    selected_device_id, result = await request_software_discovery(
        request.app, "SHOW", {"package_id": package_id, "version": version},
        device_id=device_id)
    metadata = parse_show_output(result["output"])
    if metadata["display_name"] is None or metadata["package_id"] is None:
        raise WingetDiscoveryError(
            "winget_unusable_output", "WinGet package details did not include a package name")
    if metadata["package_id"].casefold() != package_id.casefold():
        raise WingetDiscoveryError(
            "package_identity_mismatch", "WinGet returned a different package identity")
    if version is not None and metadata["version"] is not None and metadata["version"] != version:
        raise WingetDiscoveryError(
            "version_not_found", "WinGet returned a different package version")
    return {**metadata, "source": source, "search_device_id": str(selected_device_id)}


@router.get("/software/discovery/status")
def winget_discovery_status(request: Request, _admin=Depends(require_role("SUPER_ADMIN"))):
    available = bool(request.app.state.active_devices)
    return {
        "available": available,
        "version": None,
        "execution_identity": "online Windows client" if available else None,
        "error": None if available else {
            "code": "winget_client_unavailable",
            "message": "No online Windows client is available for WinGet discovery.",
        },
    }


@router.get("/software/discovery/sources")
def list_winget_repository_sources(_admin=Depends(require_role("SUPER_ADMIN"))):
    return {"winget_version": None, "sources": [{"name": "winget"}]}


@router.get("/software/discovery/search")
async def search_winget_repository(request: Request,
                                  query: str = Query(min_length=1, max_length=128),
                                  source: str = Query(default="winget", min_length=1, max_length=64,
                                                      pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"),
                                  device_id: UUID | None = None,
                                  _admin=Depends(require_role("LAB_ADMIN"))):
    if source.casefold() != "winget":
        raise HTTPException(status_code=422, detail={"code": "winget_source_not_deployable",
                           "message": "Deployment searches are restricted to the fixed winget community source"})
    try:
        search_device_id, result = await request_software_discovery(
            request.app, "SEARCH", {"query": query, "source": source},
            device_id=device_id)
        packages = parse_search_output(result["output"], source)
    except WingetDiscoveryError as exc:
        raise _winget_discovery_http_error(exc) from exc
    discovery_id = store_search_results(request.app, search_device_id, packages)
    return {
        "source": "winget",
        "winget_version": result.get("version"),
        "search_device_id": str(search_device_id),
        "results": [{**package.as_dict(), "discovery_id": str(discovery_id),
                     "search_device_id": str(search_device_id)} for package in packages],
    }


@router.get("/software/discovery/package/{package_id}")
async def get_winget_repository_package(
        request: Request,
        package_id: str = Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$"),
        discovery_id: UUID | None = None,
        device_id: UUID | None = None,
        _admin=Depends(require_role("LAB_ADMIN"))):
    if discovery_id is not None:
        metadata = discovered_package(request.app, discovery_id, package_id)
        if metadata is None:
            raise HTTPException(status_code=409, detail={
                "code": "winget_discovery_expired",
                "message": "The selected WinGet search result expired. Search again to refresh package details.",
            })
        return {**metadata, "source": "winget"}
    try:
        metadata = await _remote_winget_metadata(request, package_id, "winget",
                                                 device_id=device_id)
    except WingetDiscoveryError as exc:
        raise _winget_discovery_http_error(exc) from exc
    metadata.pop("search_device_id", None)
    return {**metadata, "source": "winget"}


@router.post("/software/discovery/import", status_code=201)
async def import_winget_discovery(body: WingetCatalogImport, request: Request,
                                  admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                  db: Session = Depends(get_db)):
    # Existing client jobs deliberately accept only the v0.6 community source.
    # Keep discovery from creating approved entries that the agent cannot execute faithfully.
    if body.source.casefold() != "winget":
        raise HTTPException(status_code=422, detail={"code": "winget_source_not_deployable",
                           "message": "Only packages from the configured winget source can be added to the deployable catalog"})
    existing = db.scalar(select(SoftwareCatalogPackage).where(
        SoftwareCatalogPackage.package_manager == "WINGET",
        func.lower(SoftwareCatalogPackage.package_id) == body.package_id.lower()))
    if existing is not None:
        return {"package": catalog_out(existing), "created": False}
    metadata = discovered_package(request.app, body.discovery_id, body.package_id) if body.discovery_id else None
    if metadata is None:
        try:
            metadata = await _remote_winget_metadata(request, body.package_id, body.source)
        except WingetDiscoveryError as exc:
            raise _winget_discovery_http_error(exc) from exc
    package = SoftwareCatalogPackage(
        display_name=metadata["display_name"], package_id=body.package_id,
        package_manager="WINGET", publisher=metadata["publisher"], description=metadata["description"],
        version_policy="LATEST", approved_version=None, supported_scopes=body.supported_scopes,
        source="WINGET_COMMUNITY", approved=False, approval_status="PENDING", created_by=admin.id,
    )
    db.add(package)
    db.flush()
    audit(db, admin.id, "software.catalog.discover", "software_package", str(package.id),
          {"package_id": package.package_id, "source": body.source})
    db.commit()
    db.refresh(package)
    request.app.state.admin_events.publish({"type": "software.catalog", "package_id": str(package.id)})
    return {"package": catalog_out(package), "created": True}


@router.post("/software/catalog", status_code=201)
def create_software_catalog_package(body: SoftwareCatalogPackageCreate,
                                    request: Request,
                                    admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                    db: Session = Depends(get_db)):
    if body.package_manager == "GUI":
        raise HTTPException(status_code=410, detail={"code": "gui_automation_deprecated",
            "message": "GUI installer deployment is temporarily disabled."})
    existing = db.scalar(select(SoftwareCatalogPackage).where(
        SoftwareCatalogPackage.package_manager == body.package_manager,
        func.lower(SoftwareCatalogPackage.package_id) == body.package_id.lower()))
    if existing is not None:
        raise HTTPException(status_code=409, detail={"code": "package_exists", "message": "This package is already in the catalog"})
    package = SoftwareCatalogPackage(**body.model_dump(), source="WINGET_COMMUNITY",
        approved=False, approval_status="PENDING", created_by=admin.id)
    db.add(package)
    audit(db, admin.id, "software.catalog.create", "software_package", str(package.id),
          {"package_id": package.package_id, "package_manager": package.package_manager})
    db.commit()
    db.refresh(package)
    return catalog_out(package)


@router.post("/software/catalog/{package_id}/approve")
def approve_software_catalog_package(package_id: UUID, request: Request,
                                     admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                     db: Session = Depends(get_db)):
    package = db.scalar(select(SoftwareCatalogPackage).where(
        SoftwareCatalogPackage.id == package_id).with_for_update())
    if package is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Catalog package not found"})
    if package.package_manager == "GUI":
        raise HTTPException(status_code=410, detail={"code": "gui_automation_deprecated",
            "message": "GUI installer deployment is temporarily disabled."})
    if package.package_manager != "WINGET":
        raise HTTPException(status_code=409, detail={"code": "unsupported_package_manager",
            "message": "Only WinGet packages can be approved for deployment."})
    if not package.approved:
        package.approved = True
        package.approval_status = "APPROVED"
        package.approved_at = now_utc()
        audit(db, admin.id, "software.catalog.approve", "software_package", str(package.id),
              {"package_id": package.package_id, "package_manager": package.package_manager})
        db.commit()
    return catalog_out(package)


@router.post("/software/catalog/{package_id}/revoke")
def revoke_software_catalog_package(package_id: UUID, admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                    db: Session = Depends(get_db)):
    package = db.scalar(select(SoftwareCatalogPackage).where(
        SoftwareCatalogPackage.id == package_id).with_for_update())
    if package is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Catalog package not found"})
    if package.approved:
        package.approved = False
        package.approval_status = "REVOKED"
        package.approved_at = None
        audit(db, admin.id, "software.catalog.revoke", "software_package", str(package.id),
              {"package_id": package.package_id, "package_manager": package.package_manager})
        db.commit()
    return catalog_out(package)


@router.post("/software/catalog/{package_id}/reject")
def reject_software_catalog_package(package_id: UUID,
                                    admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                    db: Session = Depends(get_db)):
    package = db.scalar(select(SoftwareCatalogPackage).where(
        SoftwareCatalogPackage.id == package_id).with_for_update())
    if package is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Catalog package not found"})
    if package.approved:
        raise HTTPException(status_code=409, detail={"code": "package_already_approved", "message": "Revoke approval before rejecting this package"})
    if package.approval_status != "REJECTED":
        package.approval_status = "REJECTED"
        package.approved_at = None
        audit(db, admin.id, "software.catalog.reject", "software_package", str(package.id),
              {"package_id": package.package_id, "package_manager": package.package_manager})
        db.commit()
    return catalog_out(package)


@router.get("/software/gui/interactions")
def get_gui_interaction_requests(
        status: str | None = Query(
            default="PENDING",
            pattern=r"^(PENDING|RESPONDED|VALIDATED|FAILED|EXPIRED)$"),
        device_id: UUID | None = None,
        limit: int = Query(default=50, ge=1, le=100),
        _admin=Depends(require_role("VIEWER")),
        db: Session = Depends(get_db)):
    return {"items": list_interaction_requests(
        db, status=status, device_id=device_id, limit=limit)}


@router.post("/software/gui/interactions/{request_id}/decision")
async def submit_gui_interaction_decision(
        request_id: UUID, body: GuiInteractionDecisionIn, request: Request,
        admin=Depends(require_role("LAB_ADMIN", csrf=True)),
        db: Session = Depends(get_db)):
    has_transient_input = any(
        item.action == "set_text" for item in body.interaction_sequence)
    pending_row = db.get(GuiInteractionRequest, request_id) if has_transient_input else None
    if (has_transient_input and pending_row is not None
            and pending_row.status == "PENDING"
            and request.app.state.active_devices.get(pending_row.device_id) is None):
        raise HTTPException(status_code=409, detail={
            "code": "gui_text_input_requires_connected_client",
            "message": "Text entry is sent live and requires the client to be connected.",
        })
    row = submit_decision(db, request_id, admin.id, body)
    payload = {
        "request_id": str(row.id),
        "job_id": str(row.job_id),
        "session_id": row.session_id,
        "capture_id": row.capture_id,
        "ui_signature": row.fingerprint,
        "decision": body.model_dump(mode="json", exclude_none=True),
    }
    if has_transient_input:
        store_transient_gui_decision(request.app, row.id, payload["decision"])
    dispatched = await send_gui_action(request.app, row.device_id, payload)
    if has_transient_input and not dispatched:
        clear_transient_gui_decision(request.app, row.id)
        reset_transient_decision(db, row.id)
        raise HTTPException(status_code=503, detail={
            "code": "gui_text_input_delivery_failed",
            "message": "The client disconnected before text could be sent. The request is open for another attempt.",
        })
    audit(db, admin.id, "software.gui_interaction_decided", "gui_interaction",
          str(row.id), {
              "job_id": str(row.job_id),
              "device_id": str(row.device_id),
              "ui_signature": row.fingerprint,
              "status": body.status,
              "action_count": sum(item.action != "none" for item in body.interaction_sequence),
              "text_field_count": sum(item.action == "set_text" for item in body.interaction_sequence),
          })
    db.commit()
    request.app.state.admin_events.publish({
        "type": "gui.interaction.decision",
        "request_id": str(row.id),
        "device_id": str(row.device_id),
        "status": row.status,
    })
    return {**interaction_request_out(row), "dispatched": dispatched}


@router.get("/software/gui/cache")
def get_gui_action_cache(
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        search: str | None = Query(default=None, max_length=200),
        _admin=Depends(require_role("VIEWER")),
        db: Session = Depends(get_db)):
    return list_gui_action_knowledge(db, limit=limit, offset=offset, search=search)


@router.put("/software/gui/cache/{fingerprint}")
def edit_gui_action_cache(
        fingerprint: str = Path(pattern=r"^[0-9a-f]{64}$"),
        body: GuiActionKnowledgeUpdateIn = ...,
        admin=Depends(require_role("LAB_ADMIN", csrf=True)),
        db: Session = Depends(get_db)):
    row = update_gui_action_knowledge(db, fingerprint, body)
    audit(db, admin.id, "software.gui_cache_edited", "gui_action_knowledge",
          fingerprint, {
              "action_count": sum(
                  item.action != "none" for item in body.interaction_sequence),
              "expected_transition": body.expected_transition,
          })
    db.commit()
    return row


@router.delete("/software/gui/cache/{fingerprint}")
def remove_gui_action_cache(
        fingerprint: str = Path(pattern=r"^[0-9a-f]{64}$"),
        admin=Depends(require_role("LAB_ADMIN", csrf=True)),
        db: Session = Depends(get_db)):
    delete_gui_action_knowledge(db, fingerprint)
    audit(db, admin.id, "software.gui_cache_entry_deleted", "gui_action_knowledge",
          fingerprint)
    db.commit()
    return {"deleted": 1}


@router.delete("/software/gui/cache")
def clear_gui_action_cache(
        admin=Depends(require_role("LAB_ADMIN", csrf=True)),
        db: Session = Depends(get_db)):
    deleted = clear_gui_action_knowledge(db)
    audit(db, admin.id, "software.gui_cache_cleared", "gui_action_knowledge", "all",
          {"deleted": deleted})
    db.commit()
    return {"deleted": deleted}


@router.post("/devices/{device_id}/software/jobs", status_code=202)
async def create_device_software_job(device_id: UUID, body: SoftwareJobCreate, request: Request,
                                     admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                     db: Session = Depends(get_db)):
    direct_winget = None
    if body.action == "INSTALL" and body.catalog_package_id is None and body.installer_file_id is None:
        if body.package_manager != "WINGET" or body.source is None or body.source.casefold() != "winget" or body.package_id is None:
            raise HTTPException(status_code=422, detail={"code": "invalid_direct_package", "message": "Direct installation is restricted to exact WinGet package IDs from the winget source"})
        if body.discovery_id is not None:
            direct_winget = discovered_package(request.app, body.discovery_id, body.package_id)
            if direct_winget is None:
                raise HTTPException(status_code=409, detail={
                    "code": "winget_discovery_expired",
                    "message": "The selected WinGet search result expired. Search again before installing.",
                })
        else:
            try:
                direct_winget = await _remote_winget_metadata(
                    request, body.package_id, "winget", body.version,
                    device_id if device_id in request.app.state.active_devices else None)
            except WingetDiscoveryError as exc:
                raise _winget_discovery_http_error(exc) from exc
    live_item = None
    if body.inventory_item_id is not None:
        for item in request.app.state.live_software_inventory.get(str(device_id), {}).get("items", []):
            if item["id"] == str(body.inventory_item_id):
                live_item = item
                break
    job = create_software_job(db, device_id, admin.id, body,
        direct_winget=direct_winget, live_inventory_item=live_item)
    audit(db, admin.id, "software.job_requested", "software_job", str(job.id), {
        "device_id": str(device_id), "action": job.action, "package_id": job.package_id,
        "package_manager": job.package_manager,
        "installer_file_id": str(body.installer_file_id) if body.installer_file_id else None,
        "inventory_item_id": str(body.inventory_item_id) if body.inventory_item_id else None,
    })
    db.commit()
    if job.package_manager == "GUI" and job.action == "INSTALL":
        await dispatch_pending_deliveries(request.app, device_id)
    await dispatch_software_job(request.app, job.id)
    refreshed = db.get(SoftwareJob, job.id)
    request.app.state.admin_events.publish({"type": "software.job", "job_id": str(job.id),
        "device_id": str(device_id), "status": refreshed.status})
    return job_out(refreshed)


@router.get("/software/jobs")
def list_software_jobs(status: str | None = Query(default=None, pattern=r"^(PENDING|DISPATCHED|RUNNING|SUCCEEDED|FAILED|CANCELLED|EXPIRED)$"),
                       device_id: UUID | None = None, offset: int = Query(default=0, ge=0, le=1_000_000),
                       limit: int = Query(default=50, ge=1, le=200),
                       _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    query = select(SoftwareJob)
    if status:
        query = query.where(SoftwareJob.status == status)
    if device_id:
        query = query.where(SoftwareJob.device_id == device_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    jobs = db.scalars(query.order_by(SoftwareJob.created_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [job_out(job) for job in jobs], "total": total, "offset": offset, "limit": limit}


@router.delete("/software/jobs")
def delete_terminal_software_jobs(request: Request, device_id: UUID | None = None,
                                  admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                  db: Session = Depends(get_db)):
    if device_id is None and admin.role != "SUPER_ADMIN":
        raise HTTPException(status_code=403, detail={"code": "super_admin_required",
            "message": "Only a Super Admin can clear job history across all devices."})
    if device_id is not None and db.get(Device, device_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found."})
    deleted_count = clear_terminal_software_jobs(db, device_id=device_id)
    audit(db, admin.id, "software.jobs_cleared", "software_job_history",
          str(device_id) if device_id else "all_devices", {"deleted_count": deleted_count,
          "scope": "device" if device_id else "all_devices", "terminal_only": True})
    db.commit()
    request.app.state.admin_events.publish({"type": "software.job", "cleared": True,
        "device_id": str(device_id) if device_id else None})
    return {"deleted_count": deleted_count}


@router.get("/devices/{device_id}/software/jobs")
def list_device_software_jobs(device_id: UUID, offset: int = Query(default=0, ge=0, le=1_000_000),
                              limit: int = Query(default=50, ge=1, le=200),
                              _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    if db.get(Device, device_id) is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    query = select(SoftwareJob).where(SoftwareJob.device_id == device_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    jobs = db.scalars(query.order_by(SoftwareJob.created_at.desc()).offset(offset).limit(limit)).all()
    return {"items": [job_out(job) for job in jobs], "total": total, "offset": offset, "limit": limit}


@router.get("/software/jobs/{job_id}")
def get_software_job(job_id: UUID, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    job = db.get(SoftwareJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Software job not found"})
    return job_out(job)


@router.post("/software/jobs/{job_id}/cancel")
async def post_cancel_software_job(job_id: UUID, request: Request,
                                   admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                   db: Session = Depends(get_db)):
    job = cancel_software_job(db, job_id)
    audit(db, admin.id, "software.job_cancelled", "software_job", str(job.id), {
        "device_id": str(job.device_id), "action": job.action,
        "package_id": job.package_id, "previous_status": "active",
    })
    db.commit()
    delivered = await send_software_job_cancel(request.app, job.device_id, job.id)
    request.app.state.admin_events.publish({
        "type": "software.job", "job_id": str(job.id),
        "device_id": str(job.device_id), "status": job.status,
    })
    return {**job_out(job), "cancel_delivered": delivered}


@router.get("/software/{software_key}/installations")
def list_software_installations(request: Request, software_key: str = Path(pattern=r"^[0-9a-f]{64}$"),
                                offset: int = Query(default=0, ge=0, le=1_000_000),
                                limit: int = Query(default=200, ge=1, le=500),
                                _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    active_ids = set(request.app.state.active_devices)
    devices = db.scalars(select(Device).where(Device.id.in_(active_ids))).all() if active_ids else []
    devices_by_id = {str(device.id): {"assigned_name": device.assigned_name,
                                     "hostname": device.hostname} for device in devices}
    items, total = query_live_software_installations(request.app.state.live_software_inventory,
        active_ids, software_key, devices_by_id, offset=offset, limit=limit)
    return {"items": items, "total": total, "offset": offset, "limit": limit}


@router.delete("/devices/{device_id}", status_code=204)
async def remove_device(device_id: UUID, request: Request,
                        admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    device = db.scalar(select(Device).where(Device.id == device_id).with_for_update())
    if device is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Device not found"})
    active = request.app.state.active_devices.get(device_id)
    delete_device(db, admin.id, device)
    clear_live_telemetry(request.app.state.live_telemetry, device_id)
    clear_live_peripherals(request.app.state.live_peripherals, device_id)
    clear_live_software_inventory(request.app.state.live_software_inventory, device_id)
    if active is not None:
        if request.app.state.active_devices.get(device_id) is active:
            request.app.state.active_devices.pop(device_id, None)
            request.app.state.active_device_send_locks.pop(device_id, None)
        try:
            await active.close(code=4404, reason="device_deleted")
        except RuntimeError:
            pass
    request.app.state.admin_events.publish({"type": "device.deleted", "device_id": str(device_id)})
    return Response(status_code=204)


@router.post("/rooms", response_model=RoomOut, status_code=201)
def add_room(body: RoomCreate, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    return create_room(db, admin.id, body.model_dump())


@router.get("/lab-cameras", deprecated=True)
def get_lab_cameras(room_id: UUID | None = None, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    return [{**camera, "state": "DEPRECATED", "error_code": "camera_monitoring_deprecated",
             "last_frame_at": None} for camera in list_cameras(db, room_id)]


@router.get("/lab-cameras/{camera_id}/frame", deprecated=True)
def get_lab_camera_frame(camera_id: UUID, _admin=Depends(require_role("VIEWER"))):
    raise HTTPException(status_code=410, detail={"code": "camera_monitoring_deprecated",
        "message": "Lab camera monitoring is deprecated; live camera frames are no longer available."})


@router.post("/rooms/{room_id}/cameras", status_code=201, deprecated=True)
def post_lab_camera(room_id: UUID, body: LabCameraCreate,
                    _admin=Depends(require_role("LAB_ADMIN", csrf=True))):
    raise HTTPException(status_code=410, detail={"code": "camera_monitoring_deprecated",
        "message": "Lab camera monitoring is deprecated; new cameras cannot be configured."})


@router.patch("/lab-cameras/{camera_id}", deprecated=True)
def patch_lab_camera(camera_id: UUID, body: LabCameraPatch,
                     _admin=Depends(require_role("LAB_ADMIN", csrf=True))):
    raise HTTPException(status_code=410, detail={"code": "camera_monitoring_deprecated",
        "message": "Lab camera monitoring is deprecated; camera configuration cannot be changed."})


@router.delete("/lab-cameras/{camera_id}", status_code=204, deprecated=True)
def remove_lab_camera(camera_id: UUID, request: Request, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    camera = db.get(LabCamera, camera_id)
    if camera is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Camera not found"})
    room_id = camera.room_id
    audit(db, admin.id, "lab_camera.delete", "lab_camera", str(camera_id),
          {"room_id": str(camera.room_id), "name": camera.name})
    request.app.state.camera_frames.pop(camera_id, None)
    delete_camera_evidence(request.app.state.settings, camera_id)
    delete_camera(db, camera)
    db.commit()
    request.app.state.admin_events.publish({"type": "camera.updated", "camera_id": str(camera_id),
        "room_id": str(room_id)})
    return Response(status_code=204)


@router.get("/lab-camera-detections", deprecated=True)
def get_lab_camera_detections(room_id: UUID | None = None, camera_id: UUID | None = None,
                              limit: int = Query(default=100, ge=1, le=500),
                              _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    return list_detections(db, room_id, camera_id, limit)


@router.get("/lab-camera-detections/{detection_id}/image", deprecated=True)
def get_lab_camera_detection_image(detection_id: UUID, request: Request,
                                   _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    detection = db.get(LabCameraDetection, detection_id)
    image = camera_evidence_file(request.app.state.settings, detection) if detection is not None else None
    if image is None:
        raise HTTPException(status_code=404, detail={"code": "camera_evidence_unavailable",
            "message": "The detected-object image is unavailable or has expired."})
    return FileResponse(image, media_type="image/jpeg", filename=f"LabGuard-camera-{detection_id}.jpg",
        headers={"Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff"})


@router.delete("/lab-camera-detections/{detection_id}", status_code=204, deprecated=True)
def remove_lab_camera_detection(detection_id: UUID, request: Request,
                                admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                                db: Session = Depends(get_db)):
    detection = db.get(LabCameraDetection, detection_id)
    if detection is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Detected item not found"})
    details = {"camera_id": str(detection.camera_id), "room_id": str(detection.room_id), "label": detection.label}
    image_paths = {detection.image_path} if detection.image_path else set()
    room_id = str(detection.room_id)
    db.delete(detection)
    audit(db, admin.id, "lab_camera_detection.delete", "lab_camera_detection", str(detection_id), details)
    db.commit()
    delete_unreferenced_camera_evidence(request.app.state.settings, db, image_paths)
    request.app.state.admin_events.publish({"type": "camera.detection.deleted", "detection_id": str(detection_id),
        "room_id": room_id})
    return Response(status_code=204)


@router.delete("/lab-camera-detections", deprecated=True)
def clear_lab_camera_detections(request: Request, room_id: UUID | None = None, camera_id: UUID | None = None,
                               admin=Depends(require_role("LAB_ADMIN", csrf=True)),
                               db: Session = Depends(get_db)):
    filters = []
    if room_id is not None:
        filters.append(LabCameraDetection.room_id == room_id)
    if camera_id is not None:
        filters.append(LabCameraDetection.camera_id == camera_id)
    image_paths = set(db.scalars(select(distinct(LabCameraDetection.image_path)).where(
        *filters, LabCameraDetection.image_path.is_not(None))).all())
    result = db.execute(delete(LabCameraDetection).where(*filters))
    deleted_count = result.rowcount or 0
    audit(db, admin.id, "lab_camera_detection.clear", "lab_camera_detections", None,
          {"room_id": str(room_id) if room_id else None, "camera_id": str(camera_id) if camera_id else None,
           "deleted_count": deleted_count})
    db.commit()
    delete_unreferenced_camera_evidence(request.app.state.settings, db, image_paths)
    request.app.state.admin_events.publish({"type": "camera.detections.cleared",
        "room_id": str(room_id) if room_id else None, "camera_id": str(camera_id) if camera_id else None})
    return {"deleted_count": deleted_count}


@router.get("/rooms", response_model=list[RoomOut])
def list_rooms(_admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    return db.scalars(select(Room).where(Room.archived_at.is_(None)).order_by(Room.name)).all()


@router.get("/rooms/{room_id}", response_model=RoomOut)
def get_room(room_id: UUID, _admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db)):
    room = db.get(Room, room_id)
    if room is None or room.archived_at is not None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Room not found"})
    return room


@router.patch("/rooms/{room_id}", response_model=RoomOut)
def patch_room(room_id: UUID, body: RoomPatch, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    room = db.get(Room, room_id)
    if room is None or room.archived_at is not None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Room not found"})
    return update_room(db, admin.id, room, body.model_dump(exclude_unset=True))


@router.delete("/rooms/{room_id}", status_code=204)
def delete_room(room_id: UUID, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    room = db.get(Room, room_id)
    if room is None or room.archived_at is not None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Room not found"})
    if db.scalar(select(DevicePosition.device_id).where(DevicePosition.room_id == room_id).limit(1)):
        room.archived_at = now_utc()
        audit(db, admin.id, "room.archive", "room", str(room.id))
    else:
        audit(db, admin.id, "room.delete", "room", str(room.id))
        db.delete(room)
    db.commit()
    return Response(status_code=204)


@router.put("/rooms/{room_id}/layout", response_model=LayoutOut)
def put_layout(room_id: UUID, body: RoomLayout, admin=Depends(require_role("LAB_ADMIN", csrf=True)), db: Session = Depends(get_db)):
    room = db.get(Room, room_id)
    if room is None or room.archived_at is not None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "Room not found"})
    room = save_layout(db, admin.id, room, body)
    positions = db.scalars(select(DevicePosition).where(DevicePosition.room_id == room.id).order_by(DevicePosition.row_index, DevicePosition.column_index)).all()
    return LayoutOut(room=room, assignments=[{"device_id": p.device_id, "row": p.row_index, "column": p.column_index} for p in positions])


@router.get("/audit-events")
def list_audit_events(_admin=Depends(require_role("VIEWER")), db: Session = Depends(get_db), limit: int = 50):
    limit = min(max(limit, 1), 200)
    records = db.scalars(select(AuditEvent).order_by(AuditEvent.occurred_at.desc()).limit(limit)).all()
    return [{"id": str(x.id), "actor_type": x.actor_type, "actor_id": str(x.actor_id) if x.actor_id else None,
             "action": x.action, "target_type": x.target_type, "target_id": x.target_id, "result": x.result,
             "occurred_at": x.occurred_at.isoformat(), "metadata": json.loads(x.metadata_json or "{}")} for x in records]
