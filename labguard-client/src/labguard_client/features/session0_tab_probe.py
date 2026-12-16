"""One-shot, Session 0-only Tab input probe for the Windows service."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from labguard_client.features.software.management import running_as_local_system


def run_session0_tab_probe() -> dict[str, int | str | None]:
    """Send one Tab down/up pair and report only Windows' SendInput count."""
    if os.name != "nt":
        return {
            "session_id": -1,
            "status": "FAILED",
            "send_input_count": 0,
            "error_code": "windows_only",
        }

    session_id = wintypes.DWORD()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    process_id_to_session_id = kernel32.ProcessIdToSessionId
    process_id_to_session_id.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    process_id_to_session_id.restype = wintypes.BOOL
    if not process_id_to_session_id(os.getpid(), ctypes.byref(session_id)):
        return {
            "session_id": -1,
            "status": "FAILED",
            "send_input_count": 0,
            "error_code": "session_detection_failed",
        }
    if session_id.value != 0:
        return {
            "session_id": int(session_id.value),
            "status": "FAILED",
            "send_input_count": 0,
            "error_code": "not_session_0",
        }
    if not running_as_local_system():
        return {
            "session_id": 0,
            "status": "FAILED",
            "send_input_count": 0,
            "error_code": "not_local_system",
        }

    class KeyboardInput(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class MouseInput(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class HardwareInput(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class InputUnion(ctypes.Union):
        # Match the complete Win32 INPUT union so cbSize matches Windows' ABI.
        _fields_ = [
            ("mi", MouseInput),
            ("ki", KeyboardInput),
            ("hi", HardwareInput),
        ]

    class Input(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", InputUnion)]

    key_up = 0x0002
    input_keyboard = 1
    tab_virtual_key = 0x09
    events = (Input * 2)(
        Input(type=input_keyboard, u=InputUnion(ki=KeyboardInput(wVk=tab_virtual_key))),
        Input(
            type=input_keyboard,
            u=InputUnion(ki=KeyboardInput(wVk=tab_virtual_key, dwFlags=key_up)),
        ),
    )

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    send_input = user32.SendInput
    send_input.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
    send_input.restype = wintypes.UINT
    accepted = int(send_input(2, events, ctypes.sizeof(Input)))

    # If Windows accepted key-down but rejected key-up, make one bounded release
    # attempt so the diagnostic cannot leave Tab held in the service desktop.
    if accepted == 1:
        release = Input(
            type=input_keyboard,
            u=InputUnion(ki=KeyboardInput(wVk=tab_virtual_key, dwFlags=key_up)),
        )
        send_input(1, ctypes.byref(release), ctypes.sizeof(Input))

    return {
        "session_id": 0,
        "status": "SUCCEEDED" if accepted == 2 else "FAILED",
        "send_input_count": min(accepted, 2),
        "error_code": None if accepted == 2 else "send_input_incomplete",
    }
