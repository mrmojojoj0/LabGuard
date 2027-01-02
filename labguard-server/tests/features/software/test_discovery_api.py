import asyncio
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from uuid import uuid4

from labguard_server.core.models import AuditEvent, SoftwareCatalogPackage
from labguard_server.api.websocket import request_software_discovery
from labguard_server.features.software.discovery import WingetDiscoveryError, WingetPackage
from labguard_server.features.software.remote_discovery import store_search_results


def login(client, username="admin", password="correct-horse-battery-staple"):
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def test_remote_discovery_uses_requested_device_or_random_online_device(monkeypatch):
    first, second = uuid4(), uuid4()
    application = SimpleNamespace(state=SimpleNamespace(
        active_devices={first: object(), second: object()},
        active_device_send_locks={}, software_discovery_requests={},
    ))
    monkeypatch.setattr("labguard_server.api.websocket.random.sample", lambda devices, _count: list(devices))
    requests = []

    async def send(_websocket, device_id, _event_type, payload):
        requests.append(device_id)
        pending = application.state.software_discovery_requests[payload["request_id"]]
        pending["future"].set_result({
            "version": "v1", "output": "results",
            "error_code": "winget_unavailable" if device_id == first else None,
        })

    monkeypatch.setattr("labguard_server.api.websocket._send", send)

    async def exercise():
        selected, result = await request_software_discovery(
            application, "SEARCH", {"query": "Firefox"})
        assert selected == second
        assert result["output"] == "results"
        with pytest.raises(WingetDiscoveryError) as error:
            await request_software_discovery(
                application, "SEARCH", {"query": "Firefox"}, device_id=first)
        assert error.value.code == "winget_unavailable"

    asyncio.run(exercise())
    assert requests == [first, second, first]


def test_remote_discovery_includes_bounded_command_diagnostic(monkeypatch):
    device_id = uuid4()
    application = SimpleNamespace(state=SimpleNamespace(
        active_devices={device_id: object()},
        active_device_send_locks={}, software_discovery_requests={},
    ))

    outputs = iter([
        "  Source access failed\ncheck credentials  ",
        "",
        "x" * 600,
    ])

    async def send(_websocket, _device_id, _event_type, payload):
        pending = application.state.software_discovery_requests[payload["request_id"]]
        pending["future"].set_result({
            "version": "v1", "output": next(outputs),
            "error_code": "winget_command_failed",
        })

    monkeypatch.setattr("labguard_server.api.websocket._send", send)

    async def exercise():
        expected = [
            "WinGet reported a discovery command failure. "
            "Details: Source access failed check credentials",
            "WinGet reported a discovery command failure. "
            "Details: No diagnostic output was received from the client; update and restart the client agent.",
            "WinGet reported a discovery command failure. Details: " + ("x" * 512),
        ]
        for message in expected:
            with pytest.raises(WingetDiscoveryError) as error:
                await request_software_discovery(
                    application, "SEARCH", {"query": "Firefox"}, device_id=device_id)
            assert error.value.message == message

    asyncio.run(exercise())


def test_discovery_search_is_lab_admin_only_and_returns_fixed_source_results(client, monkeypatch):
    calls = []
    search_device_id = uuid4()
    output = "\n".join([
        f"{'Name':<32}{'Id':<30}{'Version':<11}Source",
        "-" * 83,
        f"{'Firefox':<32}{'Mozilla.Firefox':<30}{'132.0':<11}winget",
    ])

    async def search(_application, operation, params, device_id=None):
        calls.append((operation, params, device_id))
        return search_device_id, {"version": "v1.9.0", "output": output}

    monkeypatch.setattr("labguard_server.api.rest.request_software_discovery", search)
    viewer_csrf = login(client, "viewer", "viewer-password-123")
    denied = client.get("/api/v1/software/discovery/search?query=Firefox", headers={"X-CSRF-Token": viewer_csrf})
    assert denied.status_code == 403

    login(client)
    result = client.get("/api/v1/software/discovery/search?query=Firefox")
    assert result.status_code == 200
    payload = result.json()
    assert payload["source"] == "winget"
    assert payload["winget_version"] == "v1.9.0"
    assert payload["search_device_id"] == str(search_device_id)
    assert len(payload["results"]) == 1
    assert payload["results"][0] == {
        "name": "Firefox", "package_id": "Mozilla.Firefox", "version": "132.0",
        "source": "winget", "publisher": None,
        "discovery_id": payload["results"][0]["discovery_id"],
        "search_device_id": str(search_device_id),
    }
    assert calls == [("SEARCH", {"query": "Firefox", "source": "winget"}, None)]

    invalid_source = client.get("/api/v1/software/discovery/search?query=Firefox&source=msstore")
    assert invalid_source.status_code == 422
    assert calls == [("SEARCH", {"query": "Firefox", "source": "winget"}, None)]


def test_discovery_import_adds_pending_catalog_entry_audits_and_deduplicates(client, monkeypatch):
    discovery_id = store_search_results(client.app, uuid4(), [
        WingetPackage("Mozilla Firefox", "Mozilla.Firefox", "132.0", "winget", "Mozilla"),
    ])
    csrf = login(client)
    headers = {"X-CSRF-Token": csrf}
    body = {"package_id": "Mozilla.Firefox", "source": "winget",
            "discovery_id": str(discovery_id), "supported_scopes": ["MACHINE"]}

    created = client.post("/api/v1/software/discovery/import", headers=headers, json=body)
    assert created.status_code == 201, created.text
    result = created.json()
    package = result["package"]
    assert result["created"] is True
    assert package["package_manager"] == "WINGET"
    assert package["approval_status"] == "PENDING" and package["approved"] is False
    assert package["publisher"] == "Mozilla"

    duplicate = client.post("/api/v1/software/discovery/import", headers=headers, json=body)
    assert duplicate.status_code == 201
    assert duplicate.json()["created"] is False
    assert duplicate.json()["package"]["id"] == package["id"]
    with client.app.state.session_factory() as db:
        records = db.scalars(select(SoftwareCatalogPackage).where(
            SoftwareCatalogPackage.package_manager == "WINGET")).all()
        audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "software.catalog.discover"))
        assert len(records) == 1
        assert audit is not None and audit.target_id == package["id"]


def test_discovery_import_rejects_bad_package_id_before_calling_winget(client, monkeypatch):
    called = False

    def metadata(*_args):
        nonlocal called
        called = True
        raise AssertionError("invalid package ID must not reach WinGet")

    monkeypatch.setattr("labguard_server.api.rest._remote_winget_metadata", metadata)
    csrf = login(client)
    response = client.post("/api/v1/software/discovery/import", headers={"X-CSRF-Token": csrf}, json={
        "package_id": "../bad.exe", "source": "winget",
    })
    assert response.status_code == 422
    assert called is False


def test_package_details_requires_lab_admin_and_returns_exact_metadata(client, monkeypatch):
    async def metadata(_request, package_id, source, version=None, device_id=None):
        return {
        "display_name": "Mozilla Firefox", "package_id": package_id, "version": "132.0",
        "publisher": "Mozilla", "description": None, "search_device_id": str(device_id or uuid4()),
    }
    monkeypatch.setattr("labguard_server.api.rest._remote_winget_metadata", metadata)
    viewer_csrf = login(client, "viewer", "viewer-password-123")
    denied = client.get("/api/v1/software/discovery/package/Mozilla.Firefox",
        headers={"X-CSRF-Token": viewer_csrf})
    assert denied.status_code == 403
    login(client)
    result = client.get("/api/v1/software/discovery/package/Mozilla.Firefox")
    assert result.status_code == 200
    assert result.json() == {"display_name": "Mozilla Firefox", "package_id": "Mozilla.Firefox",
        "version": "132.0", "publisher": "Mozilla", "description": None, "source": "winget"}


def test_package_details_reuses_search_result_without_an_online_client(client):
    discovery_id = store_search_results(client.app, uuid4(), [
        WingetPackage("Mozilla Firefox", "Mozilla.Firefox", "132.0", "winget", "Mozilla"),
    ])
    login(client)
    result = client.get(
        f"/api/v1/software/discovery/package/Mozilla.Firefox?discovery_id={discovery_id}")
    assert result.status_code == 200
    assert result.json() == {
        "display_name": "Mozilla Firefox", "package_id": "Mozilla.Firefox",
        "version": "132.0", "publisher": "Mozilla", "description": None,
        "source": "winget",
    }


def test_package_details_rejects_mismatched_and_expired_discovery_results(client):
    discovery_id = store_search_results(client.app, uuid4(), [
        WingetPackage("Mozilla Firefox", "Mozilla.Firefox", "132.0", "winget", "Mozilla"),
    ])
    login(client)

    mismatched = client.get(
        f"/api/v1/software/discovery/package/Other.Package?discovery_id={discovery_id}")
    assert mismatched.status_code == 409
    assert mismatched.json()["error"]["code"] == "winget_discovery_expired"

    client.app.state.winget_discovery_cache[str(discovery_id)]["expires_at"] = 0
    expired = client.get(
        f"/api/v1/software/discovery/package/Mozilla.Firefox?discovery_id={discovery_id}")
    assert expired.status_code == 409
    assert expired.json()["error"]["code"] == "winget_discovery_expired"
