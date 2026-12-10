from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import getpass
import hashlib
import json
import logging
import ntpath
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from labguard_client.features.software.discovery import (
    WingetExecutableNotFound,
    discover_winget_executable,
)

REGISTRY_PATH = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
MAX_ENTRIES = 10_000
MAX_ERRORS = 20
MAX_BATCH_BYTES = 48 * 1024
_QUIET_UNINSTALL_SWITCHES = {
    "/q", "/qn", "/quiet", "/silent", "/s", "/verysilent",
    "-q", "--quiet", "--silent", "--verysilent",
}
_UNSAFE_UNINSTALL_EXECUTABLES = {
    "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
    "mshta.exe", "rundll32.exe", "regsvr32.exe", "bash.exe", "sh.exe",
    "python.exe", "pythonw.exe", "msiexec.exe",
}


@dataclass(frozen=True)
class RegisteredGuiUninstaller:
    kind: str
    executable: str
    arguments: tuple[str, ...]


@dataclass
class SoftwareInventory:
    entries: list[dict[str, Any]]
    errors: list[str]
    detected_package_managers: list[str]

    @property
    def complete(self) -> bool:
        return not self.errors


def inventory_digest(entries: list[dict[str, Any]]) -> str:
    canonical = json.dumps(sorted(entries, key=lambda item: item["entry_key"]),
                           sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _execution_context() -> tuple[str, str]:
    try:
        account = getpass.getuser()[:128]
    except (OSError, KeyError):
        account = "unknown"
    session = "unknown"
    if os.name == "nt":
        try:
            import ctypes
            value = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(value))
            if ok:
                session = str(value.value)
        except (AttributeError, OSError):
            pass
    return account, session


def _clean(value: Any, limit: int) -> str | None:
    if not isinstance(value, (str, int, float)):
        return None
    text = str(value).strip()
    return text[:limit] or None


def _normalize_architecture(value: str | None) -> str:
    if not value:
        return "UNKNOWN"
    normalized = value.strip().casefold().replace("_", "-")
    if normalized in {"x86", "32", "32-bit", "win32", "i386", "i686"}:
        return "x86"
    if normalized in {"x64", "amd64", "64", "64-bit", "x86-64"}:
        return "x64"
    if normalized in {"arm64", "aarch64"}:
        return "ARM64"
    return value.strip()[:32] or "UNKNOWN"


def _make_entry(*, name: str, version: str | None, publisher: str | None,
                architecture: str | None, install_date: str | None,
                install_location: str | None, package_id: str | None,
                source: str, scope: str) -> dict[str, Any]:
    name = name.strip()[:256]
    architecture = _normalize_architecture(architecture)
    normalized = "\x1f".join((source, scope, name.casefold(), (package_id or "").casefold(),
                             (publisher or "").casefold(), (architecture or "UNKNOWN").casefold(),
                             (version or "").casefold(), (install_location or "").casefold()))
    return {
        "entry_key": hashlib.sha256(normalized.encode("utf-8", "replace")).hexdigest(),
        "name": name,
        "version": _clean(version, 128),
        "publisher": _clean(publisher, 256),
        "architecture": _clean(architecture, 32) or "UNKNOWN",
        "install_date": install_date,
        "install_location": _clean(install_location, 1024),
        "package_id": _clean(package_id, 256),
        "source": source,
        "discovery_sources": [source],
        "installation_scope": scope,
        "uninstaller_type": None,
        "silent_uninstaller_available": False,
    }


def _split_windows_arguments(value: str) -> list[str] | None:
    """Parse a Windows argument tail using CommandLineToArgvW semantics."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            command_line_to_argv = shell32.CommandLineToArgvW
            command_line_to_argv.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
            command_line_to_argv.restype = ctypes.POINTER(wintypes.LPWSTR)
            local_free = kernel32.LocalFree
            local_free.argtypes = [wintypes.HLOCAL]
            local_free.restype = wintypes.HLOCAL
            count = ctypes.c_int()
            argv = command_line_to_argv("LabGuardUninstaller.exe " + value, ctypes.byref(count))
            if not argv:
                return None
            try:
                return [argv[index] for index in range(1, count.value)]
            finally:
                local_free(argv)
        except (AttributeError, OSError, ValueError):
            return None
    # Inventory tests and non-Windows development can still validate parsing
    # without making the resulting command launchable on those systems.
    import shlex
    try:
        return shlex.split(value, posix=False)
    except ValueError:
        return None


def _expand_registry_path(value: str, environ: dict[str, str] | None = None) -> str | None:
    env = {key.casefold(): val for key, val in (os.environ if environ is None else environ).items()}

    def replace(match: re.Match[str]) -> str:
        return env.get(match.group(1).casefold(), "")

    expanded = re.sub(r"%([^%]+)%", replace, value).strip()
    if not expanded or "%" in expanded or any(char in expanded for char in ("\x00", "\r", "\n")):
        return None
    return expanded


def _resolve_uninstaller_executable(value: str, environ: dict[str, str] | None,
                                    *, require_file: bool) -> str | None:
    expanded = _expand_registry_path(value.strip().strip('"'), environ)
    if expanded is None or not ntpath.isabs(expanded):
        return None
    drive, _ = ntpath.splitdrive(expanded)
    if not drive or expanded.startswith(("\\\\", "//")) or ntpath.basename(expanded).casefold() in _UNSAFE_UNINSTALL_EXECUTABLES:
        return None
    if ntpath.splitext(expanded)[1].casefold() != ".exe":
        return None
    if not require_file:
        return ntpath.normpath(expanded)
    try:
        candidate = Path(expanded)
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve(strict=True)
        if not resolved.is_file() or resolved.suffix.casefold() != ".exe":
            return None
        return str(resolved)
    except (OSError, RuntimeError, ValueError):
        return None


def _parse_registered_uninstall_exe(command: Any, *, environ: dict[str, str] | None = None,
                                    require_file: bool = True,
                                    strip_quiet_switches: bool = True) -> tuple[str, tuple[str, ...]] | None:
    """Extract one local EXE and its arguments from an UninstallString.

    The command is never passed to a shell. Ambiguous unquoted executable paths,
    command interpreters, scripts, and non-local executables are rejected.
    """
    if (not isinstance(command, str) or not command.strip() or len(command) > 4096
            or any(char in command for char in ("\x00", "\r", "\n"))):
        return None
    raw = command.strip()
    candidates: list[tuple[str, str]] = []
    if raw.startswith('"'):
        end = raw.find('"', 1)
        if end <= 1:
            return None
        executable = raw[1:end]
        tail = raw[end + 1:].strip()
        if tail and raw[end + 1] not in " \t":
            return None
        candidates.append((executable, tail))
    else:
        for match in re.finditer(r"(?i)\.exe(?=\s|$)", raw):
            executable = raw[:match.end()].strip()
            if '"' in executable:
                continue
            candidates.append((executable, raw[match.end():].strip()))

    parsed: list[tuple[str, tuple[str, ...]]] = []
    for executable, tail in candidates:
        resolved = _resolve_uninstaller_executable(
            executable, environ, require_file=require_file)
        if resolved is None:
            continue
        arguments = _split_windows_arguments(tail) if tail else []
        if arguments is None or len(arguments) > 64:
            continue
        if any(not isinstance(value, str) or len(value) > 1024
               or any(char in value for char in ("\x00", "\r", "\n")) for value in arguments):
            continue
        visible_arguments = (tuple(value for value in arguments
                                   if value.casefold() not in _QUIET_UNINSTALL_SWITCHES)
                             if strip_quiet_switches else tuple(arguments))
        parsed.append((resolved, visible_arguments))
    unique = {(ntpath.normcase(path), args): (path, args) for path, args in parsed}
    if len(unique) != 1:
        return None
    return next(iter(unique.values()))


def _is_nsis_uninstaller(executable: str) -> bool:
    """Recognize NSIS uninstaller stubs without reading a potentially huge overlay."""
    marker = b"nullsoft install system"
    window = 2 * 1024 * 1024
    try:
        path = Path(executable)
        size = path.stat().st_size
        with path.open("rb") as stream:
            beginning = stream.read(window)
            if size > window:
                stream.seek(max(0, size - window))
                ending = stream.read(window)
            else:
                ending = b""
    except OSError:
        return False
    return marker in beginning.lower() or marker in ending.lower()


def _current_user_sid() -> str | None:
    if os.name != "nt":
        return None
    try:
        import win32api
        import win32con
        import win32security
        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        try:
            sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
            return win32security.ConvertSidToStringSid(sid)
        finally:
            token.Close()
    except (ImportError, OSError, AttributeError):
        return None


def _normalized_app_name(value: str) -> str:
    value = re.sub(r"\s*\((?:x86|x64|arm64|32-bit|64-bit)(?:\s+[a-z]{2}(?:-[A-Z]{2})?)?\)\s*$", "", value, flags=re.I)
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def _edition_markers(value: str) -> frozenset[str]:
    words = set(re.findall(r"[a-z0-9]+", value.casefold()))
    return frozenset(words.intersection({"esr", "enterprise", "community", "standard", "professional",
                                        "pro", "home", "education", "ultimate", "server", "developer",
                                        "nightly", "beta"}))


def _can_reconcile(registry: dict[str, Any], winget: dict[str, Any]) -> bool:
    if _edition_markers(registry["name"]) != _edition_markers(winget["name"]):
        return False
    if (registry["installation_scope"] != "UNKNOWN" and winget["installation_scope"] != "UNKNOWN"
            and registry["installation_scope"] != winget["installation_scope"]):
        return False
    if (registry["architecture"] != "UNKNOWN" and winget["architecture"] != "UNKNOWN"
            and registry["architecture"].casefold() != winget["architecture"].casefold()):
        return False
    if registry["version"] and winget["version"] and registry["version"].casefold() != winget["version"].casefold():
        return False
    if registry["publisher"] and winget["publisher"] and registry["publisher"].casefold() != winget["publisher"].casefold():
        return False
    if registry["package_id"] and winget["package_id"]:
        return registry["package_id"].casefold() == winget["package_id"].casefold()
    names_match = _normalized_app_name(registry["name"]) == _normalized_app_name(winget["name"])
    if not names_match:
        return False
    # Exact normalized names need at least one corroborating identity field;
    # conflicting package IDs, versions, publishers, architecture or scopes were rejected above.
    return bool((registry["publisher"] and winget["publisher"])
                or (registry["version"] and winget["version"]))


def reconcile_inventory_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge only unambiguous WinGet/Registry pairs, retaining their source provenance."""
    records = [dict(entry) for entry in entries]
    registry = [item for item in records if item["source"] == "WINDOWS_REGISTRY"]
    winget = [item for item in records if item["source"] == "WINGET"]
    candidates: dict[str, list[dict[str, Any]]] = {}
    reverse: dict[str, list[dict[str, Any]]] = {}
    for reg in registry:
        matches = [win for win in winget if _can_reconcile(reg, win)]
        candidates[reg["entry_key"]] = matches
        for match in matches:
            reverse.setdefault(match["entry_key"], []).append(reg)
    merges: dict[str, dict[str, Any]] = {}
    consumed: set[str] = set()
    for reg in sorted(registry, key=lambda item: item["entry_key"]):
        matches = candidates[reg["entry_key"]]
        if len(matches) != 1 or len(reverse[matches[0]["entry_key"]]) != 1:
            continue
        win = matches[0]
        sources = sorted(set(reg.get("discovery_sources", [reg["source"]])
                             + win.get("discovery_sources", [win["source"]])))
        merged = dict(win)
        for field in ("publisher", "architecture", "installation_scope", "install_date", "install_location"):
            if merged.get(field) in (None, "UNKNOWN") and reg.get(field) not in (None, "UNKNOWN"):
                merged[field] = reg[field]
        # A merged WinGet row can still need the registry's interactive
        # uninstaller when WinGet exposes only an ARP inventory identifier.
        if merged.get("uninstaller_type") is None:
            merged["uninstaller_type"] = reg.get("uninstaller_type")
        if not merged.get("silent_uninstaller_available"):
            merged["silent_uninstaller_available"] = reg.get("silent_uninstaller_available", False)
        merged["discovery_sources"] = sources
        # Preserve the Windows registry key because it is the live identity used
        # to verify and launch a registry-based uninstaller.
        merged["entry_key"] = reg["entry_key"]
        merges[win["entry_key"]] = merged
        consumed.add(reg["entry_key"])
    result = [merges.get(item["entry_key"], item) for item in records if item["entry_key"] not in consumed]
    return sorted(result, key=lambda item: item["entry_key"])


def _registry_entries(winreg, errors: list[str], *, preserve_duplicates: bool = False,
                      environ: dict[str, str] | None = None) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    is_64_bit = platform.machine().lower() in {"amd64", "x86_64", "arm64", "aarch64"}
    read = winreg.KEY_READ
    views = [getattr(winreg, "KEY_WOW64_64KEY", 0),
             getattr(winreg, "KEY_WOW64_32KEY", 0)] if is_64_bit else [0]
    current_sid = _current_user_sid()
    roots: list[tuple[Any, str, str, str | None]] = [
        (winreg.HKEY_LOCAL_MACHINE, REGISTRY_PATH, "MACHINE", None),
        (winreg.HKEY_CURRENT_USER, REGISTRY_PATH, "USER", current_sid),
    ]
    # LocalSystem's HKCU is its own profile. Include only loaded ordinary user hives.
    try:
        with winreg.OpenKey(winreg.HKEY_USERS, "") as users:
            index = 0
            while index < 4096:
                try:
                    sid = winreg.EnumKey(users, index)
                except OSError:
                    break
                index += 1
                if re.fullmatch(r"S-1-5-21-(?:\d+-){2,}\d+", sid):
                    if current_sid and sid.casefold() == current_sid.casefold():
                        continue  # HKCU already represents this same loaded hive.
                    roots.append((winreg.HKEY_USERS, sid + "\\" + REGISTRY_PATH, "USER", sid))
    except OSError as exc:
        if getattr(exc, "winerror", None) == 5:
            errors.append("registry_access_denied:loaded_user_hives")

    for root, path, scope, owner_sid in roots:
        for view_index, view in enumerate(views):
            try:
                with winreg.OpenKey(root, path, 0, read | view) as uninstall:
                    index = 0
                    while index < MAX_ENTRIES:
                        try:
                            subkey = winreg.EnumKey(uninstall, index)
                        except OSError:
                            break
                        index += 1
                        try:
                            with winreg.OpenKey(uninstall, subkey, 0, read) as app:
                                def value(name: str):
                                    try:
                                        return winreg.QueryValueEx(app, name)[0]
                                    except OSError as exc:
                                        if getattr(exc, "winerror", None) == 5:
                                            errors.append("registry_value_access_denied")
                                        return None

                                display_name = _clean(value("DisplayName"), 256)
                                if not display_name or value("SystemComponent") == 1:
                                    continue
                                raw_date = _clean(value("InstallDate"), 16)
                                install_date = None
                                if raw_date and re.fullmatch(r"\d{8}", raw_date):
                                    try:
                                        install_date = datetime.strptime(raw_date, "%Y%m%d").date().isoformat()
                                    except ValueError:
                                        pass
                                item = _make_entry(
                                    name=display_name, version=_clean(value("DisplayVersion"), 128),
                                    publisher=_clean(value("Publisher"), 256),
                                    architecture=_normalize_architecture(_clean(value("Architecture"), 32)),
                                    install_date=install_date, install_location=_clean(value("InstallLocation"), 1024),
                                    package_id=_clean(value("PackageId") or value("ProductId"), 256),
                                    source="WINDOWS_REGISTRY", scope=scope,
                                )
                                raw_uninstall = value("UninstallString")
                                raw_quiet_uninstall = value("QuietUninstallString")
                                item["_registry_owner_sid"] = owner_sid
                                item["_registry_view"] = "64" if view_index == 0 and is_64_bit else (
                                    "32" if is_64_bit else "native")
                                item["_registry_subkey"] = subkey
                                item["_registry_uninstall_string"] = raw_uninstall
                                item["_registry_quiet_uninstall_string"] = raw_quiet_uninstall
                                # The server sees only this digest, while the endpoint
                                # can use it to resolve one exact hive/view/subkey later.
                                registry_identity = "\x1f".join((
                                    item["entry_key"], str(owner_sid or "").casefold(),
                                    subkey.casefold(),
                                ))
                                item["entry_key"] = hashlib.sha256(
                                    registry_identity.encode("utf-8", "replace")).hexdigest()
                                if (value("WindowsInstaller") == 1 and re.fullmatch(
                                        r"\{[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}\}", subkey)):
                                    item["_msi_product_code"] = subkey
                                    item["uninstaller_type"] = "MSI"
                                    item["silent_uninstaller_available"] = scope == "MACHINE"
                                else:
                                    parsed = _parse_registered_uninstall_exe(
                                        raw_uninstall, environ=environ, require_file=False)
                                    if parsed is not None:
                                        item["uninstaller_type"] = "EXE"
                                        item["silent_uninstaller_available"] = (scope == "MACHINE" and
                                            _parse_registered_uninstall_exe(
                                                raw_quiet_uninstall, environ=environ,
                                                require_file=True,
                                                strip_quiet_switches=False) is not None
                                        )
                                result.append(item)
                        except OSError as exc:
                            if getattr(exc, "winerror", None) == 5:
                                errors.append("registry_entry_access_denied")
            except OSError as exc:
                if getattr(exc, "winerror", None) == 5:
                    errors.append("registry_access_denied:uninstall_key")
    if preserve_duplicates:
        return result
    unique: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for item in result:
        key = item["entry_key"]
        existing = unique.get(key)
        if existing is None:
            unique[key] = item
            continue
        command_identity = lambda value: (
            value.get("uninstaller_type"),
            value.get("_msi_product_code") if value.get("uninstaller_type") == "MSI"
            else value.get("_registry_uninstall_string"),
        )
        if command_identity(existing) != command_identity(item):
            conflicts.add(key)
        elif (existing.get("_registry_quiet_uninstall_string")
              != item.get("_registry_quiet_uninstall_string")):
            existing["silent_uninstaller_available"] = False
    for key in conflicts:
        unique[key]["uninstaller_type"] = None
        unique[key]["silent_uninstaller_available"] = False
        unique[key].pop("_msi_product_code", None)
    return list(unique.values())


def _run_fixed_command(command: list[str], timeout: float = 20.0) -> str:
    kwargs: dict[str, Any] = {"capture_output": True, "text": True, "timeout": timeout,
                              "check": False, "shell": False, "encoding": "utf-8", "errors": "replace"}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    completed = subprocess.run(command, **kwargs)
    if completed.returncode != 0:
        diagnostic = f"{completed.stdout or ''}\n{completed.stderr or ''}".casefold()
        if "access is denied" in diagnostic or "0x80070005" in diagnostic:
            reason = "access_denied"
        elif any(marker in diagnostic for marker in ("app installer", "package registration", "0x80073d")):
            reason = "package_registration"
        else:
            reason = "command_failed"
        raise RuntimeError(f"{reason}:{completed.returncode}")
    return completed.stdout[:2_000_000]


def _winget_entries(which, run, errors, environ=None):
    env = os.environ if environ is None else environ
    try:
        executable = discover_winget_executable(which=which, environ=env)
    except WingetExecutableNotFound:
        logger = logging.getLogger("labguard_client")
        account, session = _execution_context()
        logger.warning("WinGet inventory discovery failed reason=executable_not_found account=%s session=%s local_app_data_present=%s path_entries=%d",
                       account, session, bool(env.get("LOCALAPPDATA")), len(env.get("PATH", "").split(os.pathsep)))
        errors.append("winget_executable_not_found")
        return [], False
    try:
        # WinGet currently permits list --count values only up to 1000.
        output = run([executable, "list", "--disable-interactivity", "--accept-source-agreements", "--count", "1000"])
        lines = output.splitlines()
        header_index = next((i for i, line in enumerate(lines) if re.search(r"\bID\b", line, re.I)
                             and re.search(r"\bVersion\b", line, re.I)), None)
        if header_index is None:
            raise ValueError("winget_table_unavailable")
        header = lines[header_index]
        id_start = re.search(r"\bID\b", header, re.I).start()
        version_match = re.search(r"\bVersion\b", header, re.I)
        later = [match.start() for label in ("Available", "Source")
                 if (match := re.search(rf"\b{label}\b", header, re.I)) and match.start() > version_match.start()]
        version_end = min(later) if later else len(header)
        entries = []
        for line in lines[header_index + 1:]:
            if not line.strip() or set(line.strip()) == {"-"}:
                continue
            package_id = line[id_start:version_match.start()].strip().split()[0:1]
            version = line[version_match.start():version_end].strip().split()[0:1]
            name = line[:id_start].strip()
            if not name or not package_id:
                continue
            entries.append(_make_entry(name=name, version=version[0] if version else None, publisher=None,
                architecture="UNKNOWN", install_date=None, install_location=None, package_id=package_id[0],
                source="WINGET", scope="UNKNOWN"))
        return entries[:2000], True
    except subprocess.TimeoutExpired:
        category = "timeout"
    except subprocess.SubprocessError as exc:
        category = f"process_error:{type(exc).__name__}"
    except PermissionError as exc:
        category = f"access_denied:{getattr(exc, 'winerror', None) or 'unknown'}"
    except FileNotFoundError:
        category = "executable_not_found"
    except RuntimeError as exc:
        category = str(exc).split(":", 1)[0]
    except ValueError as exc:
        category = str(exc)
    except OSError as exc:
        category = f"process_error:{getattr(exc, 'winerror', None) or type(exc).__name__}"
    else:
        return entries[:2000], True
    account, session = _execution_context()
    logging.getLogger("labguard_client").warning(
        "WinGet inventory query failed reason=%s account=%s session=%s executable_found=true local_app_data_present=%s",
        category[:64], account, session, bool(os.environ.get("LOCALAPPDATA")))
    if category.startswith("access_denied"):
        errors.append("winget_access_denied")
    elif category == "timeout":
        errors.append("winget_timeout")
    elif category == "package_registration":
        errors.append("winget_package_registration_unavailable")
    elif category == "executable_not_found":
        errors.append("winget_executable_not_found")
    elif category.startswith("command_failed"):
        errors.append("winget_command_failed")
    elif category.startswith("process_error"):
        errors.append("winget_process_error")
    else:
        errors.append("winget_query_unavailable")
    return [], True


def collect_software_inventory(*, winreg_module=None, which=shutil.which, run=_run_fixed_command,
                               windows: bool | None = None) -> SoftwareInventory:
    """Read Windows uninstall metadata and optional WinGet listings."""
    errors: list[str] = []
    detected: list[str] = []
    if windows is None:
        windows = platform.system() == "Windows"
    entries: list[dict[str, Any]] = []
    if windows:
        if winreg_module is None:
            try:
                import winreg as winreg_module
            except ImportError:
                errors.append("registry_unavailable")
        if winreg_module is not None:
            environment = dict(os.environ)
            try:
                from labguard_client.features.software.gui_session import active_console_user_profile
                profile = active_console_user_profile()
                environment.update({
                    "USERPROFILE": str(profile),
                    "LOCALAPPDATA": str(profile / "AppData" / "Local"),
                    "APPDATA": str(profile / "AppData" / "Roaming"),
                })
            except Exception:
                # Registry collection still works without an active console user;
                # only per-user commands requiring those variables stay unsupported.
                pass
            entries.extend(_registry_entries(winreg_module, errors, environ=environment))
        winget, has_winget = _winget_entries(which, run, errors)
        if has_winget:
            detected.append("WINGET")
        entries.extend(winget)
    else:
        errors.append("windows_software_inventory_unavailable")
    entries = reconcile_inventory_entries(entries)
    for item in entries:
        for private_field in (
            "_msi_product_code", "_standard_uninstaller", "_registry_owner_sid",
            "_registry_view", "_registry_subkey", "_registry_uninstall_string",
            "_registry_quiet_uninstall_string",
            "_uninstall_executable", "_uninstall_arguments",
        ):
            item.pop(private_field, None)
    unique = {item["entry_key"]: item for item in entries}
    if len(unique) > MAX_ENTRIES:
        errors.append("inventory_entry_limit_exceeded")
    bounded = list(unique.values())[:MAX_ENTRIES]
    if len(errors) > MAX_ERRORS:
        errors = errors[:MAX_ERRORS]
    logging.getLogger("labguard_client").info(
        "Software inventory collected entries=%d errors=%d managers=%s",
        len(bounded), len(errors), ",".join(detected) or "none")
    return SoftwareInventory(bounded, errors, detected)


def registered_msi_product_code(entry_key: str, *, winreg_module=None) -> str | None:
    """Resolve a live inventory key to an MSI product GUID, without using uninstall strings."""
    if winreg_module is None:
        try:
            import winreg as winreg_module
        except ImportError:
            return None
    errors: list[str] = []
    for item in _registry_entries(winreg_module, errors):
        if item.get("entry_key") == entry_key:
            code = item.get("_msi_product_code")
            return code if isinstance(code, str) and re.fullmatch(
                r"\{[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}\}", code) else None
    return None


def registered_gui_uninstaller(target: dict[str, Any], *, allowed_user_sid: str | None = None,
                               environ: dict[str, str] | None = None,
                               winreg_module=None,
                               silent: bool = False) -> RegisteredGuiUninstaller:
    """Resolve the selected registry entry to one MSI or EXE uninstall command."""
    if os.name != "nt":
        raise RuntimeError("windows_interactive_session_required")
    if winreg_module is None:
        try:
            import winreg as winreg_module
        except ImportError as exc:
            raise RuntimeError("windows_registry_unavailable") from exc
    expected_fields = (
        "entry_key", "name", "publisher", "version", "architecture",
        "installation_scope",
    )
    if (not isinstance(target, dict) or any(field not in target for field in expected_fields)
            or not isinstance(target.get("entry_key"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", target["entry_key"])
            or target.get("uninstaller_type") not in {"MSI", "EXE"}):
        raise RuntimeError("registry_uninstall_target_invalid")
    if target.get("installation_scope") not in {"MACHINE", "USER"}:
        raise RuntimeError("registry_uninstall_scope_unsupported")
    errors: list[str] = []
    records = _registry_entries(winreg_module, errors, preserve_duplicates=True)

    def same_installation(item: dict[str, Any]) -> bool:
        return item.get("source") == "WINDOWS_REGISTRY" and all(
            item.get(field) == target.get(field)
            for field in expected_fields
        )

    matches = [item for item in records if same_installation(item)]
    if target["installation_scope"] == "USER":
        if not isinstance(allowed_user_sid, str) or not allowed_user_sid:
            raise RuntimeError("interactive_user_identity_unavailable")
        matches = [item for item in matches
                   if str(item.get("_registry_owner_sid") or "").casefold()
                   == allowed_user_sid.casefold()]
    else:
        matches = [item for item in matches if item.get("_registry_owner_sid") is None]
    # HKCU/HKEY_USERS and 32/64-bit views can expose the same registry key.
    # Collapse only identical commands for the same owner/subkey; conflicts remain ambiguous.
    unique_matches: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for match in matches:
        if match.get("uninstaller_type") == "MSI":
            command_value = match.get("_msi_product_code")
        elif silent:
            command_value = match.get("_registry_quiet_uninstall_string")
        else:
            command_value = match.get("_registry_uninstall_string")
        command_identity = str(command_value or "")
        if match.get("uninstaller_type") == "MSI":
            command_identity = command_identity.casefold()
        identity = (
            str(match.get("_registry_owner_sid") or "").casefold(),
            str(match.get("_registry_subkey") or "").casefold(),
            str(match.get("uninstaller_type") or "").casefold(),
            command_identity,
        )
        unique_matches.setdefault(identity, match)
    matches = list(unique_matches.values())
    if not matches:
        raise RuntimeError("registry_uninstall_target_changed")
    if len(matches) != 1:
        raise RuntimeError("registry_uninstall_target_ambiguous")
    item = matches[0]
    if item.get("uninstaller_type") != target.get("uninstaller_type"):
        raise RuntimeError("registry_uninstaller_changed")
    if silent and not item.get("silent_uninstaller_available"):
        raise RuntimeError("registered_silent_uninstaller_unavailable")
    if target["uninstaller_type"] == "MSI":
        product_code = item.get("_msi_product_code")
        if not isinstance(product_code, str) or not re.fullmatch(
                r"\{[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}\}", product_code):
            raise RuntimeError("msi_product_code_unavailable")
        system_root = (environ or os.environ).get("SystemRoot") or r"C:\Windows"
        executable = Path(system_root) / "System32" / "msiexec.exe"
        try:
            executable = executable.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise RuntimeError("msiexec_unavailable") from exc
        if not executable.is_file() or executable.name.casefold() != "msiexec.exe":
            raise RuntimeError("msiexec_unavailable")
        arguments = ("/x", product_code, "/qn", "/norestart") if silent else ("/x", product_code)
        return RegisteredGuiUninstaller("MSI", str(executable), arguments)
    if target["uninstaller_type"] != "EXE":
        raise RuntimeError("registry_uninstaller_unsupported")
    raw_command = (item.get("_registry_quiet_uninstall_string") if silent
                   else item.get("_registry_uninstall_string"))
    parsed = _parse_registered_uninstall_exe(
        raw_command, environ=environ, require_file=True,
        strip_quiet_switches=not silent)
    if parsed is None:
        raise RuntimeError("registered_uninstaller_unavailable")
    executable, arguments = parsed
    if _is_nsis_uninstaller(executable):
        # NSIS otherwise starts a temporary copy and exits the registry-launched
        # process before the GUI worker can follow the interactive uninstall.
        # _?= must be last; its Windows path must be passed without quotes.
        arguments = tuple(
            argument for argument in arguments
            if not argument.casefold().startswith("_?=")
        )
        arguments = (*arguments, f"_?={Path(executable).parent}")
    return RegisteredGuiUninstaller("EXE", executable, arguments)


def registered_standard_uninstaller(entry_key: str, *, winreg_module=None) -> str | None:
    """Resolve a fixed standard uninstaller filename inside the live install location."""
    if winreg_module is None:
        try:
            import winreg as winreg_module
        except ImportError:
            return None
    errors: list[str] = []
    for item in _registry_entries(winreg_module, errors):
        if item.get("entry_key") != entry_key:
            continue
        registered = item.pop("_standard_uninstaller", None)
        if isinstance(registered, str):
            try:
                resolved = Path(registered).resolve(strict=True)
                if (resolved.is_file() and not resolved.is_symlink()
                        and resolved.suffix.lower() == ".exe"
                        and re.fullmatch(r"(?i)uninstall(?:er)?\.exe|uninst(?:aller|000)?\.exe",
                                         resolved.name)):
                    return str(resolved)
            except (OSError, RuntimeError):
                pass
        install_location = item.get("install_location")
        if not isinstance(install_location, str) or not install_location.strip():
            return None
        try:
            root = Path(install_location).resolve(strict=True)
            if not root.is_dir():
                return None
        except (OSError, RuntimeError):
            return None
        names = ("uninstall.exe", "uninstaller.exe", "uninst.exe", "unins000.exe")
        candidates = [root / name for name in names]
        candidates.extend(sorted(root.glob("*uninstall*.exe"), key=lambda path: path.name.casefold())[:8])
        candidates.extend(sorted(root.glob("unins*.exe"), key=lambda path: path.name.casefold())[:8])
        seen: set[Path] = set()
        matches: list[Path] = []
        for candidate in candidates:
            try:
                resolved = candidate.resolve(strict=True)
                if resolved in seen or not resolved.is_file():
                    continue
                seen.add(resolved)
                if resolved.parent != root:
                    continue
                matches.append(resolved)
            except (OSError, RuntimeError):
                continue
        if len(matches) == 1:
            return str(matches[0])
        return None
    return None


def batch_entries(entries: list[dict[str, Any]], payload_base: dict[str, Any],
                  max_bytes: int = MAX_BATCH_BYTES) -> list[list[dict[str, Any]]]:
    """Partition inventory into protocol-safe batches, including payload metadata overhead."""
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for entry in entries:
        candidate = current + [entry]
        payload = {**payload_base, "batch_index": 255, "batch_count": 256, "entries": candidate}
        if current and (len(candidate) > 100 or len(json.dumps(payload, separators=(",", ":")).encode("utf-8")) > max_bytes):
            batches.append(current)
            current = [entry]
        else:
            current = candidate
        if len(json.dumps({**payload_base, "batch_index": 255, "batch_count": 256,
                           "entries": current}, separators=(",", ":")).encode("utf-8")) > max_bytes:
            raise ValueError("A software inventory entry exceeds the safe batch size")
    if current or not batches:
        batches.append(current)
    if len(batches) > 256:
        raise ValueError("Software inventory exceeds the supported batch count")
    return batches
