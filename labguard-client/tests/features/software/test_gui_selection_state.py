"""Tests and opt-in live diagnostics for installer checkbox state capture.

Run the deterministic tests with:
    python -m pytest labguard-client/tests/features/software/test_gui_selection_state.py

To also inspect the actual Git Setup window, leave it open on the components
page and set LABGUARD_RUN_LIVE_GUI_DIAGNOSTIC=1 before running pytest with -s.
The live check compares the states shown in the user's Git Setup reference.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


_CLIENT_SRC = Path(__file__).resolve().parents[3] / "src"
if str(_CLIENT_SRC) not in sys.path:
    sys.path.insert(0, str(_CLIENT_SRC))
_CLIENT_TOOLS = Path(__file__).resolve().parents[3] / "tools"
if str(_CLIENT_TOOLS) not in sys.path:
    sys.path.insert(0, str(_CLIENT_TOOLS))

from labguard_client.features.software import gui_automation as gui  # noqa: E402
import gui_tester  # noqa: E402


def test_uia_checkbox_toggle_state_is_authoritative_over_legacy_state():
    class Control:
        iface_legacy_iaccessible = SimpleNamespace(CurrentState=0x10)

        @staticmethod
        def get_toggle_state():
            return 0  # UIA says unchecked; legacy accessibility says checked.

    assert gui._selection_state(Control(), "CheckBox") == "unchecked"


def test_gui_tester_uses_the_client_checkbox_state_reader():
    class Control:
        element_info = SimpleNamespace(control_type="CheckBox", class_name="")
        iface_legacy_iaccessible = SimpleNamespace(CurrentState=0x10)
        iface_selection_item = SimpleNamespace(CurrentIsSelected=False)

        @staticmethod
        def get_toggle_state():
            return 0  # The tester must use the same UIA state as production.

    assert gui_tester._selection_state(Control()) == "unchecked"


def test_legacy_checkbox_state_is_fallback_when_uia_toggle_is_unavailable():
    control = SimpleNamespace(
        iface_legacy_iaccessible=SimpleNamespace(CurrentState=0x10)
    )

    assert gui._selection_state(control, "CheckBox") == "checked"


@pytest.mark.parametrize(
    ("raw_state", "expected"),
    [
        (0, "unchecked"),
        (0x10, "checked"),
        (0x20, "indeterminate"),
        (0x10 | 0x100, "checked"),  # Other MSAA flags must not change the result.
    ],
)
def test_legacy_checkbox_state_flags(raw_state: int, expected: str):
    control = SimpleNamespace(
        iface_legacy_iaccessible=SimpleNamespace(CurrentState=raw_state)
    )

    assert gui._selection_state(control, "CheckBox") == expected


@pytest.mark.parametrize(
    ("raw_state", "expected"),
    [(0, "not selected"), (0x10, "selected"), (0x10 | 0x100, "selected")],
)
def test_legacy_radio_state_flags(raw_state: int, expected: str):
    control = SimpleNamespace(
        iface_legacy_iaccessible=SimpleNamespace(CurrentState=raw_state)
    )

    assert gui._selection_state(control, "RadioButton") == expected


def _read_raw(control: Any, path: tuple[str, ...]) -> str:
    try:
        value = control
        for attribute in path:
            value = getattr(value, attribute)
        value = value() if callable(value) else value
        return repr(value)
    except Exception as exc:
        return f"unavailable ({type(exc).__name__})"


def _walk(component: dict[str, Any]):
    if str(component.get("type", "")).casefold() == "checkbox":
        yield component
    for child in component.get("children", []):
        if isinstance(child, dict):
            yield from _walk(child)


_REFERENCE_STATES = {
    "Additional icons": "checked",
    "On the Desktop": "checked",
    "Windows Explorer integration": "checked",
    "Open Git Bash here": "checked",
    "Open Git GUI here": "checked",
    "Git LFS (Large File Support)": "checked",
    "Associate .git* configuration files with the default text editor": "checked",
    "Associate .sh files to be run with Bash": "checked",
    "Check daily for Git for Windows updates": "unchecked",
    "Add a Git Bash Profile to Windows Terminal": "checked",
    "Scalar (Git add-on to manage large-scale repositories)": "checked",
    "Only show new options": "unchecked",
}


@pytest.mark.skipif(
    os.name != "nt" or os.environ.get("LABGUARD_RUN_LIVE_GUI_DIAGNOSTIC") != "1",
    reason="Set LABGUARD_RUN_LIVE_GUI_DIAGNOSTIC=1 on Windows with Git Setup open.",
)
def test_live_git_setup_checkbox_states():
    """Print raw accessibility values and compare against the provided screenshot."""
    from pywinauto import Desktop

    windows = Desktop(backend="uia").windows(visible_only=True)
    git_windows = [
        window for window in windows
        if "git" in str(window.window_text()).casefold()
        and "setup" in str(window.window_text()).casefold()
    ]
    if not git_windows:
        pytest.fail("Git Setup window not found; leave it open on Select Components.")
    if len(git_windows) > 1:
        titles = [str(window.window_text()) for window in git_windows]
        pytest.fail(f"Multiple Git Setup windows found; close extras first: {titles}")

    window = git_windows[0]
    captured = gui.capture_window(window, {})
    components = list(_walk(captured.snapshot.get("component_tree") or {}))
    failures: list[str] = []
    matched_labels: set[str] = set()

    print(f"Git Setup title: {window.window_text()}")
    print(f"Captured components: {captured.snapshot.get('component_count')}")
    for component in components:
        label = str(component.get("text") or component.get("name") or "").strip()
        control = captured.controls.get(str(component.get("control_id")))
        if control is None:
            continue
        raw = {
            "uia_toggle": _read_raw(control, ("get_toggle_state",)),
            "uia_selection": _read_raw(
                control, ("iface_selection_item", "CurrentIsSelected")
            ),
            "legacy_state": _read_raw(
                control, ("iface_legacy_iaccessible", "CurrentState")
            ),
            "native_state": gui._native_inno_toggle_state(control, "checkbox"),
        }
        detected = gui._selection_state(control, "CheckBox")
        captured_state = component.get("selection_state")
        print(
            f"{label!r}: captured={captured_state!r}; live={detected!r}; raw={raw}"
        )

        for expected_label, expected_state in _REFERENCE_STATES.items():
            if expected_label.casefold() not in label.casefold():
                continue
            matched_labels.add(expected_label)
            if captured_state != expected_state:
                failures.append(
                    f"{expected_label}: expected {expected_state}, "
                    f"captured {captured_state}; live={detected}; raw={raw}"
                )

    missing = sorted(set(_REFERENCE_STATES) - matched_labels)
    if missing:
        failures.append(f"Could not match expected checkbox labels: {missing}")
    assert not failures, "\n".join(failures)
