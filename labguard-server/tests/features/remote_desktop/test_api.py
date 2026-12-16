import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select

from labguard_server.core.models import AuditEvent
from labguard_server.features.remote_desktop import api as remote_api
from labguard_server.features.remote_desktop.api import RemoteDesktopStart
from labguard_server.features.remote_desktop.sessions import (
    RemoteDesktopSession,
    _cursor_update_rate_allowed,
    _valid_clipboard_update,
    _valid_cursor_update,
    publish_remote_desktop_frame,
    validate_remote_input,
)
from labguard_server.features.screenshots.streaming import (
    SCREEN_STREAM_HEADER,
    ScreenStream,
)
from tests.conftest import login


class FakeAgentSocket:
    def __init__(self, app, *, ready_on_start=True, start_error=None):
        self.app = app
        self.messages = []
        self.ready_on_start = ready_on_start
        self.start_error = start_error

    async def send_json(self, message):
        self.messages.append(message)
        if (message["type"] != "server.remote_desktop.command"
                or message["payload"]["operation"] != "start"):
            return
        session = self.app.state.remote_desktop_sessions[
            UUID(message["device_id"])
        ]
        if self.start_error is not None:
            session.device_offer_error = self.start_error
            session.device_offer_ready.set()
        elif self.ready_on_start:
            session.media.source_ready.set()
            session.device_offer_ready.set()


class FakeDataChannel:
    def __init__(self):
        self.readyState = "open"
        self.messages = []

    def send(self, message):
        self.messages.append(message)

    def close(self):
        self.readyState = "closed"


def _approved_device(client):
    from labguard_client.core.identity import DeviceIdentity

    identity = DeviceIdentity.ephemeral()
    csrf = login(client)
    headers = {"X-CSRF-Token": csrf}
    code = client.post("/api/v1/enrollment-codes", headers=headers).json()["code"]
    response = client.post("/api/v1/enrollment/request", json={
        "enrollment_code": code,
        "device_id": identity.device_id,
        "public_key": identity.public_key_pem(),
        "hostname": "REMOTE-DESKTOP-PC",
    })
    assert response.status_code == 201, response.text
    approved = client.post(
        f"/api/v1/enrollment/requests/{identity.device_id}/approve",
        json={"assigned_name": "REMOTE-DESKTOP-PC"},
        headers=headers,
    )
    assert approved.status_code == 200, approved.text
    return identity.device_id, headers


def test_remote_desktop_start_requires_explicit_confirmation():
    settings = RemoteDesktopStart(authorized=True)
    assert settings.authorized is True
    assert settings.resolution == "720p"
    assert settings.quality == 70
    assert settings.video_transport == "webrtc"
    for settings in ({}, {"authorized": False}, {"authorized": True, "extra": 1}):
        try:
            RemoteDesktopStart(**settings)
        except ValidationError:
            continue
        raise AssertionError(f"Accepted invalid Remote Desktop settings: {settings}")


def test_remote_desktop_relay_validates_cursor_and_bounded_clipboard_messages():
    import base64
    from uuid import uuid4

    clipboard_payload = base64.b64encode("hello 🌍".encode()).decode()
    clipboard_message = {
        "kind": "clipboard.changed",
        "text_base64": clipboard_payload,
    }

    assert _valid_cursor_update({"kind": "cursor", "cursor": "text"})
    assert not _valid_cursor_update({"kind": "cursor", "cursor": ["pointer"]})
    cursor_image = base64.b64encode(b"\x89PNG\r\n\x1a\nimage").decode()
    assert _valid_cursor_update({
        "kind": "cursor",
        "cursor": "default",
        "image_base64": cursor_image,
        "hotspot_x": 2,
        "hotspot_y": 3,
    })
    assert not _valid_cursor_update({
        "kind": "cursor",
        "cursor": "default",
        "image_base64": cursor_image,
        "hotspot_x": -1,
        "hotspot_y": 3,
    })
    assert not _valid_cursor_update({
        "kind": "cursor",
        "cursor": "default",
        "image_base64": "not-base64",
        "hotspot_x": 2,
        "hotspot_y": 3,
    })
    cursor_session = RemoteDesktopSession(
        id=UUID("24eb386a-6c2f-40f3-aa66-38e6621e8282"),
        device_id=UUID("560c8190-14c4-48b6-9fb5-7246ecf99294"),
        administrator_id=UUID("975ff126-0421-424b-bfde-1e47ae3ce488"),
        media=ScreenStream(
            UUID("24eb386a-6c2f-40f3-aa66-38e6621e8282"),
            UUID("560c8190-14c4-48b6-9fb5-7246ecf99294"),
            UUID("975ff126-0421-424b-bfde-1e47ae3ce488"),
        ),
        expires_at=datetime.now(timezone.utc),
    )
    assert all(_cursor_update_rate_allowed(cursor_session) for _ in range(12))
    assert not _cursor_update_rate_allowed(cursor_session)
    assert _valid_clipboard_update(clipboard_message)
    assert not _valid_clipboard_update({
        **clipboard_message,
        "text_base64": base64.b64encode(b"x" * (32 * 1024 + 1)).decode(),
    })
    assert validate_remote_input({
        "event_id": str(uuid4()),
        "kind": "clipboard.write",
        "text_base64": clipboard_payload,
    }) is not None
    assert validate_remote_input({
        "event_id": str(uuid4()),
        "kind": "keyboard.text",
        "text_base64": clipboard_payload,
    }) is not None
    assert validate_remote_input({
        "event_id": str(uuid4()),
        "kind": "keyboard.text",
        "text_base64": base64.b64encode(b"").decode(),
    }) is None
    assert validate_remote_input({
        "event_id": str(uuid4()),
        "kind": "keyboard.text",
        "text_base64": base64.b64encode(b"x" * (32 * 1024 + 1)).decode(),
    }) is None


def test_remote_desktop_is_restricted_to_lab_admin_roles(client):
    viewer_csrf = login(client, "viewer", "viewer-password-123")
    response = client.post(
        "/api/v1/devices/00000000-0000-0000-0000-000000000001/remote-desktop",
        headers={"X-CSRF-Token": viewer_csrf},
        json={"authorized": True},
    )

    assert response.status_code == 403
    assert client.app.state.remote_desktop_sessions == {}


def test_remote_desktop_session_is_audited_and_stops_independently(client, monkeypatch):
    monkeypatch.setattr(remote_api, "_require_webrtc_runtime", lambda: None)
    device_id_text, headers = _approved_device(client)
    device_id = UUID(device_id_text)
    socket = FakeAgentSocket(client.app)
    client.app.state.active_devices[device_id] = socket
    administrator_id = UUID(client.get("/api/v1/auth/me").json()["id"])
    screen_session = ScreenStream(
        UUID("4c6e8fe9-4ad8-4ed8-b5dc-30acbfaa1d30"),
        device_id,
        administrator_id,
    )
    client.app.state.screen_streams[device_id] = screen_session

    invalid_authorization = client.post(
        f"/api/v1/devices/{device_id}/remote-desktop",
        headers=headers,
        json={"authorized": False},
    )
    assert invalid_authorization.status_code == 422

    started = client.post(
        f"/api/v1/devices/{device_id}/remote-desktop",
        headers=headers,
        json={"authorized": True, "video_transport": "mjpeg"},
    )
    assert started.status_code == 202, started.text
    session = started.json()
    assert session["recorded"] is False
    assert session["video_transport"] == "mjpeg"
    assert socket.messages[0]["type"] == "server.remote_desktop.command"
    assert socket.messages[0]["payload"]["operation"] == "start"
    assert socket.messages[0]["payload"]["session_id"] == session["session_id"]
    assert socket.messages[0]["payload"]["video_transport"] == "mjpeg"

    remote_session = client.app.state.remote_desktop_sessions[device_id]
    jpeg_frame = b"\xff\xd8\xffjpeg\xff\xd9"
    packet = (
        SCREEN_STREAM_HEADER
        + UUID(session["session_id"]).bytes
        + (1).to_bytes(4, "big")
        + jpeg_frame
    )
    assert publish_remote_desktop_frame(client.app, device_id, packet)
    assert remote_session.media.frames.get_nowait() == jpeg_frame
    assert remote_session.clipboard_enabled is False
    device_channel = FakeDataChannel()
    remote_session.device_input_channel = device_channel
    not_ready = client.put(
        f"/api/v1/devices/{device_id}/remote-desktop/{session['session_id']}/clipboard",
        headers=headers,
        json={"enabled": True},
    )
    assert not_ready.status_code == 409
    assert remote_session.clipboard_enabled is False
    remote_session.viewer_input_channel = FakeDataChannel()
    clipboard_enabled = client.put(
        f"/api/v1/devices/{device_id}/remote-desktop/{session['session_id']}/clipboard",
        headers=headers,
        json={"enabled": True},
    )
    assert clipboard_enabled.status_code == 200, clipboard_enabled.text
    assert clipboard_enabled.json() == {"enabled": True}
    assert remote_session.clipboard_enabled is True
    assert device_channel.messages[0].find('"kind":"clipboard.enabled"') >= 0

    with client.app.state.session_factory() as db:
        audit_row = db.scalar(select(AuditEvent).where(
            AuditEvent.action == "device.remote_desktop.started",
        ))
        assert audit_row is not None
        assert audit_row.actor_type == "ADMIN"
        assert audit_row.target_id == str(device_id)
        assert audit_row.metadata_json is not None
        assert "administrator_confirmation" in audit_row.metadata_json
        assert '"video_transport":"mjpeg"' in audit_row.metadata_json

    clipboard_disabled = client.put(
        f"/api/v1/devices/{device_id}/remote-desktop/{session['session_id']}/clipboard",
        headers=headers,
        json={"enabled": False},
    )
    assert clipboard_disabled.status_code == 200
    assert remote_session.clipboard_enabled is False
    assert len(device_channel.messages) == 2
    with client.app.state.session_factory() as db:
        clipboard_audit = db.scalar(select(AuditEvent).where(
            AuditEvent.action == "device.remote_desktop.clipboard_sharing_changed",
        ))
        assert clipboard_audit is not None
        assert '"enabled":true' in clipboard_audit.metadata_json

    stopped = client.post(
        f"/api/v1/devices/{device_id}/remote-desktop/{session['session_id']}/stop",
        headers=headers,
        json={},
    )
    assert stopped.status_code == 204
    assert socket.messages[-1]["payload"] == {
        "operation": "stop",
        "session_id": session["session_id"],
    }
    assert device_id not in client.app.state.remote_desktop_sessions
    assert client.app.state.screen_streams[device_id] is screen_session

    with client.app.state.session_factory() as db:
        audit_row = db.scalar(select(AuditEvent).where(
            AuditEvent.action == "device.remote_desktop.stopped",
        ))
        assert audit_row is not None


def test_remote_desktop_start_times_out_and_cleans_up_if_endpoint_never_offers_video(
    client,
    monkeypatch,
):
    monkeypatch.setattr(remote_api, "_require_webrtc_runtime", lambda: None)
    monkeypatch.setattr(remote_api, "REMOTE_DESKTOP_START_TIMEOUT_SECONDS", 0)
    device_id_text, headers = _approved_device(client)
    device_id = UUID(device_id_text)
    socket = FakeAgentSocket(client.app, ready_on_start=False)
    client.app.state.active_devices[device_id] = socket

    started = client.post(
        f"/api/v1/devices/{device_id}/remote-desktop",
        headers=headers,
        json={"authorized": True},
    )

    assert started.status_code == 504
    assert started.json()["error"]["code"] == "remote_desktop_source_timeout"
    assert device_id not in client.app.state.remote_desktop_sessions
    assert socket.messages[-1]["payload"]["operation"] == "stop"


def test_remote_desktop_stop_notifies_endpoint_before_async_connection_cleanup(
    monkeypatch,
):
    async def run():
        device_id = UUID("6d414446-f99f-4d0d-b5cf-891ab3437292")
        session_id = UUID("55121754-6bd2-4c38-814b-788bfa13e969")
        administrator_id = UUID("29537148-b493-4fe7-bc3b-0183e6ee3f1e")
        session = RemoteDesktopSession(
            id=session_id,
            device_id=device_id,
            administrator_id=administrator_id,
            media=ScreenStream(session_id, device_id, administrator_id),
            expires_at=datetime.now(timezone.utc),
            video_transport="mjpeg",
        )
        state = SimpleNamespace(
            remote_desktop_sessions={device_id: session},
            active_devices={device_id: object()},
            remote_desktop_cleanup_tasks=set(),
            session_factory=object(),
        )
        application = SimpleNamespace(state=state)
        cleanup_started = asyncio.Event()
        finish_cleanup = asyncio.Event()
        events = []

        async def send_stop(_application, _device_id, payload):
            assert payload == {"operation": "stop", "session_id": str(session_id)}
            events.append("stop_sent")
            return True

        async def close_connections(_session):
            events.append("connection_cleanup_started")
            cleanup_started.set()
            await finish_cleanup.wait()

        monkeypatch.setattr(remote_api, "send_remote_desktop_command", send_stop)
        monkeypatch.setattr(
            remote_api,
            "close_remote_desktop_connections",
            close_connections,
        )
        monkeypatch.setattr(
            remote_api,
            "_audit_session_end",
            lambda *_args: events.append("audited"),
        )

        await remote_api.stop_remote_desktop(
            application,
            device_id,
            session_id,
            "administrator_requested",
        )

        await asyncio.wait_for(cleanup_started.wait(), timeout=1)
        assert events[0] == "stop_sent"
        assert session.closed
        assert session.media.closed
        assert device_id not in state.remote_desktop_sessions
        cleanup_tasks = tuple(state.remote_desktop_cleanup_tasks)
        assert len(cleanup_tasks) == 1

        finish_cleanup.set()
        await asyncio.gather(*cleanup_tasks)

    asyncio.run(run())


def test_remote_desktop_start_returns_endpoint_uac_cancellation_immediately(client, monkeypatch):
    monkeypatch.setattr(remote_api, "_require_webrtc_runtime", lambda: None)
    device_id_text, headers = _approved_device(client)
    device_id = UUID(device_id_text)
    socket = FakeAgentSocket(
        client.app,
        start_error="remote_desktop_uac_cancelled",
    )
    client.app.state.active_devices[device_id] = socket

    started = client.post(
        f"/api/v1/devices/{device_id}/remote-desktop",
        headers=headers,
        json={"authorized": True},
    )

    assert started.status_code == 403
    assert started.json()["error"]["code"] == "remote_desktop_uac_cancelled"
    assert "canceled the Windows elevation prompt" in started.json()["error"]["message"]
    assert device_id not in client.app.state.remote_desktop_sessions
    assert socket.messages[-1]["payload"]["operation"] == "stop"


def test_remote_desktop_mjpeg_video_endpoint_streams_original_frames_and_closes_session(
    client,
    monkeypatch,
):
    monkeypatch.setattr(remote_api, "_require_webrtc_runtime", lambda: None)
    device_id_text, headers = _approved_device(client)
    device_id = UUID(device_id_text)
    socket = FakeAgentSocket(client.app)
    client.app.state.active_devices[device_id] = socket

    started = client.post(
        f"/api/v1/devices/{device_id}/remote-desktop",
        headers=headers,
        json={"authorized": True, "video_transport": "mjpeg"},
    )
    assert started.status_code == 202, started.text
    session = started.json()
    remote_session = client.app.state.remote_desktop_sessions[device_id]
    remote_session.media.frames = asyncio.Queue()
    remote_session.media.frames.put_nowait(b"\xff\xd8\xffframe\xff\xd9")
    remote_session.media.frames.put_nowait(None)

    response = client.get(
        f"/api/v1/devices/{device_id}/remote-desktop/{session['session_id']}/video",
        headers=headers,
    )

    assert response.status_code == 200
    assert "multipart/x-mixed-replace" in response.headers["content-type"]
    assert b"Content-Type: image/jpeg" in response.content
    assert b"\xff\xd8\xffframe\xff\xd9" in response.content
    assert device_id not in client.app.state.remote_desktop_sessions
