from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select

from labguard_server.core.models import AuditEvent
from labguard_server.features.remote_desktop import api as remote_api
from labguard_server.features.remote_desktop.api import RemoteDesktopStart
from labguard_server.features.screenshots.streaming import ScreenStream
from tests.conftest import login


class FakeAgentSocket:
    def __init__(self, app, *, ready_on_start=True):
        self.app = app
        self.messages = []
        self.ready_on_start = ready_on_start

    async def send_json(self, message):
        self.messages.append(message)
        if (message["type"] == "server.remote_desktop.command"
                and message["payload"]["operation"] == "start"
                and self.ready_on_start):
            session = self.app.state.remote_desktop_sessions[
                UUID(message["device_id"])
            ]
            session.media.source_ready.set()
            session.device_offer_ready.set()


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
    assert RemoteDesktopStart(authorized=True).authorized is True
    for settings in ({}, {"authorized": False}, {"authorized": True, "extra": 1}):
        try:
            RemoteDesktopStart(**settings)
        except ValidationError:
            continue
        raise AssertionError(f"Accepted invalid Remote Desktop settings: {settings}")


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
        json={"authorized": True},
    )
    assert started.status_code == 202, started.text
    session = started.json()
    assert session["recorded"] is False
    assert socket.messages[0]["type"] == "server.remote_desktop.command"
    assert socket.messages[0]["payload"]["operation"] == "start"
    assert socket.messages[0]["payload"]["session_id"] == session["session_id"]

    with client.app.state.session_factory() as db:
        audit_row = db.scalar(select(AuditEvent).where(
            AuditEvent.action == "device.remote_desktop.started",
        ))
        assert audit_row is not None
        assert audit_row.actor_type == "ADMIN"
        assert audit_row.target_id == str(device_id)
        assert audit_row.metadata_json is not None
        assert "administrator_confirmation" in audit_row.metadata_json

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
