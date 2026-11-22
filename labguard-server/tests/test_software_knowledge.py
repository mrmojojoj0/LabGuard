from uuid import uuid4

from labguard_server.schemas import GuiControlObservation, GuiObservationIn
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


def test_gui_state_fingerprint_includes_job_and_full_page_context():
    first = observation()
    second = observation()
    assert _gui_fingerprint(first)[0] != _gui_fingerprint(second)[0]
    second.job_id = first.job_id
    second.page_text = "Choose installation folder"
    assert _gui_fingerprint(first)[0] != _gui_fingerprint(second)[0]
