"""Receive a LabGuard file into the managed endpoint folder; never execute it."""
from __future__ import annotations

import hashlib
import os
import re
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from uuid import UUID

ALLOWED_SUFFIXES = {".exe", ".msi", ".msix", ".appx", ".zip"}
MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024
_CAPABILITY = re.compile(r"^[A-Za-z0-9_-]{40,100}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _download_profile() -> Path:
    """Resolve the interactive user's profile when the agent runs as LocalSystem."""
    if os.name == "nt":
        token = None
        environment = None
        try:
            import ctypes
            import win32api
            import win32profile
            import win32ts

            get_console_session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
            get_console_session.restype = ctypes.c_ulong
            session_id = int(get_console_session())
            if session_id not in (0, 0xFFFFFFFF):
                token = win32ts.WTSQueryUserToken(session_id)
                environment = win32profile.CreateEnvironmentBlock(token, False)
                profile = environment.get("USERPROFILE")
                if profile and Path(profile).is_absolute():
                    return Path(profile)
        except Exception:
            # If no interactive session is available, use the service account's
            # profile, matching the existing documented fallback behavior.
            pass
        finally:
            if environment is not None:
                try:
                    win32profile.DestroyEnvironmentBlock(environment)
                except Exception:
                    pass
            if token is not None:
                try:
                    win32api.CloseHandle(token)
                except Exception:
                    pass
    return Path(os.environ.get("USERPROFILE") or Path.home())


def receive_file_delivery(server_url: str, ssl_context: ssl.SSLContext, payload: dict) -> dict:
    required = {"delivery_id", "filename", "file_size", "sha256", "capability", "expires_at"}
    if not isinstance(payload, dict) or set(payload) != required:
        raise ValueError("invalid_offer")
    delivery_id = str(UUID(payload["delivery_id"]))
    filename = payload["filename"]
    if (not isinstance(filename, str) or not filename or len(filename) > 255
            or Path(filename).name != filename or filename in {".", ".."}
            or any(char in filename for char in ("/", "\\", ":", "\x00", "<", ">", '"', "|", "?", "*"))
            or filename.endswith((".", " "))
            or Path(filename).stem.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
            or Path(filename).suffix.lower() not in ALLOWED_SUFFIXES):
        raise ValueError("invalid_filename")
    size, digest, capability = payload["file_size"], payload["sha256"], payload["capability"]
    if type(size) is not int or not 0 < size <= MAX_FILE_BYTES:
        raise ValueError("invalid_size")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ValueError("invalid_digest")
    if not isinstance(capability, str) or not _CAPABILITY.fullmatch(capability):
        raise ValueError("invalid_capability")

    user_profile = _download_profile()
    target_dir = user_profile / "Downloads" / "LabGuard"
    target_dir.mkdir(parents=True, exist_ok=True)
    destination = target_dir / filename
    if destination.exists():
        if not destination.is_file() or destination.is_symlink():
            raise FileExistsError("destination_conflict")
        if destination.stat().st_size != size:
            raise FileExistsError("destination_conflict")
        existing_hash = hashlib.sha256()
        with destination.open("rb") as existing_file:
            while chunk := existing_file.read(1024 * 1024):
                existing_hash.update(chunk)
        existing = existing_hash.hexdigest()
        if existing == digest:
            return {"status": "DELIVERED", "result_code": None, "target_path": str(destination)}
        raise FileExistsError("destination_conflict")

    partial = target_dir / (filename + ".part")
    url = server_url.rstrip("/") + "/api/v1/agent/file-delivery/download"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {capability}"})
    hashed = hashlib.sha256()
    received = 0
    try:
        with urllib.request.urlopen(request, timeout=120, context=ssl_context) as response, partial.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                if received > size or received > MAX_FILE_BYTES:
                    raise ValueError("size_mismatch")
                output.write(chunk)
                hashed.update(chunk)
        if received != size or hashed.hexdigest() != digest:
            raise ValueError("integrity_check_failed")
        os.replace(partial, destination)
    except (OSError, urllib.error.URLError, ValueError):
        partial.unlink(missing_ok=True)
        raise
    return {"status": "DELIVERED", "result_code": None, "target_path": str(destination)}
