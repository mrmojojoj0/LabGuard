from uuid import uuid4

from labguard_server.core.schemas import GuiControlObservation, GuiObservationIn
from labguard_server.software_knowledge import _gui_fingerprint, _validate_gui_action


def observation(operation="INSTALL", label="Install"):
    return GuiObservationIn(job_id=uuid4(), operation=operation, package_id="Publisher.App",
        installer_identity="setup.exe", window_title="Setup", page_text="Ready to install",
        controls=[GuiControlObservation(control_id="c4", control_type="Button",
            label=label, enabled=True)])


def test_gui_action_revalidates_control_and_operation_specific_button():
    install_page = observation("INSTALL", "Install")
    assert _validate_gui_action({"kind": "CLICK", "control_id": "c4",
        "control_type": "Button", "label": "Install"}, install_page)
    assert _validate_gui_action({"kind": "CLICK", "control_id": "c4",
        "control_type": "Button", "label": "Yes"}, install_page) is None
    uninstall_page = observation("UNINSTALL", "Install")
    assert _validate_gui_action({"kind": "CLICK", "control_id": "c4",
        "control_type": "Button", "label": "Install"}, uninstall_page) is None
    uninstall_page = observation("UNINSTALL", "Next")
    assert _validate_gui_action({"kind": "CLICK", "control_id": "c4",
        "control_type": "Button", "label": "Next"}, uninstall_page) is None
    uninstall_page = observation("UNINSTALL", "Uninstall")
    assert _validate_gui_action({"kind": "CLICK", "control_id": "c4",
        "control_type": "Button", "label": "Uninstall"}, uninstall_page) == {
            "kind": "CLICK", "actions": [{"control_id": "c4",
                "control_type": "Button", "label": "Uninstall"}]}


def test_gui_action_rejects_descriptive_text_instead_of_exact_control_label():
    license_page = observation("INSTALL", "I Agree")
    assert _validate_gui_action({
        "kind": "CLICK",
        "control_id": "c4",
        "control_type": "Button",
        "label": "If you accept the terms of the agreement, click I Agree to continue.",
        "reason": "License consent",
    }, license_page) is None


def test_gui_action_accepts_ordered_safe_toggle_and_button_sequence():
    page = observation()
    page.controls = [
        GuiControlObservation(control_id="c4", control_type="CheckBox",
            label="Adds Copilot to PATH and downloads about 132 MB from GitHub after Visual Studio Code is installed.",
            enabled=True, selected=False),
        GuiControlObservation(control_id="c5", control_type="RadioButton",
            label="I accept the agreement", enabled=True, selected=False),
        GuiControlObservation(control_id="c6", control_type="Button",
            label="Install", enabled=True),
    ]
    assert _validate_gui_action({"kind": "CLICK", "actions": [
        {"control_id": "c4", "control_type": "CheckBox",
            "label": "Adds Copilot to PATH and downloads about 132 MB from GitHub after Visual Studio Code is installed.",
            "selected": True},
        {"control_id": "c5", "control_type": "RadioButton",
            "label": "I accept the agreement", "selected": True},
        {"control_id": "c6", "control_type": "Button", "label": "Install"},
    ]}, page) == {"kind": "CLICK", "actions": [
        {"control_id": "c4", "control_type": "CheckBox",
            "label": "Adds Copilot to PATH and downloads about 132 MB from GitHub after Visual Studio Code is installed.",
            "selected": True},
        {"control_id": "c5", "control_type": "RadioButton",
            "label": "I accept the agreement", "selected": True},
        {"control_id": "c6", "control_type": "Button", "label": "Install"},
    ]}


def test_gui_action_rejects_text_controls_and_unapproved_or_selected_toggles():
    page = observation()
    page.controls = [
        GuiControlObservation(control_id="c4", control_type="Text",
            label="Add Vendor.App to PATH", enabled=True),
    ]
    assert _validate_gui_action({"kind": "CLICK", "actions": [
        {"control_id": "c4", "control_type": "Text",
            "label": "Add Vendor.App to PATH"},
    ]}, page) is None

    page.controls = [
        GuiControlObservation(control_id="c4", control_type="CheckBox",
            label="Install additional toolbar", enabled=True, selected=False),
    ]
    assert _validate_gui_action({"kind": "CLICK", "actions": [
        {"control_id": "c4", "control_type": "CheckBox",
            "label": "Install additional toolbar", "selected": True},
    ]}, page) is None
    page.controls[0].label = "Adds Copilot to PATH and downloads about 132 MB from GitHub after Visual Studio Code is installed."
    page.controls[0].selected = True
    assert _validate_gui_action({"kind": "CLICK", "actions": [
        {"control_id": "c4", "control_type": "CheckBox",
            "label": "Adds Copilot to PATH and downloads about 132 MB from GitHub after Visual Studio Code is installed.",
            "selected": True},
    ]}, page) is None


def test_gui_action_sequence_allows_only_one_final_navigation_button():
    page = observation()
    page.controls = [
        GuiControlObservation(control_id="c4", control_type="Button",
            label="Next", enabled=True),
        GuiControlObservation(control_id="c5", control_type="Button",
            label="Install", enabled=True),
    ]
    assert _validate_gui_action({"kind": "CLICK", "actions": [
        {"control_id": "c4", "control_type": "Button", "label": "Next"},
        {"control_id": "c5", "control_type": "Button", "label": "Install"},
    ]}, page) is None


def test_gui_state_fingerprint_includes_job_and_full_page_context():
    first = observation()
    second = observation()
    assert _gui_fingerprint(first)[0] != _gui_fingerprint(second)[0]
    second.job_id = first.job_id
    second.page_text = "Choose installation folder"
    assert _gui_fingerprint(first)[0] != _gui_fingerprint(second)[0]
