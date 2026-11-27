"""Process-local latest software inventory. Scan results are intentionally not persisted."""
from __future__ import annotations

import hashlib
import threading
from datetime import UTC, datetime
from uuid import UUID, uuid5, NAMESPACE_URL

from labguard_server.core.schemas import SoftwareInventoryBatchIn

_lock = threading.RLock()


def _device_key(device_id: UUID) -> str:
    return str(device_id)


def accept_batch(cache: dict, device_id: UUID, payload: SoftwareInventoryBatchIn) -> tuple[dict, bool]:
    """Accumulate batches in memory and replace the device's current view on completion."""
    now = datetime.now(UTC)
    with _lock:
        pending_collections = cache.setdefault("_pending", {})
        # Discard abandoned transfers and bound process memory if a client keeps
        # starting collections without completing them.
        for key, transfer in list(pending_collections.items()):
            if (now - transfer["received_at"]).total_seconds() > 3600:
                pending_collections.pop(key, None)
        current = cache.get(_device_key(device_id))
        if payload.unchanged:
            if current is None or current.get("inventory_digest") != payload.inventory_digest:
                return {"accepted": False, "reason": "inventory_digest_mismatch",
                        "full_refresh_required": True}, False
            current["completed_at"] = now
            current["status"] = "UNCHANGED"
            current["last_attempt_status"] = "UNCHANGED"
            return {"accepted": True, "reason": "unchanged", "completed": True,
                    "status": "UNCHANGED"}, True

        collection_id = str(payload.collection_id)
        pending = pending_collections.get(collection_id)
        if pending is None:
            if len(pending_collections) >= 128:
                return {"accepted": False, "reason": "too_many_pending_collections"}, False
            pending = {"device_id": _device_key(device_id), "batch_count": payload.batch_count,
                       "digest": payload.inventory_digest, "started_at": payload.started_at,
                       "status": payload.collection_status, "errors": payload.errors,
                       "request_id": payload.request_id, "job_id": payload.job_id,
                       "batches": {}, "received_at": now}
            pending_collections[collection_id] = pending
        if (pending["device_id"] != _device_key(device_id) or pending["batch_count"] != payload.batch_count
                or pending["digest"] != payload.inventory_digest or pending["request_id"] != payload.request_id
                or pending["job_id"] != payload.job_id):
            return {"accepted": False, "reason": "collection_metadata_mismatch"}, False
        if payload.batch_index in pending["batches"]:
            return {"accepted": True, "reason": "duplicate_batch", "completed": False}, False
        pending["batches"][payload.batch_index] = [item.model_dump() for item in payload.entries]
        if len(pending["batches"]) < pending["batch_count"]:
            return {"accepted": True, "completed": False, "status": "IN_PROGRESS"}, False

        entries = [item for index in sorted(pending["batches"]) for item in pending["batches"][index]]
        if len(entries) > 25_600 or len({item["entry_key"] for item in entries}) != len(entries):
            pending_collections.pop(collection_id, None)
            return {"accepted": False, "reason": "invalid_inventory_entries"}, False
        for item in entries:
            item["discovery_sources"] = item["discovery_sources"] or [item["source"]]
            product = f"{item['name'].casefold().strip()}\x1f{(item['publisher'] or '').casefold().strip()}"
            item["software_key"] = hashlib.sha256(product.encode()).hexdigest()
            item["device_id"] = _device_key(device_id)
            item["id"] = str(uuid5(NAMESPACE_URL, f"labguard:{device_id}:{item['entry_key']}"))
            item["first_seen_at"] = now.isoformat()
            item["last_seen_at"] = now.isoformat()
        status = pending["status"]
        if status == "PARTIAL" and current:
            # Keep the last complete list when a partial scan cannot safely mark entries missing.
            merged = {item["entry_key"]: item for item in current.get("items", [])}
            merged.update({item["entry_key"]: item for item in entries})
            entries = list(merged.values())
        cache[_device_key(device_id)] = {"items": entries, "collection_id": collection_id,
            "request_id": str(payload.request_id) if payload.request_id else None,
            "started_at": pending["started_at"].isoformat(), "completed_at": now.isoformat(),
            "last_attempt_at": pending["started_at"].isoformat(), "status": status,
            "last_attempt_status": status, "last_successful_at": now.isoformat(),
            "last_complete_at": now.isoformat() if status == "COMPLETE" else None,
            "discovered_count": len(entries), "errors": pending["errors"], "stale": False,
            "inventory_digest": pending["digest"]}
        pending_collections.pop(collection_id, None)
        return {"accepted": True, "reason": None, "completed": True, "status": status}, True


def query_items(cache: dict, device_id: UUID, *, search=None, publisher=None, source=None,
                installation_scope=None, version=None, offset=0, limit=100):
    with _lock:
        stored = cache.get(_device_key(device_id))
        items = list(stored.get("items", [])) if stored else []
    def matches(item):
        return ((not search or search.casefold() in item["name"].casefold() or
                 search.casefold() in (item["publisher"] or "").casefold())
            and (not publisher or publisher.casefold() in (item["publisher"] or "").casefold())
            and (not source or item["source"] == source)
            and (not installation_scope or item["installation_scope"] == installation_scope)
            and (not version or item["version"] == version))
    filtered = sorted((item for item in items if matches(item)), key=lambda i: (i["name"].casefold(), i["version"] or "", i["id"]))
    return filtered[offset:offset + limit], len(filtered)


def status(cache: dict, device_id: UUID, stale_after_seconds: int = 48 * 3600) -> dict:
    with _lock:
        item = cache.get(_device_key(device_id))
        if item is None:
            return {"status": "NEVER", "started_at": None, "completed_at": None,
                    "last_attempt_at": None, "last_attempt_status": "NEVER",
                    "last_successful_at": None, "last_complete_at": None,
                    "discovered_count": 0, "errors": [], "stale": True}
        result = {key: value for key, value in item.items() if key not in {"items", "inventory_digest"}}
    completed_value = result["completed_at"]
    completed = (completed_value if isinstance(completed_value, datetime)
                 else datetime.fromisoformat(completed_value))
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=UTC)
    result["stale"] = (datetime.now(UTC) - completed).total_seconds() > stale_after_seconds
    return result

