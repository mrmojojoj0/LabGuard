"""
Windows service wrapper: the "real AnyDesk way" for UAC access.

Why a service at all? A service runs as LocalSystem, but in isolated
Session 0, where it cannot see anyone's screen. So this service does NOT
capture the screen itself. Instead it launches host.py as LocalSystem
*inside the active console session* (by duplicating winlogon.exe's token,
the same trick AnyDesk/TeamViewer-style agents use). That agent can follow
Windows to the UAC secure desktop, so prompts become visible and clickable
without weakening UAC (no PromptOnSecureDesktop registry change needed).

Setup (in an Administrator PowerShell, in this folder):

    pip install -r requirements.txt
    python -m pywin32_postinstall -install
    python service.py setup                 # set password, writes config.json
    python service.py --startup auto install
    python service.py start

Manage / remove:

    python service.py stop
    python service.py remove

Logs: service.log (this wrapper) and host.log (the agent) in this folder.
config.json holds only a derived password key, never the password, and
setup restricts it to SYSTEM + Administrators. It is still
password-equivalent for this protocol, so keep it that way.

Note: still a trusted-network prototype. Frames/keystrokes are not
encrypted yet, so use it on your own Wi-Fi or Tailscale, never port-forward.
"""

import ctypes
import getpass
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes

from common import DEFAULT_PORT, auth_key
from win_desktop import is_admin

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
SERVICE_LOG = os.path.join(HERE, "service.log")
HOST_LOG = os.path.join(HERE, "host.log")
HOST_SCRIPT = os.path.join(HERE, "host.py")

try:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
except ImportError:  # not on Windows, or pywin32 not installed yet
    servicemanager = win32event = win32service = win32serviceutil = None


def log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        with open(SERVICE_LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    if servicemanager is not None:
        try:
            servicemanager.LogInfoMsg(f"PythonRdpHost: {message}")
        except Exception:
            pass


# --------------------------------------------------------------------------
# Setup: write config.json (derived key only, ACL'd to SYSTEM + Admins)
# --------------------------------------------------------------------------

def create_config(path: str, password: str, port: int = DEFAULT_PORT) -> None:
    # Record the real python.exe now, while setup runs under it. Inside the
    # service, sys.executable is pythonservice.exe, which cannot run host.py.
    data = {"password_hash": auth_key(password).hex(), "port": port,
            "python_exe": sys.executable}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")


def restrict_config_acl(path: str) -> bool:
    """Only LocalSystem (S-1-5-18) and Administrators (S-1-5-32-544)."""
    result = subprocess.run(
        ["icacls", path, "/inheritance:r",
         "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F"],
        capture_output=True, text=True)
    return result.returncode == 0


def run_setup() -> int:
    if os.name != "nt":
        print("The service is Windows-only.")
        return 1
    if not is_admin():
        print("Run this from an Administrator PowerShell.")
        return 1
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    if not os.path.abspath(HERE).lower().startswith(
            os.path.abspath(program_files).lower()):
        print("Warning: this folder is not under Program Files. The "
              "service runs these scripts as LocalSystem, so anyone who "
              "can edit them gets SYSTEM. Move the folder to e.g. "
              r"C:\Program Files\PythonRDP before installing for real.")
    password = getpass.getpass("Set the remote-access password: ")
    if len(password) < 12:
        print("Use a password of at least 12 characters: this service "
              "listens all the time and gives full control of the PC.")
        return 1
    if getpass.getpass("Repeat it: ") != password:
        print("Passwords do not match.")
        return 1
    create_config(CONFIG_PATH, password)
    if restrict_config_acl(CONFIG_PATH):
        print(f"Wrote {CONFIG_PATH} (SYSTEM + Administrators only).")
    else:
        print(f"Wrote {CONFIG_PATH}, but could not restrict its ACL. "
              "Restrict it manually before starting the service.")
    print("Next:\n"
          "  python service.py --startup auto install\n"
          "  python service.py start")
    return 0


# --------------------------------------------------------------------------
# Launching the agent as LocalSystem in the active console session (ctypes)
# --------------------------------------------------------------------------

_PROCESS_QUERY_INFORMATION = 0x0400
_TOKEN_ASSIGN_PRIMARY = 0x0001
_TOKEN_DUPLICATE = 0x0002
_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_PRIVILEGES = 0x0020
_TOKEN_ALL_ACCESS = 0x000F01FF
_SECURITY_IMPERSONATION = 2
_TOKEN_PRIMARY = 1
_CREATE_NO_WINDOW = 0x08000000
_STARTF_USESHOWWINDOW = 0x00000001
_SW_HIDE = 0
_STILL_ACTIVE = 259
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_SESSION = 0xFFFFFFFF


class _Luid(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _LuidAndAttributes(ctypes.Structure):
    _fields_ = [("Luid", _Luid), ("Attributes", wintypes.DWORD)]


class _TokenPrivileges(ctypes.Structure):
    _fields_ = [("PrivilegeCount", wintypes.DWORD),
                ("Privileges", _LuidAndAttributes * 1)]


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260)]


class _StartupInfoW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD),
                ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD),
                ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
                ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE),
                ("hStdError", wintypes.HANDLE)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE),
                ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD),
                ("dwThreadId", wintypes.DWORD)]


# Load with use_last_error so _win_error() reports the real error code, and
# declare prototypes: without them ctypes passes/returns HANDLEs as 32-bit
# ints, truncating them on 64-bit Windows (GetCurrentProcess() is the
# pseudo-handle -1, which became an invalid handle and made
# OpenProcessToken fail with a misleading "error 0").
if os.name == "nt":
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    _kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    _kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPWSTR, wintypes.LPWSTR, ctypes.POINTER(_Luid)]
    _advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
    _advapi32.AdjustTokenPrivileges.argtypes = [wintypes.HANDLE, wintypes.BOOL, ctypes.POINTER(_TokenPrivileges), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    _advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL
    _advapi32.DuplicateTokenEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    _advapi32.CreateProcessAsUserW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPWSTR, ctypes.POINTER(_StartupInfoW), ctypes.POINTER(_ProcessInformation)]
    _advapi32.CreateProcessAsUserW.restype = wintypes.BOOL
else:
    _kernel32 = _advapi32 = None


def _win_error(what: str) -> OSError:
    return OSError(ctypes.get_last_error(),
                   f"{what} failed (error {ctypes.get_last_error()})")


def _enable_privileges(names) -> None:
    advapi32 = _advapi32
    kernel32 = _kernel32
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(),
            _TOKEN_ADJUST_PRIVILEGES | _TOKEN_QUERY, ctypes.byref(token)):
        raise _win_error("OpenProcessToken(self)")
    try:
        for name in names:
            luid = _Luid()
            if not advapi32.LookupPrivilegeValueW(
                    None, name, ctypes.byref(luid)):
                raise _win_error(f"LookupPrivilegeValue({name})")
            privs = _TokenPrivileges()
            privs.PrivilegeCount = 1
            privs.Privileges[0].Luid = luid
            privs.Privileges[0].Attributes = 0x00000002  # SE_PRIVILEGE_ENABLED
            if not advapi32.AdjustTokenPrivileges(
                    token, False, ctypes.byref(privs),
                    ctypes.sizeof(privs), None, None):
                raise _win_error(f"AdjustTokenPrivileges({name})")
            if ctypes.get_last_error() == 1300:  # ERROR_NOT_ALL_ASSIGNED
                log(f"Privilege {name} not assigned to the service account; "
                    "continuing anyway.")
    finally:
        kernel32.CloseHandle(token)


def _active_session_id() -> int:
    return _kernel32.WTSGetActiveConsoleSessionId()


def _find_winlogon_pid(session_id: int):
    """winlogon.exe runs as LocalSystem in every interactive session."""
    kernel32 = _kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        raise _win_error("CreateToolhelp32Snapshot")
    try:
        entry = _ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == "winlogon.exe":
                pid_session = wintypes.DWORD()
                if kernel32.ProcessIdToSessionId(
                        entry.th32ProcessID, ctypes.byref(pid_session)):
                    if pid_session.value == session_id:
                        return entry.th32ProcessID
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return None
    finally:
        kernel32.CloseHandle(snapshot)


def _python_executable() -> str:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            recorded = json.load(fh).get("python_exe", "")
        if recorded and os.path.exists(recorded):
            return recorded
    except (OSError, ValueError):
        pass
    exe = sys.executable
    if os.path.basename(exe).lower() != "pythonservice.exe":
        return exe
    # pythonservice.exe usually sits in Lib/site-packages/win32.
    here = os.path.dirname(exe)
    for candidate in (os.path.join(here, "..", "..", "..", "python.exe"),
                      os.path.join(here, "..", "..", "python.exe"),
                      os.path.join(here, "python.exe")):
        candidate = os.path.normpath(candidate)
        if os.path.exists(candidate):
            return candidate
    return exe


def launch_agent(session_id: int):
    """Start host.py as LocalSystem in `session_id`.

    Returns (process_handle, pid). Raises OSError on failure.
    """
    kernel32 = _kernel32
    advapi32 = _advapi32

    _enable_privileges(["SeDebugPrivilege", "SeTcbPrivilege",
                        "SeAssignPrimaryTokenPrivilege",
                        "SeIncreaseQuotaPrivilege"])

    winlogon_pid = _find_winlogon_pid(session_id)
    if winlogon_pid is None:
        raise OSError(f"No winlogon.exe found in session {session_id} yet.")

    process = kernel32.OpenProcess(
        _PROCESS_QUERY_INFORMATION, False, winlogon_pid)
    if not process:
        raise _win_error("OpenProcess(winlogon)")
    token = wintypes.HANDLE()
    primary = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(
                process,
                _TOKEN_ASSIGN_PRIMARY | _TOKEN_DUPLICATE | _TOKEN_QUERY,
                ctypes.byref(token)):
            raise _win_error("OpenProcessToken(winlogon)")
        if not advapi32.DuplicateTokenEx(
                token, _TOKEN_ALL_ACCESS, None,
                _SECURITY_IMPERSONATION, _TOKEN_PRIMARY,
                ctypes.byref(primary)):
            raise _win_error("DuplicateTokenEx")

        command = subprocess.list2cmdline(
            [_python_executable(), HOST_SCRIPT,
             "--config", CONFIG_PATH, "--log-file", HOST_LOG])
        startup = _StartupInfoW()
        startup.cb = ctypes.sizeof(startup)
        startup.lpDesktop = "winsta0\\default"
        startup.dwFlags = _STARTF_USESHOWWINDOW
        startup.wShowWindow = _SW_HIDE
        info = _ProcessInformation()
        if not advapi32.CreateProcessAsUserW(
                primary, None, ctypes.create_unicode_buffer(command),
                None, None, False, _CREATE_NO_WINDOW, None, HERE,
                ctypes.byref(startup), ctypes.byref(info)):
            raise _win_error("CreateProcessAsUser")
        kernel32.CloseHandle(info.hThread)
        log(f"Agent started: pid={info.dwProcessId} session={session_id} "
            "as LocalSystem.")
        return info.hProcess, info.dwProcessId
    finally:
        if primary:
            kernel32.CloseHandle(primary)
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)


def _agent_exit_code(handle):
    code = wintypes.DWORD()
    if not _kernel32.GetExitCodeProcess(
            handle, ctypes.byref(code)):
        return None
    return None if code.value == _STILL_ACTIVE else code.value


def _stop_agent(handle) -> None:
    kernel32 = _kernel32
    if _agent_exit_code(handle) is None:
        kernel32.TerminateProcess(handle, 0)
        kernel32.WaitForSingleObject(handle, 5000)
    kernel32.CloseHandle(handle)


# --------------------------------------------------------------------------
# The service itself
# --------------------------------------------------------------------------

if win32serviceutil is not None:

    class PythonRdpService(win32serviceutil.ServiceFramework):
        _svc_name_ = "PythonRdpHost"
        _svc_display_name_ = "Python Remote Desktop Host"
        _svc_description_ = ("Launches the Python remote-desktop host as "
                             "LocalSystem in the active session so UAC "
                             "prompts are visible remotely.")

        def __init__(self, args):
            super().__init__(args)
            self.stop_event = win32event.CreateEvent(None, 0, 0, None)
            self.agent_handle = None
            self.agent_session = None

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            win32event.SetEvent(self.stop_event)

        def SvcDoRun(self):
            log("Service starting.")
            if not os.path.exists(CONFIG_PATH):
                log(f"No {CONFIG_PATH}; run 'python service.py setup' first. "
                    "Service stopping.")
                return
            try:
                while win32event.WaitForSingleObject(
                        self.stop_event, 2000) == win32event.WAIT_TIMEOUT:
                    self._supervise_once()
            finally:
                if self.agent_handle:
                    _stop_agent(self.agent_handle)
                    self.agent_handle = None
                log("Service stopped.")

        def _supervise_once(self):
            session = _active_session_id()
            if session == _INVALID_SESSION:
                return  # nobody at the console yet; check again shortly

            if self.agent_handle is not None:
                exit_code = _agent_exit_code(self.agent_handle)
                if exit_code is not None:
                    log(f"Agent exited (code {exit_code}); relaunching.")
                    _kernel32.CloseHandle(self.agent_handle)
                    self.agent_handle = None
                    # Brief pause so a crashing agent cannot spin the CPU.
                    win32event.WaitForSingleObject(self.stop_event, 3000)
                elif session != self.agent_session:
                    log(f"Console session changed "
                        f"{self.agent_session} -> {session}; moving agent.")
                    _stop_agent(self.agent_handle)
                    self.agent_handle = None

            if self.agent_handle is None:
                try:
                    self.agent_handle, _pid = launch_agent(session)
                    self.agent_session = session
                except OSError as exc:
                    log(f"Could not launch agent: {exc}")
                    win32event.WaitForSingleObject(self.stop_event, 3000)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "setup":
        return run_setup()
    if os.name != "nt":
        print("The service is Windows-only. "
              "Use host.py directly on other systems.")
        return 1
    if win32serviceutil is None:
        print("pywin32 is not installed. Run:\n"
              "  pip install pywin32\n"
              "  python -m pywin32_postinstall -install")
        return 1
    if "install" in sys.argv[1:] and not os.path.exists(CONFIG_PATH):
        print("No config.json yet. Run this first:\n"
              "  python service.py setup")
        return 1
    # Handles: install / start / stop / restart / remove / debug
    # (options such as --startup auto go before the command).
    win32serviceutil.HandleCommandLine(PythonRdpService)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
