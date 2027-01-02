from __future__ import annotations

from dataclasses import dataclass
import ctypes
import base64
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable
from uuid import uuid4
from labguard_client.features.software.discovery import (
    WingetExecutableNotFound,
    discover_winget_executable,
)

PACKAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
PACKAGE_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")


class PackageManagerUnavailable(RuntimeError):
    pass


class UnsupportedExecutionContext(RuntimeError):
    pass


@dataclass(frozen=True)
class SoftwareJobOffer:
    job_id: str
    action: str
    package_id: str
    package_manager: str
    version: str | None
    installation_scope: str
    source: str
    source_url: str | None
    expires_at: str
    timeout_seconds: int
    installer_filename: str | None = None
    installer_sha256: str | None = None
    gui_package_identity: dict | None = None
    gui_target: dict | None = None

    @classmethod
    def parse(cls, payload: dict) -> "SoftwareJobOffer":
        required = {"job_id", "action", "package_id", "package_manager", "version",
                    "installation_scope", "source", "source_url", "expires_at", "timeout_seconds"}
        if not isinstance(payload, dict) or not required.issubset(payload) or set(payload) - required - {
                "installer_filename", "installer_sha256", "gui_package_identity", "gui_target",
                "verify_inventory"}:
            raise ValueError("Invalid software job fields")
        try:
            from uuid import UUID
            UUID(payload["job_id"])
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("Invalid software job identifier") from exc
        if payload["action"] not in {"INSTALL", "UNINSTALL"}:
            raise ValueError("Unsupported software job action")
        if not isinstance(payload["package_id"], str) or not PACKAGE_ID.fullmatch(payload["package_id"]):
            raise ValueError("Invalid package identifier")
        manager = payload["package_manager"]
        source = payload["source"]
        source_url = payload["source_url"]
        if manager == "WINGET":
            if source != "WINGET_COMMUNITY" or source_url is not None:
                raise ValueError("Invalid WinGet source")
        elif manager == "GUI":
            identity = payload.get("gui_package_identity")
            target = payload.get("gui_target")
            if source_url is not None or not isinstance(identity, dict):
                raise ValueError("Invalid GUI package identity")
            if payload["action"] == "INSTALL":
                if (source != "UPLOADED_INSTALLER" or target is not None
                        or not isinstance(payload.get("installer_filename"), str)
                        or not isinstance(payload.get("installer_sha256"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", payload["installer_sha256"])):
                    raise ValueError("Invalid GUI installer job")
                filename = payload["installer_filename"]
                if (Path(filename).name != filename or filename in {".", ".."}
                        or Path(filename).suffix.lower() not in {".exe", ".msi", ".msix"}
                        or any(char in filename for char in ("/", "\\", ":", "\x00"))):
                    raise ValueError("Invalid GUI installer filename")
            elif (source not in {"REGISTRY_GUI", "REGISTRY_SILENT"} or not isinstance(target, dict)
                  or target.get("entry_key") != payload["package_id"]
                  or not isinstance(target.get("name"), str)
                  or not isinstance(identity.get("display_name"), str)
                  or identity["display_name"].casefold() != target["name"].casefold()
                  or target.get("installation_scope") not in {"MACHINE", "USER"}
                  or target.get("installation_scope") != payload["installation_scope"]
                  or target.get("uninstaller_type") not in {"MSI", "EXE"}
                  or identity.get("operation") != "UNINSTALL"
                  or identity.get("package_id") != payload["package_id"]
                  or identity.get("entry_key") != target.get("entry_key")
                  or str(identity.get("display_name") or "").casefold() != target["name"].casefold()
                  or any(identity.get(field) != target.get(field)
                         for field in ("publisher", "version", "architecture",
                                       "installation_scope", "uninstaller_type"))
                  or payload.get("installer_filename") is not None
                  or payload.get("installer_sha256") is not None):
                raise ValueError("Invalid GUI uninstall target")
            elif source == "REGISTRY_SILENT" and payload["installation_scope"] != "MACHINE":
                raise ValueError("Silent registry uninstall requires machine scope")
        else:
            raise ValueError("Unsupported package manager")
        scope = payload["installation_scope"]
        if scope not in {"MACHINE", "USER"}:
            raise ValueError("Unsupported installation scope")
        version = payload["version"]
        if version is not None and (not isinstance(version, str) or not PACKAGE_VERSION.fullmatch(version)):
            raise ValueError("Invalid package version")
        timeout = payload["timeout_seconds"]
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 60 <= timeout <= 7200:
            raise ValueError("Invalid software job timeout")
        if not isinstance(payload["expires_at"], str) or len(payload["expires_at"]) > 40:
            raise ValueError("Invalid software job expiration")
        try:
            expires = datetime.fromisoformat(payload["expires_at"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Invalid software job expiration") from exc
        if expires.tzinfo is None:
            raise ValueError("Software job expiration must include a timezone")
        return cls(payload["job_id"], payload["action"], payload["package_id"], manager,
                   version, scope, source, source_url, payload["expires_at"], timeout,
                   payload.get("installer_filename"), payload.get("installer_sha256"),
                   payload.get("gui_package_identity"),
                   payload.get("gui_target"))


@dataclass(frozen=True)
class PackageResult:
    returncode: int
    output: str
    timed_out: bool = False
    cancelled: bool = False


def running_as_local_system() -> bool:
    if os.name != "nt":
        return False
    try:
        import win32api
        import win32con
        import win32security
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        current_sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        system_sid = win32security.CreateWellKnownSid(win32security.WinLocalSystemSid, None)
        return (win32security.ConvertSidToStringSid(current_sid).casefold()
                == win32security.ConvertSidToStringSid(system_sid).casefold())
    except (ImportError, OSError, AttributeError):
        return False


def is_administrator() -> bool:
    if os.name != "nt":
        return False
    try:
        import win32api
        import win32con
        import win32security
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        elevation = win32security.GetTokenInformation(token, win32security.TokenElevation)
        return bool(elevation)
    except (ImportError, OSError, AttributeError):
        # Fail closed when Windows cannot determine whether the current token is elevated.
        return False


def running_in_service_session() -> bool:
    """Session 0 has no interactive user's package registrations or profile."""
    if os.name != "nt":
        return False
    try:
        session_id = ctypes.c_ulong()
        kernel32 = ctypes.windll.kernel32
        if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id)):
            return True  # fail closed if Windows cannot determine the session
        return session_id.value == 0
    except (AttributeError, OSError):
        return True


def discover_winget(which: Callable[[str], str | None] = shutil.which,
                    environ: dict[str, str] | None = None) -> str:
    try:
        return discover_winget_executable(which=which, environ=environ)
    except WingetExecutableNotFound as exc:
        raise PackageManagerUnavailable("winget_not_found") from exc


def run_winget_discovery(operation: str, payload: dict, *,
                         which: Callable[[str], str | None] = shutil.which,
                         environ: dict[str, str] | None = None,
                         run=subprocess.run) -> dict[str, str | None]:
    if operation == "SEARCH":
        query = payload.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 128 or "\x00" in query:
            raise ValueError("Invalid WinGet search query")
        args = ["search", "--query", query.strip(), "--source", "winget",
                "--accept-source-agreements", "--disable-interactivity"]
    elif operation == "SHOW":
        package_id = payload.get("package_id")
        if not isinstance(package_id, str) or not PACKAGE_ID.fullmatch(package_id):
            raise ValueError("Invalid WinGet package identifier")
        args = ["show", "--id", package_id, "--exact", "--source", "winget"]
        version = payload.get("version")
        if version is not None:
            if not isinstance(version, str) or not PACKAGE_VERSION.fullmatch(version):
                raise ValueError("Invalid WinGet package version")
            args.extend(["--version", version])
        args.extend(["--accept-source-agreements", "--disable-interactivity"])
    else:
        raise ValueError("Unsupported WinGet discovery operation")

    try:
        executable = discover_winget(which=which, environ=environ)
    except PackageManagerUnavailable:
        return {"version": None, "output": "", "error_code": "winget_unavailable"}

    try:
        version_result = run([executable, "--version"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=15, shell=False)
        client_version = version_result.stdout.strip()[:64] if version_result.returncode == 0 else None
        result = run([executable, *args], capture_output=True, text=True, encoding="utf-8",
                     errors="replace", timeout=60, shell=False)
    except subprocess.TimeoutExpired:
        return {"version": None, "output": "", "error_code": "winget_timeout"}
    except OSError:
        return {"version": None, "output": "", "error_code": "winget_execution_failed"}

    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    if len(output.encode("utf-8")) > 42 * 1024:
        return {"version": client_version, "output": "", "error_code": "winget_output_too_large"}
    if result.returncode != 0:
        if operation == "SEARCH" and re.search(
                r"\bno\s+(?:package|results?|matches)\b", output, re.IGNORECASE):
            return {"version": client_version, "output": "No package found matching input criteria.",
                    "error_code": None}
        if not output:
            output = (f"{operation} exited with code {result.returncode}; "
                      f"WinGet version: {client_version or 'unknown'}; no output was returned.")
        return {"version": client_version, "output": output, "error_code": "winget_command_failed"}
    return {"version": client_version, "output": output, "error_code": None}


def build_command(offer: SoftwareJobOffer, executable: str) -> list[str]:
    if not PACKAGE_ID.fullmatch(offer.package_id):
        raise ValueError("Invalid package identifier")
    if offer.package_manager == "WINGET":
        command = [executable, "install" if offer.action == "INSTALL" else "uninstall",
                   "--id", offer.package_id, "--exact", "--source", "winget",
                   "--disable-interactivity", "--silent"]
        if offer.action == "INSTALL":
            command.extend(["--accept-source-agreements", "--accept-package-agreements"])
            command.extend(["--scope", "machine" if offer.installation_scope == "MACHINE" else "user"])
            if offer.version:
                command.extend(["--version", offer.version])
        else:
            command.extend(["--scope", "machine" if offer.installation_scope == "MACHINE" else "user"])
        return command
    raise ValueError("Unsupported package manager")


def _execute_user_scope_in_active_session(offer: SoftwareJobOffer, *, progress=None,
                                          cancellation_event=None) -> PackageResult:
    """Run only a typed USER-scope WinGet job as the active console user."""
    if os.name != "nt":
        raise UnsupportedExecutionContext("active_user_session_unavailable")
    if offer.action != "UNINSTALL" or offer.package_manager != "WINGET" or offer.installation_scope != "USER":
        raise UnsupportedExecutionContext("unsupported_active_user_operation")
    if cancellation_event is not None and cancellation_event.is_set():
        return PackageResult(1, "", cancelled=True)
    job_handle = process_handle = thread_handle = primary_token = user_token = None
    process_resumed = False
    result_path: Path | None = None
    try:
        import win32con
        import win32event
        import win32job
        import win32process
        import win32profile
        import win32security
        import win32ts

        get_console_session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
        get_console_session.restype = ctypes.c_ulong
        session_id = int(get_console_session())
        if session_id == 0xFFFFFFFF or session_id == 0:
            raise UnsupportedExecutionContext("active_user_session_unavailable")
        user_token = win32ts.WTSQueryUserToken(session_id)
        primary_token = win32security.DuplicateTokenEx(
            user_token, win32security.SecurityImpersonation, win32con.MAXIMUM_ALLOWED,
            win32security.TokenPrimary, None)
        environment = win32profile.CreateEnvironmentBlock(primary_token, False)
        temp_dir = environment.get("TEMP") or environment.get("TMP")
        if not temp_dir:
            raise UnsupportedExecutionContext("active_user_temp_unavailable")
        result_path = Path(temp_dir) / f"LabGuard-Software-{uuid4().hex}.json"
        offer_arg = base64.urlsafe_b64encode(
            json.dumps({"job_id": offer.job_id, "action": offer.action,
                        "package_id": offer.package_id, "package_manager": offer.package_manager,
                        "version": offer.version, "installation_scope": offer.installation_scope,
                        "source": offer.source, "source_url": offer.source_url,
                        "expires_at": offer.expires_at, "timeout_seconds": offer.timeout_seconds},
                       separators=(",", ":")).encode("utf-8")).decode("ascii")
        command = subprocess.list2cmdline([
            sys.executable, "-m", "labguard_client.features.software.user_helper", offer_arg, str(result_path),
        ])
        startup = win32process.STARTUPINFO()
        startup.dwFlags |= win32con.STARTF_USESHOWWINDOW
        startup.wShowWindow = win32con.SW_HIDE
        startup.lpDesktop = r"winsta0\default"
        flags = win32con.CREATE_NO_WINDOW | win32con.CREATE_SUSPENDED | getattr(win32con, "CREATE_UNICODE_ENVIRONMENT", 0)
        process_handle, thread_handle, _pid, _tid = win32process.CreateProcessAsUser(
            primary_token, sys.executable, command, None, None, False, flags,
            environment, temp_dir, startup)
        job_handle = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job_handle, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job_handle, win32job.JobObjectExtendedLimitInformation, info)
        win32job.AssignProcessToJobObject(job_handle, process_handle)
        if cancellation_event is not None and cancellation_event.is_set():
            return PackageResult(1, "", cancelled=True)
        win32process.ResumeThread(thread_handle)
        process_resumed = True
        if progress:
            progress("Running approved uninstall in active user session")
        # Allow bounded inventory scans in addition to the job timeout.
        deadline = time.monotonic() + offer.timeout_seconds + 120
        while True:
            if cancellation_event is not None and cancellation_event.is_set():
                win32process.TerminateProcess(process_handle, 1)
                win32event.WaitForSingleObject(process_handle, 5000)
                return PackageResult(1, "", cancelled=True)
            wait = win32event.WaitForSingleObject(process_handle, 250)
            if wait == win32event.WAIT_OBJECT_0:
                break
            if time.monotonic() >= deadline:
                win32process.TerminateProcess(process_handle, 1)
                win32event.WaitForSingleObject(process_handle, 5000)
                return PackageResult(1, "", timed_out=True)
        helper_exit_code = int(win32process.GetExitCodeProcess(process_handle))
        if helper_exit_code != 0:
            raise PackageManagerUnavailable(f"active_user_helper_exit_{helper_exit_code}")
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
            result = PackageResult(int(payload["returncode"]), sanitize_output(str(payload.get("output", ""))),
                                   bool(payload.get("timed_out")), bool(payload.get("cancelled")))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise PackageManagerUnavailable("active_user_result_unavailable") from exc
        return result
    except (PackageManagerUnavailable, UnsupportedExecutionContext):
        raise
    except Exception as exc:
        raise UnsupportedExecutionContext("active_user_session_unavailable") from exc
    finally:
        if result_path is not None:
            result_path.unlink(missing_ok=True)
        if process_handle is not None and not process_resumed:
            try:
                import win32process
                win32process.TerminateProcess(process_handle, 1)
            except Exception:
                pass
        for handle in (job_handle, thread_handle, process_handle, primary_token, user_token):
            if handle is not None:
                try:
                    handle.Close()
                except Exception:
                    pass


class WingetAdapter:
    discover = staticmethod(discover_winget)
    build_command = staticmethod(lambda offer, executable: build_command(offer, executable))


def sanitize_output(value: str, limit: int = 1000) -> str:
    value = re.sub(r"(?i)(password|token|secret|api[_-]?key)\s*[:=]\s*[^\s,;]+", r"\1=[redacted]", value)
    value = re.sub(r"(?i)(https?://)[^/@\s:]+:[^/@\s]+@", r"\1[redacted]@", value)
    value = "".join(char for char in value if char in "\n\t" or 32 <= ord(char) < 127)
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    return " | ".join(lines[-5:])[:limit]


def execute_package_job(offer: SoftwareJobOffer, *, which: Callable[[str], str | None] = shutil.which,
                        environ: dict[str, str] | None = None,
                        local_system: bool | None = None, administrator: bool | None = None,
                        service_context: bool | None = None,
                        popen=subprocess.Popen, progress: Callable[[str], None] | None = None,
                        cancellation_event=None) -> PackageResult:
    local_system = running_as_local_system() if local_system is None else local_system
    administrator = is_administrator() if administrator is None else administrator
    service_context = running_in_service_session() if service_context is None else service_context
    if offer.installation_scope == "USER" and (local_system or service_context):
        if service_context and local_system and offer.action == "UNINSTALL" and offer.package_manager == "WINGET":
            return _execute_user_scope_in_active_session(offer, progress=progress,
                                                         cancellation_event=cancellation_event)
        raise UnsupportedExecutionContext("user_scope_unavailable_in_service_session")
    if offer.installation_scope == "MACHINE":
        if not service_context:
            raise UnsupportedExecutionContext("privileged_service_unavailable")
        if not local_system:
            if not administrator:
                raise UnsupportedExecutionContext("machine_scope_requires_administrator")
            raise UnsupportedExecutionContext("privileged_service_unavailable")
    if offer.package_manager == "WINGET":
        env = os.environ if environ is None else environ
        executable = discover_winget(which=which, environ=env)
        command = build_command(offer, executable)
    elif (offer.package_manager == "GUI" and offer.action == "UNINSTALL"
          and offer.source == "REGISTRY_SILENT"):
        if offer.installation_scope != "MACHINE" or not isinstance(offer.gui_target, dict):
            raise UnsupportedExecutionContext("silent_registry_uninstall_requires_machine_scope")
        from labguard_client.features.software.inventory import registered_gui_uninstaller

        try:
            registered = registered_gui_uninstaller(
                offer.gui_target, environ=environ, silent=True)
        except RuntimeError as exc:
            raise PackageManagerUnavailable(str(exc)) from exc
        command = [registered.executable, *registered.arguments]
    else:
        raise PackageManagerUnavailable("unsupported_package_manager")
    if cancellation_event is not None and cancellation_event.is_set():
        return PackageResult(1, "", cancelled=True)
    if progress:
        progress("Starting registered silent uninstaller" if offer.source == "REGISTRY_SILENT"
                 else "Starting approved package manager")
    with tempfile.TemporaryFile() as output:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            if cancellation_event is not None and cancellation_event.is_set():
                return PackageResult(1, "", cancelled=True)
            proc = popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                         shell=False, creationflags=flags)
        except PermissionError as exc:
            code = "machine_scope_permission_denied" if offer.installation_scope == "MACHINE" else "user_scope_permission_denied"
            raise UnsupportedExecutionContext(code) from exc
        start = time.monotonic()
        last_progress = 0
        timed_out = False
        cancelled = False
        while proc.poll() is None:
            if cancellation_event is not None and cancellation_event.is_set():
                cancelled = True
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                break
            elapsed = time.monotonic() - start
            if elapsed >= offer.timeout_seconds:
                timed_out = True
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                break
            step = min(90, 10 + int(elapsed / max(1, offer.timeout_seconds) * 75))
            if progress and step > last_progress and elapsed >= 2:
                progress(f"Package manager running ({step}%)")
                last_progress = step
            time.sleep(0.25)
        returncode = proc.wait()
        output.seek(0, os.SEEK_END)
        size = output.tell()
        output.seek(max(0, size - 16 * 1024))
        text = output.read().decode("utf-8", "replace")
    if offer.source == "REGISTRY_SILENT" and returncode == 3010:
        returncode = 0
        text = f"{text}\nUninstall succeeded; Windows requires a restart."
    return PackageResult(returncode, sanitize_output(text), timed_out, cancelled)
