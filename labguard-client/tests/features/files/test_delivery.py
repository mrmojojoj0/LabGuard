import asyncio
import json
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace

import pytest

from labguard_client.features.files import delivery as file_delivery
from labguard_client.agent import AgentClient


def test_receives_hash_verified_file_without_execution(monkeypatch, tmp_path):
    body = b"installer bytes"
    payload = {
        "delivery_id": "3efb15c6-0205-41bc-a1ce-6c0f26a1f297",
        "filename": "approved-installer.exe",
        "file_size": len(body),
        "sha256": sha256(body).hexdigest(),
        "capability": "A" * 48,
        "expires_at": "2030-01-01T00:00:00+00:00",
    }
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    request_info = {}

    @contextmanager
    def fake_urlopen(request, timeout, context):
        request_info["url"] = request.full_url
        request_info["authorization"] = request.get_header("Authorization")
        yield SimpleNamespace(read=BytesIO(body).read)

    monkeypatch.setattr(file_delivery.urllib.request, "urlopen", fake_urlopen)
    result = file_delivery.receive_file_delivery("https://labguard.example", None, payload)
    target = tmp_path / "Downloads" / "LabGuard" / payload["filename"]

    assert result["status"] == "DELIVERED"
    assert target.read_bytes() == body
    assert request_info == {
        "url": "https://labguard.example/api/v1/agent/file-delivery/download",
        "authorization": f"Bearer {payload['capability']}",
    }
    payload["sha256"] = sha256(b"different bytes").hexdigest()
    with pytest.raises(FileExistsError, match="destination_conflict"):
        file_delivery.receive_file_delivery("https://labguard.example", None, payload)
    assert target.read_bytes() == body


def test_rejects_integrity_mismatch_and_cleans_partial_file(monkeypatch, tmp_path):
    payload = {
        "delivery_id": "3efb15c6-0205-41bc-a1ce-6c0f26a1f297",
        "filename": "archive.zip", "file_size": 4, "sha256": "0" * 64,
        "capability": "A" * 48, "expires_at": "2030-01-01T00:00:00+00:00",
    }
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    @contextmanager
    def fake_urlopen(*_args, **_kwargs):
        yield SimpleNamespace(read=BytesIO(b"data").read)

    monkeypatch.setattr(file_delivery.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ValueError, match="integrity_check_failed"):
        file_delivery.receive_file_delivery("https://labguard.example", None, payload)
    folder = tmp_path / "Downloads" / "LabGuard"
    assert list(folder.iterdir()) == []


def test_agent_routes_device_bound_delivery_offer_to_transfer_queue():
    async def run():
        device_id = "3efb15c6-0205-41bc-a1ce-6c0f26a1f297"
        offer = {"delivery_id": "d4e0cae3-7d47-42f0-a350-c84a7c56d89a"}
        message = json.dumps({"protocol": "labguard.agent", "schema_version": 1,
            "device_id": device_id, "type": "server.file.delivery.offer", "payload": offer})

        class FakeWebSocket:
            def __init__(self):
                self.sent = False

            async def recv(self):
                if self.sent:
                    raise asyncio.CancelledError
                self.sent = True
                return message

        agent = object.__new__(AgentClient)
        agent.identity = SimpleNamespace(device_id=device_id)
        queue = asyncio.Queue(maxsize=1)
        with pytest.raises(asyncio.CancelledError):
            await agent._read_session_acks(FakeWebSocket(), {}, asyncio.Queue(),
                                           file_deliveries=queue)
        assert await queue.get() == offer

    asyncio.run(run())


@pytest.mark.parametrize("filename", ["../bad.exe", "C:\\bad.exe", "notes.txt", "CON.exe"])
def test_rejects_unsafe_or_unsupported_filenames(monkeypatch, tmp_path, filename):
    payload = {
        "delivery_id": "3efb15c6-0205-41bc-a1ce-6c0f26a1f297", "filename": filename,
        "file_size": 4, "sha256": "0" * 64, "capability": "A" * 48,
        "expires_at": "2030-01-01T00:00:00+00:00",
    }
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    with pytest.raises(ValueError, match="invalid_filename"):
        file_delivery.receive_file_delivery("https://labguard.example", None, payload)
