import asyncio
from uuid import uuid4
from av import VideoFrame

from aiortc import (
    RTCConfiguration,
    RTCPeerConnection,
    RTCSessionDescription,
    RTCRtpSender,
    VideoStreamTrack,
)

from labguard_server.features.screenshots.streaming import (
    ScreenStream,
    accept_device_offer,
    accept_viewer_offer,
    close_screen_stream_connections,
)


class _SyntheticVideoTrack(VideoStreamTrack):
    async def recv(self):
        pts, time_base = await self.next_timestamp()
        frame = VideoFrame(320, 180, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        frame.pts = pts
        frame.time_base = time_base
        return frame


def test_device_and_viewer_signaling_negotiates_h264():
    async def negotiate():
        stream = ScreenStream(uuid4(), uuid4(), uuid4())
        device = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        viewer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        first_frame = asyncio.get_running_loop().create_future()
        h264 = [
            codec for codec in RTCRtpSender.getCapabilities("video").codecs
            if codec.mimeType.lower() == "video/h264"
        ]
        try:
            assert h264
            device_sender = device.addTrack(_SyntheticVideoTrack())
            for transceiver in device.getTransceivers():
                if transceiver.sender is device_sender:
                    transceiver.setCodecPreferences(h264)
            device_offer = await device.createOffer()
            await device.setLocalDescription(device_offer)
            device_answer = await accept_device_offer(
                stream,
                device.localDescription.sdp,
                device.localDescription.type,
            )
            await device.setRemoteDescription(RTCSessionDescription(
                sdp=device_answer["sdp"],
                type=device_answer["type"],
            ))

            viewer_video = viewer.addTransceiver("video", direction="recvonly")
            viewer_video.setCodecPreferences(h264)

            @viewer.on("track")
            async def on_track(track):
                frame = await track.recv()
                if not first_frame.done():
                    first_frame.set_result(frame)

            viewer_offer = await viewer.createOffer()
            await viewer.setLocalDescription(viewer_offer)
            _server_viewer, viewer_answer = await accept_viewer_offer(
                stream,
                viewer.localDescription.sdp,
                viewer.localDescription.type,
            )
            await viewer.setRemoteDescription(RTCSessionDescription(
                sdp=viewer_answer["sdp"],
                type=viewer_answer["type"],
            ))

            assert stream.source_ready.is_set()
            assert "H264" in device_answer["sdp"]
            assert "H264" in viewer_answer["sdp"]
            frame = await asyncio.wait_for(first_frame, timeout=20)
            assert (frame.width, frame.height) == (320, 180)
        finally:
            await close_screen_stream_connections(stream)
            await device.close()
            await viewer.close()

    asyncio.run(negotiate())
