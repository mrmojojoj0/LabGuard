import base64
from types import SimpleNamespace
from uuid import uuid4

import pytest

from labguard_client.features.remote_desktop.input import (
    apply_remote_input,
    validate_remote_input,
)


def test_unrecognized_windows_cursor_handle_includes_custom_cursor_image(monkeypatch):
    import base64
    import ctypes
    import sys

    from labguard_client.features.remote_desktop import input as remote_input

    cursor_handle = 123456
    image = base64.b64encode(b"\x89PNG\r\n\x1a\nimage").decode("ascii")

    def get_cursor_info(pointer):
        cursor_info = ctypes.cast(
            pointer,
            ctypes.POINTER(remote_input._CursorInfo),
        ).contents
        cursor_info.hCursor = cursor_handle
        return 1

    monkeypatch.setattr(remote_input.os, "name", "nt")
    monkeypatch.setattr(
        remote_input,
        "_system_cursor_handles",
        lambda: {},
    )
    monkeypatch.setattr(
        remote_input,
        "_cursor_image_state",
        lambda handle: {
            "image_base64": image,
            "hotspot_x": 2,
            "hotspot_y": 3,
        } if handle == cursor_handle else None,
    )
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(GetCursorInfo=get_cursor_info)),
        raising=False,
    )

    assert remote_input.get_windows_cursor_state() == {
        "cursor": "default",
        "image_base64": image,
        "hotspot_x": 2,
        "hotspot_y": 3,
    }


def test_remote_input_validation_requires_supported_bounded_messages():
    event = {
        "event_id": str(uuid4()),
        "kind": "pointer.move",
        "x": 0.25,
        "y": 0.75,
    }

    assert validate_remote_input(event) == event
    with pytest.raises(ValueError, match="remote_input_invalid"):
        validate_remote_input({**event, "x": 1.5})
    with pytest.raises(ValueError, match="remote_input_invalid"):
        validate_remote_input({**event, "unexpected": True})


def test_clipboard_input_is_bounded_and_only_accepts_utf8_text():
    event = {
        "event_id": str(uuid4()),
        "kind": "clipboard.write",
        "text_base64": base64.b64encode("hello 🌍".encode()).decode(),
    }

    assert validate_remote_input(event) == event
    with pytest.raises(ValueError, match="remote_input_invalid"):
        validate_remote_input({**event, "text_base64": "not base64!"})
    with pytest.raises(ValueError, match="remote_input_invalid"):
        validate_remote_input({
            **event,
            "text_base64": base64.b64encode(b"x" * (32 * 1024 + 1)).decode(),
        })


def test_keyboard_text_is_bounded_and_injected_as_unicode():
    text = "A\U0001F30D"
    event = {
        "event_id": str(uuid4()),
        "kind": "keyboard.text",
        "text_base64": base64.b64encode(text.encode()).decode(),
    }
    assert validate_remote_input(event) == event
    with pytest.raises(ValueError, match="remote_input_invalid"):
        validate_remote_input({**event, "text_base64": base64.b64encode(b"").decode()})
    with pytest.raises(ValueError, match="remote_input_invalid"):
        validate_remote_input({
            **event,
            "text_base64": base64.b64encode(b"x" * (32 * 1024 + 1)).decode(),
        })

    calls = []
    api = SimpleNamespace(
        keybd_event=lambda key, scan, flags, extra: calls.append(
            (key, scan, flags, extra),
        ),
    )
    constants = SimpleNamespace(
        VK_PACKET=0xE7,
        KEYEVENTF_UNICODE=0x0004,
        KEYEVENTF_KEYUP=0x0002,
    )
    apply_remote_input(event, win32api=api, win32con=constants)

    expected = []
    for code_unit in (0x0041, 0xD83C, 0xDF0D):
        expected.extend([
            (0xE7, code_unit, 0x0004, 0),
            (0xE7, code_unit, 0x0006, 0),
        ])
    assert calls == expected


def test_clipboard_input_writes_unicode_text_to_the_windows_clipboard(monkeypatch):
    import sys

    calls = []
    clipboard = SimpleNamespace(
        OpenClipboard=lambda: calls.append("open"),
        EmptyClipboard=lambda: calls.append("empty"),
        SetClipboardData=lambda format_id, text: calls.append((format_id, text)),
        CloseClipboard=lambda: calls.append("close"),
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", clipboard)
    event = {
        "event_id": str(uuid4()),
        "kind": "clipboard.write",
        "text_base64": base64.b64encode("hello 🌍".encode()).decode(),
    }

    apply_remote_input(
        event,
        win32api=object(),
        win32con=SimpleNamespace(CF_UNICODETEXT=13),
    )

    assert calls == ["open", "empty", (13, "hello 🌍"), "close"]


def test_remote_input_maps_virtual_pointer_coordinates_and_key_codes():
    calls = []
    api = SimpleNamespace(
        GetSystemMetrics=lambda metric: {
            76: -100,
            77: 20,
            78: 1001,
            79: 501,
        }[metric],
        SetCursorPos=lambda position: calls.append(("move", position)),
        keybd_event=lambda key, _scan, flags, _extra: calls.append(
            ("key", key, flags),
        ),
    )
    constants = SimpleNamespace(
        SM_XVIRTUALSCREEN=76,
        SM_YVIRTUALSCREEN=77,
        SM_CXVIRTUALSCREEN=78,
        SM_CYVIRTUALSCREEN=79,
        KEYEVENTF_EXTENDEDKEY=1,
        KEYEVENTF_KEYUP=2,
    )
    apply_remote_input(
        {"event_id": str(uuid4()), "kind": "pointer.move", "x": 1, "y": 0},
        win32api=api,
        win32con=constants,
    )
    apply_remote_input(
        {"event_id": str(uuid4()), "kind": "keyboard.key", "code": "KeyA", "pressed": False},
        win32api=api,
        win32con=constants,
    )
    apply_remote_input(
        {"event_id": str(uuid4()), "kind": "keyboard.key", "code": "NumpadAdd", "pressed": True},
        win32api=api,
        win32con=constants,
    )

    assert calls == [
        ("move", (900, 20)),
        ("key", ord("A"), 2),
        ("key", 0x6B, 0),
    ]
