"""Shared protocol helpers for the Python remote-desktop prototype."""

import hashlib
import hmac
import json
import struct

DEFAULT_PORT = 8765
_FRAME_HEADER = struct.Struct(">I")  # 4-byte big-endian length
MAX_FRAME_BYTES = 20 * 1024 * 1024


def send_message(sock, message: dict) -> None:
    """Send one JSON message as a single line."""
    data = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
    sock.sendall(data)


def read_message(stream) -> dict | None:
    """Read one JSON-line message from a buffered binary stream."""
    line = stream.readline()
    if not line:
        return None
    return json.loads(line.decode("utf-8"))


def auth_key(password: str) -> bytes:
    """Derive the protocol key from a password.

    The service stores only this derived key (as hex) in config.json, never
    the password itself. The stored key is still password-equivalent for
    this protocol, so config.json must stay readable only by SYSTEM/admins.
    """
    return hashlib.sha256(
        b"python-rdp-v1:" + password.encode("utf-8")).digest()


def auth_response_from_key(key: bytes, nonce_hex: str) -> str:
    return hmac.new(key, bytes.fromhex(nonce_hex), hashlib.sha256).hexdigest()


def auth_response(password: str, nonce_hex: str) -> str:
    """Prove knowledge of the password without sending the password itself."""
    return auth_response_from_key(auth_key(password), nonce_hex)


def send_frame(sock, jpeg_bytes: bytes) -> None:
    sock.sendall(_FRAME_HEADER.pack(len(jpeg_bytes)) + jpeg_bytes)


def _read_exact(stream, count: int) -> bytes | None:
    chunks = []
    remaining = count
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(stream) -> bytes | None:
    header = _read_exact(stream, _FRAME_HEADER.size)
    if header is None:
        return None
    (length,) = _FRAME_HEADER.unpack(header)
    if length > MAX_FRAME_BYTES:
        raise ValueError(f"Frame is too large: {length} bytes")
    return _read_exact(stream, length)
