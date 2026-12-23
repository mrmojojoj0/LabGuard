from __future__ import annotations

import asyncio
from fractions import Fraction
from io import BytesIO

from aiortc import VideoStreamTrack
from av import VideoFrame
from PIL import Image

from labguard_client.features.remote_desktop.capture import ScreenStreamCapture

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
        self._last_content: bytes | None = None
        self._consecutive_failures = 0

    async def recv(self) -> VideoFrame:
        # If the helper died and the session watchdog is restarting it,
        # repeat the last frame instead of raising: raising ends the
        # track permanently, and a restarted helper could not revive it.
        while True:
            try:
                content = await asyncio.to_thread(self.capture.read_frame)
                self._last_content = content
                self._consecutive_failures = 0
                break
            except Exception:
                self._consecutive_failures += 1
                if self._consecutive_failures > 300:
                    raise
                await asyncio.sleep(0.1)
                if self._last_content is not None:
                    content = self._last_content
                    break
        with Image.open(BytesIO(content)) as image:
            frame = VideoFrame.from_image(image.convert("RGB"))
        frame.pts = self.timestamp
        frame.time_base = Fraction(1, self.fps)
        self.timestamp += 1
        return frame
