"""Interactive Windows workstation power actions."""
from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes

from labguard_client.core.python_runtime import get_python_executable


def _process_session_id() -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_session_id = kernel32.ProcessIdToSessionId
    get_session_id.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    get_session_id.restype = wintypes.BOOL
    session_id = wintypes.DWORD()
    if not get_session_id(os.getpid(), ctypes.byref(session_id)):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(session_id.value)


def _lock_current_workstation() -> bool:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    lock_workstation = user32.LockWorkStation
    lock_workstation.argtypes = ()
    lock_workstation.restype = wintypes.BOOL
    if not lock_workstation():
        raise ctypes.WinError(ctypes.get_last_error())
    return True


def _lock_active_console_workstation() -> bool:
    """Run LockWorkStation inside the active user's desktop when called as a service."""
    import win32con
    import win32event
    import win32process
    import win32profile
    import win32security
    import win32ts

    get_session_id = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    get_session_id.restype = ctypes.c_ulong
    session_id = int(get_session_id())
    if session_id in (0, 0xFFFFFFFF):
        raise RuntimeError("active_console_session_unavailable")

    user_token = primary_token = environment = None
    process_handle = thread_handle = None
    try:
        user_token = win32ts.WTSQueryUserToken(session_id)
        primary_token = win32security.DuplicateTokenEx(
            user_token,
            win32security.SecurityImpersonation,
            win32con.MAXIMUM_ALLOWED,
            win32security.TokenPrimary,
            None,
        )
        environment = win32profile.CreateEnvironmentBlock(primary_token, False)
        python_executable = get_python_executable()
        command = [str(python_executable), "-m", "labguard_client.features.power"]
        startup = win32process.STARTUPINFO()
        startup.dwFlags |= win32con.STARTF_USESHOWWINDOW
        startup.wShowWindow = win32con.SW_HIDE
        startup.lpDesktop = r"winsta0\default"
        flags = win32con.CREATE_NO_WINDOW | getattr(
            win32con, "CREATE_UNICODE_ENVIRONMENT", 0,
        )
        process_handle, thread_handle, _, _ = win32process.CreateProcessAsUser(
            primary_token,
            command[0],
            subprocess.list2cmdline(command),
            None,
            None,
            False,
            flags,
            environment,
            str(python_executable.parent),
            startup,
        )
        thread_handle.Close()
        thread_handle = None
        if win32event.WaitForSingleObject(process_handle, 10_000) != win32event.WAIT_OBJECT_0:
            try:
                win32process.TerminateProcess(process_handle, 1)
                win32event.WaitForSingleObject(process_handle, 1_000)
            except Exception:
                pass
            return False
        return win32process.GetExitCodeProcess(process_handle) == 0
    finally:
        for handle in (thread_handle, process_handle, primary_token, user_token):
            if handle is not None:
                try:
                    handle.Close()
                except Exception:
                    pass
        if environment is not None:
            try:
                win32profile.DestroyEnvironmentBlock(environment)
            except Exception:
                pass


def lock_workstation() -> bool:
    if os.name != "nt":
        return False
    if _process_session_id() != 0:
        return _lock_current_workstation()
    return _lock_active_console_workstation()


def unlock_workstation() -> str | None:
    if os.name != "nt":
        return "unlock_unavailable"
    return "unlock_requires_user_authentication"

if __name__ == "__main__":
    try:
        raise SystemExit(0 if _lock_current_workstation() else 1)
    except Exception:
        raise SystemExit(1)
