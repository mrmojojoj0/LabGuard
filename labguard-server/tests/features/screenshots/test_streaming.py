from types import SimpleNamespace
from uuid import uuid4

from labguard_server.features.screenshots.streaming import (
    MAX_SCREEN_FRAME_BYTES,
    SCREEN_STREAM_HEADER,
    SCREEN_STREAM_HEADER_BYTES,
    ScreenStream,
    decode_screen_frame,
    end_screen_stream,
)


def _frame_packet(stream_id, frame_number, content):
    return (
        SCREEN_STREAM_HEADER
        + stream_id.bytes
        + frame_number.to_bytes(4, "big")
        + content
    )


def test_stream_frame_packet_decodes_bound_device_frame():
    stream_id = uuid4()
    content = b"\xff\xd8\xff" + b"x" * (1024 * 1024) + b"\xff\xd9"

    assert decode_screen_frame(_frame_packet(stream_id, 3, content)) == (
        stream_id,
        3,
        content,
    )


def test_stream_frame_packet_rejects_bad_or_oversized_images():
    stream_id = uuid4()

    assert decode_screen_frame(_frame_packet(stream_id, 1, b"not-jpeg")) is None
    assert decode_screen_frame(
        _frame_packet(stream_id, 1, b"\xff\xd8\xff" + b"x" * MAX_SCREEN_FRAME_BYTES + b"\xff\xd9")
    ) is None
    assert decode_screen_frame(SCREEN_STREAM_HEADER[:SCREEN_STREAM_HEADER_BYTES]) is None


def test_stream_queue_keeps_only_the_latest_valid_frame():
    stream = ScreenStream(uuid4(), uuid4(), uuid4())
    first = b"\xff\xd8\xfffirst\xff\xd9"
    latest = b"\xff\xd8\xfflatest\xff\xd9"

    assert stream.publish(1, first)
    assert stream.publish(2, latest)
    assert stream.frames.qsize() == 1
    assert stream.frames.get_nowait() == latest
    assert not stream.publish(2, first)


def test_closed_stream_rejects_new_frames_and_signals_viewer():
    stream = ScreenStream(uuid4(), uuid4(), uuid4())
    stream.close()

    assert stream.frames.get_nowait() is None
    assert not stream.publish(1, b"\xff\xd8\xffframe\xff\xd9")


def test_ending_stream_records_the_reason_for_diagnostics():
    stream = ScreenStream(uuid4(), uuid4(), uuid4())
    application = SimpleNamespace(
        state=SimpleNamespace(screen_streams={stream.device_id: stream}),
    )

    assert end_screen_stream(
        application,
        stream.device_id,
        stream.id,
        reason="device_disconnected",
    ) is stream
    assert stream.close_reason == "device_disconnected"
    assert stream.closed
    assert stream.device_id not in application.state.screen_streams
