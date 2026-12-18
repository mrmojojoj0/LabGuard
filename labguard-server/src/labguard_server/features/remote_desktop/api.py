from __future__ import annotations

import asyncio
import importlib
import json
import logging
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from labguard_server.core.db import get_db
from labguard_server.core.models import Device, now_utc
from labguard_server.core.security import require_role
from labguard_server.core.services import audit
from labguard_server.features.remote_desktop.sessions import (
    RemoteDesktopSession,
    _clipboard_rate_allowed,
    _message_rate_allowed,
    accept_remote_desktop_viewer_offer,
    close_remote_desktop_connections,
    mark_remote_desktop_connections_closed,
    validate_remote_input,
)
from labguard_server.features.remote_desktop.ice import create_ice_server_config
from labguard_server.features.screenshots.streaming import (
    MAX_ACTIVE_SCREEN_STREAMS,
    SCREEN_STREAM_FPS,
    ScreenStream,
)
from labguard_server.api.websocket import send_remote_desktop_command

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger("labguard_server.remote_desktop")
REMOTE_DESKTOP_TTL = timedelta(minutes=60)
REMOTE_DESKTOP_START_TIMEOUT_SECONDS = 310
REMOTE_DESKTOP_BOUNDARY = "labguard-remote-desktop-frame"
REMOTE_DESKTOP_FIRST_FRAME_TIMEOUT_SECONDS = 20
REMOTE_DESKTOP_FRAME_STALL_TIMEOUT_SECONDS = 10


class RemoteDesktopStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authorized: Literal[True]
    resolution: Literal["720p", "1080p"] = "720p"
    quality: int = Field(default=70, ge=20, le=80, strict=True)
    video_transport: Literal["webrtc", "mjpeg"] = "webrtc"


class RemoteDesktopOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["offer"]
    sdp: str = Field(min_length=1, max_length=64 * 1024)


class RemoteDesktopClipboardSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(strict=True)


class RemoteDesktopInputBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    events: list[dict] = Field(min_length=1, max_length=32)


def _require_webrtc_runtime() -> None:
    try:
        importlib.import_module("aiortc")
    except ImportError as exc:
        logger.error("Remote Desktop requires the server aiortc dependency: %s", exc)
        raise HTTPException(status_code=503, detail={
            "code": "remote_desktop_dependency_unavailable",
            "message": "Install server dependencies with `python -m pip install -e .` and restart the server.",
        }) from exc


async def stop_remote_desktop(
    application,
    device_id: UUID,
    session_id: UUID,
    reason: str,
) -> None:
    session = application.state.remote_desktop_sessions.get(device_id)
    if session is None or session.id != session_id:
        return
    application.state.remote_desktop_sessions.pop(device_id, None)
    mark_remote_desktop_connections_closed(session)
    if application.state.active_devices.get(device_id) is not None:
        sent = await send_remote_desktop_command(application, device_id, {
            "operation": "stop",
            "session_id": str(session.id),
        })
        if not sent:
            logger.warning(
                "Could not deliver stop command for Remote Desktop session %s",
                session.id,
            )
    cleanup_tasks = getattr(
        application.state,
        "remote_desktop_cleanup_tasks",
        None,
    )
    if cleanup_tasks is None:
        cleanup_tasks = set()
        application.state.remote_desktop_cleanup_tasks = cleanup_tasks
    cleanup_task = asyncio.create_task(close_remote_desktop_connections(session))
    cleanup_tasks.add(cleanup_task)

    def finish_cleanup(task: asyncio.Task) -> None:
        cleanup_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "Remote Desktop connection cleanup failed for session %s",
                session.id,
                exc_info=(type(error), error, error.__traceback__),
            )

    cleanup_task.add_done_callback(finish_cleanup)
    await asyncio.to_thread(_audit_session_end, application, session, reason)


def _audit_session_end(application, session: RemoteDesktopSession, reason: str) -> None:
    with application.state.session_factory() as db:
        audit(
            db,
            session.administrator_id,
            "device.remote_desktop.stopped",
            "device",
            str(session.device_id),
            {"session_id": str(session.id), "reason": reason},
        )
        db.commit()


async def _expire_remote_desktop(application, session: RemoteDesktopSession) -> None:
    await asyncio.sleep(REMOTE_DESKTOP_TTL.total_seconds())
    try:
        await stop_remote_desktop(
            application,
            session.device_id,
            session.id,
            "session_expired",
        )
    except Exception:
        logger.exception("Could not stop expired Remote Desktop session %s", session.id)


@router.post("/devices/{device_id}/remote-desktop", status_code=202)
async def start_remote_desktop(
    device_id: UUID,
    request: Request,
    settings: RemoteDesktopStart,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
    db: Session = Depends(get_db),
):
    sessions = request.app.state.remote_desktop_sessions
    device = db.get(Device, device_id)
    if device is None or not device.enabled or device.enrollment_state != "APPROVED":
        raise HTTPException(status_code=404, detail={
            "code": "device_not_found",
            "message": "Approved device not found.",
        })
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=409, detail={
            "code": "device_offline",
            "message": "The device must be online to start Remote Desktop.",
        })

    if settings.video_transport == "webrtc":
        _require_webrtc_runtime()
    session_id = uuid4()
    width, height = (1280, 720) if settings.resolution == "720p" else (1920, 1080)
    expires_at = now_utc() + REMOTE_DESKTOP_TTL
    ice_servers = (
        create_ice_server_config(
            request.app.state.settings,
            session_id,
            expires_at,
        )
        if settings.video_transport == "webrtc"
        else []
    )
    media = ScreenStream(
        id=session_id,
        device_id=device_id,
        administrator_id=admin.id,
    )
    session = RemoteDesktopSession(
        id=session_id,
        device_id=device_id,
        administrator_id=admin.id,
        media=media,
        expires_at=expires_at,
        video_transport=settings.video_transport,
        ice_servers=ice_servers,
    )
    async with request.app.state.remote_desktop_session_lock:
        if device_id in sessions:
            raise HTTPException(status_code=409, detail={
                "code": "remote_desktop_active",
                "message": "An interactive Remote Desktop session is already active for this device.",
            })
        if len(sessions) >= MAX_ACTIVE_SCREEN_STREAMS:
            raise HTTPException(status_code=429, detail={
                "code": "remote_desktop_capacity",
                "message": "The server is at its interactive Remote Desktop capacity.",
            })
        sessions[device_id] = session
    start_command = {
        "operation": "start",
        "session_id": str(session.id),
        "target_fps": SCREEN_STREAM_FPS,
        "width": width,
        "height": height,
        "quality": settings.quality,
    }
    if settings.video_transport == "mjpeg":
        start_command["video_transport"] = "mjpeg"
    if ice_servers:
        start_command["ice_servers"] = ice_servers
    sent = await send_remote_desktop_command(
        request.app,
        device_id,
        start_command,
    )
    if not sent:
        if sessions.get(device_id) is session:
            sessions.pop(device_id, None)
        raise HTTPException(status_code=409, detail={
            "code": "device_offline",
            "message": "The device disconnected before Remote Desktop could start.",
        })
    try:
        audit(db, admin.id, "device.remote_desktop.started", "device", str(device_id), {
            "session_id": str(session.id),
            "resolution": settings.resolution,
            "quality": settings.quality,
            "video_transport": settings.video_transport,
            "authorized": True,
            "authorization_source": "administrator_confirmation",
            "recorded": False,
        })
        db.commit()
    except Exception:
        try:
            await stop_remote_desktop(
                request.app,
                device_id,
                session.id,
                "start_audit_failed",
            )
        except Exception:
            logger.exception(
                "Could not clean up Remote Desktop after start audit failure",
            )
        raise
    try:
        await asyncio.wait_for(
            session.device_offer_ready.wait(),
            timeout=REMOTE_DESKTOP_START_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        await stop_remote_desktop(
            request.app,
            device_id,
            session.id,
            "device_offer_timeout",
        )
        raise HTTPException(status_code=504, detail={
            "code": "remote_desktop_source_timeout",
            "message": "The endpoint did not establish its video source in time. Check the endpoint agent logs and active Windows desktop session.",
        }) from exc
    if session.device_offer_error is not None:
        failure_messages = {
            "remote_desktop_start_failed": (
                502,
                "The endpoint could not prepare its interactive Remote Desktop session.",
            ),
            "remote_desktop_start_cancelled": (
                409,
                "Remote Desktop startup was canceled.",
            ),
            "no_active_session": (
                409,
                "A user must be logged in at the PC to start Remote Desktop.",
            ),
            "windows_capture_dependencies_missing": (
                503,
                "The endpoint is missing Windows components required for capture.",
            ),
            "required_windows_privilege_missing": (
                503,
                "The endpoint service lacks the Windows privileges required to start Remote Desktop.",
            ),
            "desktop_access_denied": (
                403,
                "Windows denied access to the active desktop.",
            ),
            "windows_capture_setup_failed": (
                503,
                "The endpoint could not prepare its interactive desktop capture.",
            ),
            "remote_desktop_uac_cancelled": (
                403,
                "The PC user canceled the Windows elevation prompt. "
                "Restart Remote Desktop and approve it on the PC.",
            ),
            "remote_desktop_elevation_timeout": (
                504,
                "Windows elevation approval was not completed in time.",
            ),
            "remote_desktop_interactive_user_unavailable": (
                409,
                "A user must be logged in at the PC to approve Remote Desktop elevation.",
            ),
            "remote_desktop_interactive_session_privilege_missing": (
                503,
                "The endpoint service cannot start the interactive elevation broker.",
            ),
            "remote_desktop_elevation_dependencies_missing": (
                503,
                "The endpoint is missing Windows components required for elevation.",
            ),
            "remote_desktop_elevation_broker_start_failed": (
                503,
                "The endpoint could not start the Windows elevation broker.",
            ),
            "remote_desktop_elevation_failed": (
                403,
                "Windows did not launch the elevation prompt. Confirm UAC is enabled and the endpoint can use the active desktop.",
            ),
            "remote_desktop_elevation_required": (
                403,
                "The elevated Remote Desktop helper did not receive administrator approval.",
            ),
            "remote_desktop_elevation_authentication_failed": (
                503,
                "The endpoint elevation helper could not authenticate its local connection.",
            ),
            "remote_desktop_elevation_handshake_invalid": (
                503,
                "The endpoint elevation helper returned an invalid local handshake.",
            ),
            "remote_desktop_elevation_broker_failed": (
                503,
                "The endpoint elevation broker could not establish its local connection.",
            ),
        }
        status_code, message = failure_messages.get(
            session.device_offer_error,
            (
                502,
                "The endpoint could not establish its interactive Remote Desktop source.",
            ),
        )
        if session.device_offer_error.startswith(
            "remote_desktop_elevation_failed_windows_",
        ):
            windows_error = session.device_offer_error.rsplit("_", 1)[-1]
            status_code = 403
            message = (
                "Windows did not launch the elevation prompt "
                f"(ShellExecuteEx error {windows_error})."
            )
        await stop_remote_desktop(
            request.app,
            device_id,
            session.id,
            "device_offer_failed",
        )
        raise HTTPException(status_code=status_code, detail={
            "code": session.device_offer_error,
            "message": message,
        })
    if settings.video_transport == "webrtc" and not session.media.source_ready.is_set():
        await stop_remote_desktop(
            request.app,
            device_id,
            session.id,
            "device_offer_failed",
        )
        raise HTTPException(status_code=502, detail={
            "code": "remote_desktop_source_unavailable",
            "message": "The endpoint could not establish its video source. Check the endpoint agent logs and active Windows desktop session.",
        })
    asyncio.create_task(_expire_remote_desktop(request.app, session))
    return {
        "session_id": str(session.id),
        "expires_at": session.expires_at.isoformat(),
        "resolution": settings.resolution,
        "quality": settings.quality,
        "video_transport": settings.video_transport,
        "ice_servers": session.ice_servers,
        "recorded": False,
    }


@router.get("/devices/{device_id}/remote-desktop/{session_id}/video")
async def view_remote_desktop_mjpeg(
    device_id: UUID,
    session_id: UUID,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN")),
):
    session = request.app.state.remote_desktop_sessions.get(device_id)
    if (
        session is None
        or session.id != session_id
        or session.administrator_id != admin.id
        or session.closed
    ):
        raise HTTPException(status_code=404, detail={
            "code": "remote_desktop_not_found",
            "message": "The interactive Remote Desktop session is no longer active.",
        })
    if session.video_transport != "mjpeg":
        raise HTTPException(status_code=409, detail={
            "code": "remote_desktop_video_transport_mismatch",
            "message": "This Remote Desktop session is not using MJPEG video.",
        })
    if session.mjpeg_viewer_connected:
        raise HTTPException(status_code=409, detail={
            "code": "remote_desktop_viewer_already_connected",
            "message": "An MJPEG viewer is already connected to this Remote Desktop session.",
        })
    session.mjpeg_viewer_connected = True
    try:
        first_frame = await asyncio.wait_for(
            session.media.frames.get(),
            timeout=REMOTE_DESKTOP_FIRST_FRAME_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError as exc:
        await stop_remote_desktop(
            request.app,
            device_id,
            session_id,
            "first_mjpeg_frame_timeout",
        )
        raise HTTPException(status_code=504, detail={
            "code": "remote_desktop_video_timeout",
            "message": "The device did not provide an MJPEG frame in time.",
        }) from exc
    if first_frame is None:
        raise HTTPException(status_code=410, detail={
            "code": "remote_desktop_stopped",
            "message": "The interactive Remote Desktop session has stopped.",
        })

    async def body():
        frame = first_frame
        try:
            while frame is not None:
                yield (
                    f"--{REMOTE_DESKTOP_BOUNDARY}\r\n"
                    "Content-Type: image/jpeg\r\n"
                    f"Content-Length: {len(frame)}\r\n\r\n"
                ).encode("ascii") + frame + b"\r\n"
                try:
                    frame = await asyncio.wait_for(
                        session.media.frames.get(),
                        timeout=REMOTE_DESKTOP_FRAME_STALL_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    break
        finally:
            await stop_remote_desktop(
                request.app,
                device_id,
                session_id,
                "mjpeg_viewer_disconnected",
            )

    return StreamingResponse(
        body(),
        media_type=f"multipart/x-mixed-replace; boundary={REMOTE_DESKTOP_BOUNDARY}",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )


@router.put("/devices/{device_id}/remote-desktop/{session_id}/clipboard")
async def set_remote_desktop_clipboard_sharing(
    device_id: UUID,
    session_id: UUID,
    settings: RemoteDesktopClipboardSettings,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
    db: Session = Depends(get_db),
):
    session = request.app.state.remote_desktop_sessions.get(device_id)
    if (
        session is None
        or session.id != session_id
        or session.administrator_id != admin.id
        or session.closed
    ):
        raise HTTPException(status_code=404, detail={
            "code": "remote_desktop_not_found",
            "message": "The interactive Remote Desktop session is no longer active.",
        })
    if session.clipboard_enabled == settings.enabled:
        return {"enabled": session.clipboard_enabled}
    channel = session.device_input_channel
    viewer_channel = session.viewer_input_channel
    if settings.enabled and (
        session.video_transport == "mjpeg"
        and request.app.state.active_devices.get(device_id) is None
        or session.video_transport == "webrtc"
        and (
            channel is None
            or channel.readyState != "open"
            or viewer_channel is None
            or viewer_channel.readyState != "open"
        )
    ):
        raise HTTPException(status_code=409, detail={
            "code": "remote_desktop_channels_unavailable",
            "message": "The Remote Desktop input connection is not ready to enable clipboard sharing.",
        })

    previous_value = session.clipboard_enabled
    channel_event = {
        "event_id": str(uuid4()),
        "kind": "clipboard.enabled",
        "enabled": settings.enabled,
    }
    session.clipboard_enabled = settings.enabled
    if session.video_transport == "mjpeg":
        try:
            sent = await send_remote_desktop_command(request.app, device_id, {
                "operation": "clipboard",
                "session_id": str(session.id),
                "enabled": settings.enabled,
            })
            if not sent:
                raise RuntimeError("remote_desktop_endpoint_unavailable")
        except Exception as exc:
            if settings.enabled:
                session.clipboard_enabled = previous_value
                logger.exception("Could not update Remote Desktop clipboard sharing")
                raise HTTPException(status_code=503, detail={
                    "code": "clipboard_sharing_unavailable",
                    "message": "The endpoint could not update clipboard sharing.",
                }) from exc
            logger.warning(
                "Could not notify the endpoint that clipboard sharing was disabled (%s)",
                type(exc).__name__,
            )
    elif channel is not None and channel.readyState == "open":
        try:
            channel.send(json.dumps(channel_event, separators=(",", ":")))
        except Exception as exc:
            if settings.enabled:
                session.clipboard_enabled = previous_value
                logger.exception("Could not update Remote Desktop clipboard sharing")
                raise HTTPException(status_code=503, detail={
                    "code": "clipboard_sharing_unavailable",
                    "message": "The endpoint could not update clipboard sharing.",
                }) from exc
            logger.warning(
                "Could not notify the endpoint that clipboard sharing was disabled (%s)",
                type(exc).__name__,
            )

    try:
        audit(
            db,
            admin.id,
            "device.remote_desktop.clipboard_sharing_changed",
            "device",
            str(device_id),
            {"session_id": str(session_id), "enabled": settings.enabled},
        )
        db.commit()
    except Exception:
        db.rollback()
        session.clipboard_enabled = previous_value
        try:
            if session.video_transport == "mjpeg":
                await send_remote_desktop_command(request.app, device_id, {
                    "operation": "clipboard",
                    "session_id": str(session.id),
                    "enabled": previous_value,
                })
            elif channel is not None and channel.readyState == "open":
                channel.send(json.dumps({
                    "event_id": str(uuid4()),
                    "kind": "clipboard.enabled",
                    "enabled": previous_value,
                }, separators=(",", ":")))
        except Exception:
            logger.exception(
                "Could not restore Remote Desktop clipboard state after audit failure",
            )
        raise

    session.clipboard_enabled = settings.enabled
    if not settings.enabled:
        session.clipboard_payload = None
    return {"enabled": session.clipboard_enabled}


@router.post("/devices/{device_id}/remote-desktop/{session_id}/input")
async def send_remote_desktop_input(
    device_id: UUID,
    session_id: UUID,
    batch: RemoteDesktopInputBatch,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
):
    session = request.app.state.remote_desktop_sessions.get(device_id)
    if (
        session is None
        or session.id != session_id
        or session.administrator_id != admin.id
        or session.closed
    ):
        raise HTTPException(status_code=404, detail={
            "code": "remote_desktop_not_found",
            "message": "The interactive Remote Desktop session is no longer active.",
        })
    if session.video_transport != "mjpeg":
        raise HTTPException(status_code=409, detail={
            "code": "remote_desktop_input_transport_mismatch",
            "message": "Server-relayed input is only available for MJPEG sessions.",
        })
    if request.app.state.active_devices.get(device_id) is None:
        raise HTTPException(status_code=503, detail={
            "code": "remote_desktop_input_unavailable",
            "message": "The endpoint is not connected to the server.",
        })

    events = []
    for raw_event in batch.events:
        event = validate_remote_input(raw_event)
        if event is None:
            raise HTTPException(status_code=422, detail={
                "code": "remote_input_invalid",
                "message": "The Remote Desktop input event is invalid.",
            })
        if event["kind"] == "clipboard.write" and not session.clipboard_enabled:
            raise HTTPException(status_code=409, detail={
                "code": "clipboard_sharing_disabled",
                "message": "Clipboard sharing is disabled for this session.",
            })
        events.append(event)

    if len(json.dumps(events, separators=(",", ":")).encode("utf-8")) > 48 * 1024:
        raise HTTPException(status_code=413, detail={
            "code": "remote_desktop_input_batch_too_large",
            "message": "The Remote Desktop input batch is too large.",
        })

    for event in events:
        if not _message_rate_allowed(session):
            raise HTTPException(status_code=429, detail={
                "code": "remote_desktop_input_rate_limited",
                "message": "Remote Desktop input is arriving too quickly.",
            })
        if event["kind"] == "clipboard.write" and not _clipboard_rate_allowed(session):
            raise HTTPException(status_code=429, detail={
                "code": "clipboard_rate_limited",
                "message": "Clipboard input is arriving too quickly.",
            })

    try:
        sent = await send_remote_desktop_command(request.app, device_id, {
            "operation": "input",
            "session_id": str(session.id),
            "events": events,
        })
        if not sent:
            raise RuntimeError("remote_desktop_endpoint_unavailable")
    except Exception as exc:
        logger.warning("Could not relay Remote Desktop input to device (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail={
            "code": "remote_desktop_input_unavailable",
            "message": "The endpoint input connection could not accept input.",
        }) from exc
    return {"accepted": len(events)}


@router.get("/devices/{device_id}/remote-desktop/{session_id}/state")
async def get_remote_desktop_state(
    device_id: UUID,
    session_id: UUID,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN")),
):
    session = request.app.state.remote_desktop_sessions.get(device_id)
    if (
        session is None
        or session.id != session_id
        or session.administrator_id != admin.id
        or session.closed
    ):
        raise HTTPException(status_code=404, detail={
            "code": "remote_desktop_not_found",
            "message": "The interactive Remote Desktop session is no longer active.",
        })
    clipboard_payload = session.clipboard_payload
    session.clipboard_payload = None
    input_results = list(session.input_results)
    session.input_results.clear()
    return {
        "cursor": session.cursor_state,
        "clipboard_text_base64": clipboard_payload,
        "input_results": input_results,
    }


@router.post("/devices/{device_id}/remote-desktop/{session_id}/offer")
async def negotiate_remote_desktop_viewer(
    device_id: UUID,
    session_id: UUID,
    offer: RemoteDesktopOffer,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
):
    session = request.app.state.remote_desktop_sessions.get(device_id)
    if (
        session is None
        or session.id != session_id
        or session.administrator_id != admin.id
        or session.closed
    ):
        raise HTTPException(status_code=404, detail={
            "code": "remote_desktop_not_found",
            "message": "The interactive Remote Desktop session is no longer active.",
        })
    try:
        peer_connection, answer = await accept_remote_desktop_viewer_offer(
            session,
            offer.sdp,
            offer.type,
        )
    except asyncio.TimeoutError as exc:
        await stop_remote_desktop(
            request.app,
            device_id,
            session_id,
            "source_timeout",
        )
        raise HTTPException(status_code=504, detail={
            "code": "remote_desktop_timeout",
            "message": "The device did not provide a WebRTC video track in time.",
        }) from exc
    except RuntimeError as exc:
        logger.exception("Remote Desktop viewer negotiation failed")
        raise HTTPException(status_code=409, detail={
            "code": "remote_desktop_unavailable",
            "message": "The interactive Remote Desktop session could not be established.",
        }) from exc
    except Exception as exc:
        logger.exception("Remote Desktop viewer negotiation failed")
        raise HTTPException(status_code=400, detail={
            "code": "remote_desktop_offer_invalid",
            "message": "The browser Remote Desktop offer could not be negotiated.",
        }) from exc

    @peer_connection.on("connectionstatechange")
    async def on_connection_state_change():
        if peer_connection.connectionState == "failed":
            try:
                await stop_remote_desktop(
                    request.app,
                    device_id,
                    session_id,
                    "viewer_connection_failed",
                )
            except Exception:
                logger.exception("Could not stop a failed Remote Desktop session")

    return answer


@router.post(
    "/devices/{device_id}/remote-desktop/{session_id}/stop",
    status_code=204,
)
async def stop_remote_desktop_endpoint(
    device_id: UUID,
    session_id: UUID,
    request: Request,
    admin=Depends(require_role("LAB_ADMIN", csrf=True)),
):
    session = request.app.state.remote_desktop_sessions.get(device_id)
    if session is None:
        return
    if session.id != session_id or session.administrator_id != admin.id:
        raise HTTPException(status_code=404, detail={
            "code": "remote_desktop_not_found",
            "message": "The interactive Remote Desktop session is no longer active.",
        })
    await stop_remote_desktop(
        request.app,
        device_id,
        session_id,
        "administrator_stopped",
    )
