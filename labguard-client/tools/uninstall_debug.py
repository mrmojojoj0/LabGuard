"""Read-only local diagnostics for LabGuard Registry and WinGet uninstall discovery.

Run on Windows with the same Python installation and Windows account used by the
client. This script reads uninstall registry entries and runs only ``winget list``.
It never launches an UninstallString, msiexec, or ``winget uninstall``.

Examples (from the repository root):
    py -3.12 labguard-client/tools/uninstall_debug.py --filter "Stack Builder"
    py -3.12 labguard-client/tools/uninstall_debug.py --filter "Vendor App" --resolve
    py -3.12 labguard-client/tools/uninstall_debug.py --filter "Vendor App" > labguard-client/tools/uninstall_debug.txt

The output can contain local install paths and registered command arguments.
Review it before sharing it outside your machine.
"""

from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
CLIENT_SOURCE = ROOT / "labguard-client" / "src"
if str(CLIENT_SOURCE) not in sys.path:
    sys.path.insert(0, str(CLIENT_SOURCE))

from labguard_client.features.software import inventory  # noqa: E402


def _matches(filter_text: str | None, *values: Any) -> bool:
    if not filter_text:
        return True
    needle = filter_text.casefold()
    return any(needle in str(value or "").casefold() for value in values)


def _read_registry_diagnostics(winreg, item: dict[str, Any]) -> dict[str, Any]:
    """Read uninstall fields needed for an explicit command preview."""
    owner_sid = item.get("_registry_owner_sid")
    subkey = item.get("_registry_subkey")
    if not isinstance(subkey, str) or not subkey:
        return {}

    if owner_sid:
        root = winreg.HKEY_USERS
        key_path = str(owner_sid) + "\\" + inventory.REGISTRY_PATH + "\\" + subkey
    else:
        root = winreg.HKEY_LOCAL_MACHINE
        key_path = inventory.REGISTRY_PATH + "\\" + subkey

    view = item.get("_registry_view")
    if view == "64":
        view_flag = getattr(winreg, "KEY_WOW64_64KEY", 0)
    elif view == "32":
        view_flag = getattr(winreg, "KEY_WOW64_32KEY", 0)
    else:
        view_flag = 0

    values: dict[str, Any] = {}
    try:
        with winreg.OpenKey(root, key_path, 0, winreg.KEY_READ | view_flag) as key:
            for name in ("UninstallString", "QuietUninstallString", "WindowsInstaller"):
                try:
                    values[name] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    values[name] = None
    except OSError as exc:
        values["_read_error"] = f"{type(exc).__name__}: winerror={getattr(exc, 'winerror', None)}"
    return values


def _print_value(label: str, value: Any) -> None:
    if value is None:
        print(f"  {label}: <not present>")
        return
    rendered = repr(value)
    if len(rendered) > 4200:
        rendered = rendered[:4200] + "... <truncated>"
    print(f"  {label}: {rendered}")


def _client_environment() -> dict[str, str]:
    """Mirror the client environment additions used for active-user paths."""
    environ = dict(os.environ)
    try:
        from labguard_client.features.software.gui_session import active_console_user_profile

        profile = active_console_user_profile()
        environ.update({
            "USERPROFILE": str(profile),
            "LOCALAPPDATA": str(profile / "AppData" / "Local"),
            "APPDATA": str(profile / "AppData" / "Roaming"),
        })
    except Exception:
        # Keep the current process environment if Windows cannot resolve a
        # console profile; the parser will show unresolved variables as a failure.
        pass
    return environ


def _print_registry_item(winreg, item: dict[str, Any], *, resolve: bool,
                         environ: dict[str, str]) -> None:
    extra = _read_registry_diagnostics(winreg, item)
    raw_uninstall = extra.get("UninstallString", item.get("_registry_uninstall_string"))
    item_name = item.get("name") or "<unnamed>"
    print(f"\n[{item_name}]")
    print(f"  version: {item.get('version') or '<unknown>'}")
    print(f"  publisher: {item.get('publisher') or '<unknown>'}")
    print(f"  scope / owner SID: {item.get('installation_scope')} / {item.get('_registry_owner_sid') or '<machine>'}")
    print(f"  registry view / key: {item.get('_registry_view')} / {item.get('_registry_subkey')}")
    print(f"  package ID: {item.get('package_id') or '<none>'}")
    print(f"  LabGuard uninstaller_type: {item.get('uninstaller_type') or '<unsupported>'}")
    print(f"  LabGuard silent uninstall available: {item.get('silent_uninstaller_available', False)}")
    if item.get("_msi_product_code"):
        print(f"  MSI product code: {item['_msi_product_code']}")
    if extra.get("_read_error"):
        print(f"  supplemental registry read: {extra['_read_error']}")
    _print_value("UninstallString (used by the current EXE resolver)", raw_uninstall)
    _print_value("QuietUninstallString",
                 extra.get("QuietUninstallString"))
    _print_value("WindowsInstaller", extra.get("WindowsInstaller"))

    if item.get("uninstaller_type") == "EXE":
        parsed = inventory._parse_registered_uninstall_exe(
            raw_uninstall, environ=environ, require_file=False)
        print(f"  current EXE parser accepts: {parsed is not None}")
        if parsed is not None:
            print(f"  parsed executable: {parsed[0]}")
            print(f"  parsed arguments (quiet switches removed): {list(parsed[1])!r}")
        on_disk = inventory._parse_registered_uninstall_exe(
            raw_uninstall, environ=environ, require_file=True)
        print(f"  executable exists and passes endpoint path checks: {on_disk is not None}")
    elif item.get("uninstaller_type") == "MSI":
        print("  MSI supports a quiet /qn uninstall using the validated product code.")
    else:
        print("  current Registry uninstall UI will mark this entry unsupported.")

    if resolve:
        target = {
            field: item.get(field)
            for field in ("entry_key", "name", "publisher", "version", "architecture",
                          "installation_scope", "uninstaller_type")
        }
        try:
            allowed_user_sid = None
            if item.get("installation_scope") == "USER":
                from labguard_client.features.software.gui_session import active_console_user_sid

                allowed_user_sid = active_console_user_sid()
            command = inventory.registered_gui_uninstaller(
                target,
                allowed_user_sid=allowed_user_sid,
                environ=environ,
                winreg_module=winreg,
            )
            preview = subprocess.list2cmdline([command.executable, *command.arguments])
            print("  exact live resolver: accepted")
            print(f"  uninstall command preview (NOT EXECUTED): {preview}")
        except Exception as exc:
            print(f"  exact live resolver: rejected ({type(exc).__name__}: {exc})")
        if (item.get("silent_uninstaller_available")
                and item.get("installation_scope") == "MACHINE"):
            try:
                command = inventory.registered_gui_uninstaller(
                    target,
                    environ=environ,
                    winreg_module=winreg,
                    silent=True,
                )
                preview = subprocess.list2cmdline([command.executable, *command.arguments])
                print("  exact silent resolver: accepted")
                print(f"  silent command preview (NOT EXECUTED): {preview}")
            except Exception as exc:
                print(f"  exact silent resolver: rejected ({type(exc).__name__}: {exc})")


def _read_winget_inventory() -> tuple[list[dict[str, Any]], list[str], str | None]:
    errors: list[str] = []
    try:
        executable = inventory.discover_winget_executable()
    except Exception as exc:
        return [], [f"{type(exc).__name__}: {exc}"], None

    # Reuse the production parser, but omit its source-agreement acceptance flag
    # so this diagnostic does not accept an agreement as a side effect.
    def run_read_only(command: list[str]) -> str:
        safe_command = [argument for argument in command if argument != "--accept-source-agreements"]
        return inventory._run_fixed_command(safe_command)

    entries, _detected = inventory._winget_entries(
        which=lambda _name: executable,
        run=run_read_only,
        errors=errors,
    )
    return entries, errors, executable


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--filter", help="case-insensitive substring for app name, ID, or Registry key")
    parser.add_argument("--limit", type=int, default=30, help="maximum entries shown per section (default: 30)")
    parser.add_argument(
        "--resolve", action="store_true",
        help="also run LabGuard's exact live Registry resolver; requires --filter; still does not launch anything",
    )
    args = parser.parse_args(argv)
    if platform.system() != "Windows":
        print("This diagnostic reads Windows Registry uninstall keys and must run on Windows.", file=sys.stderr)
        return 2
    if args.limit < 1 or args.limit > 500:
        parser.error("--limit must be between 1 and 500")
    if args.resolve and not args.filter:
        parser.error("--resolve requires --filter so the live Registry check stays narrowly scoped")

    import winreg

    environ = _client_environment()
    account, session = inventory._execution_context()
    print("LabGuard uninstall diagnostic (read-only)")
    print(f"Python: {sys.version.split()[0]} ({struct.calcsize('P') * 8}-bit)")
    print(f"Windows: {platform.platform()}")
    print(f"Account / session: {account} / {session} (getpass: {getpass.getuser()})")
    print(f"Filter: {args.filter or '<all entries>'}")
    print("Registry source: HKLM, HKCU, and loaded ordinary user hives; both registry views on 64-bit Windows.")
    print("No Registry uninstall command or WinGet uninstall command will be executed.")

    registry_errors: list[str] = []
    registry_items = inventory._registry_entries(
        winreg, registry_errors, preserve_duplicates=True, environ=environ,
    )
    selected = [item for item in registry_items if _matches(
        args.filter, item.get("name"), item.get("package_id"), item.get("_registry_subkey"),
        item.get("_registry_uninstall_string"), item.get("_registry_quiet_uninstall_string"),
    )]
    print(f"\nRegistry entries: {len(registry_items)} total; {len(selected)} match the filter.")
    for item in selected[:args.limit]:
        _print_registry_item(winreg, item, resolve=args.resolve, environ=environ)
    if len(selected) > args.limit:
        print(f"\n... {len(selected) - args.limit} matching Registry entries omitted; increase --limit to show more.")
    if registry_errors:
        print("Registry collection diagnostics: " + ", ".join(registry_errors[:20]))
    if not selected:
        print("No Registry entries matched. Try a shorter --filter or omit it to list entries.")

    print("\nWinGet installed-package inventory")
    winget_entries, winget_errors, winget_executable = _read_winget_inventory()
    print(f"Resolved executable: {winget_executable or '<not found>'}")
    print("Read-only command: winget list --disable-interactivity --count 1000")
    print("The source-agreement acceptance flag used by the client was omitted to avoid changing agreement state.")
    winget_selected = [item for item in winget_entries if _matches(
        args.filter, item.get("name"), item.get("package_id"),
    )]
    print(f"WinGet entries: {len(winget_entries)} parsed; {len(winget_selected)} match the filter.")
    for item in winget_selected[:args.limit]:
        print(f"  {item.get('name')} | ID={item.get('package_id')} | Version={item.get('version')}")
    if len(winget_selected) > args.limit:
        print(f"  ... {len(winget_selected) - args.limit} matching WinGet entries omitted.")
    if winget_errors:
        print("WinGet diagnostics: " + ", ".join(winget_errors[:20]))

    print("\nWinGet job uninstall format: winget uninstall --id <ID> --exact --source winget "
          "--disable-interactivity --silent --scope <machine|user>")
    print("WinGet uninstall uses the exact package ID; it does not use the Registry UninstallString.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
