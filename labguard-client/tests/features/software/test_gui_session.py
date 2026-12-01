import hashlib
import socket
import threading

import pytest

from labguard_client import agent
from labguard_client.agent import AgentClient
from labguard_client.features.software import gui_automation, gui_session


class _Process:
    def poll(self):
        return None

    def close(self):
        pass


class _Checkbox:
    def __init__(self):
        self.checked = False

    def is_enabled(self):
        return True

    def get_toggle_state(self):
        return int(self.checked)

    def check(self):
        self.checked = True


def test_worker_rechecks_installer_hash_before_launch(tmp_path, monkeypatch):
    installer = tmp_path / "setup.exe"
    installer.write_bytes(b"approved installer")
    launches = []
    monkeypatch.setattr(
        gui_session, "launch_installer",
        lambda path: launches.append(path) or gui_automation.LaunchedInstaller(42, _Process()),
    )
    state = gui_session._WorkerState({})

    with pytest.raises(gui_automation.GuiAutomationError, match="installer_integrity_check_failed"):
        state.dispatch("launch", {"path": str(installer), "sha256": "0" * 64})
    assert launches == []

    digest = hashlib.sha256(installer.read_bytes()).hexdigest()
    result = state.dispatch("launch", {"path": str(installer), "sha256": digest})
    assert result == {"process_id": 42}
    assert launches == [installer.resolve()]


@pytest.mark.skipif(gui_automation.os.name != "nt", reason="Windows UAC launch behavior")
def test_exe_requiring_elevation_uses_explicit_uac_consent(tmp_path, monkeypatch):
    installer = tmp_path / "setup.exe"
    installer.write_bytes(b"approved installer")
    calls = []

    def require_elevation(*_args, **_kwargs):
        error = OSError("requires elevation")
        error.winerror = 740
        raise error

    monkeypatch.setattr(gui_automation.subprocess, "Popen", require_elevation)
    monkeypatch.setattr(
        gui_automation, "_shell_execute_installer",
        lambda path, verb, *args, **kwargs: (
            calls.append((path, verb)) or gui_automation.LaunchedInstaller(43, _Process())
        ),
    )

    launched = gui_automation.launch_installer(installer)

    assert launched.process_id == 43
    assert calls == [(installer, "runas")]


def test_worker_rejects_stale_actions_and_sets_toggle_state_idempotently(
        tmp_path, monkeypatch):
    installer = tmp_path / "setup.exe"
    installer.write_bytes(b"approved installer")
    checkbox = _Checkbox()
    component = {
        "control_id": "root/0",
        "type": "CheckBox",
        "text": "Desktop shortcut",
        "name": "Desktop shortcut",
        "selection_state": "unchecked",
        "enabled": True,
        "children": [],
    }
    captured = gui_automation.CapturedUI(
        {
            "component_tree": {
                "control_id": "root",
                "type": "Window",
                "text": "Setup",
                "children": [component],
            },
        },
        {"root/0": checkbox},
        "signature-1",
    )
    monkeypatch.setattr(
        gui_session, "launch_installer",
        lambda _path: gui_automation.LaunchedInstaller(42, _Process()),
    )
    monkeypatch.setattr(gui_session, "capture_installer_ui", lambda *_args: captured)
    state = gui_session._WorkerState({})
    digest = hashlib.sha256(installer.read_bytes()).hexdigest()
    state.dispatch("launch", {"path": str(installer), "sha256": digest})
    state.dispatch("capture", {"process_id": 42, "tracked_processes": []})
    action = {
        "control_id": "root/0",
        "control_type": "CheckBox",
        "text": "Desktop shortcut",
        "action": "set_state",
        "desired_state": "checked",
    }

    with pytest.raises(gui_automation.GuiAutomationError, match="interaction_precondition_mismatch"):
        state.dispatch("apply", {"action": action, "signature": "stale-signature"})
    assert not checkbox.checked

    assert state.dispatch("apply", {"action": action, "signature": "signature-1"}) == {
        "changed": True,
    }
    assert checkbox.checked
    assert state.dispatch("apply", {"action": action, "signature": "signature-1"}) == {
        "changed": False,
    }


def test_activity_payload_round_trips_process_identities():
    sample = gui_session._activity_from_payload({
        "cpu_seconds": 1.25,
        "read_bytes": 64,
        "write_bytes": 32,
        "processes": [[42, 1234.5], [43, 1235.5]],
    })

    assert sample == gui_automation.ActivitySample(
        1.25, 64, 32, ((42, 1234.5), (43, 1235.5)),
    )


def test_worker_rpc_correlates_sequential_requests():
    client_socket, worker_socket = socket.socketpair()
    session = object.__new__(gui_session.GuiAutomationSession)
    session._connection = client_socket
    session._reader = client_socket.makefile("rb")
    session._lock = threading.Lock()
    session._sequence = 0
    session._thread_handle = None
    session._process_handle = None
    worker_reader = worker_socket.makefile("rb")
    received = []

    def worker():
        for _ in range(2):
            request = gui_session._read_message(worker_reader)
            received.append(request)
            gui_session._write_message(worker_socket, {
                "id": request["id"],
                "result": {"method": request["method"]},
            })

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert session._request("capture", {}) == {"method": "capture"}
        assert session._request("sample", {}) == {"method": "sample"}
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert [request["id"] for request in received] == [1, 2]
    finally:
        session._close_worker_handles()
        worker_socket.close()


def test_service_resolves_installer_from_active_user_profile(tmp_path, monkeypatch):
    profile = tmp_path / "interactive-user"
    installer_dir = profile / "Downloads" / "LabGuard"
    installer_dir.mkdir(parents=True)
    installer = installer_dir / "setup.exe"
    installer.write_bytes(b"approved installer")
    digest = hashlib.sha256(installer.read_bytes()).hexdigest()
    monkeypatch.setattr(agent, "running_in_service_session", lambda: True)
    monkeypatch.setattr(agent, "active_console_user_profile", lambda: profile)
    offer = type("Offer", (), {
        "installer_filename": installer.name,
        "installer_sha256": digest,
    })()

    assert AgentClient._verified_gui_installer_path(offer) == installer.resolve()
