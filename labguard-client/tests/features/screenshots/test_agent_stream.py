import asyncio
import json
from types import SimpleNamespace

import pytest

from labguard_client.agent import AgentClient


def test_agent_queues_valid_screen_stream_start_and_stop_commands():
    device_id = "3efb15c6-0205-41bc-a1ce-6c0f26a1f297"
    commands = [
        {
            "operation": "start",
            "stream_id": "d4e0cae3-7d47-42f0-a350-c84a7c56d89a",
            "target_fps": 24,
            "width": 1920,
            "height": 1080,
            "quality": 65,
            "transport": "mjpeg",
            "max_frame_bytes": 512 * 1024,
        },
        {
            "operation": "stop",
            "stream_id": "d4e0cae3-7d47-42f0-a350-c84a7c56d89a",
        },
    ]
    messages = [
        json.dumps({
            "protocol": "labguard.agent",
            "schema_version": 1,
            "device_id": device_id,
            "type": "server.screen_stream.command",
            "payload": command,
        })
        for command in commands
    ]

    class FakeWebSocket:
        async def recv(self):
            if messages:
                return messages.pop(0)
            raise asyncio.CancelledError

    async def exercise():
        agent = object.__new__(AgentClient)
        agent.identity = SimpleNamespace(device_id=device_id)
        queue = asyncio.Queue(maxsize=4)

        with pytest.raises(asyncio.CancelledError):
            await agent._read_session_acks(
                FakeWebSocket(),
                {},
                asyncio.Queue(),
                screen_stream_requests=queue,
            )

        assert [queue.get_nowait(), queue.get_nowait()] == commands

    asyncio.run(exercise())


def test_agent_queues_remote_desktop_commands_separately_from_view_only_screen():
    device_id = "3efb15c6-0205-41bc-a1ce-6c0f26a1f297"
    command = {
        "operation": "start",
        "session_id": "d4e0cae3-7d47-42f0-a350-c84a7c56d89a",
        "target_fps": 24,
        "width": 1280,
        "height": 720,
        "quality": 40,
        "video_transport": "mjpeg",
    }
    messages = [json.dumps({
        "protocol": "labguard.agent",
        "schema_version": 1,
        "device_id": device_id,
        "type": "server.remote_desktop.command",
        "payload": command,
    })]

    class FakeWebSocket:
        async def recv(self):
            if messages:
                return messages.pop(0)
            raise asyncio.CancelledError

    async def exercise():
        agent = object.__new__(AgentClient)
        agent.identity = SimpleNamespace(device_id=device_id)
        remote_queue = asyncio.Queue(maxsize=4)
        screen_queue = asyncio.Queue(maxsize=4)

        with pytest.raises(asyncio.CancelledError):
            await agent._read_session_acks(
                FakeWebSocket(),
                {},
                asyncio.Queue(),
                screen_stream_requests=screen_queue,
                remote_desktop_requests=remote_queue,
            )

        assert remote_queue.get_nowait() == command
        assert screen_queue.empty()

    asyncio.run(exercise())


def test_stream_capture_helper_emits_a_bounded_jpeg_frame(monkeypatch):
    import io
    import sys

    from PIL import Image, ImageGrab

    from labguard_client.features.remote_desktop import helper

    test_image = Image.effect_noise((640, 480), 80).convert("RGB")
    previous_frame = io.BytesIO()
    test_image.save(previous_frame, "JPEG", quality=55)

    class FakeBuffer:
        def __init__(self):
            self.data = io.BytesIO()

        def write(self, content):
            return self.data.write(content)

        def flush(self):
            raise BrokenPipeError

    buffer = FakeBuffer()

    class FakeStdout:
        def __init__(self):
            self.buffer = buffer

    monkeypatch.setattr(ImageGrab, "grab", lambda **_kwargs: test_image.copy())
    monkeypatch.setattr(sys, "stdout", FakeStdout())

    assert helper._stream_frames(1280, 720, 40) == 0
    packet = buffer.data.getvalue()
    frame_size = int.from_bytes(packet[:4], "big")
    frame = packet[4:]
    assert frame_size == len(frame)
    assert frame.startswith(b"\xff\xd8\xff")
    assert frame.endswith(b"\xff\xd9")
    assert len(frame) < len(previous_frame.getvalue())


def test_stream_capture_helper_uses_selected_resolution_and_quality(monkeypatch):
    import io
    import sys

    from PIL import Image, ImageGrab

    from labguard_client.features.remote_desktop import helper

    image = Image.new("RGB", (640, 480), "black")
    thumbnail_sizes = []
    jpeg_qualities = []
    original_thumbnail = Image.Image.thumbnail
    original_save = Image.Image.save

    def track_thumbnail(instance, size, *args, **kwargs):
        thumbnail_sizes.append(size)
        return original_thumbnail(instance, size, *args, **kwargs)

    def track_save(instance, fp, format=None, **params):
        if format == "JPEG":
            jpeg_qualities.append(params["quality"])
        return original_save(instance, fp, format=format, **params)

    class FakeBuffer:
        def write(self, content):
            return len(content)

        def flush(self):
            raise BrokenPipeError

    class FakeStdout:
        buffer = FakeBuffer()

    monkeypatch.setattr(ImageGrab, "grab", lambda **_kwargs: image.copy())
    monkeypatch.setattr(Image.Image, "thumbnail", track_thumbnail)
    monkeypatch.setattr(Image.Image, "save", track_save)
    monkeypatch.setattr(sys, "stdout", FakeStdout())

    assert helper._stream_frames(1920, 1080, 65) == 0
    assert thumbnail_sizes[0] == (1920, 1080)
    assert jpeg_qualities[0] == 65


def test_stream_capture_keeps_dimensions_stable_when_jpeg_size_exceeds_limit(monkeypatch):
    import io
    import sys

    from PIL import Image, ImageGrab

    from labguard_client.features.remote_desktop import helper

    image = Image.effect_noise((1920, 1080), 80).convert("RGB")
    saved_frames = []
    original_save = Image.Image.save

    def track_save(instance, fp, format=None, **params):
        if format == "JPEG":
            saved_frames.append((instance.size, params["quality"]))
        return original_save(instance, fp, format=format, **params)

    class FakeBuffer:
        def __init__(self):
            self.flush_count = 0

        def write(self, content):
            return len(content)

        def flush(self):
            self.flush_count += 1
            if self.flush_count == 2:
                raise BrokenPipeError

    class FakeStdout:
        def __init__(self):
            self.buffer = FakeBuffer()

    stdout = FakeStdout()
    monkeypatch.setattr(helper, "MAX_STREAM_FRAME_BYTES", 1_200_000)
    monkeypatch.setattr(ImageGrab, "grab", lambda **_kwargs: image.copy())
    monkeypatch.setattr(Image.Image, "save", track_save)
    monkeypatch.setattr(sys, "stdout", stdout)

    assert helper._stream_frames(
        1920,
        1080,
        80,
        max_frame_bytes=1_200_000,
    ) == 0
    assert saved_frames == [
        ((1920, 1080), 80),
        ((1920, 1080), 70),
        ((1920, 1080), 70),
    ]


def test_stream_capture_helper_accepts_interactive_input_mode(monkeypatch):
    import sys

    from labguard_client.features.remote_desktop import helper

    calls = []
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "helper", "--stream", "1280", "720", "40",
            "--interactive", "--max-frame-bytes", str(512 * 1024),
        ],
    )
    monkeypatch.setattr(
        helper,
        "_stream_frames",
        lambda width, height, quality, interactive=False,
        follow_input_desktop=False, max_frame_bytes=None: calls.append(
            (width, height, quality, interactive, max_frame_bytes),
        ) or 0,
    )

    assert helper.main() == 0
    assert calls == [(1280, 720, 40, True, 512 * 1024)]


def test_remote_input_apply_failure_does_not_stop_video_capture(monkeypatch):
    import io
    import sys
    import threading
    from uuid import uuid4

    from labguard_client.features.remote_desktop import input as remote_input
    from labguard_client.features.remote_desktop import helper

    events = [
        {
            "event_id": str(uuid4()),
            "kind": "pointer.move",
            "x": 0.2,
            "y": 0.3,
        },
        {
            "event_id": str(uuid4()),
            "kind": "pointer.move",
            "x": 0.7,
            "y": 0.8,
        },
    ]

    class InputBuffer:
        def __init__(self):
            self.lines = [
                (json.dumps(event) + "\n").encode()
                for event in events
            ]

        def readline(self, _limit):
            return self.lines.pop(0) if self.lines else b""

    class FakeStdin:
        buffer = InputBuffer()

    attempts = []

    def apply(event):
        attempts.append(event)
        if len(attempts) == 1:
            raise RuntimeError("desktop_changed")

    monkeypatch.setattr(remote_input, "apply_remote_input", apply)
    monkeypatch.setattr(sys, "stdin", FakeStdin())
    monkeypatch.setattr(sys, "stderr", io.StringIO())

    stop_event = threading.Event()
    helper._read_remote_input(stop_event, set(), set(), threading.Event())

    assert len(attempts) == 2
    assert stop_event.is_set()
