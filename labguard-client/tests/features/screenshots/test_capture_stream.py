from io import BytesIO

import pytest

from labguard_client.features.screenshots.capture import (
    MAX_STREAM_IMAGE_BYTES,
    ScreenStreamCapture,
)


def _encoded_frame(content: bytes) -> BytesIO:
    return BytesIO(len(content).to_bytes(4, "big") + content)


def test_screen_stream_capture_reads_a_framed_jpeg():
    image = b"\xff\xd8\xffjpeg\xff\xd9"
    capture = ScreenStreamCapture(None, _encoded_frame(image))

    assert capture.read_frame() == image


def test_screen_stream_capture_rejects_oversized_frames():
    content = b"\xff\xd8\xff" + b"x" * MAX_STREAM_IMAGE_BYTES
    capture = ScreenStreamCapture(None, _encoded_frame(content))

    with pytest.raises(RuntimeError, match="screen_stream_frame_size_invalid"):
        capture.read_frame()


def test_remote_desktop_capture_writes_only_validated_input_to_helper():
    import json
    from uuid import uuid4

    class Writer:
        def __init__(self):
            self.content = bytearray()

        def write(self, content):
            self.content.extend(content)
            return len(content)

        def flush(self):
            pass

    writer = Writer()
    capture = ScreenStreamCapture(None, None, input_writer=writer)
    event = {
        "event_id": str(uuid4()),
        "kind": "pointer.button",
        "button": "left",
        "pressed": True,
    }

    capture.send_input_event(event)

    assert json.loads(writer.content) == event
    with pytest.raises(ValueError, match="remote_input_invalid"):
        capture.send_input_event({**event, "button": "unknown"})


def test_remote_desktop_capture_reports_when_the_helper_input_pipe_is_closed():
    from uuid import uuid4

    class ClosedWriter:
        def write(self, _content):
            raise BrokenPipeError

    capture = ScreenStreamCapture(
        None,
        None,
        input_writer=ClosedWriter(),
    )
    event = {
        "event_id": str(uuid4()),
        "kind": "pointer.move",
        "x": 0.5,
        "y": 0.5,
    }

    with pytest.raises(RuntimeError, match="remote_desktop_input_pipe_closed"):
        capture.send_input_event(event)
