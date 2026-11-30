"""Process-local live peripheral snapshots and active-session change history."""
from __future__ import annotations

import threading
from datetime import UTC, datetime
from uuid import UUID, uuid4

MAX_EVENTS_PER_DEVICE = 500
_lock = threading.RLock()


def record_peripheral_snapshot(cache: dict, device_id: UUID, payload) -> tuple[datetime, int]:
    received_at = datetime.now(UTC)
    key = str(device_id)
    with _lock:
        previous = cache.get(key)
        old_items = {item["device_key"]: item for item in previous["connected"]} if previous else {}
        connected = []
        events = list(previous["events"]) if previous else []
        current_items = {item.device_key: item for item in payload.peripherals}
        for device_key, item in current_items.items():
            old = old_items.get(device_key)
            connected.append({
                "device_key": device_key,
                "name": item.name,
                "category": item.category,
                "is_storage": item.is_storage,
                "first_seen_at": old["first_seen_at"] if old else received_at.isoformat(),
                "last_seen_at": received_at.isoformat(),
            })
            if old is None:
                events.append(_event(device_key, item.name, item.category, item.is_storage,
                                     "CONNECTED", received_at))
        for device_key, old in old_items.items():
            if device_key not in current_items:
                events.append(_event(device_key, old["name"], old["category"], old["is_storage"],
                                     "DISCONNECTED", received_at))
        changed = len(old_items.keys() ^ current_items.keys())
        cache[key] = {"observed_at": received_at.isoformat(), "connected": connected,
                      "events": events[-MAX_EVENTS_PER_DEVICE:]}
    return received_at, changed


def peripheral_activity(cache: dict, device_id: UUID, *, online: bool, limit: int = 100) -> dict:
    with _lock:
        current = cache.get(str(device_id)) if online else None
        connected = list(current["connected"]) if current else []
        observed_at = current["observed_at"] if current else None
        events = list(current["events"][-limit:]) if current else []
    stale = observed_at is None or (datetime.now(UTC) - _as_utc(observed_at)).total_seconds() > 90
    return {
        "device_id": str(device_id),
        "observed_at": observed_at,
        "stale": stale,
        "stale_after_seconds": 90,
        "connected": connected,
        "events": events,
    }


def clear_live_peripherals(cache: dict, device_id: UUID) -> None:
    with _lock:
        cache.pop(str(device_id), None)


def _event(device_key: str, name: str, category: str, is_storage: bool,
           action: str, occurred_at: datetime) -> dict:
    return {"id": str(uuid4()), "device_key": device_key, "name": name,
            "category": category, "is_storage": is_storage, "action": action,
            "occurred_at": occurred_at.isoformat()}


def _as_utc(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    return result.replace(tzinfo=UTC) if result.tzinfo is None else result.astimezone(UTC)
