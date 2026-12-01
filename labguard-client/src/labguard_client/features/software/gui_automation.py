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
PROCESS_MONITOR_INTERVAL = 2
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
_INTERACTIVE_TYPES = {"button", "checkbox", "radiobutton"}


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


def _normalized_text(value: Any) -> str:
    text = " ".join(str(value or "").split()).casefold()
    text = _SIGNATURE_DATE_RE.sub("{date}", text)
    text = _SIGNATURE_VERSION_RE.sub("{version}", text)
    return text[:500]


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
    if not text:
        text = name
    value = _call_or_value(control, "get_value")
    if value is None:
        try:
            value = control.iface_value.CurrentValue
        except Exception:
            value = ""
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


def _signature_component(component: dict[str, Any]) -> dict[str, Any]:
    control_type = str(component.get("type") or "Unknown")
    normalized_type = control_type.casefold()
    label = ""
    if normalized_type not in {"progressbar", "edit", "list", "listitem"}:
        label = _normalized_text(component.get("text") or component.get("name"))
    progress = component.get("progress")
    result: dict[str, Any] = {
        "type": control_type,
        "class_name": _normalized_text(component.get("class_name")),
        "automation_id": _normalized_text(component.get("automation_id")),
        "label": label,
        "children": [
            _signature_component(child)
            for child in component.get("children", [])
            if isinstance(child, dict)
        ],
    }
    if normalized_type in _INTERACTIVE_TYPES:
        enabled = component.get("enabled")
        preconditions = {
            "control_id": component.get("control_id"),
            "text": component.get("text") or component.get("name") or "",
            "enabled": enabled,
        }
        # Selection is the desired result of a cached checkbox/radio action,
        # not part of the page identity. Keeping it out of the signature lets
        # the same installer page match after a selection has changed.
        if normalized_type == "button":
            preconditions["current_state"] = "enabled" if enabled is True else "disabled"
        result["interaction_preconditions"] = preconditions
    if normalized_type == "progressbar":
        result["progress_range"] = {
            key: progress.get(key)
            for key in ("minimum", "maximum")
            if isinstance(progress, dict) and key in progress
        }
        result["progress_present"] = True
    return result


def create_ui_signature(title: str, installer_identity: dict[str, Any],
                        component_tree: dict[str, Any] | None) -> str:
    identity = {
        key: " ".join(str(installer_identity[key]).split()).casefold()
        # Package IDs identify catalog records, not installer binaries. The
        # same file may be uploaded more than once under different records.
        for key in ("display_name", "publisher", "version", "filename", "sha256")
        if installer_identity.get(key) is not None
    }
    payload = {
        "version": 4,
        "installer": identity,
        "title": _normalized_text(title),
        "tree": _signature_component(component_tree) if component_tree else None,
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
            if control_type == "Button":
                enabled = component.get("enabled")
                current_state = "enabled" if enabled is True else "disabled"
            else:
                current_state = _normalized_selection_state(
                    component.get("selection_state"), str(control_type).casefold()
                ) or "unknown"
            controls.append({
                "control_id": component["control_id"],
                "control_type": control_type,
                "text": component.get("text") or component.get("name") or "",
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
    if not isinstance(response, dict) or response.get("schema_version") != 1:
        raise GuiAutomationError("invalid_interaction_response")
    status = response.get("status")
    if status not in {"approved", "ignored"} or response.get("ui_signature") != signature:
        raise GuiAutomationError("interaction_precondition_mismatch")
    sequence = response.get("interaction_sequence")
    expected = interactive_controls(snapshot.get("component_tree"))
    if not isinstance(sequence, list) or len(sequence) != len(expected):
        raise GuiAutomationError("interaction_sequence_incomplete")
    if len(sequence) > MAX_INTERACTION_CONTROLS:
        raise GuiAutomationError("interaction_sequence_too_large")

    for index, (action, control) in enumerate(zip(sequence, expected, strict=True), 1):
        if not isinstance(action, dict) or action.get("sequence") != index:
            raise GuiAutomationError("interaction_sequence_order_invalid")
        for field in ("control_id", "control_type", "text"):
            if action.get(field) != control[field]:
                raise GuiAutomationError("interaction_control_mismatch")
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
            if action_name not in {"none", "click"}:
                raise GuiAutomationError("invalid_button_action")
            if control["current_state"] != "enabled" and action_name != "none":
                raise GuiAutomationError("disabled_control_action")
        elif control["control_type"] == "CheckBox":
            if action_name not in {"none", "set_state"}:
                raise GuiAutomationError("invalid_checkbox_action")
            if action_name == "set_state" and action.get("desired_state") not in {"checked", "unchecked"}:
                raise GuiAutomationError("invalid_checkbox_state")
        elif control["control_type"] == "RadioButton":
            if action_name not in {"none", "select"}:
                raise GuiAutomationError("invalid_radio_action")
            if action_name == "select" and action.get("desired_state") != "selected":
                raise GuiAutomationError("invalid_radio_state")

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


def apply_interaction_action(action: dict[str, Any], control: Any) -> bool:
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
        control.click()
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
    raise GuiAutomationError("unsupported_control_action")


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
