from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select

from labguard_client.core.identity import DeviceIdentity
from labguard_server.core.models import AuditEvent
from labguard_server.core.schemas import StorageOperationResultIn
from labguard_server.api import rest as rest_module
from labguard_server.api.websocket import resolve_storage_request
from tests.conftest import login


def enroll_device(client):
    csrf = login(client)
    headers = {"X-CSRF-Token": csrf}
    code = client.post("/api/v1/enrollment-codes", headers=headers).json()["code"]
    identity = DeviceIdentity.ephemeral()
    enrolled = client.post("/api/v1/enrollment/request", json={
        "enrollment_code": code,
        "device_id": identity.device_id,
        "public_key": identity.public_key_pem(),
        "hostname": "STORAGE-TEST-PC",
    })
    assert enrolled.status_code == 201, enrolled.text
    approved = client.post(
        f"/api/v1/enrollment/requests/{identity.device_id}/approve",
        headers=headers, json={"assigned_name": "Storage test"},
    )
    assert approved.status_code == 200, approved.text
    return UUID(identity.device_id), headers


def test_storage_requests_are_superadmin_only_and_bound_to_scanned_paths(client, monkeypatch):
    device_id, headers = enroll_device(client)
    client.app.state.active_devices[device_id] = object()
    allowed_path = r"C:\Users\alice\Downloads\old-files"
    file_path = allowed_path + r"\trace.log"
    quarantine_id = None
    quarantine_items = []

    async def send_result(application, target_device_id, payload):
        nonlocal quarantine_id, quarantine_items
        action = payload["action"]
        response = {
            "request_id": payload["request_id"],
            "action": action,
            "status": "COMPLETE",
            "result_code": None,
            "collected_at": datetime.now(UTC).isoformat(),
            "volumes": [],
            "entries": [],
            "quarantine_items": [],
            "truncated": False,
            "partial": False,
            "scan_approach": payload.get("scan_approach", "CURRENT"),
            "duration_ms": 42,
            "batch_index": 0,
            "batch_count": 1,
        }
        if action == "SCAN":
            assert payload.get("scan_approach", "CURRENT") in {"CURRENT", "OPTIMIZED"}
            if "path" in payload:
                assert payload["path"] == allowed_path
            response["volumes"] = [{
                "root": "C:\\", "total_bytes": 1000,
                "used_bytes": 700, "free_bytes": 300,
            }, {
                "root": "D:\\", "total_bytes": None,
                "used_bytes": None, "free_bytes": None,
            }]
            response["entries"] = [{
                "path": allowed_path, "parent_path": r"C:\Users\alice\Downloads",
                "volume_root": "C:\\", "name": "old-files",
                "size_bytes": 300, "depth": 4, "kind": "DIRECTORY",
                "quarantinable": True,
            }]
        elif action == "SCAN_FOLDER":
            assert payload.get("scan_approach", "CURRENT") in {"CURRENT", "OPTIMIZED"}
            expires_at = datetime.fromisoformat(payload["expires_at"])
            assert (expires_at - datetime.now(UTC)).total_seconds() > 3500
            assert payload["path"] in {allowed_path, "C:\\"}
            response["entries"] = [
                {
                    "path": allowed_path,
                    "parent_path": r"C:\Users\alice\Downloads",
                    "volume_root": "C:\\",
                    "name": "old-files",
                    "size_bytes": 300,
                    "depth": 1,
                    "kind": "DIRECTORY",
                    "quarantinable": True,
                },
                {
                    "path": file_path,
                    "parent_path": allowed_path,
                    "volume_root": "C:\\",
                    "name": "trace.log",
                    "size_bytes": 20,
                    "depth": 2,
                    "kind": "FILE",
                    "quarantinable": True,
                },
            ]
        elif action == "QUARANTINE":
            assert payload["kind"] == "FILE"
            quarantine_id = payload["request_id"]
            response.update({
                "quarantine_id": quarantine_id,
                "original_path": payload["path"],
                "size_bytes": payload["size_bytes"],
                "kind": "FILE",
                "quarantined_at": datetime.now(UTC).isoformat(),
            })
            quarantine_items = [{
                "quarantine_id": quarantine_id,
                "original_path": payload["path"],
                "size_bytes": payload["size_bytes"],
                "kind": "FILE",
                "quarantined_at": response["quarantined_at"],
            }]
        elif action == "LIST_QUARANTINE":
            response["quarantine_items"] = quarantine_items
        elif action == "PURGE":
            response["purge_results"] = [{
                "quarantine_id": item_id,
                "status": "PURGED",
                "result_code": None,
            } for item_id in payload["quarantine_ids"]]
            quarantine_items = []
        elif action == "RESTORE":
            response.update({
                "quarantine_id": payload["quarantine_id"],
                "original_path": file_path,
                "size_bytes": 300,
                "kind": "FILE",
            })
            quarantine_items = []
        result = StorageOperationResultIn.model_validate(response)
        assert resolve_storage_request(application, target_device_id, result)
        return True

    monkeypatch.setattr(rest_module, "send_storage_request", send_result)
    scanned = client.post(
        f"/api/v1/devices/{device_id}/storage/scans", headers=headers, json={})
    assert scanned.status_code == 200, scanned.text
    scan_id = scanned.json()["scan_id"]
    assert scanned.json()["volumes"][1] == {
        "root": "D:\\",
        "total_bytes": None,
        "used_bytes": None,
        "free_bytes": None,
    }

    selected_scan = client.post(
        f"/api/v1/devices/{device_id}/storage/scans",
        headers=headers,
        json={"path": allowed_path, "scan_approach": "OPTIMIZED"},
    )
    assert selected_scan.status_code == 200, selected_scan.text
    assert selected_scan.json()["scan_id"]
    assert selected_scan.json()["scan_approach"] == "OPTIMIZED"
    assert selected_scan.json()["duration_ms"] == 42

    refreshed_root = client.post(
        f"/api/v1/devices/{device_id}/storage/scans/folder",
        headers=headers,
        json={"scan_id": scan_id, "path": "C:\\"},
    )
    assert refreshed_root.status_code == 200, refreshed_root.text

    rejected = client.post(
        f"/api/v1/devices/{device_id}/storage/quarantine",
        headers=headers,
        json={"scan_id": scan_id, "path": r"C:\Windows\System32"},
    )
    assert rejected.status_code == 403

    folder_scan = client.post(
        f"/api/v1/devices/{device_id}/storage/scans/folder",
        headers=headers,
        json={"scan_id": scan_id, "path": allowed_path, "scan_approach": "OPTIMIZED"},
    )
    assert folder_scan.status_code == 200, folder_scan.text
    assert folder_scan.json()["scan_approach"] == "OPTIMIZED"
    folder_scan_id = folder_scan.json()["scan_id"]

    quarantined = client.post(
        f"/api/v1/devices/{device_id}/storage/quarantine",
        headers=headers,
        json={"scan_id": folder_scan_id, "path": file_path},
    )
    assert quarantined.status_code == 200, quarantined.text
    assert quarantined.json()["quarantine_id"] == quarantine_id
    assert quarantined.json()["kind"] == "FILE"

    listed = client.post(
        f"/api/v1/devices/{device_id}/storage/quarantine/list",
        headers=headers, json={},
    )
    assert listed.status_code == 200
    assert listed.json()["quarantine_items"][0]["original_path"] == file_path
    assert listed.json()["quarantine_items"][0]["kind"] == "FILE"

    purged = client.post(
        f"/api/v1/devices/{device_id}/storage/quarantine/purge",
        headers=headers,
        json={"quarantine_ids": [quarantine_id]},
    )
    assert purged.status_code == 200, purged.text
    assert purged.json()["purge_results"] == [{
        "quarantine_id": quarantine_id,
        "status": "PURGED",
        "result_code": None,
    }]

    viewer_csrf = login(client, "viewer", "viewer-password-123")
    forbidden = client.post(
        f"/api/v1/devices/{device_id}/storage/scans",
        headers={"X-CSRF-Token": viewer_csrf}, json={},
    )
    assert forbidden.status_code == 403
    purge_forbidden = client.post(
        f"/api/v1/devices/{device_id}/storage/quarantine/purge",
        headers={"X-CSRF-Token": viewer_csrf},
        json={"quarantine_ids": [quarantine_id]},
    )
    assert purge_forbidden.status_code == 403

    with client.app.state.session_factory() as db:
        actions = db.scalars(select(AuditEvent.action).where(
            AuditEvent.action.like("device.storage.%"))).all()
    assert "device.storage.scan.requested" in actions
    assert "device.storage.quarantine.completed" in actions
    assert "device.storage.purge.completed" in actions


def test_storage_result_batch_reassembly_is_ordered_and_bounded():
    from types import SimpleNamespace
    import asyncio

    request_id = uuid4()
    device_id = UUID("00000000-0000-0000-0000-000000000001")
    collected_at = datetime.now(UTC).isoformat()
    future = asyncio.new_event_loop().create_future()
    application = SimpleNamespace(state=SimpleNamespace(storage_requests={
        str(request_id): {
            "device_id": str(device_id), "action": "SCAN", "future": future,
            "batch_count": None, "batches": {},
        },
    }))

    def result(index, path):
        return StorageOperationResultIn.model_validate({
            "request_id": request_id, "action": "SCAN", "status": "COMPLETE",
            "result_code": None, "collected_at": collected_at,
            "volumes": ([{"root": "C:\\", "total_bytes": 1000,
                          "used_bytes": 700, "free_bytes": 300}] if index == 0 else []),
            "entries": [{
                "path": path, "parent_path": r"C:\Users",
                "volume_root": "C:\\", "name": path.rsplit("\\", 1)[-1],
                "size_bytes": 1, "depth": 2, "kind": "DIRECTORY",
                "quarantinable": False,
            }],
            "quarantine_items": [], "truncated": False, "partial": False,
            "batch_index": index, "batch_count": 2,
        })

    assert resolve_storage_request(application, device_id, result(0, r"C:\Users\b"))
    assert resolve_storage_request(application, device_id, result(1, r"C:\Users\a"))
    assert future.result()["entries"][0]["path"] == r"C:\Users\b"
    assert future.result()["entries"][1]["path"] == r"C:\Users\a"
    future.get_loop().close()


def test_storage_purge_result_batches_are_reassembled():
    import asyncio
    from types import SimpleNamespace

    request_id = uuid4()
    quarantine_ids = [uuid4(), uuid4()]
    device_id = UUID("00000000-0000-0000-0000-000000000001")
    collected_at = datetime.now(UTC).isoformat()
    future = asyncio.new_event_loop().create_future()
    application = SimpleNamespace(state=SimpleNamespace(storage_requests={
        str(request_id): {
            "device_id": str(device_id), "action": "PURGE", "future": future,
            "batch_count": None, "batches": {},
        },
    }))

    def result(index):
        return StorageOperationResultIn.model_validate({
            "request_id": request_id, "action": "PURGE", "status": "COMPLETE",
            "result_code": None, "collected_at": collected_at,
            "purge_results": [{
                "quarantine_id": quarantine_ids[index],
                "status": "PURGED", "result_code": None,
            }],
            "batch_index": index, "batch_count": 2,
        })

    assert resolve_storage_request(application, device_id, result(0))
    assert resolve_storage_request(application, device_id, result(1))
    assert [item["quarantine_id"] for item in future.result()["purge_results"]] == [
        str(item) for item in quarantine_ids]
    future.get_loop().close()
