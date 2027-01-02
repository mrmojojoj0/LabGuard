from datetime import UTC, datetime, timedelta
import asyncio
import hashlib
import json
import logging
import sys
import subprocess
import threading
import types
from uuid import uuid4

import pytest

from labguard_client.features.software.management import (
    PackageManagerUnavailable, SoftwareJobOffer, UnsupportedExecutionContext,
    build_command, discover_winget, execute_package_job, is_administrator,
    run_winget_discovery,
)
from labguard_client.agent import (
    AgentClient,
    _gui_uninstall_inventory_contains_target,
    _wait_for_gui_uninstall_inventory,
)
from labguard_client.core.identity import DeviceIdentity
from labguard_client.features.software.management import PackageResult


def offer_payload(**overrides):
    value = {
        "job_id": str(uuid4()), "action": "INSTALL", "package_id": "Vendor.App",
        "package_manager": "WINGET", "version": None, "installation_scope": "MACHINE",
        "source": "WINGET_COMMUNITY", "source_url": None,
        "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        "timeout_seconds": 60,
    }
    value.update(overrides)
    return value


def offer(**overrides):
    return SoftwareJobOffer.parse(offer_payload(**overrides))


def test_job_offer_validation_and_fixed_argument_vector():
    parsed = offer()
    command = build_command(parsed, r"C:\Program Files\WindowsApps\winget.exe")
    assert command[:4] == [r"C:\Program Files\WindowsApps\winget.exe", "install", "--id", "Vendor.App"]
    assert "--exact" in command and "--source" in command and "--silent" in command
    with pytest.raises(ValueError):
        offer(package_id="Vendor.App;calc.exe")
    with pytest.raises(ValueError):
        offer(source="arbitrary")


def test_winget_discovery_runs_query_as_a_single_argument_on_the_client(tmp_path):
    local_app_data = tmp_path / "LocalAppData"
    alias = local_app_data / "Microsoft" / "WindowsApps" / "winget.exe"
    alias.parent.mkdir(parents=True)
    alias.touch()
    calls = []

    def run(args, **kwargs):
        calls.append((args, kwargs))
        if args[-1] == "--version":
            return types.SimpleNamespace(returncode=0, stdout="v1.9.0", stderr="")
        return types.SimpleNamespace(returncode=0, stdout="Package results", stderr="")

    result = run_winget_discovery(
        "SEARCH", {"query": 'VLC" & whoami'},
        which=lambda _name: None, environ={"LOCALAPPDATA": str(local_app_data)}, run=run,
    )
    assert result == {"version": "v1.9.0", "output": "Package results", "error_code": None}
    assert calls[1][0][1:4] == ["search", "--query", 'VLC" & whoami']
    assert calls[1][1]["shell"] is False
    assert calls[1][1]["timeout"] == 60


def test_winget_discovery_returns_explicit_unavailable_and_timeout_errors(tmp_path):
    unavailable = run_winget_discovery(
        "SEARCH", {"query": "Firefox"}, which=lambda _name: None, environ={},
    )
    assert unavailable["error_code"] == "winget_unavailable"

    local_app_data = tmp_path / "LocalAppData"
    alias = local_app_data / "Microsoft" / "WindowsApps" / "winget.exe"
    alias.parent.mkdir(parents=True)
    alias.touch()

    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("winget", 60)

    timed_out = run_winget_discovery(
        "SEARCH", {"query": "Firefox"},
        which=lambda _name: None, environ={"LOCALAPPDATA": str(local_app_data)}, run=timeout,
    )
    assert timed_out["error_code"] == "winget_timeout"


@pytest.mark.parametrize(
    ("stdout", "stderr", "expected_output"),
    [
        ("", "Source access failed", "Source access failed"),
        ("", "", "SEARCH exited with code 1; WinGet version: v1.9.0; no output was returned."),
    ],
)
def test_winget_discovery_preserves_command_failure_output(
        tmp_path, stdout, stderr, expected_output):
    local_app_data = tmp_path / "LocalAppData"
    alias = local_app_data / "Microsoft" / "WindowsApps" / "winget.exe"
    alias.parent.mkdir(parents=True)
    alias.touch()

    def run(args, **_kwargs):
        if args[-1] == "--version":
            return types.SimpleNamespace(returncode=0, stdout="v1.9.0", stderr="")
        return types.SimpleNamespace(returncode=1, stdout=stdout, stderr=stderr)

    result = run_winget_discovery(
        "SEARCH", {"query": "Firefox"},
        which=lambda _name: None, environ={"LOCALAPPDATA": str(local_app_data)}, run=run,
    )

    assert result == {
        "version": "v1.9.0", "output": expected_output,
        "error_code": "winget_command_failed",
    }


def test_gui_job_offer_accepts_catalog_and_direct_upload_identities():
    gui = offer_payload(package_manager="GUI", source="UPLOADED_INSTALLER",
        installer_filename="ApprovedSetup.msi", installer_sha256="a" * 64, gui_package_identity={
            "display_name": "Approved App", "publisher": "Vendor"})
    parsed = SoftwareJobOffer.parse(gui)
    assert parsed.installer_filename == "ApprovedSetup.msi"
    assert parsed.gui_package_identity["display_name"] == "Approved App"
    direct_upload = SoftwareJobOffer.parse({**gui, "installer_filename": "Installer.exe",
        "gui_package_identity": {"display_name": "Installer", "publisher": None,
            "verify_inventory": False}})
    assert direct_upload.gui_package_identity["verify_inventory"] is False
    msix_upload = SoftwareJobOffer.parse({**gui, "installer_filename": "ApprovedSetup.msix"})
    assert msix_upload.installer_filename == "ApprovedSetup.msix"
    with pytest.raises(ValueError):
        SoftwareJobOffer.parse({**gui, "installer_filename": "..\\evil.exe"})
    with pytest.raises(ValueError):
        SoftwareJobOffer.parse({**gui, "action": "UNINSTALL"})


def test_gui_uninstall_offer_accepts_exact_registry_target():
    target = {
        "entry_key": "registry-entry-key",
        "name": "Approved App",
        "publisher": "Vendor",
        "installation_scope": "MACHINE",
    }
    parsed = SoftwareJobOffer.parse({
        "job_id": str(uuid4()), "action": "UNINSTALL", "package_id": "registry-entry-key",
        "package_manager": "GUI", "version": None, "installation_scope": "MACHINE",
        "source": "REGISTRY_GUI", "source_url": None,
        "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        "timeout_seconds": 60,
        "gui_package_identity": {"display_name": "Approved App", "publisher": "Vendor"},
        "gui_target": target,
    })
    assert parsed.action == "UNINSTALL"
    assert parsed.gui_target == target


def test_gui_uninstall_inventory_verification_waits_for_delayed_removal(monkeypatch):
    identity = {
        "display_name": "Adobe Illustrator",
        "publisher": "Adobe",
        "version": "26.1",
        "architecture": "x64",
        "installation_scope": "MACHINE",
    }
    installed = {
        "name": "Adobe Illustrator",
        "publisher": "Adobe",
        "version": "26.1",
        "architecture": "x64",
        "installation_scope": "MACHINE",
    }

    class Inventory:
        complete = True

        def __init__(self, entries):
            self.entries = entries

    snapshots = iter([Inventory([installed]), Inventory([])])
    monkeypatch.setattr(
        "labguard_client.agent.collect_software_inventory",
        lambda: next(snapshots),
    )
    monkeypatch.setattr(
        "labguard_client.agent.GUI_UNINSTALL_VERIFICATION_RETRY_SECONDS",
        0,
    )

    result = asyncio.run(_wait_for_gui_uninstall_inventory(identity, timeout_seconds=1))

    assert result.entries == []
    assert not _gui_uninstall_inventory_contains_target(identity, result.entries)


def test_gui_uninstall_inventory_verification_retries_incomplete_scans(monkeypatch):
    identity = {
        "display_name": "Adobe Illustrator",
        "publisher": "Adobe",
        "version": "26.1",
        "architecture": "x64",
        "installation_scope": "MACHINE",
    }

    class Inventory:
        def __init__(self, complete, errors):
            self.complete = complete
            self.errors = errors
            self.entries = []

    snapshots = iter([
        Inventory(False, ["winget_process_error"]),
        Inventory(True, []),
    ])
    calls = []

    def collect():
        calls.append(True)
        return next(snapshots)

    monkeypatch.setattr("labguard_client.agent.collect_software_inventory", collect)
    monkeypatch.setattr(
        "labguard_client.agent.GUI_UNINSTALL_VERIFICATION_RETRY_SECONDS",
        0,
    )

    result = asyncio.run(_wait_for_gui_uninstall_inventory(identity, timeout_seconds=1))

    assert len(calls) == 2
    assert result.complete is True
    assert result.entries == []


def test_gui_uninstall_inventory_verification_does_not_accept_incomplete_scan(
        monkeypatch):
    identity = {"display_name": "Adobe Illustrator"}

    class Inventory:
        complete = False
        errors = ["winget_process_error"]
        entries = []

    monkeypatch.setattr(
        "labguard_client.agent.collect_software_inventory",
        Inventory,
    )

    result = asyncio.run(_wait_for_gui_uninstall_inventory(identity, timeout_seconds=0))

    assert result.complete is False
    assert result.errors == ["winget_process_error"]


def test_gui_uninstall_inventory_verification_stays_bounded(monkeypatch):
    identity = {
        "display_name": "Adobe Illustrator",
        "publisher": "Adobe",
        "version": "26.1",
        "architecture": "x64",
        "installation_scope": "MACHINE",
    }
    installed = {
        "name": "Adobe Illustrator",
        "publisher": "Adobe",
        "version": "26.1",
        "architecture": "x64",
        "installation_scope": "MACHINE",
    }

    class Inventory:
        complete = True
        entries = [installed]

    calls = []

    def collect():
        calls.append(True)
        return Inventory()

    monkeypatch.setattr("labguard_client.agent.collect_software_inventory", collect)

    result = asyncio.run(_wait_for_gui_uninstall_inventory(identity, timeout_seconds=0))

    assert len(calls) == 1
    assert _gui_uninstall_inventory_contains_target(identity, result.entries)


def test_gui_uninstall_diagnostics_are_written_to_separate_local_file(tmp_path):
    identity = DeviceIdentity.ephemeral()
    identity.state_file = tmp_path / "identity.json"
    client = AgentClient("https://server.example.test", identity)
    log_path = tmp_path / "labguard-software-uninstall.log"
    logger_key = hashlib.sha256(str(log_path.resolve()).encode("utf-8")).hexdigest()
    diagnostic_logger = logging.getLogger(
        f"labguard_client.software_uninstall.{logger_key}")
    try:
        client._log_software_uninstall_diagnostic(
            "job-123",
            "inventory_scan",
            {"attempt": 2, "complete": True, "target_present": False},
        )

        record = json.loads(log_path.read_text(encoding="utf-8"))
        assert record["event"] == "inventory_scan"
        assert record["job_id"] == "job-123"
        assert record["details"]["attempt"] == 2
        assert record["details"]["target_present"] is False
    finally:
        for handler in diagnostic_logger.handlers[:]:
            handler.close()
            diagnostic_logger.removeHandler(handler)


def test_package_manager_discovery_uses_known_paths_without_path(tmp_path):
    candidate = tmp_path / "Microsoft" / "WindowsApps" / "winget.exe"
    candidate.parent.mkdir(parents=True)
    candidate.touch()
    winget = discover_winget(which=lambda _name: None, environ={"LOCALAPPDATA": str(tmp_path)})
    assert winget.endswith("WindowsApps\\winget.exe")


def test_winget_execution_can_find_machine_registered_app_installer(tmp_path):
    executable = tmp_path / "Apps" / "WindowsApps" / "Microsoft.DesktopAppInstaller_1.0_x64__8wekyb3d8bbwe" / "winget.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    calls = []

    class Process:
        def __init__(self, args, **_kwargs):
            calls.append(args)
        def poll(self):
            return 0
        def wait(self, **_kwargs):
            return 0

    result = execute_package_job(offer(), local_system=True, administrator=True, service_context=True,
        environ={"ProgramFiles": str(tmp_path / "Apps")}, popen=Process)
    assert result.returncode == 0
    assert calls[0][0] == str(executable)


def test_service_context_rejects_interactive_user_job_and_unprivileged_machine_job():
    with pytest.raises(UnsupportedExecutionContext, match="user_scope"):
        execute_package_job(offer(installation_scope="USER"), local_system=True,
            administrator=True, which=lambda _name: None)
    with pytest.raises(UnsupportedExecutionContext, match="user_scope"):
        execute_package_job(offer(installation_scope="USER"), local_system=False,
            administrator=True, service_context=True, which=lambda _name: None)
    with pytest.raises(UnsupportedExecutionContext, match="privileged_service_unavailable"):
        execute_package_job(offer(), local_system=False, administrator=True,
            service_context=False, which=lambda _name: None)
    with pytest.raises(UnsupportedExecutionContext, match="administrator"):
        execute_package_job(offer(), local_system=False, administrator=False,
            service_context=True, which=lambda _name: None)


def test_local_system_detection_uses_supported_pywin32_sid_conversion(monkeypatch):
    import labguard_client.features.software.management as management

    monkeypatch.setattr(management.os, "name", "nt")
    current_sid = object()
    system_sid = object()
    fake_security = types.SimpleNamespace(
        OpenProcessToken=lambda _process, _access: "token",
        GetTokenInformation=lambda _token, _kind: (current_sid, 0),
        TokenUser=1,
        WinLocalSystemSid=5,
        CreateWellKnownSid=lambda _kind, _domain: system_sid,
        ConvertSidToStringSid=lambda sid: {current_sid: "S-1-5-18", system_sid: "s-1-5-18"}[sid],
    )
    monkeypatch.setitem(sys.modules, "win32api", types.SimpleNamespace(GetCurrentProcess=lambda: "process"))
    monkeypatch.setitem(sys.modules, "win32con", types.SimpleNamespace(TOKEN_QUERY=8))
    monkeypatch.setitem(sys.modules, "win32security", fake_security)

    assert management.running_as_local_system() is True

    fake_security.ConvertSidToStringSid = lambda sid: "S-1-5-21-user" if sid is current_sid else "S-1-5-18"
    assert management.running_as_local_system() is False


def test_operation_calls_mocked_manager_without_shell_and_sanitizes_output():
    calls = []

    class Process:
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))
            kwargs["stdout"].write(b"token=supersecret installed successfully\n")
        def poll(self):
            return 0
        def wait(self, **_kwargs):
            return 0

    result = execute_package_job(offer(), local_system=True, administrator=True, service_context=True,
        which=lambda name: r"C:\trusted\Microsoft\WindowsApps\winget.exe", popen=Process,
        environ={"LOCALAPPDATA": r"C:\trusted"})
    assert result.returncode == 0 and "installed successfully" in result.output
    assert "supersecret" not in result.output
    assert calls[0][1]["shell"] is False
    assert isinstance(calls[0][0], list)


def test_user_scope_runs_only_in_interactive_context_and_permission_errors_are_clear():
    class Process:
        def __init__(self, _args, **_kwargs):
            pass
        def poll(self):
            return 0
        def wait(self, **_kwargs):
            return 0

    user_offer = offer(installation_scope="USER")
    result = execute_package_job(user_offer, local_system=False, administrator=False,
        service_context=False, which=lambda _name: r"C:\trusted\Microsoft\WindowsApps\winget.exe",
        environ={"LOCALAPPDATA": r"C:\trusted"}, popen=Process)
    assert result.returncode == 0

    with pytest.raises(UnsupportedExecutionContext, match="machine_scope_permission_denied"):
        execute_package_job(offer(), local_system=True, administrator=True, service_context=True,
            which=lambda _name: r"C:\trusted\Microsoft\WindowsApps\winget.exe",
            environ={"LOCALAPPDATA": r"C:\trusted"}, popen=lambda *_args, **_kwargs: (_ for _ in ()).throw(PermissionError()))


def test_package_execution_timeout_and_cancellation_are_reported(monkeypatch):
    class Process:
        terminated = False
        killed = False
        def __init__(self, *_args, **_kwargs):
            pass
        def poll(self):
            return None
        def terminate(self):
            self.terminated = True
        def kill(self):
            self.killed = True
        def wait(self, **_kwargs):
            return -1

    cancelled = threading.Event()
    cancelled.set()
    first = execute_package_job(offer(), local_system=True, administrator=True, service_context=True,
        which=lambda _name: r"C:\trusted\Microsoft\WindowsApps\winget.exe",
        environ={"LOCALAPPDATA": r"C:\trusted"}, popen=Process, cancellation_event=cancelled)
    assert first.cancelled is True

    ticks = iter([0.0, 61.0])
    monkeypatch.setattr("labguard_client.features.software.management.time.monotonic", lambda: next(ticks))
    timeout = execute_package_job(offer(), local_system=True, administrator=True, service_context=True,
        which=lambda _name: r"C:\trusted\Microsoft\WindowsApps\winget.exe",
        environ={"LOCALAPPDATA": r"C:\trusted"}, popen=Process)
    assert timeout.timed_out is True


def test_windows_administrator_token_check_and_access_denied_fail_closed(monkeypatch):
    monkeypatch.setattr("labguard_client.features.software.management.os.name", "nt")
    api = types.SimpleNamespace(GetCurrentProcess=lambda: object())
    con = types.SimpleNamespace(TOKEN_QUERY=1)
    security = types.SimpleNamespace(
        OpenProcessToken=lambda *_args: "token",
        GetTokenInformation=lambda *_args: {"TokenIsElevated": 1},
        TokenElevation="TokenElevation",
    )
    monkeypatch.setitem(sys.modules, "win32api", api)
    monkeypatch.setitem(sys.modules, "win32con", con)
    monkeypatch.setitem(sys.modules, "win32security", security)
    assert is_administrator() is True

    def denied(*_args):
        raise OSError("access denied")
    security.OpenProcessToken = denied
    assert is_administrator() is False


def test_reconnected_running_job_is_reported_unknown_without_reexecution(tmp_path, monkeypatch):
    identity = DeviceIdentity.ephemeral()
    identity.state_file = tmp_path / "identity.json"
    client = AgentClient("https://server.example.test", identity)
    job_id = str(uuid4())
    (tmp_path / "software-jobs.json").write_text(json.dumps({
        "version": 1, "jobs": {job_id: {"status": "RUNNING"}},
    }), encoding="utf-8")
    sent = []

    async def send(_ws, event_type, payload, _pending, _lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    monkeypatch.setattr(client, "_send_session_event", send)
    event = offer_payload(job_id=job_id)
    asyncio.run(client._run_software_job(event, object(), {}, asyncio.Lock()))
    saved = json.loads((tmp_path / "software-jobs.json").read_text(encoding="utf-8"))["jobs"][job_id]
    assert saved["result_code"] == "agent_restart_result_unknown"
    assert sent[0][0] == "client.job.failed"


def test_expired_offer_uses_server_clock_and_does_not_start_when_server_rejects(tmp_path, monkeypatch):
    identity = DeviceIdentity.ephemeral()
    identity.state_file = tmp_path / "identity.json"
    client = AgentClient("https://server.example.test", identity)
    sent = []

    async def send(_ws, event_type, payload, _pending, _lock):
        sent.append((event_type, payload))
        return {"accepted": False, "reason": "job_expired", "status": "EXPIRED"}

    monkeypatch.setattr(client, "_send_session_event", send)
    event = offer_payload(expires_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    asyncio.run(client._run_software_job(event, object(), {}, asyncio.Lock()))

    assert sent == [("client.job.accepted", {"job_id": event["job_id"]})]
    assert client._load_job_journal()[event["job_id"]] == {"status": "EXPIRED"}


def test_job_reports_lifecycle_and_requires_inventory_verification(tmp_path, monkeypatch):
    identity = DeviceIdentity.ephemeral()
    identity.state_file = tmp_path / "identity.json"
    client = AgentClient("https://server.example.test", identity)
    sent = []

    async def send(_ws, event_type, payload, _pending, _lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    async def inventory(*_args, **_kwargs):
        return True

    class Collected:
        complete = True
        entries = [{"package_id": "Vendor.App", "source": "WINGET"}]

    monkeypatch.setattr(client, "_send_session_event", send)
    monkeypatch.setattr(client, "_collect_and_send_software_inventory", inventory)
    monkeypatch.setattr("labguard_client.agent.collect_software_inventory", lambda: Collected())
    def execute(*_args, **kwargs):
        kwargs["progress"]("Downloading approved package")
        return PackageResult(0, "installed")
    monkeypatch.setattr("labguard_client.agent.execute_package_job", execute)
    asyncio.run(client._run_software_job(offer_payload(), object(), {}, asyncio.Lock()))
    types = [event_type for event_type, _ in sent]
    assert types[:2] == ["client.job.accepted", "client.job.started"]
    assert "client.job.progress" in types
    assert types[-1] == "client.job.completed"
    assert sent[-1][1]["result_code"] == "verified_success"


@pytest.mark.parametrize("complete, expected", [(True, "verified_success"), (False, "inventory_verification_failed")])
def test_uninstall_success_requires_complete_fresh_inventory(tmp_path, monkeypatch, complete, expected):
    identity = DeviceIdentity.ephemeral()
    identity.state_file = tmp_path / "identity.json"
    client = AgentClient("https://server.example.test", identity)
    sent = []

    async def send(_ws, event_type, payload, _pending, _lock):
        sent.append((event_type, payload))
        return {"accepted": True}

    async def inventory(*_args, **_kwargs):
        return True

    class Collected:
        entries = []
        errors = []
    collected = Collected()
    collected.complete = complete
    collected.errors = [] if complete else ["winget_command_failed"]

    monkeypatch.setattr(client, "_send_session_event", send)
    monkeypatch.setattr(client, "_collect_and_send_software_inventory", inventory)
    monkeypatch.setattr("labguard_client.agent.collect_software_inventory", lambda: collected)
    monkeypatch.setattr("labguard_client.agent.execute_package_job", lambda *_args, **_kwargs: PackageResult(0, "removed"))
    asyncio.run(client._run_software_job(offer_payload(action="UNINSTALL"), object(), {}, asyncio.Lock()))
    terminal = sent[-1][1]
    assert terminal["result_code"] == expected
    assert sent[-1][0] == ("client.job.completed" if complete else "client.job.failed")
