"""Process-local current telemetry and a bounded resource sample history."""
from __future__ import annotations

import threading
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from labguard_server.core.models import Device, DeviceCredential, DeviceStatus

MAX_SAMPLES_PER_DEVICE = 120
_lock = threading.RLock()


def record_telemetry(cache: dict, device_id: UUID, payload) -> datetime:
    """Replace a device's live snapshot and append to its in-memory chart window."""
    received_at = datetime.now(UTC)
    snapshot = payload.model_dump(mode="json")
    snapshot["received_at"] = received_at.isoformat()
    disk_total = sum(item.total_bytes for item in payload.storage_partitions)
    disk_used = sum(item.used_bytes for item in payload.storage_partitions)
    sample = {
        "collected_at": payload.collected_at.isoformat(),
        "received_at": received_at.isoformat(),
        "cpu_percent": payload.cpu.utilization_percent,
        "memory_used_bytes": payload.memory.used_bytes,
        "memory_total_bytes": payload.memory.total_bytes,
        "memory_percent": payload.memory.utilization_percent,
        "disk_used_bytes": disk_used,
        "disk_total_bytes": disk_total,
        "disk_percent": disk_used / disk_total * 100 if disk_total else None,
    }
    key = str(device_id)
    with _lock:
        entry = cache.setdefault(key, {"snapshot": None, "samples": []})
        entry["snapshot"] = snapshot
        entry["received_at"] = received_at.isoformat()
        entry["samples"].append(sample)
        del entry["samples"][:-MAX_SAMPLES_PER_DEVICE]
    return received_at


def consume_rejected_telemetry_sequence(db: Session, device_id: UUID, sequence: int) -> None:
    """Advance the event cursor for an invalid telemetry frame without storing its values."""
    status = db.scalar(select(DeviceStatus).where(DeviceStatus.device_id == device_id).with_for_update())
    device = db.get(Device, device_id)
    credential = db.scalar(select(DeviceCredential).where(DeviceCredential.device_id == device_id))
    if (status is None or device is None or credential is None or credential.revoked_at is not None
            or not device.enabled or device.enrollment_state != "APPROVED"):
        raise HTTPException(status_code=401, detail={"code": "device_unavailable", "message": "Device is no longer authorized"})
    if sequence > status.last_sequence:
        status.last_sequence = sequence
        db.commit()


def consume_live_report_sequence(db: Session, device_id: UUID, sequence: int) -> None:
    """Advance sequence state without treating a telemetry report as a heartbeat."""
    status = db.scalar(select(DeviceStatus).where(DeviceStatus.device_id == device_id).with_for_update())
    device = db.get(Device, device_id)
    credential = db.scalar(select(DeviceCredential).where(DeviceCredential.device_id == device_id))
    if (status is None or device is None or credential is None or credential.revoked_at is not None
            or not device.enabled or device.enrollment_state != "APPROVED"):
        raise HTTPException(status_code=401, detail={"code": "device_unavailable", "message": "Device is no longer authorized"})
    if sequence <= status.last_sequence:
        raise HTTPException(status_code=409, detail={"code": "replayed_sequence", "message": "Event sequence must increase monotonically"})
    status.last_sequence = sequence
    db.commit()


def latest_telemetry(cache: dict, device_id: UUID, *, online: bool, stale_after_seconds: int) -> dict:
    with _lock:
        entry = cache.get(str(device_id)) if online else None
        snapshot = dict(entry["snapshot"]) if entry and entry.get("snapshot") else None
        received_at = entry.get("received_at") if entry else None
    stale = snapshot is None
    if received_at:
        stale = (datetime.now(UTC) - _as_utc(received_at)).total_seconds() > stale_after_seconds
    return {"device_id": str(device_id), "snapshot": snapshot, "stale": stale,
            "stale_after_seconds": stale_after_seconds}


def telemetry_history(cache: dict, device_id: UUID, *, online: bool, limit: int) -> list[dict]:
    with _lock:
        entry = cache.get(str(device_id)) if online else None
        samples = list(entry.get("samples", [])) if entry else []
    return samples[-limit:]


def telemetry_summary(cache: dict, active_device_ids: set[UUID], stale_after_seconds: int) -> dict:
    now = datetime.now(UTC)
    fresh = []
    reporting = 0
    for device_id in active_device_ids:
        with _lock:
            entry = cache.get(str(device_id))
            snapshot = entry.get("snapshot") if entry else None
            received_at = entry.get("received_at") if entry else None
        if snapshot is None or received_at is None:
            continue
        reporting += 1
        if (now - _as_utc(received_at)).total_seconds() <= stale_after_seconds:
            fresh.append(snapshot)
    count = len(fresh)
    return {
        "reporting_devices": reporting,
        "stale_devices": len(active_device_ids) - count,
        "average_cpu_percent": sum(row["cpu"]["utilization_percent"] for row in fresh) / count if count else None,
        "average_memory_percent": sum(row["memory"]["utilization_percent"] for row in fresh) / count if count else None,
        "average_disk_percent": _average_disk_percent(fresh),
    }


def clear_live_telemetry(cache: dict, device_id: UUID) -> None:
    with _lock:
        cache.pop(str(device_id), None)


def _average_disk_percent(snapshots: list[dict]) -> float | None:
    percentages = []
    for snapshot in snapshots:
        partitions = snapshot.get("storage_partitions", [])
        total = sum(item.get("total_bytes", 0) for item in partitions)
        used = sum(item.get("used_bytes", 0) for item in partitions)
        if total:
            percentages.append(used / total * 100)
    return sum(percentages) / len(percentages) if percentages else None


def _as_utc(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)
