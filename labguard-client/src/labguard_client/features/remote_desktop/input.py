from __future__ import annotations

import math
import os
import re
from typing import Any
from uuid import UUID

_BUTTONS = {"left", "middle", "right"}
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
        if payload["button"] not in _BUTTONS or type(payload["pressed"]) is not bool:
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
    if win32api is None or win32con is None:
        if os.name != "nt":
            raise RuntimeError("remote_input_windows_only")
        import win32api as api
        import win32con as constants
        win32api = api
        win32con = constants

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
