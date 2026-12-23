from __future__ import annotations

import json
from uuid import UUID

from labguard_client.features.remote_desktop.ice import normalize_ice_server_payload
from labguard_client.features.remote_desktop.input import validate_remote_input


def validate_remote_desktop_command(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False

    operation = payload.get("operation")
    start_fields = {
        "operation", "session_id", "target_fps", "width", "height", "quality",
    }
    if operation == "start" and set(payload) in (
        start_fields,
        start_fields | {"video_transport"},
        start_fields | {"ice_servers"},
        start_fields | {"video_transport", "ice_servers"},
    ):
        try:
            UUID(payload["session_id"])
            normalize_ice_server_payload(payload.get("ice_servers"))
            return (
                payload["target_fps"] == 24
                and (payload["width"], payload["height"]) in {
                    (1280, 720), (1920, 1080),
                }
                and type(payload["quality"]) is int
                and 20 <= payload["quality"] <= 80
                and payload.get("video_transport", "webrtc") in {"webrtc", "mjpeg"}
            )
        except (TypeError, ValueError):
            return False

    if operation == "stop" and set(payload) == {"operation", "session_id"}:
        try:
            UUID(payload["session_id"])
            return True
        except (TypeError, ValueError):
            return False

    if operation == "input" and set(payload) == {
        "operation", "session_id", "events",
    }:
        try:
            UUID(payload["session_id"])
            events = payload["events"]
            if not isinstance(events, list) or not 1 <= len(events) <= 32:
                return False
            if len(json.dumps(events, separators=(",", ":")).encode("utf-8")) > 48 * 1024:
                return False
            for event in events:
                if validate_remote_input(event)["kind"] == "clipboard.enabled":
                    return False
            return True
        except (TypeError, ValueError):
            return False

    if operation == "clipboard" and set(payload) == {
        "operation", "session_id", "enabled",
    }:
        try:
            UUID(payload["session_id"])
            return type(payload["enabled"]) is bool
        except (TypeError, ValueError):
            return False

    return False
