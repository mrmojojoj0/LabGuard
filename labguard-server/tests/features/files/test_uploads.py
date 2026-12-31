from dataclasses import replace
from datetime import timedelta
from uuid import UUID
from uuid import uuid4
from sqlalchemy import select
from labguard_server.features.files import uploads
from labguard_server.features.files.uploads import cleanup_expired_files
from labguard_server.features.files.deliveries import _delivery_offer, record_delivery_result
from labguard_server.core.models import Device, FileDelivery, FileUpload, now_utc

from tests.conftest import login


def _upload(client, csrf, files):
    return client.post("/api/v1/files/upload", files=files,
                       headers={"X-CSRF-Token": csrf})


def test_single_file_upload_stores_bytes_and_metadata(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    csrf = login(client)
    response = _upload(client, csrf, {"files": ("installer.exe", b"MZ executable bytes", "application/octet-stream")})

    assert response.status_code == 200, response.text
    item = response.json()[0]
    assert item["status"] == "UPLOADED"
    assert item["original_filename"] == "installer.exe"
    assert item["file_size"] == len(b"MZ executable bytes")
    assert item["id"]
    assert item["expires_at"]
    stored_directories = list((tmp_path / "profile" / "Downloads" / "LabGuard").iterdir())
    assert len(stored_directories) == 1
    assert stored_directories[0].is_dir()
    assert stored_directories[0].name != "installer.exe"
    assert (stored_directories[0] / "installer.exe").read_bytes() == b"MZ executable bytes"


def test_bulk_upload_accepts_multiple_files(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    csrf = login(client)
    response = _upload(client, csrf, [
        ("files", ("one.msi", b"first", "application/octet-stream")),
        ("files", ("two.zip", b"second", "application/zip")),
    ])

    assert response.status_code == 200, response.text
    assert [item["original_filename"] for item in response.json()] == ["one.msi", "two.zip"]
    assert all(item["status"] == "UPLOADED" for item in response.json())
    assert len(list((tmp_path / "profile" / "Downloads" / "LabGuard").iterdir())) == 2


def test_upload_validation_rejects_bad_names_extensions_and_oversize(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    client.app.state.settings = replace(client.app.state.settings, file_upload_max_size_mb=1)
    csrf = login(client)
    response = _upload(client, csrf, [
        ("files", ("notes.txt", b"text", "text/plain")),
        ("files", ("../traversal.exe", b"bad", "application/octet-stream")),
        ("files", ("large.zip", b"x" * (1024 * 1024 + 1), "application/zip")),
    ])

    assert response.status_code == 200, response.text
    results = response.json()
    assert [item["error_code"] for item in results] == [
        "unsupported_file_type", "invalid_filename", "file_too_large",
    ]
    storage = tmp_path / "profile" / "Downloads" / "LabGuard"
    assert storage.exists()
    assert list(storage.iterdir()) == []


def test_chunked_upload_accepts_retries_and_assembles_file(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    monkeypatch.setattr(uploads, "CHUNK_SIZE", 4)
    monkeypatch.setattr("labguard_server.api.rest.CHUNK_SIZE", 4)
    csrf = login(client)
    headers = {"X-CSRF-Token": csrf}
    session = client.post("/api/v1/files/upload-sessions",
        json={"filename": "large.zip", "file_size": 10}, headers=headers)

    assert session.status_code == 200, session.text
    upload_id = session.json()["upload_id"]
    assert session.json()["chunk_size"] == 4
    first = client.put(f"/api/v1/files/upload-sessions/{upload_id}/chunks/0",
        content=b"abcd", headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["next_chunk_index"] == 1
    duplicate = client.put(f"/api/v1/files/upload-sessions/{upload_id}/chunks/0",
        content=b"abcd", headers=headers)
    assert duplicate.status_code == 200, duplicate.text
    assert duplicate.json()["duplicate"] is True
    conflict = client.put(f"/api/v1/files/upload-sessions/{upload_id}/chunks/0",
        content=b"wxyz", headers=headers)
    assert conflict.status_code == 409
    out_of_order = client.put(f"/api/v1/files/upload-sessions/{upload_id}/chunks/2",
        content=b"ij", headers=headers)
    assert out_of_order.status_code == 409
    second = client.put(f"/api/v1/files/upload-sessions/{upload_id}/chunks/1",
        content=b"efgh", headers=headers)
    assert second.status_code == 200, second.text
    third = client.put(f"/api/v1/files/upload-sessions/{upload_id}/chunks/2",
        content=b"ij", headers=headers)
    assert third.status_code == 200, third.text

    complete = client.post(f"/api/v1/files/upload-sessions/{upload_id}/complete",
        headers=headers)
    assert complete.status_code == 200, complete.text
    assert complete.json()["status"] == "UPLOADED"
    assert complete.json()["file_size"] == 10
    stored = next((tmp_path / "profile" / "Downloads" / "LabGuard" / upload_id.replace("-", "")).iterdir())
    assert stored.read_bytes() == b"abcdefghij"

    retry = client.post(f"/api/v1/files/upload-sessions/{upload_id}/complete",
        headers=headers)
    assert retry.status_code == 200, retry.text
    assert retry.json()["id"] == complete.json()["id"]


def test_delete_removes_file_and_keeps_deleted_metadata(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    csrf = login(client)
    uploaded = _upload(client, csrf, {"files": ("remove.appx", b"package", "application/octet-stream")}).json()[0]
    stored_path = next((tmp_path / "profile" / "Downloads" / "LabGuard").iterdir())

    response = client.delete(f"/api/v1/files/{uploaded['id']}", headers={"X-CSRF-Token": csrf})

    assert response.status_code == 204
    assert not stored_path.exists()
    rows = client.get("/api/v1/files").json()
    assert rows[0]["status"] == "DELETED"
    assert rows[0]["original_filename"] == "remove.appx"


def test_expiration_cleanup_removes_file_and_updates_record(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    csrf = login(client)
    uploaded = _upload(client, csrf, {"files": ("expire.zip", b"archive", "application/zip")}).json()[0]
    stored_path = next((tmp_path / "profile" / "Downloads" / "LabGuard").iterdir())
    with client.app.state.session_factory() as db:
        file_id = UUID(uploaded["id"])
        row = db.get(FileUpload, file_id)
        row.expires_at = now_utc() - timedelta(seconds=1)
        db.commit()
        assert cleanup_expired_files(db) == 1
        assert db.get(FileUpload, file_id).status == "EXPIRED"

    assert not stored_path.exists()


def test_send_file_to_selected_offline_device_queues_and_downloads_with_capability(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    csrf = login(client)
    uploaded = _upload(client, csrf, {"files": ("deploy.zip", b"archive bytes", "application/zip")}).json()[0]
    device_id, second_device_id = uuid4(), uuid4()
    with client.app.state.session_factory.begin() as db:
        db.add_all([
            Device(id=device_id, hostname="LAB-PC-01", public_key="test-key",
                   enrollment_state="APPROVED", enabled=True),
            Device(id=second_device_id, hostname="LAB-PC-02", public_key="test-key",
                   enrollment_state="APPROVED", enabled=True),
        ])

    response = client.post(f"/api/v1/files/{uploaded['id']}/deliveries",
        json={"device_ids": [str(device_id), str(second_device_id)]}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 201, response.text
    delivery = next(item for item in response.json() if item["device_id"] == str(device_id))
    assert delivery["device_name"] == "LAB-PC-01"
    assert delivery["status"] == "PENDING"
    assert len(response.json()) == 2
    with client.app.state.session_factory() as db:
        row = db.get(FileDelivery, UUID(delivery["id"]))
        offer = _delivery_offer(db, row.id, device_id)
        assert offer["filename"] == "deploy.zip"

    download = client.get("/api/v1/agent/file-delivery/download",
        headers={"Authorization": f"Bearer {offer['capability']}"})
    assert download.status_code == 200
    assert download.content == b"archive bytes"
    assert client.get("/api/v1/agent/file-delivery/download",
        headers={"Authorization": f"Bearer {offer['capability']}"}).status_code == 200
    with client.app.state.session_factory() as db:
        accepted = record_delivery_result(db, device_id, {
            "delivery_id": delivery["id"], "status": "DELIVERED", "result_code": None,
            "target_path": "C:/client-controlled/path.exe",
        })
        assert accepted
        record = db.get(FileDelivery, UUID(delivery["id"]))
        assert record.target_path == "Downloads/LabGuard/deploy.zip"


def test_delivery_targets_are_atomic_and_only_approved_enabled_devices(client, monkeypatch, tmp_path):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    csrf = login(client)
    uploaded = _upload(client, csrf, {"files": ("deploy.msi", b"installer", "application/octet-stream")}).json()[0]
    active_id, pending_id = uuid4(), uuid4()
    with client.app.state.session_factory.begin() as db:
        db.add_all([
            Device(id=active_id, hostname="APPROVED-PC", public_key="test-key",
                   enrollment_state="APPROVED", enabled=True),
            Device(id=pending_id, hostname="PENDING-PC", public_key="test-key",
                   enrollment_state="PENDING", enabled=True),
        ])
    response = client.post(f"/api/v1/files/{uploaded['id']}/deliveries",
        json={"device_ids": [str(active_id), str(pending_id)]}, headers={"X-CSRF-Token": csrf})
    assert response.status_code == 409
    with client.app.state.session_factory() as db:
        assert db.scalars(select(FileDelivery)).all() == []
