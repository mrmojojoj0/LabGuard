import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from labguard_server.core.schemas import (
    GuiActionResultIn,
    GuiInteractionDecisionIn,
    GuiInteractionAction,
    GuiObservationIn,
)
from labguard_server.features.software.gui_interactions import (
    _compact_gui_action_sequence,
    _valid_cached_response,
    _validate_decision,
    gui_log_json,
    gui_ui_fingerprint,
)


def _snapshot():
    return {
        "component_tree": {
            "type": "Window",
            "children": [
                {
                    "control_id": "root/0",
                    "type": "Button",
                    "text": "Next",
                    "enabled": True,
                    "children": [],
                },
                {
                    "control_id": "root/1",
                    "type": "CheckBox",
                    "text": "Desktop shortcut",
                    "selection_state": "unchecked",
                    "enabled": True,
                    "children": [],
                },
            ],
        },
    }


def _action(sequence, control_id, control_type, text, current_state, action, desired_state=None):
    return GuiInteractionAction(
        sequence=sequence,
        control_id=control_id,
        control_type=control_type,
        text=text,
        current_state=current_state,
        action=action,
        desired_state=desired_state,
    )


def _decision(actions, *, expected_transition=True):
    return GuiInteractionDecisionIn(
        schema_version=1,
        request_id=uuid4(),
        job_id=uuid4(),
        session_id=uuid4(),
        capture_id="capture-1",
        ui_signature="a" * 64,
        interaction_sequence=actions,
        expected_transition=expected_transition,
        status="approved",
    )


def test_gui_ui_fingerprint_ignores_automation_ids_but_uses_labels():
    identity = {
        "operation": "INSTALL",
        "package_id": "installer-package",
        "sha256": "a" * 64,
    }

    def snapshot(button_id, checkbox_id, button_label="Next"):
        return {
            "title": "Setup",
            "component_tree": {
                "type": "Window",
                "name": "Setup",
                "children": [
                    {
                        "type": "Button",
                        "text": button_label,
                        "automation_id": button_id,
                        "children": [],
                    },
                    {
                        "type": "CheckBox",
                        "text": "Desktop shortcut",
                        "automation_id": checkbox_id,
                        "children": [],
                    },
                ],
            },
        }

    first = gui_ui_fingerprint(identity, snapshot("next-1", "shortcut-1"))
    changed_ids = gui_ui_fingerprint(identity, snapshot("next-2", "shortcut-2"))
    changed_label = gui_ui_fingerprint(
        identity, snapshot("next-1", "shortcut-1", button_label="Install"))

    assert first == changed_ids
    assert first != changed_label


def test_gui_log_json_preserves_edit_and_typed_values():
    payload = {
        "snapshot": {
            "component_tree": {
                "children": [
                    {"type": "Edit", "value": r"C:\Apps\LabGuard"},
                ],
            },
        },
        "decision": {
            "interaction_sequence": [
                {"control_type": "Edit", "text_value": "installer-input"},
            ],
        },
    }

    assert json.loads(gui_log_json(payload)) == payload


def test_gui_observation_preserves_current_edit_value():
    current_value = r"C:\Apps\LabGuard"
    observation = GuiObservationIn(
        job_id=uuid4(),
        session_id=uuid4(),
        capture_id="capture-1",
        installer_identity={
            "operation": "INSTALL",
            "filename": "setup.exe",
            "sha256": "a" * 64,
        },
        snapshot={
            "component_tree": {
                "type": "Window",
                "children": [{
                    "type": "Edit",
                    "control_id": "root/1",
                    "name": "Installation directory",
                    "text": "",
                    "value": current_value,
                    "children": [],
                }],
            },
        },
        reason="unfamiliar_ui",
    )

    assert observation.snapshot["component_tree"]["children"][0]["value"] == current_value


def test_gui_action_result_preserves_current_edit_value():
    current_value = "current-edit-content"
    result = GuiActionResultIn(
        job_id=uuid4(),
        request_id=uuid4(),
        session_id=uuid4(),
        fingerprint="a" * 64,
        success=True,
        expected_transition=True,
        post_snapshot={
            "component_tree": {
                "type": "Window",
                "children": [{
                    "type": "Edit",
                    "control_id": "root/1",
                    "value": current_value,
                    "children": [],
                }],
            },
        },
    )

    assert result.post_snapshot["component_tree"]["children"][0]["value"] == current_value


def test_human_decision_accepts_selected_controls_only_in_capture_order():
    snapshot = _snapshot()
    decision = _decision([
        _action(1, "root/1", "CheckBox", "Desktop shortcut", "unchecked",
                "set_state", "checked"),
    ], expected_transition=False)

    _validate_decision(snapshot, "a" * 64, decision, reason="unfamiliar_ui")

    out_of_order = _decision([
        _action(1, "root/1", "CheckBox", "Desktop shortcut", "unchecked",
                "set_state", "checked"),
        _action(2, "root/0", "Button", "Next", "enabled", "click"),
    ])
    with pytest.raises(HTTPException) as error:
        _validate_decision(snapshot, "a" * 64, out_of_order, reason="unfamiliar_ui")

    assert error.value.status_code == 422
    assert error.value.detail["code"] == "gui_interaction_control_mismatch"


def test_human_decision_accepts_button_only_and_rejects_stale_signature():
    snapshot = _snapshot()
    button_only = _decision([
        _action(1, "root/0", "Button", "Next", "enabled", "click"),
    ])
    _validate_decision(snapshot, "a" * 64, button_only, reason="unfamiliar_ui")

    complete = _decision([
        _action(1, "root/0", "Button", "Next", "enabled", "click"),
        _action(2, "root/1", "CheckBox", "Desktop shortcut", "unchecked",
                "set_state", "checked"),
    ])
    with pytest.raises(HTTPException) as error:
        _validate_decision(snapshot, "b" * 64, complete, reason="unfamiliar_ui")
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "gui_interaction_signature_mismatch"


def test_cached_decision_is_idempotent_and_rejects_disabled_controls():
    snapshot = _snapshot()
    action = {
        "schema_version": 1,
        "status": "approved",
        "ui_signature": "a" * 64,
        "expected_transition": False,
        "interaction_sequence": [
            {
                "sequence": 1,
                "control_id": "root/0",
                "control_type": "Button",
                "text": "Next",
                "current_state": "enabled",
                "action": "none",
                "desired_state": None,
            },
            {
                "sequence": 2,
                "control_id": "root/1",
                "control_type": "CheckBox",
                "text": "Desktop shortcut",
                "current_state": "unchecked",
                "action": "set_state",
                "desired_state": "checked",
            },
        ],
    }

    assert _valid_cached_response(snapshot, "a" * 64, action)
    changed_snapshot = _snapshot()
    changed_snapshot["component_tree"]["children"][1]["selection_state"] = "checked"
    assert _valid_cached_response(changed_snapshot, "a" * 64, action)

    disabled_snapshot = _snapshot()
    disabled_snapshot["component_tree"]["children"][1]["enabled"] = False
    assert not _valid_cached_response(disabled_snapshot, "a" * 64, action)


def test_cached_decision_accepts_selected_controls_only():
    selected_only = {
        "schema_version": 1,
        "status": "approved",
        "ui_signature": "a" * 64,
        "expected_transition": False,
        "interaction_sequence": [
            {
                "sequence": 1,
                "control_id": "root/1",
                "control_type": "CheckBox",
                "text": "Desktop shortcut",
                "current_state": "unchecked",
                "action": "set_state",
                "desired_state": "checked",
            },
        ],
    }

    assert _valid_cached_response(_snapshot(), "a" * 64, selected_only)


def test_legacy_none_actions_are_removed_before_dispatch():
    action = {
        "interaction_sequence": [
            {"sequence": 1, "control_id": "root/0", "action": "none"},
            {"sequence": 2, "control_id": "root/1", "action": "set_state"},
        ],
    }

    compacted = _compact_gui_action_sequence(action)

    assert compacted["interaction_sequence"] == [
        {"sequence": 1, "control_id": "root/1", "action": "set_state"},
    ]
    assert len(action["interaction_sequence"]) == 2


def test_human_decision_cannot_activate_a_disabled_control():
    snapshot = _snapshot()
    snapshot["component_tree"]["children"][1]["enabled"] = False
    decision = _decision([
        _action(1, "root/0", "Button", "Next", "enabled", "none"),
        _action(2, "root/1", "CheckBox", "Desktop shortcut", "unchecked",
                "set_state", "checked"),
    ])

    with pytest.raises(HTTPException) as error:
        _validate_decision(snapshot, "a" * 64, decision, reason="unfamiliar_ui")

    assert error.value.status_code == 422
    assert error.value.detail["code"] == "gui_interaction_disabled_control"
