from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.orm import Session

from labguard_server.core.services import audit

logger = logging.getLogger("labguard_server.screen_stream")
SCREEN_STREAM_HEADER = b"LGSC"
SCREEN_STREAM_HEADER_BYTES = 24
MAX_SCREEN_STREAM_FRAME_BYTES = 2040 * 1024
MAX_SCREEN_FRAME_BYTES = MAX_SCREEN_STREAM_FRAME_BYTES
MAX_ACTIVE_SCREEN_STREAMS = 4
SCREEN_STREAM_FPS = 24
SCREEN_STREAM_WIDTH = 1280
SCREEN_STREAM_HEIGHT = 720


@dataclass
class ScreenStream:
    id: UUID
    device_id: UUID
    administrator_id: UUID
    frames: asyncio.Queue[bytes | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=1),
    )
    viewer_connected: bool = False
    closed: bool = False
    close_reason: str | None = None
    last_frame_number: int = 0
    source_ready: asyncio.Event = field(default_factory=asyncio.Event)
    source_track: object | None = None
    peer_connections: set[object] = field(default_factory=set)

    def publish(self, frame_number: int, content: bytes) -> bool:
        if (
            self.closed
            or frame_number <= self.last_frame_number
            or not content
            or len(content) > MAX_SCREEN_FRAME_BYTES
            or not content.startswith(b"\xff\xd8\xff")
            or not content.endswith(b"\xff\xd9")
        ):
            return False
        self.last_frame_number = frame_number
        if self.frames.full():
            try:
                self.frames.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.frames.put_nowait(content)
        return True

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.source_ready.set()
        if self.frames.full():
            try:
                self.frames.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.frames.put_nowait(None)


async def close_screen_stream_connections(stream: ScreenStream) -> None:
    connections = list(stream.peer_connections)
    stream.peer_connections.clear()
    if connections:
        results = await asyncio.gather(
            *(connection.close() for connection in connections),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                logger.error(
                    "Could not close a screen stream WebRTC connection",
                    exc_info=(type(result), result, result.__traceback__),
                )


async def accept_device_offer(
    stream: ScreenStream,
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

    if "m=application " in sdp:
        raise ValueError("screen_stream_input_not_supported")
    peer_connection = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    stream.peer_connections.add(peer_connection)
    relay = MediaRelay()

    @peer_connection.on("track")
    async def on_track(track):
        if track.kind == "video" and not stream.closed:
            stream.source_track = relay.subscribe(track, buffered=False)
            stream.source_ready.set()

    @peer_connection.on("connectionstatechange")
    async def on_connection_state_change():
        if peer_connection.connectionState == "failed" and not stream.closed:
            stream.source_track = None
            stream.source_ready.clear()

    try:
        await peer_connection.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type=description_type),
        )
        video_transceivers = [
            transceiver for transceiver in peer_connection.getTransceivers()
            if transceiver.kind == "video"
        ]
        h264_codecs = [
            codec
            for codec in RTCRtpSender.getCapabilities("video").codecs
            if codec.mimeType.lower() == "video/h264"
        ]
        if not video_transceivers or not h264_codecs:
            raise ValueError("h264_video_track_required")
        for transceiver in video_transceivers:
            transceiver.setCodecPreferences(h264_codecs)
        if not stream.source_ready.is_set():
            await asyncio.wait_for(stream.source_ready.wait(), timeout=5)
        if stream.source_track is None:
            raise ValueError("screen_stream_source_track_missing")
        answer = await peer_connection.createAnswer()
        await peer_connection.setLocalDescription(answer)
        if stream.closed:
            raise RuntimeError("screen_stream_closed")
        local_description = peer_connection.localDescription
        if local_description is None:
            raise RuntimeError("screen_stream_answer_unavailable")
        return {
            "type": local_description.type,
            "sdp": local_description.sdp,
        }
    except Exception:
        stream.peer_connections.discard(peer_connection)
        stream.source_track = None
        stream.source_ready.clear()
        await peer_connection.close()
        raise


async def accept_viewer_offer(
    stream: ScreenStream,
    sdp: str,
    description_type: str,
) -> tuple[object, dict[str, str]]:
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc import RTCRtpSender

    if "m=application " in sdp:
        raise ValueError("screen_stream_input_not_supported")
    if stream.closed:
        raise RuntimeError("screen_stream_closed")
    if not stream.source_ready.is_set():
        await asyncio.wait_for(stream.source_ready.wait(), timeout=20)
    if stream.closed or stream.source_track is None:
        raise RuntimeError("screen_stream_source_unavailable")

    peer_connection = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    stream.peer_connections.add(peer_connection)
    try:
        await peer_connection.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type=description_type),
        )
        video_transceivers = [
            transceiver for transceiver in peer_connection.getTransceivers()
            if transceiver.kind == "video"
        ]
        if not video_transceivers:
            raise ValueError("screen_stream_video_track_required")
        h264_codecs = [
            codec
            for codec in RTCRtpSender.getCapabilities("video").codecs
            if codec.mimeType.lower() == "video/h264"
        ]
        if not h264_codecs:
            raise RuntimeError("h264_encoder_unavailable")
        for transceiver in video_transceivers:
            transceiver.setCodecPreferences(h264_codecs)
        peer_connection.addTrack(stream.source_track)
        answer = await peer_connection.createAnswer()
        await peer_connection.setLocalDescription(answer)
        if stream.closed:
            raise RuntimeError("screen_stream_closed")
        local_description = peer_connection.localDescription
        if local_description is None:
            raise RuntimeError("screen_stream_answer_unavailable")
        return peer_connection, {
            "type": local_description.type,
            "sdp": local_description.sdp,
        }
    except Exception:
        stream.peer_connections.discard(peer_connection)
        await peer_connection.close()
        raise


def decode_screen_frame(packet: bytes) -> tuple[UUID, int, bytes] | None:
    if len(packet) < SCREEN_STREAM_HEADER_BYTES + 4:
        return None
    if packet[:4] != SCREEN_STREAM_HEADER:
        return None
    frame_number = int.from_bytes(packet[20:24], "big")
    content = packet[SCREEN_STREAM_HEADER_BYTES:]
    if (
        frame_number < 1
        or len(content) > MAX_SCREEN_FRAME_BYTES
        or not content.startswith(b"\xff\xd8\xff")
        or not content.endswith(b"\xff\xd9")
    ):
        return None
    try:
        stream_id = UUID(bytes=packet[4:20])
    except ValueError:
        return None
    return stream_id, frame_number, content


def publish_screen_frame(application, device_id: UUID, packet: bytes) -> bool:
    decoded = decode_screen_frame(packet)
    if decoded is None:
        return False
    stream_id, frame_number, content = decoded
    stream = application.state.screen_streams.get(device_id)
    if stream is None or stream.id != stream_id:
        return False
    return stream.publish(frame_number, content)


def end_screen_stream(
    application,
    device_id: UUID,
    stream_id: UUID | None = None,
    *,
    reason: str | None = None,
) -> ScreenStream | None:
    stream = application.state.screen_streams.get(device_id)
    if stream is None or (stream_id is not None and stream.id != stream_id):
        return None
    application.state.screen_streams.pop(device_id, None)
    stream.close_reason = reason
    stream.close()
    logger.info(
        "Ended screen stream device_id=%s stream_id=%s reason=%s",
        device_id,
        stream.id,
        reason or "unspecified",
    )
    return stream


def audit_screen_stream_end(application, stream: ScreenStream, reason: str) -> None:
    with application.state.session_factory() as db:  # type: Session
        audit(
            db,
            stream.administrator_id,
            "device.screen_stream.stopped",
            "device",
            str(stream.device_id),
            {"stream_id": str(stream.id), "reason": reason},
        )
        db.commit()
