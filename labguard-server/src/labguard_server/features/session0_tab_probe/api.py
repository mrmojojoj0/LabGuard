import asyncio
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from labguard_server.core.db import get_db
from labguard_server.core.models import Device
from labguard_server.core.security import require_role
from labguard_server.core.services import audit
from labguard_server.api.websocket import send_session0_tab_probe
from labguard_server.features.session0_tab_probe.schemas import Session0TabProbeResult

router = APIRouter(prefix="/api/v1")
PROBE_TIMEOUT_SECONDS = 20


def _audit_probe(db: Session, admin_id: UUID, device_id: UUID, request_id: UUID,
                 action: str, outcome: dict) -> None:
    audit(db, admin_id, action, "device", str(device_id), {
        "request_id": str(request_id),
        **outcome,
    })
    db.commit()


@router.post("/devices/{device_id}/diagnostics/session0-tab-probe")
async def run_session0_tab_probe(
    device_id: UUID,
    request: Request,
    admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
    db: Session = Depends(get_db),
):
    device = db.get(Device, device_id)
    if device is None or not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=404, detail={
            "code": "device_not_found",
            "message": "Approved device not found.",
        })
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={
            "code": "device_offline",
            "message": "The device must be online to run the Session 0 Tab probe.",
        })

    request_id = uuid4()
    _audit_probe(db, admin.id, device_id, request_id,
                 "device.session0_tab_probe.requested", {})

    # Serialize requests for a device so only one one-shot input probe can be
    # outstanding at a time.
    lock = request.app.state.session0_tab_probe_locks.setdefault(
        device_id, asyncio.Lock())
    async with lock:
        future = asyncio.get_running_loop().create_future()
        request.app.state.session0_tab_probe_requests[str(request_id)] = {
            "device_id": device_id,
            "future": future,
        }
        try:
            sent = await send_session0_tab_probe(
                request.app, device_id, request_id)
            if not sent:
                _audit_probe(db, admin.id, device_id, request_id,
                             "device.session0_tab_probe.failed",
                             {"outcome": "delivery_failed"})
                raise HTTPException(status_code=409, detail={
                    "code": "probe_delivery_failed",
                    "message": "The Session 0 probe command could not be delivered.",
                })
            try:
                raw_result = await asyncio.wait_for(
                    future, timeout=PROBE_TIMEOUT_SECONDS)
            except TimeoutError as exc:
                _audit_probe(db, admin.id, device_id, request_id,
                             "device.session0_tab_probe.timed_out",
                             {"outcome": "no_client_result"})
                raise HTTPException(status_code=504, detail={
                    "code": "probe_result_timeout",
                    "message": "The client did not return a Session 0 probe result in time.",
                }) from exc

            result = Session0TabProbeResult.model_validate(raw_result)
            _audit_probe(db, admin.id, device_id, request_id,
                         "device.session0_tab_probe.completed"
                         if result.status == "SUCCEEDED"
                         else "device.session0_tab_probe.failed",
                         {
                             "status": result.status,
                             "session_id": result.session_id,
                             "send_input_count": result.send_input_count,
                             "error_code": result.error_code,
                         })
            return result.model_dump(mode="json")
        finally:
            request.app.state.session0_tab_probe_requests.pop(str(request_id), None)
