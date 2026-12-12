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
