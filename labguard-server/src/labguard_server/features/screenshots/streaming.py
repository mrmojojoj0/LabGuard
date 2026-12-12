from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.orm import Session

from labguard_server.core.services import audit

SCREEN_STREAM_HEADER = b"LGSC"
SCREEN_STREAM_HEADER_BYTES = 24
MAX_SCREEN_FRAME_BYTES = 512 * 1024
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
    last_frame_number: int = 0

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
        if self.frames.full():
            try:
                self.frames.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self.frames.put_nowait(None)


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


def end_screen_stream(application, device_id: UUID, stream_id: UUID | None = None) -> ScreenStream | None:
    stream = application.state.screen_streams.get(device_id)
    if stream is None or (stream_id is not None and stream.id != stream_id):
        return None
    application.state.screen_streams.pop(device_id, None)
    stream.close()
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
