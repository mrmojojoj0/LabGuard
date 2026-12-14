from __future__ import annotations

import asyncio
from fractions import Fraction
from io import BytesIO

from aiortc import VideoStreamTrack
from av import VideoFrame
from PIL import Image

from labguard_client.features.screenshots.capture import ScreenStreamCapture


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
