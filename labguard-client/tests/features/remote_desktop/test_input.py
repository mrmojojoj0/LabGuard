from types import SimpleNamespace
from uuid import uuid4

import pytest

from labguard_client.features.remote_desktop.input import (
    apply_remote_input,
    validate_remote_input,
)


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
