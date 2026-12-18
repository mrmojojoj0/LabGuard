"""Build short-lived ICE server credentials for remote desktop sessions."""
from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import datetime, timedelta
from uuid import UUID


def create_ice_server_config(settings, session_id: UUID, expires_at: datetime) -> list[dict]:
    servers = [{"urls": settings.webrtc_stun_urls[0]}] if settings.webrtc_stun_urls else []
    if not settings.webrtc_turn_urls:
        return servers

    secret = settings.webrtc_turn_shared_secret
    if secret is None or len(secret) < 32:
        raise RuntimeError("WebRTC TURN shared secret is missing or too short")

    # Leave a small grace period so a session that ends near its lease boundary
    # can shut down normally. These temporary credentials never outlive a session
    # by more than five minutes.
    expiration = int((expires_at + timedelta(minutes=5)).timestamp())
    username = f"{expiration}:{session_id}"
    credential = base64.b64encode(
        hmac.new(secret.encode("utf-8"), username.encode("utf-8"), hashlib.sha1).digest(),
    ).decode("ascii")
    servers.append({
        "urls": settings.webrtc_turn_urls[0],
        "username": username,
        "credential": credential,
    })
    return servers


def to_aiortc_ice_servers(ice_servers: list[dict]):
    from aiortc import RTCIceServer

    parsed = []
    for server in ice_servers:
        urls = server["urls"]
        if isinstance(urls, str):
            urls = [urls]
        parsed.append(RTCIceServer(
            urls=urls,
            username=server.get("username"),
            credential=server.get("credential"),
        ))
    return parsed
