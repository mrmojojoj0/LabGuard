from __future__ import annotations

import asyncio
import importlib
import logging
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from labguard_server.core.db import get_db
from labguard_server.core.models import Device
from labguard_server.core.security import require_role
from labguard_server.core.services import audit
from labguard_server.features.screenshots.streaming import (
    MAX_ACTIVE_SCREEN_STREAMS,
    MAX_SCREEN_FRAME_BYTES,
    MAX_SCREEN_STREAM_FRAME_BYTES,
    SCREEN_STREAM_FPS,
    ScreenStream,
    accept_viewer_offer,
    audit_screen_stream_end,
    close_screen_stream_connections,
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
    transport: Literal["mjpeg", "webrtc"] = "webrtc"


class ScreenStreamOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["offer"]
    sdp: str = Field(min_length=1, max_length=64 * 1024)


def _require_webrtc_runtime() -> None:
    try:
        importlib.import_module("aiortc")
    except ImportError as exc:
        logger.error("Screen preview requires the server aiortc dependency: %s", exc)
        raise HTTPException(status_code=503, detail={
            "code": "screen_stream_dependency_unavailable",
            "message": "Install server dependencies with `python -m pip install -e .` and restart the server.",
        }) from exc


async def _stop_stream(application, device_id: UUID, stream_id: UUID, reason: str) -> None:
    stream = end_screen_stream(
        application,
        device_id,
        stream_id,
        reason=reason,
    )
    if stream is None:
        return
    await close_screen_stream_connections(stream)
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
    locks = request.app.state.screen_stream_start_locks
    lock = locks.setdefault(device_id, asyncio.Lock())
    async with lock:
        return await _start_screen_stream_locked(
            device_id, request, settings, admin, db,
        )


async def _start_screen_stream_locked(
    device_id: UUID,
    request: Request,
    settings: ScreenStreamStart,
    admin,
    db: Session,
):
    streams = request.app.state.screen_streams
    existing = streams.get(device_id)
    if existing is not None and existing.administrator_id != admin.id:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "screen_stream_active",
                "message": (
                    "A screen preview is active for this device in another "
                    "administrator session. Stop it there before retrying."
                ),
            },
        )
    if existing is not None:
        await _stop_stream(
            request.app,
            device_id,
            existing.id,
            "replaced_by_new_preview",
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

    if settings.transport == "webrtc":
        _require_webrtc_runtime()
    stream = ScreenStream(id=uuid4(), device_id=device_id, administrator_id=admin.id)
    streams[device_id] = stream
    width, height = (1280, 720) if settings.resolution == "720p" else (1920, 1080)
    max_frame_bytes = (
        MAX_SCREEN_FRAME_BYTES
        if settings.transport == "mjpeg"
        else MAX_SCREEN_STREAM_FRAME_BYTES
    )
    sent = await send_screen_stream_command(request.app, device_id, {
        "operation": "start",
        "stream_id": str(stream.id),
        "target_fps": SCREEN_STREAM_FPS,
        "width": width,
        "height": height,
        "quality": settings.quality,
        "transport": settings.transport,
        "max_frame_bytes": max_frame_bytes,
    })
    if not sent:
        end_screen_stream(
            request.app,
            device_id,
            stream.id,
            reason="device_offline_during_start",
        )
        raise HTTPException(status_code=409, detail={"code": "device_offline", "message": "The device disconnected before the preview could start."})

    try:
        audit(db, admin.id, "device.screen_stream.started", "device", str(device_id), {
            "stream_id": str(stream.id),
            "target_fps": SCREEN_STREAM_FPS,
            "resolution": settings.resolution,
            "width": width,
            "height": height,
            "quality": settings.quality,
            "transport": settings.transport,
            "max_frame_bytes": max_frame_bytes,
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
        "transport": settings.transport,
        "max_frame_bytes": max_frame_bytes,
        "recorded": False,
    }


@router.post("/devices/{device_id}/screen-stream/{stream_id}/offer")
async def negotiate_screen_stream_viewer(
    device_id: UUID,
    stream_id: UUID,
    offer: ScreenStreamOffer,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
):
    stream = request.app.state.screen_streams.get(device_id)
    if stream is None or stream.id != stream_id or stream.administrator_id != admin.id:
        raise HTTPException(status_code=404, detail={
            "code": "screen_stream_not_found",
            "message": "The screen preview is no longer active.",
        })
    try:
        peer_connection, answer = await accept_viewer_offer(
            stream, offer.sdp, offer.type,
        )
    except asyncio.TimeoutError as exc:
        await _stop_stream(request.app, device_id, stream_id, "source_timeout")
        raise HTTPException(status_code=504, detail={
            "code": "screen_stream_timeout",
            "message": "The device did not provide a WebRTC video track in time.",
        }) from exc
    except RuntimeError as exc:
        logger.exception("Screen stream viewer negotiation failed")
        raise HTTPException(status_code=409, detail={
            "code": "screen_stream_unavailable",
            "message": "The screen preview could not establish a WebRTC video track.",
        }) from exc
    except Exception as exc:
        logger.exception("Screen stream viewer negotiation failed")
        raise HTTPException(status_code=400, detail={
            "code": "screen_stream_offer_invalid",
            "message": "The browser WebRTC offer could not be negotiated.",
        }) from exc

    @peer_connection.on("connectionstatechange")
    async def on_connection_state_change():
        if peer_connection.connectionState == "connected" and not stream.closed:
            stream.viewer_connected = True
        elif peer_connection.connectionState == "failed":
            try:
                await _stop_stream(
                    request.app, device_id, stream_id, "viewer_connection_failed",
                )
            except Exception:
                logger.exception("Could not stop a failed screen stream viewer")

    return answer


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
        logger.warning(
            "Screen stream closed before its first frame device_id=%s "
            "stream_id=%s reason=%s",
            device_id,
            stream_id,
            stream.close_reason or "unspecified",
        )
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
