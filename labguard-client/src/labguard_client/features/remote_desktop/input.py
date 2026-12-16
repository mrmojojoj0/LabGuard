from __future__ import annotations

import base64
import binascii
import ctypes
import io
import math
import os
import re
from ctypes import wintypes
from functools import lru_cache
from typing import Any
from uuid import UUID

_BUTTONS = {"left", "middle", "right"}
MAX_CLIPBOARD_BYTES = 32 * 1024
MAX_CLIPBOARD_BASE64_LENGTH = 4 * ((MAX_CLIPBOARD_BYTES + 2) // 3)
MAX_CURSOR_IMAGE_BYTES = 24 * 1024
MAX_CURSOR_IMAGE_BASE64_LENGTH = 4 * ((MAX_CURSOR_IMAGE_BYTES + 2) // 3)
MAX_CURSOR_IMAGE_DIMENSION = 256
CURSOR_STYLES = {
    "default", "text", "wait", "crosshair", "n-resize", "nesw-resize",
    "ew-resize", "nwse-resize", "move", "not-allowed", "pointer",
    "progress", "help", "ns-resize",
}
_SYSTEM_CURSORS = {
    32512: "default",
    32513: "text",
    32514: "wait",
    32515: "crosshair",
    32642: "nwse-resize",
    32643: "nesw-resize",
    32644: "ew-resize",
    32645: "ns-resize",
    32646: "move",
    32648: "not-allowed",
    32649: "pointer",
    32650: "progress",
    32651: "help",
}
_KEY_CODE_RE = re.compile(
    r"^(?:Key[A-Z]|Digit[0-9]|Numpad[0-9]|"
    r"Numpad(?:Add|Subtract|Multiply|Divide|Decimal|Enter|Equal)|"
    r"F(?:[1-9]|1[0-9]|2[0-4])|"
    r"Arrow(?:Up|Down|Left|Right)|"
    r"Enter|Escape|Backspace|Tab|Space|Delete|Insert|Home|End|"
    r"PageUp|PageDown|ShiftLeft|ShiftRight|ControlLeft|ControlRight|"
    r"AltLeft|AltRight|MetaLeft|MetaRight|CapsLock|NumLock|"
    r"PrintScreen|ScrollLock|Pause|ContextMenu|"
    r"BracketLeft|BracketRight|Backslash|IntlBackslash|Semicolon|Quote|Backquote|"
    r"Comma|Period|Slash|Minus|Equal)$",
)

_FIXED_KEYS = {
    "Enter": 0x0D,
    "Escape": 0x1B,
    "Backspace": 0x08,
    "Tab": 0x09,
    "Space": 0x20,
    "Delete": 0x2E,
    "Insert": 0x2D,
    "Home": 0x24,
    "End": 0x23,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "ArrowLeft": 0x25,
    "ArrowUp": 0x26,
    "ArrowRight": 0x27,
    "ArrowDown": 0x28,
    "ShiftLeft": 0xA0,
    "ShiftRight": 0xA1,
    "ControlLeft": 0xA2,
    "ControlRight": 0xA3,
    "AltLeft": 0xA4,
    "AltRight": 0xA5,
    "MetaLeft": 0x5B,
    "MetaRight": 0x5C,
    "CapsLock": 0x14,
    "NumLock": 0x90,
    "NumpadEnter": 0x0D,
    "NumpadAdd": 0x6B,
    "NumpadSubtract": 0x6D,
    "NumpadMultiply": 0x6A,
    "NumpadDivide": 0x6F,
    "NumpadDecimal": 0x6E,
    "NumpadEqual": 0xBB,
    "IntlBackslash": 0xE2,
    "PrintScreen": 0x2C,
    "ScrollLock": 0x91,
    "Pause": 0x13,
    "ContextMenu": 0x5D,
    "BracketLeft": 0xDB,
    "BracketRight": 0xDD,
    "Backslash": 0xDC,
    "Semicolon": 0xBA,
    "Quote": 0xDE,
    "Backquote": 0xC0,
    "Comma": 0xBC,
    "Period": 0xBE,
    "Slash": 0xBF,
    "Minus": 0xBD,
    "Equal": 0xBB,
}


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and (not isinstance(value, float) or math.isfinite(value))
    )


def validate_remote_input(payload: Any) -> dict[str, Any]:
    if (isinstance(payload, dict) and payload.get("kind") == "clipboard.enabled"
            and set(payload) == {"event_id", "kind", "enabled"}):
        if type(payload["enabled"]) is not bool:
            raise ValueError("remote_input_invalid")
        try:
            UUID(payload["event_id"])
        except (ValueError, TypeError) as exc:
            raise ValueError("remote_input_invalid") from exc
        return payload

    if not isinstance(payload, dict) or not isinstance(payload.get("event_id"), str):
        raise ValueError("remote_input_invalid")
    try:
        UUID(payload["event_id"])
    except ValueError as exc:
        raise ValueError("remote_input_invalid") from exc

    kind = payload.get("kind")
    if kind == "pointer.move" and set(payload) == {"event_id", "kind", "x", "y"}:
        if not (_number(payload["x"]) and _number(payload["y"])
                and 0 <= payload["x"] <= 1 and 0 <= payload["y"] <= 1):
            raise ValueError("remote_input_invalid")
    elif kind == "pointer.button" and set(payload) == {
        "event_id", "kind", "button", "pressed",
    }:
        if (not isinstance(payload["button"], str)
                or payload["button"] not in _BUTTONS
                or type(payload["pressed"]) is not bool):
            raise ValueError("remote_input_invalid")
    elif kind == "pointer.wheel" and set(payload) == {
        "event_id", "kind", "delta_x", "delta_y",
    }:
        if any(type(payload[key]) is not int or abs(payload[key]) > 1200
               for key in ("delta_x", "delta_y")):
            raise ValueError("remote_input_invalid")
    elif kind == "keyboard.key" and set(payload) == {
        "event_id", "kind", "code", "pressed",
    }:
        if (not isinstance(payload["code"], str)
                or not _KEY_CODE_RE.fullmatch(payload["code"])
                or type(payload["pressed"]) is not bool):
            raise ValueError("remote_input_invalid")
    elif kind in {"clipboard.write", "keyboard.text"} and set(payload) == {
        "event_id", "kind", "text_base64",
    }:
        encoded = payload["text_base64"]
        if (not isinstance(encoded, str)
                or len(encoded) > MAX_CLIPBOARD_BASE64_LENGTH):
            raise ValueError("remote_input_invalid")
        try:
            decoded = base64.b64decode(encoded, validate=True)
            decoded.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            raise ValueError("remote_input_invalid") from exc
        if (len(decoded) > MAX_CLIPBOARD_BYTES
                or (kind == "keyboard.text" and not decoded)):
            raise ValueError("remote_input_invalid")
    else:
        raise ValueError("remote_input_invalid")
    return payload


def _virtual_key(code: str) -> int:
    if code.startswith("Key"):
        return ord(code[-1])
    if code.startswith("Digit"):
        return ord(code[-1])
    if code.startswith("Numpad") and code[-1].isdigit():
        return 0x60 + int(code[-1])
    if code.startswith("F"):
        return 0x70 + int(code[1:]) - 1
    try:
        return _FIXED_KEYS[code]
    except KeyError as exc:
        raise ValueError("remote_input_key_unsupported") from exc


def apply_remote_input(payload: Any, *, win32api=None, win32con=None) -> None:
    event = validate_remote_input(payload)
    if event["kind"] == "clipboard.enabled":
        return
    if win32api is None or win32con is None:
        if os.name != "nt":
            raise RuntimeError("remote_input_windows_only")
        import win32api as api
        import win32con as constants
        win32api = api
        win32con = constants

    if event["kind"] == "clipboard.write":
        import win32clipboard

        text = base64.b64decode(event["text_base64"], validate=True).decode("utf-8")
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        finally:
            win32clipboard.CloseClipboard()
        return

    if event["kind"] == "keyboard.text":
        text = base64.b64decode(event["text_base64"], validate=True).decode("utf-8")
        packet_key = getattr(win32con, "VK_PACKET", 0xE7)
        unicode_flag = getattr(win32con, "KEYEVENTF_UNICODE", 0x0004)
        keyup_flag = win32con.KEYEVENTF_KEYUP
        encoded_text = text.encode("utf-16-le")
        for offset in range(0, len(encoded_text), 2):
            code_unit = int.from_bytes(encoded_text[offset:offset + 2], "little")
            win32api.keybd_event(packet_key, code_unit, unicode_flag, 0)
            win32api.keybd_event(
                packet_key,
                code_unit,
                unicode_flag | keyup_flag,
                0,
            )
        return

    if event["kind"] == "pointer.move":
        left = win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
        top = win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
        width = win32api.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN)
        height = win32api.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN)
        if width < 1 or height < 1:
            raise RuntimeError("remote_input_desktop_unavailable")
        win32api.SetCursorPos((
            left + round(event["x"] * (width - 1)),
            top + round(event["y"] * (height - 1)),
        ))
        return

    if event["kind"] == "pointer.button":
        button_flags = {
            "left": (win32con.MOUSEEVENTF_LEFTDOWN, win32con.MOUSEEVENTF_LEFTUP),
            "middle": (win32con.MOUSEEVENTF_MIDDLEDOWN, win32con.MOUSEEVENTF_MIDDLEUP),
            "right": (win32con.MOUSEEVENTF_RIGHTDOWN, win32con.MOUSEEVENTF_RIGHTUP),
        }
        down, up = button_flags[event["button"]]
        win32api.mouse_event(down if event["pressed"] else up, 0, 0, 0, 0)
        return

    if event["kind"] == "pointer.wheel":
        if event["delta_y"]:
            win32api.mouse_event(
                win32con.MOUSEEVENTF_WHEEL, 0, 0, event["delta_y"], 0,
            )
        if event["delta_x"]:
            win32api.mouse_event(
                win32con.MOUSEEVENTF_HWHEEL, 0, 0, event["delta_x"], 0,
            )
        return

    flags = 0
    if event["code"] in {
        "ArrowLeft", "ArrowUp", "ArrowRight", "ArrowDown", "Delete", "Insert",
        "Home", "End", "PageUp", "PageDown", "ControlRight", "AltRight",
        "MetaLeft", "MetaRight", "ContextMenu", "NumpadEnter",
    }:
        flags |= win32con.KEYEVENTF_EXTENDEDKEY
    if not event["pressed"]:
        flags |= win32con.KEYEVENTF_KEYUP
    win32api.keybd_event(_virtual_key(event["code"]), 0, flags, 0)


class _Point(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _CursorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", _Point),
    ]


def _handle_resource_id(resource_id: int) -> wintypes.LPCWSTR:
    return ctypes.cast(ctypes.c_void_p(resource_id), wintypes.LPCWSTR)


@lru_cache(maxsize=1)
def _system_cursor_handles() -> dict[int, str]:
    user32 = ctypes.windll.user32
    user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadCursorW.restype = wintypes.HANDLE
    handles = {}
    for resource_id, style in _SYSTEM_CURSORS.items():
        handle = user32.LoadCursorW(None, _handle_resource_id(resource_id))
        if handle:
            handles[int(handle)] = style
    return handles


@lru_cache(maxsize=32)
def _cursor_image_state(cursor_handle: int) -> dict[str, int | str] | None:
    import win32gui
    import win32ui
    from PIL import Image

    mask_bitmap = None
    color_bitmap = None
    try:
        _, hotspot_x, hotspot_y, mask_bitmap, color_bitmap = (
            win32gui.GetIconInfo(cursor_handle)
        )
        if not color_bitmap:
            return None
        bitmap = win32ui.CreateBitmapFromHandle(color_bitmap)
        bitmap_info = bitmap.GetInfo()
        width = bitmap_info["bmWidth"]
        height = bitmap_info["bmHeight"]
        if (
            bitmap_info["bmBitsPixel"] != 32
            or not 1 <= width <= MAX_CURSOR_IMAGE_DIMENSION
            or not 1 <= height <= MAX_CURSOR_IMAGE_DIMENSION
            or not 0 <= hotspot_x < width
            or not 0 <= hotspot_y < height
        ):
            return None
        pixels = bitmap.GetBitmapBits(True)
        if len(pixels) != width * height * 4:
            return None
        image = Image.frombytes("RGBA", (width, height), pixels, "raw", "BGRA")
        if image.getchannel("A").getbbox() is None:
            return None
        encoded_image = io.BytesIO()
        image.save(encoded_image, format="PNG", optimize=True)
        image_bytes = encoded_image.getvalue()
        if len(image_bytes) > MAX_CURSOR_IMAGE_BYTES:
            return None
        return {
            "image_base64": base64.b64encode(image_bytes).decode("ascii"),
            "hotspot_x": hotspot_x,
            "hotspot_y": hotspot_y,
        }
    finally:
        if mask_bitmap:
            win32gui.DeleteObject(mask_bitmap)
        if color_bitmap:
            win32gui.DeleteObject(color_bitmap)


def get_windows_cursor_state() -> dict[str, int | str]:
    if os.name != "nt":
        return {"cursor": "default"}
    user32 = ctypes.windll.user32
    user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CursorInfo)]
    user32.GetCursorInfo.restype = wintypes.BOOL
    info = _CursorInfo()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetCursorInfo(ctypes.byref(info)):
        return {"cursor": "default"}
    cursor_handle = int(info.hCursor or 0)
    cursor_type = _system_cursor_handles().get(cursor_handle)
    if cursor_type is not None:
        return {"cursor": cursor_type}
    image_state = _cursor_image_state(cursor_handle) if cursor_handle else None
    return {"cursor": "default", **(image_state or {})}


def get_windows_cursor_type() -> str:
    return str(get_windows_cursor_state()["cursor"])


def release_remote_input(pressed_keys: set[str], pressed_buttons: set[str]) -> None:
    if not pressed_keys and not pressed_buttons:
        return
    import win32api
    import win32con

    failures = []
    for code in tuple(pressed_keys):
        try:
            apply_remote_input(
                {"event_id": "00000000-0000-0000-0000-000000000001",
                 "kind": "keyboard.key", "code": code, "pressed": False},
                win32api=win32api, win32con=win32con,
            )
        except Exception:
            failures.append("keyboard")
        finally:
            pressed_keys.discard(code)
    for button in tuple(pressed_buttons):
        try:
            apply_remote_input(
                {"event_id": "00000000-0000-0000-0000-000000000001",
                 "kind": "pointer.button", "button": button, "pressed": False},
                win32api=win32api, win32con=win32con,
            )
        except Exception:
            failures.append("pointer")
        finally:
            pressed_buttons.discard(button)
    if failures:
        raise RuntimeError("remote_input_release_failed")
