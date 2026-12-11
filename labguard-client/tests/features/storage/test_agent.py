import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from labguard_client.agent import AgentClient
from labguard_client.core.identity import DeviceIdentity


def test_storage_scan_results_are_sent_in_bounded_protocol_batches(monkeypatch):
    identity = DeviceIdentity.ephemeral()
    agent = AgentClient("http://localhost", identity, allow_insecure_dev=True)
    entries = [{
        "path": f"C:\\Users\\student\\Documents\\folder-{index}",
        "parent_path": r"C:\Users\student\Documents",
        "volume_root": "C:\\",
        "name": f"folder-{index}",
        "size_bytes": index,
        "depth": 4,
        "kind": "DIRECTORY",
        "quarantinable": True,
    } for index in range(45)]
    monkeypatch.setattr("labguard_client.agent.scan_storage_optimized", lambda: {
        "collected_at": datetime.now(UTC).isoformat(),
        "volumes": [{"root": "C:\\", "total_bytes": 1000, "used_bytes": 500, "free_bytes": 500}],
        "entries": entries,
        "truncated": False,
        "partial": False,
    })
    sent = []

    async def send_event(_ws, event_type, payload, _pending, _send_lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    monkeypatch.setattr(agent, "_send_session_event", send_event)
    payload = {
        "request_id": str(uuid4()),
        "action": "SCAN",
        "expires_at": (datetime.now(UTC) + timedelta(seconds=60)).isoformat(),
    }

    asyncio.run(agent._run_storage_request(payload, object(), {}, asyncio.Lock()))

    assert len(sent) >= 3
    assert all(event_type == "client.storage.result" for event_type, _ in sent)
    results = [item for _, item in sent]
    assert {item["batch_count"] for item in results} == {len(results)}
    assert [item["batch_index"] for item in results] == list(range(len(results)))
    assert sum(len(item["entries"]) for item in results) == len(entries)
    assert results[0]["volumes"][0]["root"] == "C:\\"
    assert all(len(json.dumps(item, separators=(",", ":")).encode("utf-8")) < 64 * 1024
               for item in results)


def test_folder_scan_request_scans_only_the_requested_folder(monkeypatch):
    identity = DeviceIdentity.ephemeral()
    agent = AgentClient("http://localhost", identity, allow_insecure_dev=True)
    scanned_paths = []
    monkeypatch.setattr("labguard_client.agent.scan_storage_optimized", lambda path: (
        scanned_paths.append(path) or {
            "collected_at": datetime.now(UTC).isoformat(),
            "volumes": [],
            "entries": [],
            "truncated": False,
            "partial": False,
        }))
    sent = []

    async def send_event(_ws, event_type, payload, _pending, _send_lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    monkeypatch.setattr(agent, "_send_session_event", send_event)
    folder_path = r"C:\Users\student\Downloads\old"
    payload = {
        "request_id": str(uuid4()),
        "action": "SCAN_FOLDER",
        "expires_at": (datetime.now(UTC) + timedelta(minutes=60)).isoformat(),
        "path": folder_path,
    }

    asyncio.run(agent._run_storage_request(payload, object(), {}, asyncio.Lock()))

    assert scanned_paths == [folder_path]
    assert sent[0][0] == "client.storage.result"
    assert sent[0][1]["action"] == "SCAN_FOLDER"


def test_selected_path_scan_passes_path_to_client_scanner(monkeypatch):
    identity = DeviceIdentity.ephemeral()
    agent = AgentClient("http://localhost", identity, allow_insecure_dev=True)
    scanned_paths = []
    monkeypatch.setattr("labguard_client.agent.scan_storage_optimized", lambda path: (
        scanned_paths.append(path) or {
            "collected_at": datetime.now(UTC).isoformat(),
            "volumes": [],
            "entries": [],
            "truncated": False,
            "partial": False,
        }))
    sent = []

    async def send_event(_ws, event_type, payload, _pending, _send_lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    monkeypatch.setattr(agent, "_send_session_event", send_event)
    selected_path = r"D:\Data"
    payload = {
        "request_id": str(uuid4()),
        "action": "SCAN",
        "expires_at": (datetime.now(UTC) + timedelta(minutes=60)).isoformat(),
        "path": selected_path,
    }

    asyncio.run(agent._run_storage_request(payload, object(), {}, asyncio.Lock()))

    assert scanned_paths == [selected_path]
    assert sent[0][1]["action"] == "SCAN"


def test_storage_scans_use_optimized_scanner_and_report_duration(monkeypatch):
    identity = DeviceIdentity.ephemeral()
    agent = AgentClient("http://localhost", identity, allow_insecure_dev=True)
    scanned_paths = []
    monkeypatch.setattr("labguard_client.agent.scan_storage_optimized", lambda path: (
        scanned_paths.append(path) or {
            "collected_at": datetime.now(UTC).isoformat(),
            "volumes": [],
            "entries": [],
            "truncated": False,
            "partial": False,
        }))
    sent = []

    async def send_event(_ws, event_type, payload, _pending, _send_lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    monkeypatch.setattr(agent, "_send_session_event", send_event)
    selected_path = r"D:\Data"
    payload = {
        "request_id": str(uuid4()),
        "action": "SCAN",
        "expires_at": (datetime.now(UTC) + timedelta(minutes=60)).isoformat(),
        "path": selected_path,
        "scan_approach": "CURRENT",
    }

    asyncio.run(agent._run_storage_request(payload, object(), {}, asyncio.Lock()))

    assert scanned_paths == [selected_path]
    assert sent[0][1]["scan_approach"] == "OPTIMIZED"
    assert sent[0][1]["duration_ms"] >= 0


def test_purge_request_reports_per_item_results(monkeypatch, tmp_path):
    identity = DeviceIdentity.ephemeral()
    identity.state_file = tmp_path / "identity.json"
    agent = AgentClient("http://localhost", identity, allow_insecure_dev=True)
    quarantine_ids = [str(uuid4()), str(uuid4())]
    monkeypatch.setattr(
        "labguard_client.agent.purge_quarantined",
        lambda ids, _state_dir, _expires_at: [{
            "quarantine_id": item_id,
            "status": "PURGED",
            "result_code": None,
        } for item_id in ids],
    )
    sent = []

    async def send_event(_ws, event_type, payload, _pending, _send_lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    monkeypatch.setattr(agent, "_send_session_event", send_event)
    payload = {
        "request_id": str(uuid4()),
        "action": "PURGE",
        "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        "quarantine_ids": quarantine_ids,
    }

    asyncio.run(agent._run_storage_request(payload, object(), {}, asyncio.Lock()))

    assert sent[0][0] == "client.storage.result"
    assert sent[0][1]["action"] == "PURGE"
    assert sent[0][1]["purge_results"] == [{
        "quarantine_id": item_id,
        "status": "PURGED",
        "result_code": None,
    } for item_id in quarantine_ids]
