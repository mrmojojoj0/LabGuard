"""
Diagnose why UAC is read-only. Run this on the HOST PC, in the same way
you run host.py (same terminal, same elevation):

    python check_uac.py

Paste the output back when asking for help.
"""

import ctypes
import getpass
import os
import sys

INTEGRITY_NAMES = {
    0: "Untrusted",
    4096: "Low",
    8192: "Medium (normal user)",
    8448: "Medium+",
    12288: "High (Administrator)",
    16384: "System",
    20480: "Protected",
}


def integrity_level():
    """Return (rid, name) for this process, or (None, 'unknown')."""
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        advapi32.OpenProcessToken.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_void_p)]
        advapi32.OpenProcessToken.restype = ctypes.c_int
        advapi32.GetTokenInformation.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        advapi32.GetTokenInformation.restype = ctypes.c_int
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(ctypes.c_ulong)
        token = ctypes.c_void_p()
        if not advapi32.OpenProcessToken(
                kernel32.GetCurrentProcess(), 0x0008,  # TOKEN_QUERY
                ctypes.byref(token)):
            return None, "unknown"
        try:
            size = ctypes.c_ulong(0)
            advapi32.GetTokenInformation(token, 25, None, 0,
                                         ctypes.byref(size))  # integrity
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(
                    token, 25, buffer, size, ctypes.byref(size)):
                return None, "unknown"
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p)).contents
            count = advapi32.GetSidSubAuthorityCount(sid).contents.value
            rid = advapi32.GetSidSubAuthority(sid, count - 1).contents.value
            return rid, INTEGRITY_NAMES.get(rid, f"RID {rid}")
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return None, "unknown"


def registry_value(name, default):
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
        ) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return default


def main():
    if os.name != "nt":
        print("This check only makes sense on the Windows host PC.")
        return 1

    username = getpass.getuser()
    is_system = username.upper() == "SYSTEM"
    is_admin = bool(ctypes.WinDLL('shell32').IsUserAnAdmin())
    rid, integrity = integrity_level()
    secure_desktop = registry_value("PromptOnSecureDesktop", 1)
    enable_lua = registry_value("EnableLUA", 1)

    print(f"Running as user:        {username}")
    print(f"Is Administrator:       {is_admin}")
    print(f"Is LocalSystem:         {is_system}")
    print(f"Integrity level:        {integrity}")
    print(f"PromptOnSecureDesktop:  {secure_desktop} "
          f"({'secure desktop ON' if secure_desktop else 'UAC on normal desktop'})")
    print(f"EnableLUA (UAC on):     {enable_lua}")
    print()
    print("Verdict:")
    if is_system:
        print("  Host runs as SYSTEM: it should see AND click UAC prompts,")
        print("  including on the secure desktop. If it still cannot, the")
        print("  problem is in the desktop-switching code -- send host.log.")
    elif is_admin and not secure_desktop:
        print("  Host is elevated and UAC shows on the normal desktop, so")
        print("  you can SEE the prompt -- but clicks/keys will still be")
        print("  dropped: consent.exe runs as SYSTEM (System integrity),")
        print("  above Administrator (High), and UIPI blocks input upward.")
        print("  --elevate only helps control already-elevated apps.")
        print("  To click the UAC prompt itself, install service.py so")
        print("  the host runs as LocalSystem.")
    elif is_admin and secure_desktop:
        print("  Host is elevated, but UAC uses the secure desktop.")
        print("  Elevated apps should be controllable, but the UAC prompt")
        print("  itself will be invisible or read-only. Setting")
        print("  PromptOnSecureDesktop to 0 only makes it visible, not")
        print("  clickable (consent.exe is SYSTEM integrity). Fix:")
        print("  install the service version (LocalSystem host).")
    else:
        print("  Host is NOT elevated. This is the read-only cause: Windows")
        print("  (UIPI) blocks clicks/keys from a normal user process to")
        print("  the UAC prompt and elevated windows.")
        print("  Fix: stop the host and restart it with:")
        print("      python host.py --elevate")
        print("  and confirm it prints 'Running as Administrator'.")
        print("  For full UAC access without that, install service.py.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
