"""
Windows desktop helpers: admin elevation and following the input desktop.

Why this exists: the UAC prompt (and the lock screen / Ctrl+Alt+Del screen)
does not appear on the normal "Default" desktop. Windows switches to a
separate secure desktop named "Winlogon". A normal app stays attached to
Default, so it captures a frozen/black picture and its synthetic mouse and
keyboard input never reaches the prompt.

A process can follow the switch with OpenInputDesktop + SetThreadDesktop,
but Windows only grants access to the secure desktop to highly privileged
processes -- in practice a host running as LocalSystem in the interactive
session, which is how AnyDesk/TeamViewer install a Windows service.
Running as Administrator alone is usually not enough for the secure
desktop, though it does let the host control other elevated windows.
"""

import ctypes
import os
import subprocess
import sys

IS_WINDOWS = os.name == "nt"

_DESKTOP_ALL_ACCESS = 0x01FF
_UOI_NAME = 2


if IS_WINDOWS:
    from ctypes import wintypes as _wt
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    _user32.OpenInputDesktop.argtypes = [_wt.DWORD, _wt.BOOL, _wt.DWORD]
    _user32.OpenInputDesktop.restype = _wt.HANDLE
    _user32.CloseDesktop.argtypes = [_wt.HANDLE]
    _user32.CloseDesktop.restype = _wt.BOOL
    _user32.SetThreadDesktop.argtypes = [_wt.HANDLE]
    _user32.SetThreadDesktop.restype = _wt.BOOL
    _user32.GetUserObjectInformationW.argtypes = [
        _wt.HANDLE, ctypes.c_int, ctypes.c_void_p, _wt.DWORD,
        ctypes.POINTER(_wt.DWORD)]
    _user32.GetUserObjectInformationW.restype = _wt.BOOL
    _advapi32.GetUserNameW.argtypes = [_wt.LPWSTR, ctypes.POINTER(_wt.DWORD)]
    _advapi32.GetUserNameW.restype = _wt.BOOL
    _shell32.IsUserAnAdmin.argtypes = []
    _shell32.IsUserAnAdmin.restype = _wt.BOOL
    _shell32.ShellExecuteW.argtypes = [
        _wt.HWND, _wt.LPWSTR, _wt.LPWSTR, _wt.LPWSTR, _wt.LPWSTR, ctypes.c_int]
    _shell32.ShellExecuteW.restype = ctypes.c_void_p
else:
    _user32 = _advapi32 = _shell32 = None


def is_system() -> bool:
    """True when running as LocalSystem (the AnyDesk-style service agent)."""
    if not IS_WINDOWS:
        return False
    try:
        size = ctypes.c_ulong(256)
        buffer = ctypes.create_unicode_buffer(size.value)
        if _advapi32.GetUserNameW(buffer, ctypes.byref(size)):
            return buffer.value.upper() == "SYSTEM"
    except Exception:
        pass
    return os.environ.get("USERNAME", "").upper() == "SYSTEM"


def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(_shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(argv: list[str]) -> bool:
    """Relaunch this script elevated. Returns True if the new process started.

    The --password value is deliberately not forwarded (it would be visible
    in the new process's command line); the elevated copy prompts instead.
    """
    if not IS_WINDOWS:
        return False
    forwarded = []
    skip_next = False
    for arg in argv:
        if skip_next:
            skip_next = False
            continue
        if arg == "--elevate":
            continue
        if arg in ("--password", "--password-hash"):
            skip_next = True
            continue
        if arg.startswith("--password="):
            continue
        forwarded.append(arg)
    script = os.path.abspath(sys.argv[0])
    command = subprocess.list2cmdline([sys.executable, script, *forwarded])
    # Go through cmd /k: if the elevated copy crashes immediately (missing
    # package in the admin account, port already in use), its window stays
    # open showing the error instead of flashing and vanishing.
    result = _shell32.ShellExecuteW(
        None, "runas", "cmd.exe", f'/k "{command}"', os.getcwd(), 1)
    return (result or 0) > 32


class InputDesktopSwitcher:
    """Attach the calling thread to whichever desktop has input focus.

    One instance per thread: SetThreadDesktop only affects the thread that
    calls it, so the capture thread and the input thread each need their own.
    """

    def __init__(self):
        self.current_name = "Default"
        self._handle = None
        self._warned = False

    def _desktop_name(self, handle) -> str:
        user32 = _user32
        needed = ctypes.c_ulong(0)
        user32.GetUserObjectInformationW(
            handle, _UOI_NAME, None, 0, ctypes.byref(needed))
        if needed.value == 0:
            return "?"
        buffer = ctypes.create_unicode_buffer(needed.value // 2 + 1)
        if not user32.GetUserObjectInformationW(
                handle, _UOI_NAME, buffer, needed.value,
                ctypes.byref(needed)):
            return "?"
        return buffer.value

    def follow_input_desktop(self) -> bool:
        """Switch this thread to the input desktop. True if it changed."""
        if not IS_WINDOWS:
            return False
        user32 = _user32
        handle = user32.OpenInputDesktop(0, False, _DESKTOP_ALL_ACCESS)
        if not handle:
            # Typical when the UAC secure desktop is showing and this
            # process is not running as LocalSystem.
            if not self._warned:
                self._warned = True
                print("Cannot open the secure desktop (UAC prompt). "
                      "Run the host as LocalSystem, or see the README's "
                      "UAC section for the easier workaround.")
            return False

        name = self._desktop_name(handle)
        if name == self.current_name:
            user32.CloseDesktop(handle)
            return False

        if not user32.SetThreadDesktop(handle):
            user32.CloseDesktop(handle)
            if not self._warned:
                self._warned = True
                print(f"Cannot switch to the {name!r} desktop; "
                      "UAC prompts will not be visible/controllable.")
            return False

        if self._handle:
            user32.CloseDesktop(self._handle)
        self._handle = handle
        self.current_name = name
        self._warned = False
        print(f"Input desktop is now: {name}")
        return True
