from __future__ import annotations

import ctypes
import json
import os
import sys
from ctypes import wintypes

_DESKTOP_ALL_ACCESS = 0x01FF
_DESKTOP_READOBJECTS = 0x0001
_UOI_NAME = 2


if os.name == "nt":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.OpenInputDesktop.argtypes = (
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    )
    _user32.OpenInputDesktop.restype = wintypes.HANDLE
    _user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
    _user32.CloseDesktop.restype = wintypes.BOOL
    _user32.SetThreadDesktop.argtypes = (wintypes.HANDLE,)
    _user32.SetThreadDesktop.restype = wintypes.BOOL
    _user32.GetUserObjectInformationW.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )
    _user32.GetUserObjectInformationW.restype = wintypes.BOOL
else:
    _user32 = None


class InputDesktopSwitcher:
    """Let one worker thread follow the desktop that currently has input."""

    def __init__(self) -> None:
        self.current_name = "Default"
        self._handle = None
        self._reported_error = False

    def _desktop_name(self, handle) -> str:
        needed = wintypes.DWORD()
        _user32.GetUserObjectInformationW(
            handle, _UOI_NAME, None, 0, ctypes.byref(needed),
        )
        if not needed.value:
            return "?"
        buffer = ctypes.create_unicode_buffer(needed.value // 2 + 1)
        if not _user32.GetUserObjectInformationW(
            handle,
            _UOI_NAME,
            buffer,
            needed.value,
            ctypes.byref(needed),
        ):
            return "?"
        return buffer.value

    def _report_error(self, operation: str) -> None:
        if self._reported_error:
            return
        self._reported_error = True
        print(f"LG_DESKTOP_ERROR:{operation}", file=sys.stderr, flush=True)

    def _report_state(self, name: str) -> None:
        self.current_name = name
        self._reported_error = False
        print(
            "LG_DESKTOP:" + json.dumps({"name": name}, separators=(",", ":")),
            file=sys.stderr,
            flush=True,
        )

    def observe_input_desktop(self) -> bool:
        """Report the active desktop name without switching this thread."""
        if _user32 is None:
            return False
        handle = _user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
        if not handle:
            self._report_error("open_input_desktop")
            return False
        try:
            name = self._desktop_name(handle)
        finally:
            _user32.CloseDesktop(handle)
        if not name or name == "?":
            self._report_error("read_input_desktop")
            return False
        changed = name != self.current_name
        recovered = self._reported_error
        self.current_name = name
        self._reported_error = False
        if changed or recovered:
            print(
                "LG_DESKTOP:" + json.dumps({"name": name}, separators=(",", ":")),
                file=sys.stderr,
                flush=True,
            )
        return changed or recovered

    def follow_input_desktop(self) -> bool:
        """Attach this thread to the current input desktop when it changes."""
        if _user32 is None:
            return False
        handle = _user32.OpenInputDesktop(0, False, _DESKTOP_ALL_ACCESS)
        if not handle:
            self._report_error("open_input_desktop")
            return False

        name = self._desktop_name(handle)
        if name == self.current_name:
            _user32.CloseDesktop(handle)
            if self._reported_error:
                self._report_state(name)
            return False
        if not _user32.SetThreadDesktop(handle):
            _user32.CloseDesktop(handle)
            self._report_error("set_thread_desktop")
            return False

        previous = self._handle
        self._handle = handle
        if previous:
            _user32.CloseDesktop(previous)
        self._report_state(name)
        return True
