import asyncio
import json
from datetime import UTC, datetime, timedelta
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
from labguard_server.features.remote_desktop.sessions import (
    INPUT_LABEL,
    REMOTE_DESKTOP_H264_BITRATE,
    RemoteDesktopSession,
    accept_remote_desktop_device_offer,
    accept_remote_desktop_viewer_offer,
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


def test_remote_desktop_relays_video_and_authenticated_input_channel():
    async def negotiate():
        session_id = uuid4()
        media = ScreenStream(session_id, uuid4(), uuid4())
        session = RemoteDesktopSession(
            id=session_id,
            device_id=media.device_id,
            administrator_id=media.administrator_id,
            media=media,
            expires_at=datetime.now(UTC) + timedelta(minutes=60),
        )
        device = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        viewer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        device_input = device.createDataChannel(INPUT_LABEL, ordered=True)
        viewer_input = viewer.createDataChannel(INPUT_LABEL, ordered=True)
        input_received = asyncio.get_running_loop().create_future()
        ack_received = asyncio.get_running_loop().create_future()
        device_ready = asyncio.Event()
        viewer_ready = asyncio.Event()
        h264 = [
            codec for codec in RTCRtpSender.getCapabilities("video").codecs
            if codec.mimeType.lower() == "video/h264"
        ]
        device.addTrack(_SyntheticVideoTrack())
        for transceiver in device.getTransceivers():
            if transceiver.kind == "video":
                transceiver.setCodecPreferences(h264)

        @device_input.on("open")
        def on_device_open():
            device_ready.set()

        @device_input.on("message")
        def on_device_message(message):
            if not input_received.done():
                input_received.set_result(message)

        @viewer_input.on("open")
        def on_viewer_open():
            viewer_ready.set()

        @viewer_input.on("message")
        def on_viewer_message(message):
            if not ack_received.done():
                ack_received.set_result(message)

        try:
            offer = await device.createOffer()
            await device.setLocalDescription(offer)
            device_answer = await accept_remote_desktop_device_offer(
                session,
                device.localDescription.sdp,
                device.localDescription.type,
            )
            await device.setRemoteDescription(RTCSessionDescription(
                sdp=device_answer["sdp"],
                type=device_answer["type"],
            ))

            video = viewer.addTransceiver("video", direction="recvonly")
            video.setCodecPreferences(h264)
            offer = await viewer.createOffer()
            await viewer.setLocalDescription(offer)
            _server_viewer, viewer_answer = await accept_remote_desktop_viewer_offer(
                session,
                viewer.localDescription.sdp,
                viewer.localDescription.type,
            )
            await viewer.setRemoteDescription(RTCSessionDescription(
                sdp=viewer_answer["sdp"],
                type=viewer_answer["type"],
            ))
            viewer_sender = next(
                sender for sender in _server_viewer.getSenders()
                if sender.kind == "video"
            )
            encoder = getattr(viewer_sender, "_RTCRtpSender__encoder")
            assert encoder.target_bitrate == REMOTE_DESKTOP_H264_BITRATE

            await asyncio.wait_for(device_ready.wait(), timeout=20)
            await asyncio.wait_for(viewer_ready.wait(), timeout=20)
            assert "H264" in device_answer["sdp"]
            assert "H264" in viewer_answer["sdp"]

            event = {
                "event_id": str(uuid4()),
                "kind": "keyboard.key",
                "code": "KeyA",
                "pressed": True,
            }
            viewer_input.send(json.dumps(event))
            assert json.loads(
                await asyncio.wait_for(input_received, timeout=5),
            ) == event

            ack = {
                "kind": "ack",
                "event_id": event["event_id"],
                "accepted": True,
            }
            device_input.send(json.dumps(ack))
            assert json.loads(
                await asyncio.wait_for(ack_received, timeout=5),
            ) == ack
        finally:
            await close_screen_stream_connections(media)
            await device.close()
            await viewer.close()

    asyncio.run(negotiate())


def test_remote_desktop_mjpeg_negotiates_input_channel_without_video():
    async def negotiate():
        session_id = uuid4()
        media = ScreenStream(session_id, uuid4(), uuid4())
        session = RemoteDesktopSession(
            id=session_id,
            device_id=media.device_id,
            administrator_id=media.administrator_id,
            media=media,
            expires_at=datetime.now(UTC) + timedelta(minutes=60),
            video_transport="mjpeg",
        )
        device = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        viewer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        device_input = device.createDataChannel(INPUT_LABEL, ordered=True)
        viewer_input = viewer.createDataChannel(INPUT_LABEL, ordered=True)
        device_ready = asyncio.Event()
        viewer_ready = asyncio.Event()
        forwarded_input = asyncio.get_running_loop().create_future()
        forwarded_cursor = asyncio.get_running_loop().create_future()

        @device_input.on("open")
        def on_device_open():
            device_ready.set()

        @device_input.on("message")
        def on_device_message(message):
            if not forwarded_input.done():
                forwarded_input.set_result(message)

        @viewer_input.on("open")
        def on_viewer_open():
            viewer_ready.set()

        @viewer_input.on("message")
        def on_viewer_message(message):
            if not forwarded_cursor.done():
                forwarded_cursor.set_result(message)

        try:
            offer = await device.createOffer()
            await device.setLocalDescription(offer)
            device_answer = await accept_remote_desktop_device_offer(
                session,
                device.localDescription.sdp,
                device.localDescription.type,
            )
            await device.setRemoteDescription(RTCSessionDescription(
                sdp=device_answer["sdp"],
                type=device_answer["type"],
            ))

            offer = await viewer.createOffer()
            await viewer.setLocalDescription(offer)
            _server_viewer, viewer_answer = await accept_remote_desktop_viewer_offer(
                session,
                viewer.localDescription.sdp,
                viewer.localDescription.type,
            )
            await viewer.setRemoteDescription(RTCSessionDescription(
                sdp=viewer_answer["sdp"],
                type=viewer_answer["type"],
            ))
            await asyncio.wait_for(device_ready.wait(), timeout=20)
            await asyncio.wait_for(viewer_ready.wait(), timeout=20)
            assert "m=video" not in device_answer["sdp"]
            assert "m=video" not in viewer_answer["sdp"]
            assert not media.source_ready.is_set()

            event = {
                "event_id": str(uuid4()),
                "kind": "pointer.move",
                "x": 0.5,
                "y": 0.5,
            }
            viewer_input.send(json.dumps(event))
            assert json.loads(await asyncio.wait_for(forwarded_input, timeout=5)) == event

            cursor = {"kind": "cursor", "cursor": "text"}
            device_input.send(json.dumps(cursor))
            assert json.loads(await asyncio.wait_for(forwarded_cursor, timeout=5)) == cursor
        finally:
            await close_screen_stream_connections(media)
            await device.close()
            await viewer.close()

    asyncio.run(negotiate())


def test_view_only_screen_rejects_webrtc_data_channels():
    async def rejects_offer():
        stream = ScreenStream(uuid4(), uuid4(), uuid4())
        offer = "v=0\r\nm=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"
        try:
            await accept_device_offer(stream, offer, "offer")
        except ValueError as exc:
            assert str(exc) == "screen_stream_input_not_supported"
        else:
            raise AssertionError("Remote Screen accepted an input data channel")
        try:
            await accept_viewer_offer(stream, offer, "offer")
        except ValueError as exc:
            assert str(exc) == "screen_stream_input_not_supported"
        else:
            raise AssertionError("Remote Screen viewer accepted an input data channel")

    asyncio.run(rejects_offer())
