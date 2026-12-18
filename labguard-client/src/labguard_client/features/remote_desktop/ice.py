"""Validate and convert server-provided ICE settings for remote desktop."""
from __future__ import annotations


_STUN_SCHEMES = {"stun", "stuns"}
_TURN_SCHEMES = {"turn", "turns"}


def normalize_ice_server_payload(payload) -> list[dict]:
    if payload is None:
        return []
    if not isinstance(payload, list) or len(payload) > 2:
        raise ValueError("remote_desktop_ice_servers_invalid")

    normalized = []
    for server in payload:
        if not isinstance(server, dict) or set(server) not in (
            {"urls"},
            {"urls", "username", "credential"},
        ):
            raise ValueError("remote_desktop_ice_servers_invalid")
        urls = server["urls"]
        if isinstance(urls, str):
            urls = [urls]
        if not isinstance(urls, list) or len(urls) != 1:
            raise ValueError("remote_desktop_ice_servers_invalid")

        schemes = set()
        for url in urls:
            if (not isinstance(url, str) or len(url) > 512
                    or any(character.isspace() for character in url)):
                raise ValueError("remote_desktop_ice_servers_invalid")
            scheme, separator, address = url.partition(":")
            if not separator or not address or "@" in address or "," in address:
                raise ValueError("remote_desktop_ice_servers_invalid")
            schemes.add(scheme.lower())

        if schemes <= _STUN_SCHEMES and "username" not in server:
            normalized.append({"urls": urls})
            continue
        if (not schemes or not schemes <= _TURN_SCHEMES
                or not isinstance(server.get("username"), str)
                or not server["username"]
                or len(server["username"]) > 256
                or not isinstance(server.get("credential"), str)
                or not server["credential"]
                or len(server["credential"]) > 256):
            raise ValueError("remote_desktop_ice_servers_invalid")
        normalized.append({
            "urls": urls,
            "username": server["username"],
            "credential": server["credential"],
        })
    return normalized


def to_aiortc_ice_servers(payload):
    from aiortc import RTCIceServer

    return [
        RTCIceServer(
            urls=server["urls"],
            username=server.get("username"),
            credential=server.get("credential"),
        )
        for server in normalize_ice_server_payload(payload)
    ]
