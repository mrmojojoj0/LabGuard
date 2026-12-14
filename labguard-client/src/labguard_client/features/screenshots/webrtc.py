from __future__ import annotations

import asyncio
from fractions import Fraction
from io import BytesIO

from aiortc import VideoStreamTrack
from av import VideoFrame
from PIL import Image

from labguard_client.features.screenshots.capture import ScreenStreamCapture

REMOTE_DESKTOP_H264_BITRATE = 3_000_000


def configure_h264_sender_bitrate(sender) -> None:
    from aiortc.codecs.h264 import H264Encoder

    encoder = H264Encoder()
    encoder.target_bitrate = REMOTE_DESKTOP_H264_BITRATE
    # aiortc has no public sender bitrate setter; seed its encoder before sending.
    setattr(sender, "_RTCRtpSender__encoder", encoder)


class ScreenCaptureVideoTrack(VideoStreamTrack):
    def __init__(self, capture: ScreenStreamCapture, fps: int = 24):
        super().__init__()
        self.capture = capture
        self.fps = fps
        self.timestamp = 0

    async def recv(self) -> VideoFrame:
        content = await asyncio.to_thread(self.capture.read_frame)
        with Image.open(BytesIO(content)) as image:
            frame = VideoFrame.from_image(image.convert("RGB"))
        frame.pts = self.timestamp
        frame.time_base = Fraction(1, self.fps)
        self.timestamp += 1
        return frame
