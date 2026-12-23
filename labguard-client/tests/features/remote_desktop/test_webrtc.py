import asyncio
from fractions import Fraction
from io import BytesIO

from aiortc.codecs.h264 import H264Encoder
from PIL import Image

from labguard_client.features.remote_desktop.webrtc import ScreenCaptureVideoTrack


class _Capture:
    def __init__(self, content: bytes):
        self.content = content

    def read_frame(self) -> bytes:
        return self.content


def test_screen_capture_track_produces_encodable_h264_frames():
    output = BytesIO()
    Image.new("RGB", (64, 48), "navy").save(output, format="JPEG")
    track = ScreenCaptureVideoTrack(_Capture(output.getvalue()))

    frame = asyncio.run(track.recv())
    encoded, timestamp = H264Encoder().encode(frame)

    assert frame.pts == 0
    assert frame.time_base == Fraction(1, 24)
    assert encoded
    assert timestamp == 0
