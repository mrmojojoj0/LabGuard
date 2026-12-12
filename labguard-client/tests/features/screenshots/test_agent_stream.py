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
            "width": 1280,
            "height": 720,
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


def test_stream_capture_helper_emits_a_bounded_jpeg_frame(monkeypatch):
    import io
    import sys

    from PIL import Image, ImageGrab

    from labguard_client.features.screenshots import helper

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

    monkeypatch.setattr(ImageGrab, "grab", lambda **_kwargs: Image.new("RGB", (640, 480), "black"))
    monkeypatch.setattr(sys, "stdout", FakeStdout())

    assert helper._stream_frames() == 0
    packet = buffer.data.getvalue()
    frame_size = int.from_bytes(packet[:4], "big")
    frame = packet[4:]
    assert frame_size == len(frame)
    assert frame.startswith(b"\xff\xd8\xff")
    assert frame.endswith(b"\xff\xd9")
