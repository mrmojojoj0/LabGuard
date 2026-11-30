from uuid import uuid4

import pytest
from fastapi import HTTPException

from labguard_server.core.schemas import GuiInteractionDecisionIn, GuiInteractionAction
from labguard_server.features.software.gui_interactions import (
    _valid_cached_response,
    _validate_decision,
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


def _decision(actions):
    return GuiInteractionDecisionIn(
        schema_version=1,
        request_id=uuid4(),
        job_id=uuid4(),
        session_id=uuid4(),
        capture_id="capture-1",
        ui_signature="a" * 64,
        interaction_sequence=actions,
        expected_transition=True,
        status="approved",
    )


def test_human_decision_must_match_captured_control_order():
    snapshot = _snapshot()
    decision = _decision([
        _action(1, "root/0", "Button", "Next", "enabled", "click"),
        _action(2, "root/1", "CheckBox", "Desktop shortcut", "unchecked",
                "set_state", "checked"),
    ])

    with pytest.raises(HTTPException) as error:
        _validate_decision(snapshot, "a" * 64, decision, reason="unfamiliar_ui")

    assert error.value.status_code == 422
    assert error.value.detail["code"] == "gui_interaction_after_transition"


def test_human_decision_rejects_missing_or_stale_controls():
    snapshot = _snapshot()
    incomplete = _decision([
        _action(1, "root/0", "Button", "Next", "enabled", "click"),
    ])
    with pytest.raises(HTTPException) as error:
        _validate_decision(snapshot, "a" * 64, incomplete, reason="unfamiliar_ui")
    assert error.value.detail["code"] == "gui_interaction_sequence_incomplete"

    complete = _decision([
        _action(1, "root/0", "Button", "Next", "enabled", "click"),
        _action(2, "root/1", "CheckBox", "Desktop shortcut", "unchecked",
                "set_state", "checked"),
    ])
    with pytest.raises(HTTPException) as error:
        _validate_decision(snapshot, "b" * 64, complete, reason="unfamiliar_ui")
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "gui_interaction_signature_mismatch"


def test_cached_decision_requires_matching_preconditions():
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
    assert not _valid_cached_response(changed_snapshot, "a" * 64, action)

    disabled_snapshot = _snapshot()
    disabled_snapshot["component_tree"]["children"][1]["enabled"] = False
    assert not _valid_cached_response(disabled_snapshot, "a" * 64, action)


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
