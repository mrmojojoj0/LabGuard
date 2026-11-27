"""Launch the GUI automation worker in the active interactive Windows session."""
from __future__ import annotations

import base64
import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import UUID

from labguard_client.features.software.management import PackageManagerUnavailable, UnsupportedExecutionContext


def run_gui_worker_in_active_session(config: dict, *, timeout_seconds: int) -> dict:
    if os.name != "nt":
        raise UnsupportedExecutionContext("gui_requires_windows")
    try:
        import win32con
        import win32event
        import win32process
        import win32profile
        import win32security
        import win32ts
    except ImportError as exc:
        raise PackageManagerUnavailable("gui_windows_dependencies_missing") from exc

    session_getter = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    session_getter.restype = ctypes.c_ulong
    session_id = int(session_getter())
    if session_id in (0, 0xFFFFFFFF):
        raise UnsupportedExecutionContext("gui_active_session_unavailable")

    user_token = primary_token = process_handle = thread_handle = None
    environment = None
    result_path = None
    try:
        user_token = win32ts.WTSQueryUserToken(session_id)
        primary_token = win32security.DuplicateTokenEx(user_token,
            win32security.SecurityImpersonation, win32con.MAXIMUM_ALLOWED,
            win32security.TokenPrimary, None)
        environment = win32profile.CreateEnvironmentBlock(primary_token, False)
        user_profile = environment.get("USERPROFILE")
        user_temp = environment.get("TEMP") or environment.get("TMP")
        if not user_profile or not user_temp:
            raise UnsupportedExecutionContext("gui_user_profile_unavailable")

        working_dir = Path(user_profile) / "Downloads" / "LabGuard"
        working_dir.mkdir(parents=True, exist_ok=True)
        job_id = str(UUID(config["job"]["job_id"]))
        worker_dir = Path(user_temp) / "LabGuard-GUI-Workers" / job_id
        worker_dir.mkdir(parents=True, exist_ok=True)
        staged_script = worker_dir / "LabGuard-GUI-Automation.py"
        source_script = Path(__file__).with_name("gui_automation.py")
        if not source_script.is_file():
            raise PackageManagerUnavailable("gui_automation_script_unavailable")
        # A pywin32 Windows service runs under pythonservice.exe, which hosts
        # the service but cannot execute a normal Python script. Use the venv
        # interpreter for the interactive-session worker instead.
        python_executable = Path(sys.prefix) / "Scripts" / "python.exe"
        if not python_executable.is_file():
            raise PackageManagerUnavailable("gui_python_runtime_unavailable")
        shutil.copyfile(source_script, staged_script)

        result_path = Path(user_temp) / f"LabGuard-GUI-{job_id}.json"
        result_path.unlink(missing_ok=True)
        encoded = base64.urlsafe_b64encode(json.dumps(config, separators=(",", ":")).encode("utf-8")).decode("ascii")
        command = subprocess.list2cmdline([str(python_executable), str(staged_script),
            "--worker-json", encoded, "--result-path", str(result_path)])
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = r"winsta0\default"
        flags = getattr(win32con, "CREATE_UNICODE_ENVIRONMENT", 0)
        process_handle, thread_handle, _pid, _tid = win32process.CreateProcessAsUser(
            primary_token, str(python_executable), command, None, None, False, flags,
            environment, str(working_dir), startup)
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            if win32event.WaitForSingleObject(process_handle, 250) == win32event.WAIT_OBJECT_0:
                break
        else:
            win32process.TerminateProcess(process_handle, 1)
            win32event.WaitForSingleObject(process_handle, 5000)
            raise PackageManagerUnavailable("gui_worker_timeout")
        exit_code = int(win32process.GetExitCodeProcess(process_handle))
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            raise PackageManagerUnavailable(f"gui_worker_exit_{exit_code}") from exc
        if not isinstance(result, dict):
            raise PackageManagerUnavailable("gui_worker_result_invalid")
        return result
    except (PackageManagerUnavailable, UnsupportedExecutionContext):
        raise
    except Exception as exc:
        code = getattr(exc, "winerror", None)
        if code == 1314:
            raise UnsupportedExecutionContext("gui_session_privilege_missing") from exc
        if code in (2, 3):
            raise PackageManagerUnavailable("gui_python_runtime_unavailable") from exc
        raise UnsupportedExecutionContext("gui_active_session_launch_failed") from exc
    finally:
        if environment is not None:
            try:
                win32profile.DestroyEnvironmentBlock(environment)
            except Exception:
                pass
        for handle in (thread_handle, process_handle, primary_token, user_token):
            if handle is not None:
                try:
                    handle.Close()
                except Exception:
                    pass
