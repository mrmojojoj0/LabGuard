from __future__ import annotations

import asyncio
import logging
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from labguard_server.core.db import get_db
from labguard_server.core.models import Device
from labguard_server.core.security import require_role
from labguard_server.core.services import audit
from labguard_server.features.screenshots.streaming import (
    MAX_ACTIVE_SCREEN_STREAMS,
    SCREEN_STREAM_FPS,
    ScreenStream,
    audit_screen_stream_end,
    end_screen_stream,
)
from labguard_server.api.websocket import send_screen_stream_command

router = APIRouter(prefix="/api/v1")
BOUNDARY = "labguard-screen-frame"
FIRST_FRAME_TIMEOUT_SECONDS = 20
FRAME_STALL_TIMEOUT_SECONDS = 10
VIEWER_CONNECT_TIMEOUT_SECONDS = 15
logger = logging.getLogger("labguard_server.screen_stream")


class ScreenStreamStart(BaseModel):
    resolution: Literal["720p", "1080p"] = "720p"
    quality: int = Field(default=40, ge=20, le=80, strict=True)


async def _stop_stream(application, device_id: UUID, stream_id: UUID, reason: str) -> None:
    stream = end_screen_stream(application, device_id, stream_id)
    if stream is None:
        return
    if application.state.active_devices.get(device_id) is not None:
        sent = await send_screen_stream_command(
            application,
            device_id,
            {"operation": "stop", "stream_id": str(stream.id)},
        )
        if not sent:
            logger.warning("Could not deliver stop command for screen preview %s", stream.id)
    await asyncio.to_thread(audit_screen_stream_end, application, stream, reason)


async def _stop_if_viewer_does_not_connect(application, stream: ScreenStream) -> None:
    await asyncio.sleep(VIEWER_CONNECT_TIMEOUT_SECONDS)
    current = application.state.screen_streams.get(stream.device_id)
    if current is stream and not stream.viewer_connected:
        try:
            await _stop_stream(application, stream.device_id, stream.id, "viewer_not_connected")
        except Exception:
            logger.exception("Could not stop screen preview with no connected viewer")


@router.post("/devices/{device_id}/screen-stream", status_code=202)
async def start_screen_stream(
    device_id: UUID,
    request: Request,
    settings: ScreenStreamStart,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
    db: Session = Depends(get_db),
):
    streams = request.app.state.screen_streams
    if device_id in streams:
        raise HTTPException(
            status_code=409,
            detail={"code": "screen_stream_active", "message": "A screen preview is already active for this device."},
        )
    if len(streams) >= MAX_ACTIVE_SCREEN_STREAMS:
        raise HTTPException(
            status_code=429,
            detail={"code": "screen_stream_capacity", "message": "The server is at its live preview capacity."},
        )
    device = db.get(Device, device_id)
    if device is None or not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=404, detail={"code": "device_not_found", "message": "Approved device not found."})
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device must be online to preview its screen."})

    stream = ScreenStream(id=uuid4(), device_id=device_id, administrator_id=admin.id)
    streams[device_id] = stream
    width, height = (1280, 720) if settings.resolution == "720p" else (1920, 1080)
    sent = await send_screen_stream_command(request.app, device_id, {
        "operation": "start",
        "stream_id": str(stream.id),
        "target_fps": SCREEN_STREAM_FPS,
        "width": width,
        "height": height,
        "quality": settings.quality,
    })
    if not sent:
        end_screen_stream(request.app, device_id, stream.id)
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device disconnected before the preview could start."})

    try:
        audit(db, admin.id, "device.screen_stream.started", "device", str(device_id), {
            "stream_id": str(stream.id),
            "target_fps": SCREEN_STREAM_FPS,
            "resolution": settings.resolution,
            "width": width,
            "height": height,
            "quality": settings.quality,
            "recorded": False,
        })
        db.commit()
    except Exception:
        try:
            await _stop_stream(request.app, device_id, stream.id, "start_audit_failed")
        except Exception:
            logger.exception("Could not clean up screen preview after start audit failure")
        raise
    asyncio.create_task(_stop_if_viewer_does_not_connect(request.app, stream))
    return {
        "stream_id": str(stream.id),
        "target_fps": SCREEN_STREAM_FPS,
        "resolution": settings.resolution,
        "quality": settings.quality,
        "recorded": False,
    }


@router.get("/devices/{device_id}/screen-stream/{stream_id}")
async def view_screen_stream(
    device_id: UUID,
    stream_id: UUID,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN")),
):
    stream = request.app.state.screen_streams.get(device_id)
    if stream is None or stream.id != stream_id or stream.administrator_id != admin.id:
        raise HTTPException(status_code=404, detail={"code": "screen_stream_not_found", "message": "The screen preview is no longer active."})
    stream.viewer_connected = True
    try:
        first_frame = await asyncio.wait_for(
            stream.frames.get(),
            timeout=FIRST_FRAME_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        await _stop_stream(request.app, device_id, stream_id, "first_frame_timeout")
        raise HTTPException(status_code=504, detail={"code": "screen_stream_timeout", "message": "The device did not provide a screen frame in time."}) from exc
    if first_frame is None:
        raise HTTPException(status_code=410, detail={"code": "screen_stream_stopped", "message": "The screen preview has stopped."})

    async def body():
        frame = first_frame
        try:
            while frame is not None:
                yield (
                    f"--{BOUNDARY}\r\n"
                    "Content-Type: image/jpeg\r\n"
                    f"Content-Length: {len(frame)}\r\n\r\n"
                ).encode("ascii") + frame + b"\r\n"
                try:
                    frame = await asyncio.wait_for(
                        stream.frames.get(),
                        timeout=FRAME_STALL_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    break
        finally:
            await _stop_stream(request.app, device_id, stream_id, "viewer_disconnected")

    return StreamingResponse(
        body(),
        media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


@router.post("/devices/{device_id}/screen-stream/{stream_id}/stop", status_code=204)
async def stop_screen_stream(
    device_id: UUID,
    stream_id: UUID,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
):
    stream = request.app.state.screen_streams.get(device_id)
    if stream is None:
        return
    if stream.id != stream_id or stream.administrator_id != admin.id:
        raise HTTPException(status_code=404, detail={"code": "screen_stream_not_found", "message": "The screen preview is no longer active."})
    await _stop_stream(request.app, device_id, stream_id, "administrator_stopped")
