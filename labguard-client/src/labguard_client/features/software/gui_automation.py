"""Deterministic, accessibility-based installer UI helpers."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from enum import StrEnum
from typing import Any


WAIT_KEYWORDS = ["wait"]
INITIAL_LAUNCH_DELAY = 5
SERVER_DATA_REQUEST_INTERVAL = 5
CLICK_ACTION_DELAY = 5
INTERACTION_ACTION_DELAY = 3
PROCESS_MONITOR_INTERVAL = 2
POST_ACTION_TRANSITION_TIMEOUT = 60
IDLE_WARNING_SECONDS = 120
USER_INTERACTION_TIMEOUT = 300
CPU_ACTIVITY_THRESHOLD_SECONDS = 0.1
DISK_ACTIVITY_THRESHOLD_BYTES = 1
MAX_UI_COMPONENTS = 1000
MAX_UI_DEPTH = 20
MAX_INTERACTION_CONTROLS = 250


class AutomationState(StrEnum):
    LAUNCHING = "LAUNCHING"
    INITIAL_DELAY = "INITIAL_DELAY"
    CAPTURING = "CAPTURING"
    CACHE_LOOKUP = "CACHE_LOOKUP"
    EXECUTING_INTERACTIONS = "EXECUTING_INTERACTIONS"
    WAITING = "WAITING"
    POTENTIALLY_IDLE = "POTENTIALLY_IDLE"
    USER_INTERACTION_REQUIRED = "USER_INTERACTION_REQUIRED"
    VALIDATING = "VALIDATING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


_SIGNATURE_VERSION_RE = re.compile(r"\b(?:v)?\d+(?:\.\d+){1,3}(?:[-+][a-z0-9.-]+)?\b", re.I)
_SIGNATURE_DATE_RE = re.compile(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b")
_INTERACTIVE_TYPES = {"button", "checkbox", "radiobutton", "edit"}


class GuiAutomationError(RuntimeError):
    """The installer UI or requested interaction cannot be handled safely."""


@dataclass(frozen=True)
class CapturedUI:
    snapshot: dict[str, Any]
    controls: dict[str, Any]
    signature: str


@dataclass(frozen=True)
class ActivitySample:
    cpu_seconds: float
    read_bytes: int
    write_bytes: int
    processes: tuple[tuple[int, float], ...] = ()


@dataclass
class LaunchedInstaller:
    process_id: int
    process: subprocess.Popen | None = None
    handle: Any = None

    def poll(self) -> int | None:
        if self.process is not None:
            return self.process.poll()
        if self.handle is None:
            return 0
        try:
            import ctypes

            result = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(
                    self.handle, ctypes.byref(result)):
                return None
            return None if result.value == 259 else int(result.value)
        except (AttributeError, OSError):
            return None

    def cancel(self) -> bool:
        if self.process is not None:
            if self.process.poll() is not None:
                return False
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            except OSError:
                return False
            return True
        if self.handle is None or self.poll() is not None:
            return False
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel32.TerminateProcess.restype = wintypes.BOOL
            return bool(kernel32.TerminateProcess(wintypes.HANDLE(self.handle), 1))
        except (AttributeError, OSError):
            return False

    def close(self) -> None:
        if self.handle is not None:
            try:
                import ctypes

                ctypes.windll.kernel32.CloseHandle(self.handle)
            except (AttributeError, OSError):
                pass
            self.handle = None


def launch_installer(installer_path: Path) -> LaunchedInstaller:
    if os.name != "nt":
        raise GuiAutomationError("windows_interactive_session_required")
    suffix = installer_path.suffix.casefold()
    if suffix == ".msi":
        try:
            process = subprocess.Popen(
                ["msiexec.exe", "/i", str(installer_path)],
                cwd=str(installer_path.parent),
                shell=False,
            )
        except OSError as exc:
            if getattr(exc, "winerror", None) == 740:
                return _shell_execute_installer(
                    Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "msiexec.exe",
                    "runas",
                    subprocess.list2cmdline(["/i", str(installer_path)]),
                    working_directory=installer_path.parent,
                )
            raise GuiAutomationError(
                f"installer_launch_failed_{getattr(exc, 'winerror', None) or exc.errno or 'unknown'}"
            ) from exc
        return LaunchedInstaller(process.pid, process)
    if suffix == ".exe":
        try:
            process = subprocess.Popen(
                [str(installer_path)],
                cwd=str(installer_path.parent),
                shell=False,
            )
        except OSError as exc:
            if getattr(exc, "winerror", None) == 740:
                return _shell_execute_installer(installer_path, "runas")
            raise GuiAutomationError(
                f"installer_launch_failed_{getattr(exc, 'winerror', None) or exc.errno or 'unknown'}"
            ) from exc
        return LaunchedInstaller(process.pid, process)
    if suffix == ".msix":
        return _shell_execute_installer(installer_path, "open")
    raise GuiAutomationError("unsupported_gui_installer_type")


def launch_uninstaller(executable: Path, arguments: tuple[str, ...]) -> LaunchedInstaller:
    """Launch one registry-resolved local uninstaller without a shell."""
    if os.name != "nt":
        raise GuiAutomationError("windows_interactive_session_required")
    if (not executable.is_absolute() or executable.suffix.casefold() != ".exe"
            or executable.name.casefold() in {
                "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
                "mshta.exe", "rundll32.exe", "regsvr32.exe", "bash.exe", "sh.exe",
                "python.exe", "pythonw.exe", "msiexec.exe",
            }
            or len(arguments) > 64
            or any(not isinstance(value, str) or len(value) > 1024
                   or any(char in value for char in ("\x00", "\r", "\n"))
                   for value in arguments)):
        raise GuiAutomationError("registered_uninstaller_invalid")
    try:
        if executable.is_symlink():
            raise GuiAutomationError("registered_uninstaller_unavailable")
        resolved = executable.resolve(strict=True)
        if not resolved.is_file():
            raise GuiAutomationError("registered_uninstaller_unavailable")
        nsis_arguments = [index for index, value in enumerate(arguments)
                          if value.casefold().startswith("_?=")]
        if nsis_arguments:
            if (len(nsis_arguments) != 1 or nsis_arguments[0] != len(arguments) - 1
                    or '"' in arguments[-1]):
                raise GuiAutomationError("registered_uninstaller_invalid")
            parameters = _uninstaller_parameter_string(arguments)
            # NSIS requires _?= to be the final raw command-line text with no
            # quotes, including when the install directory contains spaces.
            command = f"{subprocess.list2cmdline([str(resolved)])} {parameters}"
            process = subprocess.Popen(
                command, executable=str(resolved), cwd=str(resolved.parent), shell=False)
        else:
            parameters = subprocess.list2cmdline(list(arguments))
            process = subprocess.Popen(
                [str(resolved), *arguments], cwd=str(resolved.parent), shell=False)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740:
            return _shell_execute_installer(
                resolved, "runas", parameters,
                working_directory=resolved.parent,
            )
        raise GuiAutomationError(
            f"uninstaller_launch_failed_{getattr(exc, 'winerror', None) or exc.errno or 'unknown'}"
        ) from exc
    except GuiAutomationError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise GuiAutomationError("registered_uninstaller_unavailable") from exc
    return LaunchedInstaller(process.pid, process)


def _uninstaller_parameter_string(arguments: tuple[str, ...]) -> str:
    """Format arguments while keeping NSIS's final _?= path unquoted."""
    nsis_arguments = [index for index, value in enumerate(arguments)
                      if value.casefold().startswith("_?=")]
    if not nsis_arguments:
        return subprocess.list2cmdline(list(arguments))
    if (len(nsis_arguments) != 1 or nsis_arguments[0] != len(arguments) - 1
            or '"' in arguments[-1]):
        raise GuiAutomationError("registered_uninstaller_invalid")
    prefix = subprocess.list2cmdline(list(arguments[:-1]))
    return f"{prefix} {arguments[-1]}".strip()


def _shell_execute_installer(installer_path: Path, verb: str,
                             parameters: str | None = None,
                             *, working_directory: Path | None = None) -> LaunchedInstaller:
    try:
        import ctypes
        from ctypes import wintypes

        class ShellExecuteInfo(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("fMask", wintypes.ULONG),
                ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR),
                ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR),
                ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE),
                ("hProcess", wintypes.HANDLE),
            ]

        info = ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x00000040
        info.lpVerb = verb
        info.lpFile = str(installer_path)
        info.lpParameters = parameters
        info.lpDirectory = str(working_directory or installer_path.parent)
        info.nShow = 1
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            if verb == "runas" and error == 1223:
                raise GuiAutomationError("installer_elevation_cancelled")
            raise GuiAutomationError(f"installer_shell_execute_failed_{error}")

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
        kernel32.GetProcessId.restype = wintypes.DWORD
        process_id = kernel32.GetProcessId(info.hProcess)
        if not info.hProcess or not process_id:
            if info.hProcess:
                kernel32.CloseHandle(info.hProcess)
            raise GuiAutomationError("installer_process_unavailable")
        return LaunchedInstaller(int(process_id), handle=info.hProcess)
    except GuiAutomationError:
        raise
    except (AttributeError, OSError) as exc:
        raise GuiAutomationError("installer_shell_execute_unavailable") from exc


def _process_tree_identities(root_pid: int,
                             tracked: tuple[tuple[int, float], ...] = ()) -> dict[int, tuple[Any, float]]:
    import psutil

    identities: dict[int, tuple[Any, float]] = {}
    pending: list[int] = []
    root_created_at = dict(tracked).get(root_pid)
    if root_created_at is None:
        pending.append(root_pid)
    for pid, created_at in tracked:
        try:
            process = psutil.Process(pid)
            actual_created_at = process.create_time()
            if abs(actual_created_at - created_at) < 0.01:
                identities[pid] = (process, created_at)
                pending.append(pid)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    while pending:
        pid = pending.pop()
        try:
            process = psutil.Process(pid)
            created_at = process.create_time()
            identities[pid] = (process, created_at)
            pending.extend(child.pid for child in process.children())
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return identities


def capture_installer_ui(root_pid: int, installer_identity: dict[str, Any],
                         tracked_processes: tuple[tuple[int, float], ...] = ()) -> CapturedUI:
    try:
        from pywinauto import Desktop
    except ImportError as exc:
        raise GuiAutomationError("pywinauto_unavailable") from exc

    pids = set(_process_tree_identities(root_pid, tracked_processes))
    desktop = Desktop(backend="uia")
    candidates = []
    try:
        windows = desktop.windows(visible_only=True)
    except Exception as exc:
        raise GuiAutomationError("installer_windows_unavailable") from exc
    for window in windows:
        try:
            if int(window.process_id()) in pids:
                candidates.append(window)
        except Exception:
            continue
    if not candidates:
        raise GuiAutomationError("installer_window_not_found")

    try:
        import win32con
        import win32gui

        z_order: dict[int, int] = {}
        handle = win32gui.GetTopWindow(0)
        for index in range(5000):
            if not handle:
                break
            z_order[int(handle)] = index
            handle = win32gui.GetWindow(handle, win32con.GW_HWNDNEXT)
        candidates.sort(key=lambda item: z_order.get(int(item.handle), 5001))
    except (ImportError, OSError, AttributeError):
        pass

    selected = candidates[0]
    for candidate in candidates:
        try:
            if candidate.is_active():
                selected = candidate
                break
        except Exception:
            continue

    while True:
        try:
            if selected.is_enabled():
                break
            child_dialogs = [
                child for child in selected.children()
                if str(_element_info(child, "control_type", "")).casefold() == "window"
                and child.is_visible() and child.is_enabled()
            ]
        except Exception:
            child_dialogs = []
        if not child_dialogs:
            break
        selected = child_dialogs[0]
    return capture_window(selected, installer_identity)


class WaitingStateTracker:
    def __init__(self) -> None:
        self.idle_since: float | None = None
        self.warning_reported = False
        self.escalation_reported = False

    def update(self, now: float, *, waiting: bool, active: bool) -> str | None:
        if not waiting or active:
            self.idle_since = None
            self.warning_reported = False
            self.escalation_reported = False
            return "WAITING" if waiting else None
        if self.idle_since is None:
            self.idle_since = now
        idle_seconds = now - self.idle_since
        if idle_seconds >= USER_INTERACTION_TIMEOUT and not self.escalation_reported:
            self.escalation_reported = True
            return "USER_INTERACTION_REQUIRED"
        if idle_seconds >= IDLE_WARNING_SECONDS and not self.warning_reported:
            self.warning_reported = True
            return "POTENTIALLY_IDLE"
        return "WAITING"


def _element_info(control: Any, attribute: str, default: Any = "") -> Any:
    try:
        return getattr(control.element_info, attribute)
    except Exception:
        return default


def _call_or_value(control: Any, attribute: str) -> Any:
    try:
        value = getattr(control, attribute)
        return value() if callable(value) else value
    except Exception:
        return None


def _password_state(control: Any) -> bool | None:
    is_password = _element_info(control, "is_password", None)
    if isinstance(is_password, bool):
        return is_password

    try:
        is_password = control.iface_element.CurrentIsPassword
    except Exception:
        is_password = None
    if isinstance(is_password, bool):
        return is_password

    handle = _call_or_value(control, "handle")
    if handle is None:
        return None
    try:
        import win32con
        import win32gui

        handle = int(handle)
        native_class = win32gui.GetClassName(handle).casefold()
        if native_class not in {"edit", "tedit", "tnewedit", "tnewmemo"}:
            return None
        style = win32gui.GetWindowLong(handle, win32con.GWL_STYLE)
        return bool(int(style) & win32con.ES_PASSWORD)
    except Exception:
        return None


def _normalized_text(value: Any) -> str:
    text = " ".join(str(value or "").split()).casefold()
    text = _SIGNATURE_DATE_RE.sub("{date}", text)
    text = _SIGNATURE_VERSION_RE.sub("{version}", text)
    return text[:500]


def ui_transition_signature(snapshot: dict[str, Any] | None) -> str:
    """Hash stable accessible UI text and control state for transition checks."""
    if not isinstance(snapshot, dict):
        return ""
    tree = snapshot.get("component_tree")
    if not isinstance(tree, dict):
        return ""

    surface: list[dict[str, Any]] = []
    visited = 0

    def visit(component: dict[str, Any], depth: int = 0) -> None:
        nonlocal visited
        visited += 1
        if visited > MAX_UI_COMPONENTS or depth > MAX_UI_DEPTH:
            return
        control_type = str(component.get("type") or "unknown").casefold()
        if control_type in {"scrollbar", "titlebar", "menubar", "menuitem"}:
            return
        if control_type in {"text", "button", "checkbox", "radiobutton", "progressbar"}:
            item: dict[str, Any] = {
                "type": control_type,
                "label": _normalized_text(component.get("text") or component.get("name")),
            }
            if control_type in {"button", "checkbox", "radiobutton"}:
                item["enabled"] = component.get("enabled", "unknown")
            if control_type in {"checkbox", "radiobutton"}:
                item["state"] = _normalized_selection_state(
                    component.get("selection_state"), control_type) or "unknown"
            if control_type == "progressbar":
                item["progress"] = component.get("progress")
            if (item["label"] or control_type in {"checkbox", "radiobutton", "progressbar"}
                    or item.get("enabled") is not None):
                surface.append(item)
        for child in component.get("children", []):
            if isinstance(child, dict):
                visit(child, depth + 1)

    visit(tree)
    payload = {
        "version": 1,
        "title": _normalized_text(snapshot.get("title") or snapshot.get("window_title")),
        "surface": surface,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _progress_value(control: Any) -> dict[str, Any] | None:
    pattern = None
    try:
        pattern = control.iface_range_value
    except Exception:
        pass

    values: dict[str, Any] = {}
    if pattern is not None:
        for field, attribute in (
            ("current", "CurrentValue"),
            ("minimum", "Minimum"),
            ("maximum", "Maximum"),
        ):
            try:
                values[field] = float(getattr(pattern, attribute))
            except (AttributeError, TypeError, ValueError):
                continue
    if "current" not in values:
        value = _call_or_value(control, "get_value")
        try:
            values["current"] = float(value)
        except (TypeError, ValueError):
            pass
    return values or None


def _normalized_selection_state(value: Any, kind: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        numeric = int(value)
    else:
        numeric = None
        try:
            numeric = int(getattr(value, "value", value))
        except (TypeError, ValueError, OverflowError):
            pass
    if numeric is not None:
        if kind == "checkbox":
            return {0: "unchecked", 1: "checked", 2: "indeterminate"}.get(numeric)
        return {0: "not selected", 1: "selected", 2: "indeterminate"}.get(numeric)

    normalized = re.sub(r"[_.\s]+", " ", str(value).strip().casefold())
    normalized = re.sub(r"\s*\(\s*[012]\s*\)\s*$", "", normalized)
    normalized = re.sub(r"^(?:toggle state|togglestate|togglepattern|selection item state)\s*", "", normalized)
    states = {
        "off": "unchecked" if kind == "checkbox" else "not selected",
        "unchecked": "unchecked",
        "false": "unchecked" if kind == "checkbox" else "not selected",
        "0": "unchecked" if kind == "checkbox" else "not selected",
        "on": "checked" if kind == "checkbox" else "selected",
        "checked": "checked",
        "selected": "selected",
        "true": "checked" if kind == "checkbox" else "selected",
        "1": "checked" if kind == "checkbox" else "selected",
        "not selected": "not selected",
        "unselected": "not selected",
        "indeterminate": "indeterminate",
        "mixed": "indeterminate",
        "2": "indeterminate",
    }
    return states.get(normalized)


def _native_inno_toggle_state(control: Any, kind: str) -> str | None:
    """Read standard Inno Setup checkbox/radio HWND state when UIA omits it."""
    class_name = re.sub(
        r"[^a-z0-9]", "", str(_element_info(control, "class_name", "") or "").casefold())
    class_token = "tnewcheckbox" if kind == "checkbox" else "tnewradiobutton"
    if class_token not in class_name and class_name != "button":
        return None

    raw_style = _element_info(control, "style", None)
    try:
        style = int(raw_style)
    except (TypeError, ValueError):
        try:
            style = int(str(raw_style), 0)
        except (TypeError, ValueError):
            return None
    button_style = style & 0xF
    supported_styles = {2, 3, 5, 6} if kind == "checkbox" else {4, 9}
    if button_style not in supported_styles:
        return None

    handle = _call_or_value(control, "handle")
    try:
        handle = int(handle)
    except (TypeError, ValueError, OverflowError):
        return None
    if handle <= 0:
        return None

    try:
        import ctypes
        import ctypes.wintypes

        send_message = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
        send_message.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM,
            ctypes.wintypes.LPARAM,
            ctypes.wintypes.UINT,
            ctypes.wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        send_message.restype = ctypes.wintypes.LPARAM
        result = ctypes.c_size_t()
        delivered = send_message(
            handle, 0x00F0, 0, 0, 0x0002, 500, ctypes.byref(result))
        if delivered and result.value in {0, 1, 2}:
            return _normalized_selection_state(result.value, kind)
    except Exception:
        return None
    return None


def _legacy_accessible_selection_state(control: Any, kind: str) -> str | None:
    """Read checked state from the element's MSAA/LegacyIAccessible state."""
    try:
        raw_state = control.iface_legacy_iaccessible.CurrentState
        state = int(getattr(raw_state, "value", raw_state))
    except Exception:
        return None

    # Win32 STATE_SYSTEM_MIXED and STATE_SYSTEM_CHECKED. For radio buttons,
    # MSAA also represents the active choice with STATE_SYSTEM_CHECKED.
    if kind == "checkbox" and state & 0x20:
        return "indeterminate"
    if state & 0x10:
        return "checked" if kind == "checkbox" else "selected"
    if kind == "checkbox":
        return "unchecked"
    return "not selected"


def _selection_state(control: Any, control_type: str) -> str | None:
    kind = control_type.casefold()
    if kind not in {"checkbox", "radiobutton"}:
        return None

    # Prefer UIA's TogglePattern for checkboxes. Some controls expose
    # LegacyIAccessible state that disagrees with their current toggle state.
    accessors = (
        ("get_toggle_state",),
        ("iface_toggle", "CurrentToggleState"),
        ("get_check_state",),
    ) if kind == "checkbox" else (
        ("is_selected",),
        ("iface_selection_item", "CurrentIsSelected"),
        ("get_toggle_state",),
        ("iface_toggle", "CurrentToggleState"),
        ("get_check_state",),
    )
    for path in accessors:
        try:
            value = control
            for attribute in path:
                value = getattr(value, attribute)
            value = value() if callable(value) else value
        except Exception:
            continue
        state = _normalized_selection_state(value, kind)
        if state is not None:
            return state

    # LegacyIAccessible is a useful fallback when UIA does not expose a
    # TogglePattern, but must not override a readable UIA checkbox state.
    legacy_state = _legacy_accessible_selection_state(control, kind)
    if legacy_state is not None:
        return legacy_state

    # Some installers expose virtual checkboxes under a shared HWND. Prefer
    # the per-control accessibility state above; use BM_GETCHECK only when it
    # has no readable state for a standard native control.
    native_state = _native_inno_toggle_state(control, kind)
    if native_state is not None:
        return native_state
    return "unknown"


def _component_record(control: Any, control_id: str) -> dict[str, Any]:
    control_type = str(_element_info(control, "control_type", "Unknown") or "Unknown")
    try:
        text = control.window_text()
    except Exception:
        text = ""
    name = _element_info(control, "name", "") or ""
    if not text and control_type.casefold() != "edit":
        text = name
    value = _call_or_value(control, "get_value")
    # Some installer controls expose an empty string through pywinauto's
    # get_value() wrapper even though the UIA ValuePattern has the current
    # contents. Treat whitespace as missing so the direct pattern can fill it.
    if value is None or not str(value).strip():
        try:
            current_value = control.iface_value.CurrentValue
            if current_value is not None and str(current_value).strip():
                value = current_value
        except Exception:
            pass
    try:
        rect = control.rectangle()
        bounds = {
            "left": rect.left,
            "top": rect.top,
            "right": rect.right,
            "bottom": rect.bottom,
            "width": rect.right - rect.left,
            "height": rect.bottom - rect.top,
        }
    except Exception:
        bounds = None
    try:
        visible: bool | str = bool(control.is_visible())
    except Exception:
        visible = "unknown"
    try:
        enabled: bool | str = bool(control.is_enabled())
    except Exception:
        enabled = "unknown"

    record: dict[str, Any] = {
        "control_id": control_id,
        "type": control_type,
        "name": " ".join(str(name).split())[:500],
        "text": " ".join(str(text).split())[:500],
        "value": " ".join(str(value or "").split())[:1000],
        "selection_state": _selection_state(control, control_type),
        "automation_id": str(_element_info(control, "automation_id", "") or "")[:300],
        "class_name": str(_element_info(control, "class_name", "") or "")[:300],
        "bounds": bounds,
        "visible": visible,
        "enabled": enabled,
    }
    if control_type.casefold() == "progressbar":
        record["progress"] = _progress_value(control)
    return record


def _signature_components(component: dict[str, Any] | None) -> dict[str, list[Any]]:
    """Return only the controls that define an installer page for cache matching."""
    result: dict[str, list[Any]] = {"buttons": [], "radios": [], "checkboxes": []}

    def visit(node: dict[str, Any]) -> None:
        control_type = str(node.get("type") or "Unknown").casefold()
        # Scrollbar arrows and window/menu chrome are not installer choices.
        # Ignore their full subtrees, including thumbs and title-bar buttons.
        if control_type in {"scrollbar", "titlebar", "menubar", "menuitem"}:
            return

        label = _normalized_text(node.get("text") or node.get("name"))
        automation_id = _normalized_text(node.get("automation_id"))
        if control_type == "button":
            result["buttons"].append({"label": label, "automation_id": automation_id})
        elif control_type == "radiobutton":
            result["radios"].append({
                "label": label,
                "automation_id": automation_id,
                "state": _normalized_selection_state(node.get("selection_state"), "radiobutton") or "unknown",
            })
        elif control_type == "checkbox":
            result["checkboxes"].append({"label": label, "automation_id": automation_id})

        for child in node.get("children", []):
            if isinstance(child, dict):
                visit(child)

    if component is not None:
        visit(component)
    return result


def _signature_heading(component: dict[str, Any] | None, title: str) -> str:
    """Pick a page label while ignoring repeated installer branding."""
    if component is None:
        return ""

    candidates: list[str] = []

    def visit(node: dict[str, Any], ancestors: tuple[str, ...] = ()) -> None:
        control_type = str(node.get("type") or "Unknown").casefold()
        if control_type == "text" and not any(
                ancestor in {
                    "titlebar", "menubar", "menuitem", "edit", "combobox", "progressbar",
                }
                for ancestor in ancestors):
            label = node.get("text") or node.get("name")
            normalized = _normalized_text(label)
            contains_windows_path = bool(re.search(
                r"(?:\b[a-z]:[\\/]|\\\\[^\s\\]+\\)", str(label or ""), re.I))
            contains_progress = bool(re.search(r"\b\d{1,3}(?:\.\d+)?\s*%", str(label or "")))
            if (normalized and normalized != _normalized_text(title)
                    and not contains_windows_path and not contains_progress):
                candidates.append(normalized)
        for child in node.get("children", []):
            if isinstance(child, dict):
                visit(child, (*ancestors, control_type))

    visit(component)
    if not candidates:
        return ""
    counts: dict[str, int] = {}
    for candidate in candidates:
        counts[candidate] = counts.get(candidate, 0) + 1
    return next((item for item in candidates if counts[item] == 1), candidates[0])


def create_ui_signature(title: str, installer_identity: dict[str, Any],
                        component_tree: dict[str, Any] | None) -> str:
    """Create a local-only page-change key; the server owns cache fingerprints."""
    operation = _normalized_text(installer_identity.get("operation") or "INSTALL")
    artifact_identity = {
        "operation": operation,
        "package_id": _normalized_text(installer_identity.get("package_id")),
        "sha256": str(installer_identity.get("sha256") or "").casefold(),
    }
    if operation == "uninstall":
        artifact_identity.update({
            "entry_key": _normalized_text(installer_identity.get("entry_key")),
            "version": _normalized_text(installer_identity.get("version")),
            "architecture": _normalized_text(installer_identity.get("architecture")),
            "installation_scope": _normalized_text(installer_identity.get("installation_scope")),
            "uninstaller_type": _normalized_text(installer_identity.get("uninstaller_type")),
        })
    payload = {
        "version": 1,
        "artifact": artifact_identity,
        "title": _normalized_text(title),
        "heading": _signature_heading(component_tree, title),
        "window_name": _normalized_text(component_tree.get("name")) if component_tree else "",
        "controls": _signature_components(component_tree),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def capture_window(window: Any, installer_identity: dict[str, Any],
                   *, max_depth: int = MAX_UI_DEPTH,
                   max_components: int = MAX_UI_COMPONENTS) -> CapturedUI:
    title = " ".join(str(_call_or_value(window, "window_text") or "").split())[:500]
    if not title:
        title = "(untitled window)"
    process_id = _call_or_value(window, "process_id")
    try:
        process_id = int(process_id)
    except (TypeError, ValueError):
        process_id = None

    controls: dict[str, Any] = {}
    count = 0

    def visit(control: Any, depth: int, control_id: str) -> dict[str, Any] | None:
        nonlocal count
        if count >= max_components:
            return None
        if depth > 0 and str(_element_info(control, "control_type", "")).casefold() == "window":
            return None
        try:
            if not control.is_visible():
                return None
        except Exception:
            pass
        record = _component_record(control, control_id)
        controls[control_id] = control
        count += 1
        node = {**record, "children": []}
        if depth >= max_depth or count >= max_components:
            return node
        try:
            children = control.children()
        except Exception:
            return node
        for index, child in enumerate(children):
            child_node = visit(child, depth + 1, f"{control_id}/{index}")
            if child_node is not None:
                node["children"].append(child_node)
            if count >= max_components:
                break
        return node

    tree = visit(window, 0, "root")
    snapshot = {
        "title": title,
        "process_id": process_id,
        "component_count": count,
        "component_limit_reached": count >= max_components,
        "component_tree": tree,
    }
    signature = create_ui_signature(title, installer_identity, tree)
    return CapturedUI(snapshot, controls, signature)


def interactive_controls(component_tree: dict[str, Any] | None) -> list[dict[str, Any]]:
    controls: list[dict[str, Any]] = []

    def visit(component: dict[str, Any]) -> None:
        control_type = component.get("type")
        if str(control_type).casefold() in _INTERACTIVE_TYPES:
            current_state: str
            if control_type in {"Button", "Edit"}:
                enabled = component.get("enabled")
                current_state = "enabled" if enabled is True else "disabled"
            else:
                current_state = _normalized_selection_state(
                    component.get("selection_state"), str(control_type).casefold()
                ) or "unknown"
            controls.append({
                "control_id": component["control_id"],
                "control_type": control_type,
                "text": "" if control_type == "Edit" else (
                    component.get("text") or component.get("name") or ""),
                "current_state": current_state,
            })
        for child in component.get("children", []):
            if isinstance(child, dict):
                visit(child)

    if component_tree is not None:
        visit(component_tree)
    return controls


def validate_interaction_response(response: dict[str, Any],
                                  snapshot: dict[str, Any],
                                  signature: str,
                                  *, allow_cached_state_changes: bool = False) -> None:
    if (not isinstance(response, dict)
            or response.get("schema_version") not in {1, 2}):
        raise GuiAutomationError("invalid_interaction_response")
    status = response.get("status")
    if status not in {"approved", "ignored"} or response.get("ui_signature") != signature:
        raise GuiAutomationError("interaction_precondition_mismatch")
    sequence = response.get("interaction_sequence")
    expected = interactive_controls(snapshot.get("component_tree"))
    if (any(item["control_type"] == "Edit" for item in expected)
            and response.get("schema_version") != 2):
        raise GuiAutomationError("gui_edit_schema_version_required")
    if not isinstance(sequence, list) or len(sequence) > len(expected):
        raise GuiAutomationError("interaction_sequence_incomplete")
    if len(sequence) > MAX_INTERACTION_CONTROLS:
        raise GuiAutomationError("interaction_sequence_too_large")

    expected_by_id = {}
    if sequence:
        expected_by_id = {
            control["control_id"]: (index, control)
            for index, control in enumerate(expected)
            if isinstance(control.get("control_id"), str) and control["control_id"]
        }
        if len(expected_by_id) != len(expected):
            raise GuiAutomationError("interaction_control_mismatch")
    last_expected_index = -1
    for sequence_index, action in enumerate(sequence, 1):
        if not isinstance(action, dict) or action.get("sequence") != sequence_index:
            raise GuiAutomationError("interaction_sequence_order_invalid")
        control_id = action.get("control_id")
        if not isinstance(control_id, str):
            raise GuiAutomationError("interaction_control_mismatch")
        match = expected_by_id.get(control_id)
        if match is None:
            raise GuiAutomationError("interaction_control_mismatch")
        expected_index, control = match
        if expected_index <= last_expected_index:
            raise GuiAutomationError("interaction_sequence_order_invalid")
        for field in ("control_id", "control_type", "text"):
            if action.get(field) != control[field]:
                raise GuiAutomationError("interaction_control_mismatch")
        last_expected_index = expected_index
        action_name = action.get("action")
        if action.get("current_state") != control["current_state"]:
            cached_state_is_safe = allow_cached_state_changes and (
                control["control_type"] == "CheckBox"
                and action_name in {"none", "set_state"}
                and (action_name == "none" or control["current_state"] in {"checked", "unchecked"})
                or control["control_type"] == "RadioButton"
                and action_name in {"none", "select"}
                and (action_name == "none" or control["current_state"] in {"selected", "not selected"})
            )
            if not cached_state_is_safe:
                raise GuiAutomationError("interaction_control_mismatch")
        if control["control_type"] == "Button":
            if action.get("text_value") is not None:
                raise GuiAutomationError("invalid_interaction_response")
            if action_name not in {"none", "click"}:
                raise GuiAutomationError("invalid_button_action")
            if control["current_state"] != "enabled" and action_name != "none":
                raise GuiAutomationError("disabled_control_action")
        elif control["control_type"] == "CheckBox":
            if action.get("text_value") is not None:
                raise GuiAutomationError("invalid_interaction_response")
            if action_name not in {"none", "set_state"}:
                raise GuiAutomationError("invalid_checkbox_action")
            if action_name == "set_state" and action.get("desired_state") not in {"checked", "unchecked"}:
                raise GuiAutomationError("invalid_checkbox_state")
        elif control["control_type"] == "RadioButton":
            if action.get("text_value") is not None:
                raise GuiAutomationError("invalid_interaction_response")
            if action_name not in {"none", "select"}:
                raise GuiAutomationError("invalid_radio_action")
            if action_name == "select" and action.get("desired_state") != "selected":
                raise GuiAutomationError("invalid_radio_state")
        elif control["control_type"] == "Edit":
            text_value = action.get("text_value")
            if action_name not in {"none", "set_text"}:
                raise GuiAutomationError("invalid_edit_action")
            if action_name == "set_text":
                if (control["current_state"] != "enabled"
                        or not isinstance(text_value, str)
                        or len(text_value) > 2048
                        or "\x00" in text_value):
                    raise GuiAutomationError("invalid_edit_text")
            elif text_value is not None:
                raise GuiAutomationError("invalid_edit_text")

    text_bytes = 0
    for item in sequence:
        if isinstance(item, dict) and item.get("text_value") is not None:
            value = item["text_value"]
            if not isinstance(value, str):
                raise GuiAutomationError("invalid_edit_text")
            text_bytes += len(value.encode("utf-8"))
    if text_bytes > 8192:
        raise GuiAutomationError("invalid_edit_text")

    if type(response.get("expected_transition")) is not bool:
        raise GuiAutomationError("expected_transition_required")
    button_clicks = [
        item for item in sequence
        if item.get("control_type") == "Button" and item.get("action") == "click"
    ]
    if len(button_clicks) > 1:
        raise GuiAutomationError("multiple_button_clicks_unsupported")
    if status == "ignored" and (
            response["expected_transition"]
            or any(item.get("action") != "none" for item in sequence)):
        raise GuiAutomationError("ignored_decision_contains_actions")
    if button_clicks and not response["expected_transition"]:
        raise GuiAutomationError("button_transition_precondition_required")


def _read_current_selection(control: Any, control_type: str) -> str:
    return _selection_state(control, control_type) or "unknown"


def _edit_text_matches(control: Any, text_value: str) -> bool | None:
    observed_values: list[str] = []
    try:
        getter = getattr(control, "get_value", None)
        observed = getter() if callable(getter) else None
        if observed is not None:
            observed_values.append(str(observed))
    except Exception:
        pass
    try:
        observed = control.iface_value.CurrentValue
        if observed is not None:
            observed_values.append(str(observed))
    except Exception:
        pass
    if any(observed == text_value for observed in observed_values):
        return True
    return False if observed_values else None


def _set_edit_text_via_native_message(control: Any, text_value: str) -> bool:
    try:
        import win32con
        import win32gui

        handle = int(control.handle)
        if not handle or not win32gui.IsWindow(handle):
            return False
        return bool(win32gui.SendMessage(
            handle, win32con.WM_SETTEXT, 0, text_value))
    except Exception:
        return False


def _set_edit_text_via_keyboard(control: Any, window: Any, text_value: str) -> None:
    if window is not None:
        try:
            if window.is_minimized():
                window.restore()
            window.set_focus()
        except Exception:
            # The edit control's own focus method may still activate its window.
            pass
    try:
        control.set_focus()
    except Exception:
        try:
            control.click_input()
        except Exception as exc:
            raise GuiAutomationError("edit_text_focus_failed") from exc
    if _call_or_value(control, "has_keyboard_focus") is False:
        try:
            control.click_input()
        except Exception as exc:
            raise GuiAutomationError("edit_text_focus_failed") from exc
        if _call_or_value(control, "has_keyboard_focus") is False:
            raise GuiAutomationError("edit_text_focus_failed")

    # Use Unicode SendInput events instead of parsing text as a key sequence;
    # characters such as ^, %, +, braces, and non-ASCII passwords stay literal.
    try:
        from pywinauto import keyboard

        keyboard.send_keys("^a", pause=0, turn_off_numlock=False)
        encoded = text_value.encode("utf-16-le", "surrogatepass")
        for offset in range(0, len(encoded), 2):
            code_unit = encoded[offset] | (encoded[offset + 1] << 8)
            keyboard.KeyAction(chr(code_unit)).run()
    except Exception as exc:
        raise GuiAutomationError("edit_text_keyboard_failed") from exc


def apply_interaction_action(action: dict[str, Any], control: Any,
                             window: Any = None, *,
                             password_field: bool = False) -> bool:
    """Apply one validated action; return whether a UI mutation was performed."""
    action_name = action["action"]
    if action_name == "none":
        return False
    try:
        enabled = bool(control.is_enabled())
    except Exception as exc:
        raise GuiAutomationError("control_enabled_state_unavailable") from exc
    if not enabled:
        raise GuiAutomationError("disabled_control_action")

    control_type = action["control_type"]
    if control_type == "Button" and action_name == "click":
        if window is None:
            raise GuiAutomationError("button_window_unavailable")
        apply_mouse_fallback(action, control, window)
        return True
    if control_type == "CheckBox" and action_name == "set_state":
        current = _read_current_selection(control, control_type)
        desired = action["desired_state"]
        if current == desired:
            return False
        if current not in {"checked", "unchecked"}:
            raise GuiAutomationError("checkbox_state_unavailable")

        # Prefer state-setting methods, then UIA TogglePattern, then a physical
        # click. Some installer controls expose TogglePattern but reject Toggle;
        # verifying after every attempt avoids applying a second toggle if the
        # first operation changed the state before raising an error.
        methods = (
            "check" if desired == "checked" else "uncheck",
            "toggle",
            "click_input",
        )
        last_error: Exception | None = None
        attempted = False
        for method in methods:
            try:
                operation = getattr(control, method, None)
            except Exception as exc:
                last_error = exc
                continue
            if not callable(operation):
                continue
            attempted = True
            try:
                operation()
            except Exception as exc:
                last_error = exc

            observed = _read_current_selection(control, control_type)
            if observed == desired:
                return True
            if observed == "unknown":
                raise GuiAutomationError("checkbox_state_transition_failed")
            if observed != current:
                raise GuiAutomationError("checkbox_state_transition_failed")

        if not attempted:
            raise GuiAutomationError("checkbox_state_control_unavailable")
        if last_error is not None:
            raise GuiAutomationError("checkbox_state_action_failed") from last_error
        raise GuiAutomationError("checkbox_state_transition_failed")
    if control_type == "RadioButton" and action_name == "select":
        if _read_current_selection(control, control_type) == "selected":
            return False
        operation = getattr(control, "select", None)
        if callable(operation):
            operation()
        else:
            control.click()
        return True
    if control_type == "Edit" and action_name == "set_text":
        text_value = action.get("text_value")
        if (not isinstance(text_value, str) or len(text_value) > 2048
                or "\x00" in text_value):
            raise GuiAutomationError("invalid_edit_text")
        password_state = _password_state(control) or password_field
        errors: list[Exception] = []

        try:
            if password_state is not True:
                try:
                    set_value = getattr(
                        getattr(control, "iface_value", None), "SetValue", None)
                    if callable(set_value):
                        set_value(text_value)
                        if _edit_text_matches(control, text_value) is True:
                            return True
                except Exception as exc:
                    errors.append(exc)

                if (_set_edit_text_via_native_message(control, text_value)
                        and _edit_text_matches(control, text_value) is True):
                    return True

            _set_edit_text_via_keyboard(control, window, text_value)
            matches = _edit_text_matches(control, text_value)
            if matches is True or matches is None or password_state is True:
                return True
            raise GuiAutomationError("edit_text_verification_failed")
        except GuiAutomationError:
            raise
        except Exception as exc:
            errors.append(exc)
            error_kind = type(errors[-1]).__name__.casefold()[:24]
            raise GuiAutomationError(f"edit_text_action_failed_{error_kind}") from None
        return True
    raise GuiAutomationError("unsupported_control_action")


def apply_mouse_fallback(action: dict[str, Any], control: Any, window: Any) -> bool:
    """Simulate one approved button click after foregrounding its live window."""
    if action.get("control_type") != "Button" or action.get("action") != "click":
        raise GuiAutomationError("mouse_fallback_action_unsupported")

    try:
        if window.is_minimized():
            window.restore()
        window.set_focus()
        time.sleep(0.1)
        if not window.is_active():
            raise GuiAutomationError("mouse_fallback_window_not_foreground")
        if not control.is_visible():
            raise GuiAutomationError("mouse_fallback_control_not_visible")
        if not control.is_enabled():
            raise GuiAutomationError("mouse_fallback_control_disabled")
    except GuiAutomationError:
        raise
    except Exception as exc:
        raise GuiAutomationError("mouse_fallback_window_activation_failed") from exc

    try:
        control.click_input()
    except Exception as exc:
        raise GuiAutomationError("mouse_fallback_click_failed") from exc
    return True


def validate_postcondition(before_signature: str, after_signature: str,
                           expected_transition: bool) -> bool:
    return (before_signature != after_signature) if expected_transition else True


def has_wait_keyword(snapshot: dict[str, Any],
                     keywords: list[str] | None = None) -> bool:
    terms = [word.casefold() for word in (keywords or WAIT_KEYWORDS)]

    def visit(component: dict[str, Any]) -> bool:
        text = " ".join(str(component.get(key) or "") for key in ("name", "text")).casefold()
        if any(keyword in text for keyword in terms):
            return True
        return any(visit(child) for child in component.get("children", [])
                   if isinstance(child, dict))

    tree = snapshot.get("component_tree")
    return visit(tree) if isinstance(tree, dict) else False


def has_meaningful_activity(previous: ActivitySample, current: ActivitySample) -> bool:
    return (
        current.cpu_seconds - previous.cpu_seconds >= CPU_ACTIVITY_THRESHOLD_SECONDS
        or current.read_bytes - previous.read_bytes >= DISK_ACTIVITY_THRESHOLD_BYTES
        or current.write_bytes - previous.write_bytes >= DISK_ACTIVITY_THRESHOLD_BYTES
    )


def sample_process_tree(root_pid: int,
                        tracked_processes: tuple[tuple[int, float], ...] = ()) -> ActivitySample:
    import psutil

    identities = _process_tree_identities(root_pid, tracked_processes)
    cpu_seconds = 0.0
    read_bytes = 0
    write_bytes = 0
    for process, _ in identities.values():
        try:
            cpu = process.cpu_times()
            cpu_seconds += cpu.user + cpu.system
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
        try:
            io = process.io_counters()
            read_bytes += io.read_bytes
            write_bytes += io.write_bytes
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess,
                AttributeError, NotImplementedError):
            pass
    process_identities = tuple((pid, created_at) for pid, (_, created_at) in identities.items())
    return ActivitySample(cpu_seconds, read_bytes, write_bytes, process_identities)


def wait_for_seconds(seconds: float) -> None:
    time.sleep(seconds)
