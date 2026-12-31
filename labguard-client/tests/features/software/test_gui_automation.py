from labguard_client.features.software import gui_automation as gui


def test_capture_import_failure_logs_missing_dependency(monkeypatch, caplog):
    import builtins

    original_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "pywinauto":
            raise ModuleNotFoundError("No module named 'comtypes'", name="comtypes")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing_import)

    try:
        gui.capture_installer_ui(1, {})
    except gui.GuiAutomationError as exc:
        assert str(exc) == "pywinauto_unavailable"
    else:
        raise AssertionError("Expected missing GUI automation dependency to fail")

    assert "module=comtypes exception=ModuleNotFoundError" in caplog.text


def test_edit_capture_includes_values_regardless_of_password_metadata():
    from types import SimpleNamespace

    class EditControl:
        def __init__(self, value, is_password):
            self.element_info = SimpleNamespace(
                control_type="Edit", is_password=is_password, name=value,
                automation_id="custom-field", class_name="",
            )
            self.value = value

        def window_text(self):
            return self.value

        def get_value(self):
            return self.value

    for index, is_password in enumerate((True, None)):
        value = f"captured-value-{index}"
        record = gui._component_record(EditControl(value, is_password), f"root/{index}")

        assert record["name"] == value
        assert record["text"] == value
        assert record["value"] == value
        assert "is_password" not in record


def test_edit_capture_does_not_substitute_accessible_name_for_empty_value():
    from types import SimpleNamespace

    class EditControl:
        element_info = SimpleNamespace(control_type="Edit", name="Password")

        def window_text(self):
            return ""

        def get_value(self):
            return ""

        def rectangle(self):
            raise RuntimeError("no bounds")

        def is_visible(self):
            return True

        def is_enabled(self):
            return True

    record = gui._component_record(EditControl(), "root/1")

    assert record["name"] == "Password"
    assert record["text"] == ""
    assert record["value"] == ""


def test_keyboard_fallback_focuses_and_verifies_consecutive_text_fields(monkeypatch):
    import sys
    from types import SimpleNamespace

    keyboard_state = SimpleNamespace(active=None)

    class Keyboard:
        @staticmethod
        def send_keys(keys, **_kwargs):
            if keys == "^a":
                keyboard_state.active.value = ""

        @staticmethod
        def KeyAction(character):
            class Action:
                def run(self):
                    keyboard_state.active.value += character

            return Action()

    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(keyboard=Keyboard))
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(
        GWL_STYLE=-16, ES_PASSWORD=0x20, WM_SETTEXT=12,
    ))
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        GetClassName=lambda _handle: "Edit",
        GetWindowLong=lambda _handle, _index: 0,
        IsWindow=lambda _handle: True,
        SendMessage=lambda *_args: False,
    ))

    class EditControl:
        def __init__(self, *, focus_works):
            self.value = ""
            self.element_info = SimpleNamespace(is_password=None)
            self.handle = 123
            class ValuePattern:
                @property
                def CurrentValue(pattern_self):
                    return self.value

            self.iface_value = ValuePattern()
            self.focus_works = focus_works

        def is_enabled(self):
            return True

        def get_value(self):
            return self.value if self.focus_works else ""

        def set_focus(self):
            if self.focus_works:
                keyboard_state.active = self

        def has_keyboard_focus(self):
            return keyboard_state.active is self

        def click_input(self):
            keyboard_state.active = self

    class Window:
        def is_minimized(self):
            return False

        def set_focus(self):
            pass

    first = EditControl(focus_works=True)
    second = EditControl(focus_works=False)
    for control_id, control, value in (
        ("root/0", first, "first value"),
        ("root/1", second, "second value"),
    ):
        assert gui.apply_interaction_action({
            "action": "set_text",
            "control_type": "Edit",
            "control_id": control_id,
            "text_value": value,
        }, control, Window())

    assert first.value == "first value"
    assert second.value == "second value"


def test_password_fields_use_keyboard_when_programmatic_writes_are_unverifiable(monkeypatch):
    import sys
    from types import SimpleNamespace

    keyboard_state = SimpleNamespace(active=None)
    calls = {"set_value": 0, "send_message": 0}

    class Keyboard:
        @staticmethod
        def send_keys(keys, **_kwargs):
            if keys == "^a":
                keyboard_state.active.value = ""

        @staticmethod
        def KeyAction(character):
            class Action:
                def run(self):
                    keyboard_state.active.value += character

            return Action()

    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(keyboard=Keyboard))
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(
        GWL_STYLE=-16, ES_PASSWORD=0x20, WM_SETTEXT=12,
    ))
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        GetClassName=lambda _handle: "Edit",
        GetWindowLong=lambda _handle, _index: 0x20,
        IsWindow=lambda _handle: True,
        SendMessage=lambda *_args: calls.update(send_message=calls["send_message"] + 1),
    ))

    class PasswordControl:
        element_info = SimpleNamespace(is_password=True)
        handle = 123

        def __init__(self):
            self.value = ""
            self.iface_value = SimpleNamespace(SetValue=self.set_value)

        def is_enabled(self):
            return True

        def get_value(self):
            return None

        def set_value(self, _value):
            calls["set_value"] += 1

        def set_focus(self):
            keyboard_state.active = self

        def has_keyboard_focus(self):
            return keyboard_state.active is self

    first = PasswordControl()
    second = PasswordControl()
    for control_id, control, value in (
        ("root/0", first, "first-password"),
        ("root/1", second, "second-password"),
    ):
        assert gui.apply_interaction_action({
            "action": "set_text",
            "control_type": "Edit",
            "control_id": control_id,
            "text_value": value,
        }, control)

    assert first.value == "first-password"
    assert second.value == "second-password"
    assert calls == {"set_value": 0, "send_message": 0}


def test_password_label_allows_unreadable_password_value_after_keyboard_input(monkeypatch):
    import sys
    from types import SimpleNamespace

    keyboard_state = SimpleNamespace(active=None)

    class Keyboard:
        @staticmethod
        def send_keys(keys, **_kwargs):
            if keys == "^a":
                keyboard_state.active.value = ""

        @staticmethod
        def KeyAction(character):
            class Action:
                def run(self):
                    keyboard_state.active.value += character

            return Action()

    monkeypatch.setitem(sys.modules, "pywinauto", SimpleNamespace(keyboard=Keyboard))
    monkeypatch.setitem(sys.modules, "win32con", SimpleNamespace(
        GWL_STYLE=-16, ES_PASSWORD=0x20, WM_SETTEXT=12,
    ))
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        GetClassName=lambda _handle: "Edit",
        GetWindowLong=lambda _handle, _index: 0,
        IsWindow=lambda _handle: True,
        SendMessage=lambda *_args: False,
    ))

    class PasswordEdit:
        element_info = SimpleNamespace(is_password=False)
        handle = 123
        iface_value = SimpleNamespace(CurrentValue="")

        def __init__(self):
            self.value = ""

        def is_enabled(self):
            return True

        def get_value(self):
            return ""

        def set_focus(self):
            keyboard_state.active = self

        def has_keyboard_focus(self):
            return keyboard_state.active is self

    control = PasswordEdit()
    assert gui.apply_interaction_action({
        "action": "set_text",
        "control_type": "Edit",
        "text_value": "password-value",
    }, control, password_field=True)
    assert control.value == "password-value"


def _snapshot(checkbox_state="unchecked", button_enabled=True):
    return {
        "component_tree": {
            "control_id": "root",
            "type": "Window",
            "text": "Setup",
            "children": [
                {"control_id": "root/0", "type": "Button", "text": "Next",
                 "name": "Next", "enabled": button_enabled, "children": []},
                {"control_id": "root/1", "type": "CheckBox", "text": "Desktop shortcut",
                 "name": "Desktop shortcut", "selection_state": checkbox_state,
                 "enabled": True, "children": []},
            ],
        },
    }


def _response(snapshot, signature, *, expected_transition=True):
    controls = gui.interactive_controls(snapshot["component_tree"])
    return {
        "schema_version": 1,
        "status": "approved",
        "ui_signature": signature,
        "expected_transition": expected_transition,
        "interaction_sequence": [
            {
                **controls[0],
                "sequence": 1,
                "action": "click",
            },
            {
                **controls[1],
                "sequence": 2,
                "desired_state": "checked",
                "action": "set_state",
            },
        ],
    }


def test_signature_tracks_action_preconditions_but_ignores_dynamic_progress():
    identity = {"filename": "setup.exe", "sha256": "a" * 64}
    tree = {
        "type": "Window",
        "text": "Setup v1.2.3",
        "class_name": "Window",
        "automation_id": "",
        "children": [
            {"type": "CheckBox", "text": "Desktop shortcut", "selection_state": "unchecked",
             "enabled": True, "bounds": {"left": 1}, "children": []},
            {"type": "ProgressBar", "text": "", "progress": {"current": 10, "minimum": 0, "maximum": 100},
             "children": []},
        ],
    }
    changed = {
        **tree,
        "text": "Setup v9.8.7",
        "children": [
            {"type": "CheckBox", "text": "Desktop shortcut", "selection_state": "checked",
             "enabled": False, "bounds": {"left": 99}, "children": []},
            {"type": "ProgressBar", "text": "", "progress": {"current": 80, "minimum": 0, "maximum": 100},
             "children": []},
        ],
    }

    signature = gui.create_ui_signature("Setup", identity, tree)

    assert signature == gui.create_ui_signature("Setup", identity, tree)
    dynamic_only = {
        **tree,
        "text": "Setup v9.8.7",
        "children": [
            {**tree["children"][0], "bounds": {"left": 99}},
            {**tree["children"][1], "progress": {"current": 80, "minimum": 0, "maximum": 100}},
        ],
    }
    assert signature == gui.create_ui_signature("Setup", identity, dynamic_only)
    assert signature != gui.create_ui_signature("Setup", identity, changed)
    assert signature != gui.create_ui_signature(
        "Setup", identity, {**tree, "children": [{**tree["children"][0], "text": "Different option"}]},
    )


def test_response_preserves_control_order_and_rejects_stale_or_disabled_controls():
    snapshot = _snapshot()
    signature = gui.create_ui_signature("Setup", {}, snapshot["component_tree"])
    response = _response(snapshot, signature)

    gui.validate_interaction_response(response, snapshot, signature)

    response["interaction_sequence"].reverse()
    try:
        gui.validate_interaction_response(response, snapshot, signature)
    except gui.GuiAutomationError as exc:
        assert str(exc) == "interaction_sequence_order_invalid"
    else:
        raise AssertionError("Reordered actions must be rejected")

    disabled_snapshot = _snapshot(button_enabled=False)
    disabled_signature = gui.create_ui_signature("Setup", {}, disabled_snapshot["component_tree"])
    disabled_response = _response(disabled_snapshot, disabled_signature)
    try:
        gui.validate_interaction_response(disabled_response, disabled_snapshot, disabled_signature)
    except gui.GuiAutomationError as exc:
        assert str(exc) == "disabled_control_action"
    else:
        raise AssertionError("Disabled controls must not be actionable")


def test_response_accepts_only_selected_controls_in_original_order():
    snapshot = _snapshot()
    signature = gui.create_ui_signature("Setup", {}, snapshot["component_tree"])
    checkbox = gui.interactive_controls(snapshot["component_tree"])[1]
    response = {
        "schema_version": 1,
        "status": "approved",
        "ui_signature": signature,
        "expected_transition": False,
        "interaction_sequence": [
            {
                **checkbox,
                "sequence": 1,
                "action": "set_state",
                "desired_state": "checked",
            },
        ],
    }

    gui.validate_interaction_response(response, snapshot, signature)

    response["interaction_sequence"][0]["control_id"] = "missing-control"
    try:
        gui.validate_interaction_response(response, snapshot, signature)
    except gui.GuiAutomationError as exc:
        assert str(exc) == "interaction_control_mismatch"
    else:
        raise AssertionError("Actions for controls outside the capture must be rejected")


def test_checkbox_action_sets_state_idempotently():
    class Checkbox:
        state = "unchecked"

        def is_enabled(self):
            return True

        def get_toggle_state(self):
            return {"unchecked": 0, "checked": 1}[self.state]

        def check(self):
            self.state = "checked"

        def uncheck(self):
            self.state = "unchecked"

    control = Checkbox()
    action = {
        "action": "set_state",
        "control_type": "CheckBox",
        "desired_state": "checked",
    }

    assert gui.apply_interaction_action(action, control)
    assert control.state == "checked"
    assert not gui.apply_interaction_action(action, control)
    assert control.state == "checked"

    control.state = "checked"
    assert not gui.apply_interaction_action(action, control)
    assert control.state == "checked"


def test_button_action_uses_foregrounded_mouse_click(monkeypatch):
    calls = []

    class Button:
        def is_enabled(self):
            return True

        def is_visible(self):
            return True

        def click(self):
            calls.append("uia")

        def click_input(self):
            calls.append("mouse")

    class Window:
        def is_minimized(self):
            return False

        def set_focus(self):
            calls.append("focus")

        def is_active(self):
            return True

    monkeypatch.setattr(gui.time, "sleep", lambda _delay: None)
    assert gui.apply_interaction_action({
        "action": "click",
        "control_type": "Button",
        "text": "Next",
    }, Button(), Window())

    assert calls == ["focus", "mouse"]


def test_wait_detection_activity_and_idle_escalation(monkeypatch):
    monkeypatch.setattr(gui, "IDLE_WARNING_SECONDS", 5)
    monkeypatch.setattr(gui, "USER_INTERACTION_TIMEOUT", 10)
    snapshot = {
        "component_tree": {
            "type": "Window",
            "text": "Setup",
            "children": [{"type": "Text", "text": "Downloading files", "children": []}],
        },
    }

    assert gui.has_wait_keyword(snapshot)
    assert not gui.has_wait_keyword(snapshot, ["installing"])
    tracker = gui.WaitingStateTracker()
    assert tracker.update(0, waiting=True, active=False) == "WAITING"
    assert tracker.update(5, waiting=True, active=False) == "POTENTIALLY_IDLE"
    assert tracker.update(10, waiting=True, active=False) == "USER_INTERACTION_REQUIRED"
    assert tracker.update(12, waiting=True, active=False) == "WAITING"
    assert tracker.update(13, waiting=True, active=True) == "WAITING"
    assert tracker.update(14, waiting=True, active=False) == "WAITING"
    assert gui.has_meaningful_activity(
        gui.ActivitySample(1.0, 100, 100),
        gui.ActivitySample(1.2, 100, 100),
    )
    assert gui.has_meaningful_activity(
        gui.ActivitySample(1.0, 100, 100),
        gui.ActivitySample(1.0, 101, 100),
    )


def test_postcondition_checks_expected_transition():
    assert gui.validate_postcondition("before", "after", True)
    assert not gui.validate_postcondition("same", "same", True)
    assert gui.validate_postcondition("same", "same", False)
