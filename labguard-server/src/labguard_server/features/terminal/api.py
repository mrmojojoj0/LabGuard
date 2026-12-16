from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from labguard_server.core.db import get_db
from labguard_server.core.models import Device
from labguard_server.core.security import require_role
from labguard_server.core.services import audit
from labguard_server.features.terminal.sessions import (
    ACTIVE_STATUSES,
    MAX_SESSIONS_PER_ADMIN,
    MAX_SESSIONS_PER_DEVICE,
    TERMINAL_SESSION_TIMEOUT,
    TerminalSession,
    active_sessions,
    get_owned_session,
)
from labguard_server.api.websocket import send_terminal_command

router = APIRouter(prefix="/terminal", tags=["terminal"])


class TerminalSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: UUID
    shell: Literal["POWERSHELL", "CMD"]
    execution_mode: Literal["CURRENT", "ELEVATED"]
    reason: str | None = Field(default=None, max_length=500)
    cols: int = Field(default=100, ge=20, le=240)
    rows: int = Field(default=30, ge=5, le=100)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class TerminalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    data: str = Field(min_length=1, max_length=8192)

    @field_validator("data")
    @classmethod
    def validate_input_size(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 8192:
            raise ValueError("Terminal input exceeds 8192 UTF-8 bytes")
        return value


class TerminalResize(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cols: int = Field(ge=20, le=240)
    rows: int = Field(ge=5, le=100)


def _session_or_404(request: Request, session_id: UUID, administrator_id: UUID) -> TerminalSession:
    session = get_owned_session(request.app, session_id, administrator_id)
    if session is None:
        raise HTTPException(status_code=404, detail={
            "code": "terminal_session_not_found", "message": "Terminal session not found",
        })
    return session


@router.get("/sessions")
def list_terminal_sessions(request: Request,
                           admin=Depends(require_role("SUPER_ADMIN"))):
    sessions = [session.summary() for session in active_sessions(request.app).values()
                if session.administrator_id == admin.id and session.status in ACTIVE_STATUSES]
    sessions.sort(key=lambda item: item["created_at"])
    return {"sessions": sessions}


@router.post("/sessions")
async def create_terminal_session(body: TerminalSessionCreate, request: Request,
                                  admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                  db: Session = Depends(get_db)):
    device = db.get(Device, body.device_id)
    if device is None:
        raise HTTPException(status_code=404, detail={
            "code": "device_not_found", "message": "Device not found",
        })
    if not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=409, detail={
            "code": "device_not_authorized", "message": "The device must be enabled and approved",
        })
    if request.app.state.active_devices.get(body.device_id) is None:
        raise HTTPException(status_code=409, detail={
            "code": "device_offline", "message": "The device must be online to open a terminal",
        })

    label = device.assigned_name or device.hostname
    async with request.app.state.terminal_session_lock:
        all_sessions = active_sessions(request.app)
        if sum(session.device_id == body.device_id and session.status in ACTIVE_STATUSES
               for session in all_sessions.values()) >= MAX_SESSIONS_PER_DEVICE:
            raise HTTPException(status_code=409, detail={
                "code": "terminal_device_session_limit", "message": "This device already has the maximum number of active terminal sessions",
            })
        if sum(session.administrator_id == admin.id and session.status in ACTIVE_STATUSES
               for session in all_sessions.values()) >= MAX_SESSIONS_PER_ADMIN:
            raise HTTPException(status_code=409, detail={
                "code": "terminal_admin_session_limit", "message": "You already have the maximum number of active terminal sessions",
            })

        session = TerminalSession(
            id=uuid4(), device_id=body.device_id, device_label=label,
            administrator_id=admin.id, shell=body.shell,
            execution_mode=body.execution_mode, reason=body.reason,
            expires_at=datetime.now(UTC) + TERMINAL_SESSION_TIMEOUT,
        )
        all_sessions[session.id] = session

    try:
        audit(db, admin.id, "terminal.session.opened", "terminal_session", str(session.id), {
            "device_id": str(body.device_id),
            "shell": body.shell,
            "execution_mode": body.execution_mode,
            "execution_context": (
                "active_console_user"
                if body.execution_mode == "CURRENT"
                else "active_console_user_uac_elevation"
            ),
            "reason": body.reason,
            "session_lifetime": "60_minutes",
        })
        db.commit()
    except Exception:
        all_sessions.pop(session.id, None)
        db.rollback()
        raise

    audit(db, admin.id, "terminal.session.dispatched", "terminal_session", str(session.id), {
        "device_id": str(body.device_id),
    })
    db.commit()
    sent = await send_terminal_command(request.app, body.device_id, {
        "operation": "start", "session_id": str(session.id), "shell": body.shell,
        "execution_mode": body.execution_mode,
        "cols": body.cols, "rows": body.rows,
        "expires_at": session.expires_at.isoformat(),
    })
    if not sent:
        all_sessions.pop(session.id, None)
        audit(db, admin.id, "terminal.session.dispatch_failed", "terminal_session", str(session.id), {
            "device_id": str(body.device_id),
        })
        db.commit()
        raise HTTPException(status_code=409, detail={
            "code": "device_disconnected", "message": "The device disconnected before the terminal could start",
        })
    return session.summary()


@router.get("/sessions/{session_id}")
async def get_terminal_session(session_id: UUID, request: Request,
                               after: int = Query(default=0, ge=0),
                               wait_seconds: float = Query(default=0, ge=0, le=2),
                               admin=Depends(require_role("SUPER_ADMIN"))):
    session = _session_or_404(request, session_id, admin.id)
    return await session.read_output(after, wait_seconds)


@router.get("/sessions/{session_id}/stream")
async def stream_terminal_session(
    session_id: UUID,
    request: Request,
    after: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    admin=Depends(require_role("SUPER_ADMIN")),
):
    session = _session_or_404(request, session_id, admin.id)
    cursor = after
    if last_event_id is not None:
        try:
            cursor = max(cursor, int(last_event_id))
        except ValueError:
            pass

    async def stream():
        current_cursor = cursor
        snapshot = await session.read_output(current_cursor)
        current_cursor = snapshot["cursor"]
        current_status = snapshot["status"]
        yield f"id: {current_cursor}\ndata: {json.dumps(snapshot, separators=(',', ':'))}\n\n"
        while current_status not in {"CLOSED", "FAILED", "EXPIRED", "DISCONNECTED"}:
            changed = await session.wait_for_change(current_cursor, current_status)
            if not changed:
                yield ": keep-alive\n\n"
                continue
            snapshot = await session.read_output(current_cursor)
            current_cursor = snapshot["cursor"]
            current_status = snapshot["status"]
            yield f"id: {current_cursor}\ndata: {json.dumps(snapshot, separators=(',', ':'))}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
    })


@router.post("/sessions/{session_id}/input", status_code=202)
async def send_terminal_input(session_id: UUID, body: TerminalInput, request: Request,
                              admin=Depends(require_role("SUPER_ADMIN", csrf=True))):
    session = _session_or_404(request, session_id, admin.id)
    if session.status != "RUNNING":
        raise HTTPException(status_code=409, detail={
            "code": "terminal_not_running", "message": "The terminal is not accepting input",
        })
    if not session.accept_input(body.data):
        raise HTTPException(status_code=429, detail={
            "code": "terminal_input_rate_limited", "message": "Terminal input rate limit exceeded",
        })
    sent = await send_terminal_command(request.app, session.device_id, {
        "operation": "input", "session_id": str(session.id), "data": body.data,
    })
    if not sent:
        raise HTTPException(status_code=409, detail={
            "code": "device_disconnected", "message": "The device disconnected",
        })
    return {"accepted": True}


@router.post("/sessions/{session_id}/resize", status_code=202)
async def resize_terminal(session_id: UUID, body: TerminalResize, request: Request,
                          admin=Depends(require_role("SUPER_ADMIN", csrf=True))):
    session = _session_or_404(request, session_id, admin.id)
    if session.status != "RUNNING":
        raise HTTPException(status_code=409, detail={
            "code": "terminal_not_running", "message": "The terminal is not running",
        })
    sent = await send_terminal_command(request.app, session.device_id, {
        "operation": "resize", "session_id": str(session.id),
        "cols": body.cols, "rows": body.rows,
    })
    if not sent:
        raise HTTPException(status_code=409, detail={
            "code": "device_disconnected", "message": "The device disconnected",
        })
    return {"accepted": True}


@router.post("/sessions/{session_id}/close", status_code=202)
async def close_terminal_session(session_id: UUID, request: Request,
                                 admin=Depends(require_role("SUPER_ADMIN", csrf=True)),
                                 db: Session = Depends(get_db)):
    session = _session_or_404(request, session_id, admin.id)
    if session.status not in ACTIVE_STATUSES:
        return session.summary()
    await session.set_status("CLOSING")
    sent = await send_terminal_command(request.app, session.device_id, {
        "operation": "close", "session_id": str(session.id),
    })
    audit(db, admin.id, "terminal.session.closed", "terminal_session", str(session.id), {
        "device_id": str(session.device_id),
        "shell": session.shell,
        "dispatch_accepted": sent,
    })
    db.commit()
    if not sent:
        await session.set_status("DISCONNECTED", error_code="agent_disconnected")
    return session.summary()
