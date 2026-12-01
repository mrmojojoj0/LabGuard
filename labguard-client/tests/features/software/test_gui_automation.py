from labguard_client.features.software import gui_automation as gui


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
