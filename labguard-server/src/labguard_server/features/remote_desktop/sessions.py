from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import math
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from labguard_server.features.screenshots.streaming import (
    ScreenStream,
    close_screen_stream_connections,
)
from labguard_server.features.remote_desktop.ice import to_aiortc_ice_servers

logger = logging.getLogger("labguard_server.remote_desktop")
INPUT_LABEL = "labguard-input"
REMOTE_DESKTOP_H264_BITRATE = 3_000_000
MAX_INPUT_MESSAGE_BYTES = 48 * 1024
MAX_CLIPBOARD_BYTES = 32 * 1024
MAX_CLIPBOARD_BASE64_LENGTH = 4 * ((MAX_CLIPBOARD_BYTES + 2) // 3)
MAX_CURSOR_IMAGE_BYTES = 24 * 1024
MAX_CURSOR_IMAGE_BASE64_LENGTH = 4 * ((MAX_CURSOR_IMAGE_BYTES + 2) // 3)
MAX_INPUT_MESSAGES_PER_SECOND = 240
MAX_CURSOR_MESSAGES_PER_SECOND = 12
MAX_CLIPBOARD_MESSAGES_PER_SECOND = 5
CURSOR_STYLES = {
    "default", "text", "wait", "crosshair", "n-resize", "nesw-resize",
    "ew-resize", "nwse-resize", "move", "not-allowed", "pointer",
    "progress", "help", "ns-resize",
}
_BUTTONS = {"left", "middle", "right"}
_KEY_CODE_RE = re.compile(
    r"^(?:Key[A-Z]|Digit[0-9]|Numpad[0-9]|"
    r"Numpad(?:Add|Subtract|Multiply|Divide|Decimal|Enter|Equal)|"
    r"F(?:[1-9]|1[0-9]|2[0-4])|"
    r"Arrow(?:Up|Down|Left|Right)|"
    r"Enter|Escape|Backspace|Tab|Space|Delete|Insert|Home|End|"
    r"PageUp|PageDown|ShiftLeft|ShiftRight|ControlLeft|ControlRight|"
    r"AltLeft|AltRight|MetaLeft|MetaRight|CapsLock|NumLock|"
    r"PrintScreen|ScrollLock|Pause|ContextMenu|"
    r"BracketLeft|BracketRight|Backslash|IntlBackslash|Semicolon|Quote|Backquote|"
    r"Comma|Period|Slash|Minus|Equal)$",
)


@dataclass
class RemoteDesktopSession:
    id: UUID
    device_id: UUID
    administrator_id: UUID
    media: ScreenStream
    expires_at: datetime
    video_transport: str = "webrtc"
    ice_servers: list[dict] = field(default_factory=list)
    device_input_channel: object | None = None
    viewer_input_channel: object | None = None
    viewer_peer_connection: object | None = None
    viewer_negotiating: bool = False
    mjpeg_viewer_connected: bool = False
    closed: bool = False
    device_offer_ready: asyncio.Event = field(default_factory=asyncio.Event)
    device_offer_error: str | None = None
    recent_input_at: deque[float] = field(default_factory=deque)
    recent_cursor_at: deque[float] = field(default_factory=deque)
    recent_clipboard_at: deque[float] = field(default_factory=deque)
    clipboard_enabled: bool = False
    cursor_state: dict = field(default_factory=lambda: {"kind": "cursor", "cursor": "default"})
    input_desktop_name: str = "Default"
    input_desktop_error: str | None = None
    clipboard_payload: str | None = None
    input_results: deque[dict] = field(default_factory=deque)


def _is_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and (not isinstance(value, float) or math.isfinite(value))
    )


def validate_remote_input(payload) -> dict | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("event_id"), str):
        return None
    try:
        UUID(payload["event_id"])
    except ValueError:
        return None
    kind = payload.get("kind")
    if kind == "pointer.move" and set(payload) == {"event_id", "kind", "x", "y"}:
        if not (_is_number(payload["x"]) and _is_number(payload["y"])
                and 0 <= payload["x"] <= 1 and 0 <= payload["y"] <= 1):
            return None
    elif kind == "pointer.button" and set(payload) == {
        "event_id", "kind", "button", "pressed",
    }:
        if (not isinstance(payload["button"], str)
                or payload["button"] not in _BUTTONS
                or type(payload["pressed"]) is not bool):
            return None
    elif kind == "pointer.wheel" and set(payload) == {
        "event_id", "kind", "delta_x", "delta_y",
    }:
        if any(type(payload[key]) is not int or abs(payload[key]) > 1200
               for key in ("delta_x", "delta_y")):
            return None
    elif kind == "keyboard.key" and set(payload) == {
        "event_id", "kind", "code", "pressed",
    }:
        if (not isinstance(payload["code"], str)
                or not _KEY_CODE_RE.fullmatch(payload["code"])
                or type(payload["pressed"]) is not bool):
            return None
    elif kind in {"clipboard.write", "keyboard.text"} and set(payload) == {
        "event_id", "kind", "text_base64",
    }:
        encoded = payload["text_base64"]
        if (not isinstance(encoded, str)
                or len(encoded) > MAX_CLIPBOARD_BASE64_LENGTH):
            return None
        try:
            decoded = base64.b64decode(encoded, validate=True)
            decoded.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
        if (len(decoded) > MAX_CLIPBOARD_BYTES
                or (kind == "keyboard.text" and not decoded)):
            return None
    else:
        return None
    return payload


def _valid_ack(payload) -> bool:
    return (
        isinstance(payload, dict)
        and set(payload) in (
            {"kind", "event_id", "accepted"},
            {"kind", "event_id", "accepted", "code"},
        )
        and payload.get("kind") == "ack"
        and isinstance(payload.get("event_id"), str)
        and _is_uuid(payload["event_id"])
        and type(payload.get("accepted")) is bool
        and (
            "code" not in payload
            or isinstance(payload["code"], str) and len(payload["code"]) <= 64
        )
    )


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _clipboard_rate_allowed(session: RemoteDesktopSession) -> bool:
    now = time.monotonic()
    while session.recent_clipboard_at and now - session.recent_clipboard_at[0] >= 1:
        session.recent_clipboard_at.popleft()
    if len(session.recent_clipboard_at) >= MAX_CLIPBOARD_MESSAGES_PER_SECOND:
        return False
    session.recent_clipboard_at.append(now)
    return True


def _valid_cursor_update(payload) -> bool:
    if (
        not isinstance(payload, dict)
        or payload.get("kind") != "cursor"
        or not isinstance(payload.get("cursor"), str)
        or payload["cursor"] not in CURSOR_STYLES
    ):
        return False
    if set(payload) == {"kind", "cursor"}:
        return True
    if set(payload) != {
        "kind", "cursor", "image_base64", "hotspot_x", "hotspot_y",
    }:
        return False
    encoded_image = payload["image_base64"]
    hotspot_x = payload["hotspot_x"]
    hotspot_y = payload["hotspot_y"]
    if (
        not isinstance(encoded_image, str)
        or len(encoded_image) > MAX_CURSOR_IMAGE_BASE64_LENGTH
        or type(hotspot_x) is not int
        or type(hotspot_y) is not int
        or not 0 <= hotspot_x < 256
        or not 0 <= hotspot_y < 256
    ):
        return False
    try:
        image_bytes = base64.b64decode(encoded_image, validate=True)
    except (binascii.Error, ValueError):
        return False
    return (
        len(image_bytes) <= MAX_CURSOR_IMAGE_BYTES
        and image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    )


def _cursor_update_rate_allowed(session: RemoteDesktopSession) -> bool:
    now = time.monotonic()
    while session.recent_cursor_at and now - session.recent_cursor_at[0] >= 1:
        session.recent_cursor_at.popleft()
    if len(session.recent_cursor_at) >= MAX_CURSOR_MESSAGES_PER_SECOND:
        return False
    session.recent_cursor_at.append(now)
    return True


def _valid_clipboard_update(payload) -> bool:
    if (not isinstance(payload, dict)
            or set(payload) != {"kind", "text_base64"}
            or payload.get("kind") != "clipboard.changed"):
        return False
    encoded = payload.get("text_base64")
    if not isinstance(encoded, str) or len(encoded) > MAX_CLIPBOARD_BASE64_LENGTH:
        return False
    try:
        decoded = base64.b64decode(encoded, validate=True)
        decoded.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return False
    return len(decoded) <= MAX_CLIPBOARD_BYTES


def _valid_desktop_state_update(payload) -> bool:
    if (
        not isinstance(payload, dict)
        or set(payload) != {"kind", "name", "error"}
        or payload.get("kind") != "desktop.state"
    ):
        return False
    name = payload.get("name")
    error = payload.get("error")
    return (
        isinstance(name, str)
        and 0 < len(name) <= 64
        and (
            error is None
            or isinstance(error, str) and len(error) <= 64
        )
    )


def publish_remote_desktop_frame(application, device_id: UUID, packet: bytes) -> bool:
    from labguard_server.features.screenshots.streaming import decode_screen_frame

    decoded = decode_screen_frame(packet)
    if decoded is None:
        return False
    session_id, frame_number, content = decoded
    session = application.state.remote_desktop_sessions.get(device_id)
    if (
        session is None
        or session.id != session_id
        or session.video_transport != "mjpeg"
        or session.closed
    ):
        return False
    return session.media.publish(frame_number, content)


def _decode_message(message) -> dict | None:
    if isinstance(message, bytes):
        if len(message) > MAX_INPUT_MESSAGE_BYTES:
            return None
        try:
            message = message.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(message, str):
        return None
    try:
        if len(message.encode("utf-8")) > MAX_INPUT_MESSAGE_BYTES:
            return None
    except UnicodeEncodeError:
        return None
    try:
        payload = json.loads(message)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _message_rate_allowed(session: RemoteDesktopSession) -> bool:
    now = time.monotonic()
    while session.recent_input_at and now - session.recent_input_at[0] >= 1:
        session.recent_input_at.popleft()
    if len(session.recent_input_at) >= MAX_INPUT_MESSAGES_PER_SECOND:
        return False
    session.recent_input_at.append(now)
    return True


def _configure_h264_sender_bitrate(sender) -> None:
    from aiortc.codecs.h264 import H264Encoder

    encoder = H264Encoder()
    encoder.target_bitrate = REMOTE_DESKTOP_H264_BITRATE
    # aiortc has no public sender bitrate setter; seed its encoder before sending.
    setattr(sender, "_RTCRtpSender__encoder", encoder)


def _send_ack(session: RemoteDesktopSession, event_id: str, accepted: bool,
              code: str | None = None) -> None:
    channel = session.viewer_input_channel
    if channel is None or channel.readyState != "open":
        return
    payload = {"kind": "ack", "event_id": event_id, "accepted": accepted}
    if code is not None:
        payload["code"] = code[:64]
    channel.send(json.dumps(payload, separators=(",", ":")))


def mark_remote_desktop_connections_closed(session: RemoteDesktopSession) -> None:
    session.closed = True
    session.clipboard_enabled = False
    session.viewer_peer_connection = None
    session.viewer_negotiating = False
    session.mjpeg_viewer_connected = False
    if not session.device_offer_ready.is_set():
        session.device_offer_error = "remote_desktop_session_closed"
        session.device_offer_ready.set()
    for channel in (session.device_input_channel, session.viewer_input_channel):
        if channel is not None and channel.readyState != "closed":
            channel.close()
    session.device_input_channel = None
    session.viewer_input_channel = None
    session.media.close()


async def close_remote_desktop_connections(session: RemoteDesktopSession) -> None:
    mark_remote_desktop_connections_closed(session)
    await close_screen_stream_connections(session.media)


async def accept_remote_desktop_device_offer(
    session: RemoteDesktopSession,
    sdp: str,
    description_type: str,
) -> dict[str, str]:
    from aiortc import (
        RTCConfiguration,
        RTCPeerConnection,
        RTCSessionDescription,
        RTCRtpSender,
    )
    from aiortc.contrib.media import MediaRelay

    if "m=application " not in sdp:
        raise ValueError("remote_desktop_input_channel_required")
    peer_connection = RTCPeerConnection(
        RTCConfiguration(iceServers=to_aiortc_ice_servers(session.ice_servers)),
    )
    session.media.peer_connections.add(peer_connection)
    relay = MediaRelay()

    @peer_connection.on("track")
    async def on_track(track):
        if track.kind == "video" and not session.closed:
            session.media.source_track = relay.subscribe(track, buffered=False)
            session.media.source_ready.set()

    @peer_connection.on("datachannel")
    def on_data_channel(channel):
        if channel.label != INPUT_LABEL or session.closed:
            channel.close()
            return
        session.device_input_channel = channel

        @channel.on("message")
        def on_device_message(message):
            if session.closed:
                return
            payload = _decode_message(message)
            if _valid_ack(payload):
                session.input_results.append(payload)
                while len(session.input_results) > 256:
                    session.input_results.popleft()
            elif _valid_cursor_update(payload):
                if not _cursor_update_rate_allowed(session):
                    logger.warning("Rate-limited Remote Desktop cursor update from device")
                    return
                session.cursor_state = payload
                viewer = session.viewer_input_channel
                if viewer is not None and viewer.readyState == "open":
                    viewer.send(json.dumps(payload, separators=(",", ":")))
                return
            elif _valid_clipboard_update(payload):
                if not session.clipboard_enabled:
                    return
                if not _clipboard_rate_allowed(session):
                    logger.warning("Rate-limited Remote Desktop clipboard update from device")
                    return
                session.clipboard_payload = payload["text_base64"]
            elif _valid_desktop_state_update(payload):
                session.input_desktop_name = payload["name"]
                session.input_desktop_error = payload["error"]
            else:
                logger.warning("Rejected malformed Remote Desktop device message")
                return
            viewer = session.viewer_input_channel
            if viewer is not None and viewer.readyState == "open":
                viewer.send(json.dumps(payload, separators=(",", ":")))

    try:
        await peer_connection.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type=description_type),
        )
        video_transceivers = [
            transceiver for transceiver in peer_connection.getTransceivers()
            if transceiver.kind == "video"
        ]
        if session.video_transport == "webrtc":
            h264_codecs = [
                codec for codec in RTCRtpSender.getCapabilities("video").codecs
                if codec.mimeType.lower() == "video/h264"
            ]
            if not video_transceivers or not h264_codecs:
                raise ValueError("h264_video_track_required")
            for transceiver in video_transceivers:
                transceiver.setCodecPreferences(h264_codecs)
            if not session.media.source_ready.is_set():
                await asyncio.wait_for(session.media.source_ready.wait(), timeout=5)
            if session.media.source_track is None:
                raise ValueError("remote_desktop_source_track_missing")
        elif video_transceivers:
            raise ValueError("unexpected_remote_desktop_video_track")
        answer = await peer_connection.createAnswer()
        await peer_connection.setLocalDescription(answer)
        if session.closed:
            raise RuntimeError("remote_desktop_session_closed")
        local_description = peer_connection.localDescription
        if local_description is None:
            raise RuntimeError("remote_desktop_answer_unavailable")
        session.device_offer_ready.set()
        return {"type": local_description.type, "sdp": local_description.sdp}
    except Exception:
        session.media.peer_connections.discard(peer_connection)
        session.media.source_track = None
        session.media.source_ready.clear()
        await peer_connection.close()
        session.device_offer_error = "remote_desktop_device_offer_failed"
        session.device_offer_ready.set()
        raise


async def accept_remote_desktop_viewer_offer(
    session: RemoteDesktopSession,
    sdp: str,
    description_type: str,
) -> tuple[object, dict[str, str]]:
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc import RTCRtpSender

    if session.closed:
        raise RuntimeError("remote_desktop_session_closed")
    if "m=application " not in sdp:
        raise ValueError("remote_desktop_input_channel_required")
    if session.viewer_input_channel is not None or session.viewer_negotiating:
        raise RuntimeError("remote_desktop_viewer_already_connected")
    session.viewer_negotiating = True
    if session.video_transport == "webrtc" and not session.media.source_ready.is_set():
        try:
            await asyncio.wait_for(session.media.source_ready.wait(), timeout=20)
        except BaseException:
            session.viewer_negotiating = False
            raise
    if (session.closed
            or session.video_transport == "webrtc" and session.media.source_track is None):
        session.viewer_negotiating = False
        raise RuntimeError("remote_desktop_source_unavailable")

    try:
        peer_connection = RTCPeerConnection(
            RTCConfiguration(iceServers=to_aiortc_ice_servers(session.ice_servers)),
        )
    except Exception:
        session.viewer_negotiating = False
        raise
    session.media.peer_connections.add(peer_connection)
    session.viewer_peer_connection = peer_connection
    try:
        @peer_connection.on("datachannel")
        def on_data_channel(channel):
            if channel.label != INPUT_LABEL or session.closed:
                channel.close()
                return
            if session.viewer_input_channel is not None:
                channel.close()
                return
            session.viewer_input_channel = channel
            session.viewer_negotiating = False

            @channel.on("message")
            def on_viewer_message(message):
                if session.closed:
                    return
                payload = _decode_message(message)
                if isinstance(payload, dict) and payload.get("kind") == "clipboard.write":
                    event = validate_remote_input(payload)
                    if event is None:
                        logger.warning("Rejected invalid Remote Desktop clipboard message")
                        return
                    if not session.clipboard_enabled:
                        _send_ack(session, event["event_id"], False, "clipboard_sharing_disabled")
                        return
                    if not _clipboard_rate_allowed(session):
                        _send_ack(session, event["event_id"], False, "clipboard_rate_limited")
                        return
                    device = session.device_input_channel
                    if device is None or device.readyState != "open":
                        _send_ack(session, event["event_id"], False, "device_input_unavailable")
                        return
                    device.send(json.dumps(event, separators=(",", ":")))
                    return
                event = validate_remote_input(payload)
                if event is None:
                    logger.warning("Rejected invalid remote desktop input message")
                    return
                if not _message_rate_allowed(session):
                    _send_ack(session, event["event_id"], False, "input_rate_limited")
                    return
                device = session.device_input_channel
                if device is None or device.readyState != "open":
                    _send_ack(session, event["event_id"], False, "device_input_unavailable")
                    return
                device.send(json.dumps(event, separators=(",", ":")))

            @channel.on("close")
            async def on_viewer_channel_close():
                if session.viewer_input_channel is channel:
                    session.viewer_input_channel = None
                if session.viewer_peer_connection is peer_connection:
                    session.viewer_peer_connection = None
                    session.media.peer_connections.discard(peer_connection)
                    await peer_connection.close()

        @peer_connection.on("connectionstatechange")
        async def on_viewer_connection_state_change():
            if peer_connection.connectionState not in {"failed", "closed"}:
                return
            if session.viewer_peer_connection is peer_connection:
                session.viewer_peer_connection = None
                session.viewer_input_channel = None
            session.media.peer_connections.discard(peer_connection)
            if peer_connection.connectionState == "failed":
                await peer_connection.close()

        await peer_connection.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type=description_type),
        )
        video_transceivers = [
            transceiver for transceiver in peer_connection.getTransceivers()
            if transceiver.kind == "video"
        ]
        if session.video_transport == "webrtc":
            if not video_transceivers:
                raise ValueError("remote_desktop_video_track_required")
            h264_codecs = [
                codec for codec in RTCRtpSender.getCapabilities("video").codecs
                if codec.mimeType.lower() == "video/h264"
            ]
            if not h264_codecs:
                raise RuntimeError("h264_encoder_unavailable")
            for transceiver in video_transceivers:
                transceiver.setCodecPreferences(h264_codecs)
            sender = peer_connection.addTrack(session.media.source_track)
            _configure_h264_sender_bitrate(sender)
        elif video_transceivers:
            raise ValueError("unexpected_remote_desktop_video_track")
        answer = await peer_connection.createAnswer()
        await peer_connection.setLocalDescription(answer)
        if session.closed:
            raise RuntimeError("remote_desktop_session_closed")
        local_description = peer_connection.localDescription
        if local_description is None:
            raise RuntimeError("remote_desktop_answer_unavailable")
        return peer_connection, {
            "type": local_description.type,
            "sdp": local_description.sdp,
        }
    except BaseException:
        session.viewer_negotiating = False
        if session.viewer_peer_connection is peer_connection:
            session.viewer_peer_connection = None
            session.viewer_input_channel = None
        session.media.peer_connections.discard(peer_connection)
        await peer_connection.close()
        raise
