"""Launch an installer and append structured GUI snapshots whenever N is entered.

Supports interactive .exe, .msi, and .msix installers on Windows. Snapshots use
Windows accessibility/UI Automation data, including checkbox and radio-button
state; they do not use OCR or click controls.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import ctypes
import ctypes.wintypes
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any


_CLIENT_SOURCE = Path(__file__).resolve().parent / "labguard-client" / "src"
if _CLIENT_SOURCE.is_dir() and str(_CLIENT_SOURCE) not in sys.path:
    sys.path.insert(0, str(_CLIENT_SOURCE))

from labguard_client.features.software.gui_automation import (  # noqa: E402
    _native_inno_toggle_state as _client_native_toggle_state,
    _selection_state as _client_selection_state,
)


DEFAULT_OUTPUT = Path(__file__).with_name("gui_components.json")
DEFAULT_CLICK_LOG = Path(__file__).with_name("gui_click_events.jsonl")
REPORT_FORMAT = "labguard.gui-capture"
REPORT_SCHEMA_VERSION = 1
_CLICKABLE_TYPES = {
    "button", "checkbox", "combobox", "edit", "hyperlink", "listitem",
    "menuitem", "radiobutton", "splitbutton", "tabitem", "togglebutton",
    "treeitem",
}


def _clean(value: Any, limit: int = 1000) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())[:limit]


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


def _pattern_value(control: Any, pattern: str, attribute: str) -> Any:
    try:
        return getattr(getattr(control, pattern), attribute)
    except Exception:
        return None


def _bool_state(value: Any, positive: str, negative: str) -> str | None:
    if isinstance(value, bool):
        return positive if value else negative
    if isinstance(value, int) and value in (0, 1):
        return positive if value == 1 else negative
    normalized = str(value).strip().casefold()
    if normalized in {"true", "yes", "1", "selected", "on", "checked"}:
        return positive
    if normalized in {"false", "no", "0", "not selected", "off", "unchecked"}:
        return negative
    return None


def _toggle_state(value: Any, kind: str) -> str | None:
    if isinstance(value, int):
        states = {
            0: {"checkbox": "unchecked", "radio": "not selected", "toggle": "off"},
            1: {"checkbox": "checked", "radio": "selected", "toggle": "on"},
            2: {"checkbox": "indeterminate", "radio": "indeterminate",
                "toggle": "indeterminate"},
        }
        return states.get(value, {}).get(kind)

    normalized = str(value).strip().casefold()
    if normalized in {"off", "unchecked", "0"}:
        return {"checkbox": "unchecked", "radio": "not selected", "toggle": "off"}[kind]
    if normalized in {"on", "checked", "1"}:
        return {"checkbox": "checked", "radio": "selected", "toggle": "on"}[kind]
    if normalized in {"indeterminate", "2"}:
        return "indeterminate"
    return None


def _checkable_kind(control: Any) -> str | None:
    control_type = str(_element_info(control, "control_type", "")).casefold()
    if "checkbox" in control_type:
        return "checkbox"
    if "radio" in control_type:
        return "radio"
    if "togglebutton" in control_type:
        return "toggle"

    class_name = str(_element_info(control, "class_name", "")).casefold()
    if control_type == "button" or class_name == "button":
        # Win32 BUTTON low style bits identify checkbox and radio variants.
        style = _call_or_value(control, "style")
        if isinstance(style, int):
            button_type = style & 0xF
            if button_type in {2, 3, 5, 6}:
                return "checkbox"
            if button_type in {4, 9}:
                return "radio"
    return None


def _selection_state(control: Any) -> str | None:
    kind = _checkable_kind(control)

    # Keep the diagnostic tester's checkbox/radio values identical to the
    # production client. In particular, do not treat SelectionItem as a
    # checkbox state source: some installer providers report it inverted.
    if kind in {"checkbox", "radio"}:
        control_type = "CheckBox" if kind == "checkbox" else "RadioButton"
        return _client_selection_state(control, control_type)

    # TogglePattern is authoritative for toggle buttons; SelectionItem is for
    # controls whose role is selection rather than a checkbox/radio toggle.
    if kind == "toggle":
        toggle_value = _pattern_value(control, "iface_toggle", "CurrentToggleState")
        if toggle_value is None:
            toggle_value = _call_or_value(control, "get_toggle_state")
        if toggle_value is not None:
            return _toggle_state(toggle_value, kind)

    # UI Automation's SelectionItem pattern gives radio buttons their native
    # selected/not-selected state.
    selected = _pattern_value(control, "iface_selection_item", "CurrentIsSelected")
    if selected is None:
        selected = _call_or_value(control, "is_selected")
    if selected is not None:
        state = _bool_state(selected, "selected", "not selected")
        if state:
            return state
        if kind is None:
            kind = "radio"

    # TogglePattern is used by UIA checkboxes and toggle buttons. The Win32
    # check-state method below covers native checkbox/radio controls.
    toggle_value = _pattern_value(control, "iface_toggle", "CurrentToggleState")
    if toggle_value is None:
        toggle_value = _call_or_value(control, "get_toggle_state")
    if toggle_value is not None:
        if kind is None:
            kind = "toggle"
        state = _toggle_state(toggle_value, kind)
        if state:
            return state

    if kind in {"checkbox", "radio"}:
        check_value = _call_or_value(control, "get_check_state")
        if check_value is not None:
            state = _toggle_state(check_value, kind)
            if state:
                return state
        return "unknown"
    return None


def _json_scalar(value: Any) -> str | int | float | bool | None:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    try:
        scalar = value.value
    except Exception:
        scalar = None
    if scalar is None or isinstance(scalar, (str, int, float, bool)):
        return scalar
    return repr(value)[:200]


def _selection_state_diagnostics(control: Any, kind: str) -> dict[str, Any]:
    """Preserve raw state providers to diagnose custom installer controls."""
    return {
        "legacy_accessible_current_state": _json_scalar(
            _pattern_value(control, "iface_legacy_iaccessible", "CurrentState")
        ),
        "uia_toggle_current_state": _json_scalar(
            _pattern_value(control, "iface_toggle", "CurrentToggleState")
        ),
        "uia_selection_item_is_selected": _json_scalar(
            _pattern_value(control, "iface_selection_item", "CurrentIsSelected")
        ),
        "win32_check_state": _json_scalar(_call_or_value(control, "get_check_state")),
        "native_bm_getcheck": _client_native_toggle_state(control, kind),
    }


def _control_record(control: Any) -> dict[str, Any]:
    try:
        text = control.window_text()
    except Exception:
        text = ""
    name = _element_info(control, "name", "")
    if not text:
        text = name

    value = ""
    try:
        value = control.get_value()
    except Exception:
        try:
            value = control.iface_value.CurrentValue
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
    try:
        has_keyboard_focus: bool | None = bool(control.has_keyboard_focus())
    except Exception:
        has_keyboard_focus = None

    control_type = _element_info(control, "control_type", "Unknown") or "Unknown"
    record = {
        "type": control_type,
        "name": _clean(name),
        "text": _clean(text),
        "value": _clean(value),
        "selection_state": _selection_state(control),
        "automation_id": _clean(_element_info(control, "automation_id", ""), 300),
        "class_name": _clean(_element_info(control, "class_name", ""), 300),
        "bounds": bounds,
        "visible": visible,
        "enabled": enabled,
        "has_keyboard_focus": has_keyboard_focus,
    }
    kind = _checkable_kind(control)
    if kind in {"checkbox", "radio"}:
        record["selection_state_diagnostics"] = _selection_state_diagnostics(control, kind)
    return record


def _window_title(window: Any) -> str:
    try:
        return _clean(window.window_text(), 500) or "(untitled window)"
    except Exception:
        return "(window title unavailable)"


def _window_pid(window: Any) -> int | None:
    try:
        return int(window.process_id())
    except Exception:
        return None


def _window_handle(window: Any) -> int | None:
    try:
        return int(window.handle)
    except Exception:
        try:
            return int(window.element_info.handle)
        except Exception:
            return None


def _foreground_dialog(window: Any) -> Any:
    try:
        if window.is_enabled():
            return window
    except Exception:
        return window

    parent_pid = _window_pid(window)

    def find_enabled_dialog(parent: Any) -> Any | None:
        try:
            children = parent.children()
        except Exception:
            return None

        for child in children:
            child_type = str(_element_info(child, "control_type", "")).casefold()
            if child_type != "window":
                continue
            try:
                is_visible = child.is_visible()
                is_enabled = child.is_enabled()
            except Exception:
                continue
            child_pid = _window_pid(child)
            if (is_visible and is_enabled
                    and (parent_pid is None or child_pid is None
                         or child_pid == parent_pid)):
                return find_enabled_dialog(child) or child

            nested_dialog = find_enabled_dialog(child)
            if nested_dialog is not None:
                return nested_dialog
        return None

    return find_enabled_dialog(window) or window


def _topmost_windows_by_process(windows: list[Any]) -> list[Any]:
    if len(windows) < 2:
        return windows

    windows_by_handle = {
        handle: window
        for window in windows
        if (handle := _window_handle(window)) is not None
    }
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetTopWindow.argtypes = [ctypes.wintypes.HWND]
    user32.GetTopWindow.restype = ctypes.wintypes.HWND
    user32.GetWindow.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT]
    user32.GetWindow.restype = ctypes.wintypes.HWND

    selected = []
    selected_pids: set[int] = set()
    visited_handles: set[int] = set()
    handle = user32.GetTopWindow(None)
    while handle:
        hwnd = int(handle)
        if hwnd in visited_handles:
            break
        visited_handles.add(hwnd)

        window = windows_by_handle.get(hwnd)
        if window is not None:
            process_id = _window_pid(window)
            if process_id is None or process_id not in selected_pids:
                selected.append(window)
                if process_id is not None:
                    selected_pids.add(process_id)

        # Capture input focuses the console, so use window Z-order, not foreground focus.
        handle = user32.GetWindow(handle, 2)  # GW_HWNDNEXT

    for window in windows:
        handle = _window_handle(window)
        if handle in visited_handles:
            continue
        process_id = _window_pid(window)
        if process_id is None or process_id not in selected_pids:
            selected.append(window)
            if process_id is not None:
                selected_pids.add(process_id)
    return selected


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD),
        ("fMask", ctypes.wintypes.ULONG),
        ("hwnd", ctypes.wintypes.HWND),
        ("lpVerb", ctypes.wintypes.LPCWSTR),
        ("lpFile", ctypes.wintypes.LPCWSTR),
        ("lpParameters", ctypes.wintypes.LPCWSTR),
        ("lpDirectory", ctypes.wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.wintypes.LPCWSTR),
        ("hkeyClass", ctypes.wintypes.HKEY),
        ("dwHotKey", ctypes.wintypes.DWORD),
        ("hIcon", ctypes.wintypes.HANDLE),
        ("hProcess", ctypes.wintypes.HANDLE),
    ]


def _is_admin() -> bool:
    """Return whether this process is running with an elevated token."""
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.IsUserAnAdmin.argtypes = []
    shell32.IsUserAnAdmin.restype = ctypes.wintypes.BOOL
    return bool(shell32.IsUserAnAdmin())


def _relaunch_elevated() -> None:
    """Relaunch this script after Windows obtains administrator consent."""
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = ctypes.wintypes.BOOL

    script_path = Path(__file__).resolve()
    parameters = subprocess.list2cmdline([str(script_path), *sys.argv[1:]])
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.lpVerb = "runas"
    info.lpFile = sys.executable
    info.lpParameters = parameters
    info.lpDirectory = str(script_path.parent)
    info.nShow = 1  # SW_SHOWNORMAL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        message = (
            "Windows administrator consent was cancelled"
            if error == 1223
            else "Windows could not relaunch the GUI tester elevated"
        )
        raise OSError(error, message)


def _open_msix(path: Path) -> int | None:
    """Open an MSIX through its registered Windows App Installer handler."""
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = ctypes.wintypes.BOOL

    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "open"
    info.lpFile = str(path)
    info.lpDirectory = str(path.parent)
    info.nShow = 1  # SW_SHOWNORMAL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        raise OSError(error, "Windows could not open this MSIX package", str(path))

    process_id = None
    if info.hProcess:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetProcessId.argtypes = [ctypes.wintypes.HANDLE]
        kernel32.GetProcessId.restype = ctypes.wintypes.DWORD
        pid = int(kernel32.GetProcessId(info.hProcess))
        process_id = pid or None
        kernel32.CloseHandle(info.hProcess)
    return process_id


def _launch_installer(path: Path) -> tuple[int | None, str]:
    suffix = path.suffix.casefold()
    if suffix == ".exe":
        process = subprocess.Popen([str(path)], cwd=str(path.parent))
        return process.pid, "executable"
    if suffix == ".msi":
        process = subprocess.Popen(["msiexec.exe", "/i", str(path)], cwd=str(path.parent))
        return process.pid, "Windows Installer (msiexec /i)"
    if suffix == ".msix":
        return _open_msix(path), "Windows App Installer (MSIX file association)"
    raise ValueError("Choose a .exe, .msi, or .msix file.")


def _monitor_process_tree(root_pid: int | None, tracked_pids: set[int],
                          process_ids_lock: threading.Lock,
                          stop_event: threading.Event) -> None:
    """Remember installer child processes, including short-lived bootstrap parents."""
    if root_pid is None:
        return
    try:
        import psutil
    except ImportError:
        return

    while not stop_event.is_set():
        with process_ids_lock:
            known_pids = tuple(tracked_pids)
        discovered: set[int] = set()
        for pid in known_pids:
            try:
                children = psutil.Process(pid).children(recursive=True)
                discovered.update(child.pid for child in children)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        if discovered:
            with process_ids_lock:
                tracked_pids.update(discovered)
        stop_event.wait(0.25)


def _installer_title_tokens(installer_path: Path) -> tuple[str, ...]:
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", installer_path.stem)
    ignored = {
        "setup", "install", "installer", "installation", "windows", "window",
        "win", "x64", "x86", "64bit", "32bit", "64", "32", "exe", "msi", "msix",
        "update", "release", "version",
    }
    return tuple(token for token in re.findall(r"[a-z0-9]+", name.casefold())
                 if len(token) >= 3 and not token.isdigit() and token not in ignored)


def _select_windows(desktop: Any, process_ids: set[int], baseline_handles: set[int],
                    title_filter: str | None, all_windows: bool,
                    installer_path: Path) -> tuple[list[Any], str, int, list[str]]:
    windows = desktop.windows(visible_only=True)
    titled_windows = [(window, _window_title(window)) for window in windows]
    if title_filter:
        matches = [window for window, title in titled_windows
                   if title_filter.casefold() in title.casefold()]
        return (_topmost_windows_by_process(matches),
                f"explicit title filter {title_filter!r} (topmost window per process)",
                len(windows), [])
    if all_windows:
        return list(windows), "all visible windows (explicit --all-windows)", len(windows), []

    process_matches = [window for window in windows if _window_pid(window) in process_ids]
    if process_matches:
        return (_topmost_windows_by_process(process_matches),
                "installer process ID match (topmost window per process)",
                len(windows), [])

    tokens = _installer_title_tokens(installer_path)
    product_matches = []
    for window, title in titled_windows:
        compact_title = re.sub(r"[^a-z0-9]", "", title.casefold())
        if any(token in compact_title for token in tokens):
            product_matches.append(window)
    if product_matches:
        return (_topmost_windows_by_process(product_matches),
                f"installer filename title match ({', '.join(tokens)}; "
                "topmost window per process)", len(windows), [])

    # Some setup launchers hand their UI to Windows Installer or another
    # process that is not a child of the original EXE. Include top-level
    # windows that appeared after launch as a fallback.
    new_windows = [window for window in windows
                   if _window_handle(window) not in baseline_handles]
    if new_windows:
        return (_topmost_windows_by_process(new_windows),
                "new visible windows since launch (process fallback; "
                "topmost window per process)",
                len(windows), [])

    generic_setup_windows = [
        window for window, title in titled_windows
        if re.search(r"\b(?:setup|install(?:er|ation)?|wizard)\b", title, re.I)
    ]
    if generic_setup_windows:
        return (_topmost_windows_by_process(generic_setup_windows),
                "generic Setup/Install/ Wizard window title fallback "
                "(topmost window per process)", len(windows), [])

    reason = ("no process, installer-title, or new-window match; searched process IDs "
              f"{sorted(process_ids)}")
    installer_titles = []
    for _window, title in titled_windows:
        compact_title = re.sub(r"[^a-z0-9]", "", title.casefold())
        if (re.search(r"\b(?:setup|install(?:er|ation)?|wizard)\b", title, re.I)
                or any(token in compact_title for token in tokens)):
            installer_titles.append(title)
    return [], reason, len(windows), installer_titles[:10]


def _collect_window(window: Any, max_depth: int,
                    max_components: int) -> tuple[dict[str, Any] | None, dict[str, list[str]], int]:
    text_by_type: dict[str, list[str]] = {}
    count = 0

    def visit(control: Any, depth: int) -> dict[str, Any] | None:
        nonlocal count
        if count >= max_components:
            return None
        if (depth > 0
                and str(_element_info(control, "control_type", "")).casefold() == "window"):
            return None
        try:
            if not control.is_visible():
                return None
        except Exception:
            pass

        record = _control_record(control)
        if record["text"]:
            text_by_type.setdefault(record["type"], []).append(record["text"])
        if record["value"] and record["value"] != record["text"]:
            text_by_type.setdefault(f"{record['type']} value", []).append(record["value"])
        count += 1
        node = {**record, "children": []}

        if depth >= max_depth or count >= max_components:
            return node
        try:
            children = control.children()
        except Exception:
            return node
        for child in children:
            child_node = visit(child, depth + 1)
            if child_node is not None:
                node["children"].append(child_node)
            if count >= max_components:
                return node
        return node

    tree = visit(window, 0)
    return tree, text_by_type, count


def _is_clickable_control(control: Any, record: dict[str, Any]) -> bool:
    control_type = str(record.get("type", "")).casefold()
    return control_type in _CLICKABLE_TYPES or _checkable_kind(control) is not None


def _collect_clickable_controls(windows: list[Any], max_depth: int,
                                max_components: int) -> list[dict[str, Any]]:
    """Collect visible interactive controls while keeping their live wrappers."""
    controls: list[dict[str, Any]] = []
    for window in windows:
        dialog = _foreground_dialog(window)
        title = _window_title(dialog)
        count = 0

        def visit(control: Any, depth: int) -> None:
            nonlocal count
            if count >= max_components:
                return
            if (depth > 0
                    and str(_element_info(control, "control_type", "")).casefold() == "window"):
                return
            try:
                if not control.is_visible():
                    return
            except Exception:
                pass

            record = _control_record(control)
            count += 1
            if _is_clickable_control(control, record):
                controls.append({
                    "control": control,
                    "window_title": title,
                    "process_id": _window_pid(dialog),
                })

            if depth >= max_depth or count >= max_components:
                return
            try:
                children = control.children()
            except Exception:
                return
            for child in children:
                visit(child, depth + 1)
                if count >= max_components:
                    return

        visit(dialog, 0)
    return controls


def _semantic_ui_state(windows: list[Any], max_depth: int,
                       max_components: int) -> str:
    """Serialize visible UI content while ignoring focus and screen coordinates."""
    stable_fields = (
        "type", "name", "text", "value", "selection_state", "automation_id",
        "class_name", "visible", "enabled",
    )

    def stable_node(node: dict[str, Any] | None) -> dict[str, Any] | None:
        if node is None:
            return None
        return {
            **{key: node.get(key) for key in stable_fields},
            "children": [stable_node(child) for child in node.get("children", [])],
        }

    state = []
    for window in windows:
        dialog = _foreground_dialog(window)
        tree, _text_by_type, _count = _collect_window(
            dialog, max_depth, max_components)
        state.append({
            "title": _window_title(dialog),
            "process_id": _window_pid(dialog),
            "tree": stable_node(tree),
        })
    return json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _same_control_target(original: dict[str, Any], candidate: dict[str, Any]) -> bool:
    original_record = _control_record(original["control"])
    candidate_record = _control_record(candidate["control"])
    identity_fields = ("type", "name", "text", "automation_id", "class_name")
    return (
        original["process_id"] == candidate["process_id"]
        and original["window_title"] == candidate["window_title"]
        and all(original_record.get(key) == candidate_record.get(key)
                for key in identity_fields)
    )


def _print_clickable_controls(controls: list[dict[str, Any]]) -> None:
    if not controls:
        print("No visible interactive controls found.")
        return

    print("\nInteractive controls (enter a number to click):")
    for number, item in enumerate(controls, start=1):
        record = _control_record(item["control"])
        label = record["text"] or record["name"] or record["automation_id"] or "(unnamed)"
        details = f"{number}. [{record['type']}] {label}"
        if record["selection_state"] is not None:
            details += f" — state: {record['selection_state']}"
        if record["enabled"] is False:
            details += " — disabled"
        if len(controls) > 1:
            details += f" — window: {item['window_title']}"
        print(details)


def _append_click_event(log_path: Path, event: dict[str, Any]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", newline="\n") as output:
        output.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
        output.write("\n")


def _choose_click_method() -> str:
    print("\nChoose how gui_tester should activate controls for this run:")
    print("  1. Mouse simulation (click_input)")
    print("  2. UI Automation pattern (Button InvokePattern; requires --backend uia)")
    while True:
        choice = input("Select [1/2] (default 1): ").strip().casefold()
        if choice in {"", "1", "mouse", "m"}:
            print("Using mouse simulation for the rest of this run.")
            return "mouse"
        if choice in {"2", "automation", "uia", "a"}:
            print("Using UI Automation pattern activation for the rest of this run.")
            return "automation"
        print("Enter 1 for mouse simulation or 2 for UI Automation.")


def _click_control(item: dict[str, Any], number: int, log_path: Path,
                   session_number: int, capture_number: int,
                   click_method: str, fallback_from: str | None = None) -> str:
    control = item["control"]
    before = _control_record(control)
    status = "success"
    error_message = None
    activation_call = None

    if before["visible"] is False:
        status = "skipped_not_visible"
        error_message = "Control is no longer visible. Scan again before clicking."
    elif before["enabled"] is False:
        status = "skipped_disabled"
        error_message = "Control is disabled."
    else:
        try:
            if click_method == "mouse":
                control.click_input()
                activation_call = "click_input"
            elif before["type"].casefold() == "button":
                invoke = getattr(control, "invoke", None)
                if not callable(invoke):
                    raise RuntimeError(
                        "This control has no UIA InvokePattern; use --backend uia "
                        "or choose mouse simulation."
                    )
                invoke()
                activation_call = "uia_invoke"
            else:
                control.click()
                activation_call = "uia_click"
            time.sleep(0.15)
        except Exception as exc:
            status = "failed"
            error_message = _clean(f"{type(exc).__name__}: {exc}")

    try:
        after = _control_record(control)
    except Exception:
        after = before

    event = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "event": "click_input" if click_method == "mouse" else "click",
        "click_method": click_method,
        "activation_call": activation_call,
        "status": status,
        "session_number": session_number,
        "capture_number": capture_number,
        "listed_number": number,
        "window_title": item["window_title"],
        "process_id": item["process_id"],
        "control": {
            key: before.get(key)
            for key in ("type", "name", "text", "value", "automation_id",
                        "class_name", "bounds")
        },
        "enabled_before": before["enabled"],
        "has_keyboard_focus_before": before["has_keyboard_focus"],
        "has_keyboard_focus_after": after["has_keyboard_focus"],
        "state_before": before["selection_state"],
        "state_after": after["selection_state"],
        "state_diagnostics_before": before.get("selection_state_diagnostics"),
        "state_diagnostics_after": after.get("selection_state_diagnostics"),
        "error": error_message,
    }
    if fallback_from:
        event["fallback_from"] = fallback_from
    try:
        _append_click_event(log_path, event)
        if status == "success":
            print("Activation method returned; this does not confirm the installer advanced. "
                  f"Logged to {log_path.resolve()}.")
        else:
            print(f"Click event {status}; logged to {log_path.resolve()}.")
    except OSError as exc:
        print(f"Click event {status}, but its log could not be written: {exc}",
              file=sys.stderr)

    label = before["text"] or before["name"] or before["automation_id"] or "(unnamed)"
    if status == "success":
        print(f"Activated [{before['type']}] {label} via {activation_call}; "
              f"focus {before['has_keyboard_focus']} -> {after['has_keyboard_focus']}, "
              f"state {before['selection_state']} -> {after['selection_state']}.")
    elif error_message:
        print(f"Could not click [{before['type']}] {label}: {error_message}")
    return status


def _write_report(output_path: Path, report: dict[str, Any]) -> None:
    temporary_path = output_path.with_name(f".{output_path.name}.tmp")
    try:
        with temporary_path.open("w", encoding="utf-8", newline="\n") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary_path.replace(output_path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def _load_report(output_path: Path) -> dict[str, Any]:
    if not output_path.exists() or output_path.stat().st_size == 0:
        return {"format": REPORT_FORMAT, "schema_version": REPORT_SCHEMA_VERSION, "sessions": []}
    try:
        with output_path.open("r", encoding="utf-8") as source:
            report = json.load(source)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"{output_path} is not a valid JSON report; choose a new .json output path"
        ) from exc
    if (not isinstance(report, dict) or report.get("format") != REPORT_FORMAT
            or report.get("schema_version") != REPORT_SCHEMA_VERSION
            or not isinstance(report.get("sessions"), list)):
        raise ValueError(f"{output_path} is not a compatible {REPORT_FORMAT} report")
    return report


def _append_capture(output_path: Path, report: dict[str, Any], session: dict[str, Any],
                    capture_number: int,
                    windows: list[Any], max_depth: int,
                    max_components: int, match_method: str,
                    visible_windows_scanned: int,
                    candidate_titles: list[str]) -> None:
    captured_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
    capture: dict[str, Any] = {
        "capture_number": capture_number,
        "captured_at": captured_at,
        "status": "success" if windows else "no_matching_windows",
        "selection_method": match_method,
        "visible_windows_scanned": visible_windows_scanned,
        "window_count": len(windows),
        "candidate_titles": candidate_titles if not windows else [],
        "windows": [],
    }
    if not windows:
        capture["message"] = (
            "No matching visible installer windows were found. Wait for the installer UI "
            "or use --window-title to select it, then capture again."
        )
    else:
        for window in windows:
            dialog = _foreground_dialog(window)
            component_tree, text_by_type, count = _collect_window(
                dialog, max_depth, max_components)
            capture["windows"].append({
                "title": _window_title(dialog),
                "process_id": _window_pid(dialog),
                "component_count": count,
                "component_limit_reached": count >= max_components,
                "text_by_type": text_by_type,
                "component_tree": component_tree,
            })
    session["captures"].append(capture)
    _write_report(output_path, report)


def _append_capture_error(output_path: Path, report: dict[str, Any],
                          session: dict[str, Any], capture_number: int,
                          error: Exception) -> None:
    session["captures"].append({
        "capture_number": capture_number,
        "captured_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "status": "failed",
        "error": {"type": type(error).__name__, "message": str(error)},
    })
    _write_report(output_path, report)


def _get_installer_path(argument_path: Path | None) -> Path:
    raw_path = str(argument_path) if argument_path else input("Enter the EXE, MSI, or MSIX file path: ")
    raw_path = raw_path.strip().strip('"').strip()
    path = Path(raw_path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"Not a file: {path}")
    if path.suffix.casefold() not in {".exe", ".msi", ".msix"}:
        raise ValueError("Choose a .exe, .msi, or .msix file.")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", nargs="?", type=Path,
                        help="path to an .exe, .msi, or .msix installer")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"append captures to this formatted JSON report (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--click-log", type=Path, default=DEFAULT_CLICK_LOG,
                        help=f"append numbered-control click events here (default: {DEFAULT_CLICK_LOG})")
    parser.add_argument("--window-title", help="select visible installer windows by title substring")
    parser.add_argument("--all-windows", action="store_true",
                        help="include all visible windows in each capture")
    parser.add_argument("--attach", action="store_true",
                        help="capture an already-open installer without launching another copy")
    parser.add_argument("--elevate", action="store_true",
                        help="relaunch this tester with administrator access after Windows consent")
    parser.add_argument("--backend", choices=("uia", "win32"), default="uia",
                        help="pywinauto accessibility backend (default: uia)")
    parser.add_argument("--click-method", choices=("mouse", "automation"),
                        help="control activation method (default: ask on first click)")
    parser.add_argument("--max-depth", type=int, default=20,
                        help="maximum component tree depth")
    parser.add_argument("--max-components", type=int, default=3000,
                        help="maximum components per window")
    args = parser.parse_args()

    if args.window_title and args.all_windows:
        parser.error("use --window-title or --all-windows, not both")
    if args.max_depth < 0 or args.max_components < 1:
        parser.error("--max-depth must be >= 0 and --max-components must be >= 1")
    if args.output.suffix.casefold() != ".json":
        parser.error("--output must use a .json extension")
    if sys.platform != "win32":
        parser.error("gui_tester.py is for Windows.")
    if args.elevate:
        try:
            if not _is_admin():
                _relaunch_elevated()
                print("Started the elevated GUI tester; continue in its console window.")
                return 0
        except OSError as exc:
            print(f"Could not obtain elevated access: {exc}", file=sys.stderr)
            return 1
    running_as_admin = _is_admin()

    try:
        installer_path = _get_installer_path(args.installer)
        from pywinauto import Desktop
        desktop = Desktop(backend=args.backend)
    except ImportError:
        print("Install GUI extraction dependencies with: py -m pip install pywinauto psutil",
              file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Could not prepare the installer capture: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 2

    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = _load_report(args.output)
    except (OSError, ValueError) as exc:
        print(f"Could not use JSON output file: {exc}", file=sys.stderr)
        return 2

    try:
        baseline_handles = {
            handle for window in desktop.windows(visible_only=True)
            if (handle := _window_handle(window)) is not None
        }
    except Exception:
        baseline_handles = set()
    if args.attach:
        process_id = None
        launch_method = "attached to existing installer (not launched)"
    else:
        try:
            process_id, launch_method = _launch_installer(installer_path)
        except (OSError, ValueError) as exc:
            print(f"Could not launch installer: {exc}", file=sys.stderr)
            return 1

    session: dict[str, Any] = {
        "session_number": len(report["sessions"]) + 1,
        "started_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "installer": {"path": str(installer_path), "name": installer_path.name},
        "launch_method": launch_method,
        "tester_is_admin": running_as_admin,
        "initial_process_id": process_id,
        "settings": {
            "backend": args.backend,
            "window_title_filter": args.window_title,
            "all_windows": args.all_windows,
            "max_depth": args.max_depth,
            "max_components": args.max_components,
        },
        "captures": [],
    }
    report["sessions"].append(session)
    try:
        _write_report(args.output, report)
    except OSError as exc:
        print(f"Could not initialize JSON output file: {exc}", file=sys.stderr)
        return 2

    tracked_pids: set[int] = {process_id} if process_id else set()
    process_ids_lock = threading.Lock()
    stop_monitor = threading.Event()
    if process_id:
        threading.Thread(target=_monitor_process_tree,
                         args=(process_id, tracked_pids, process_ids_lock, stop_monitor),
                         daemon=True).start()

    if args.attach:
        print(f"Attached to the existing {installer_path.name} UI; no second copy was launched.")
    else:
        print(f"Launched {installer_path.name} using {launch_method}.")
    print(f"Tester administrator access: {'yes' if running_as_admin else 'no'}.")
    print(f"Captures will be appended to: {args.output.resolve()}")
    print(f"Click events will be appended to: {args.click_log.resolve()}")
    if not process_id and not args.window_title and not args.all_windows:
        print("Windows did not return an installer process ID; use --window-title to target its window.")
    print("Advance the installer manually. Scan with N, then enter a listed number to click a control.")

    capture_number = 0
    click_method = args.click_method
    current_ui_state: str | None = None
    clickable_controls: list[dict[str, Any]] = []
    while True:
        try:
            prompt = "[N] Scan  [Q] Quit: "
            if clickable_controls:
                prompt = "[N] Rescan  [number] Click  [Q] Quit: "
            command = input(prompt).strip().casefold()
        except EOFError:
            break
        if command in {"q", "quit", "exit"}:
            break
        if command == "n":
            capture_number += 1
            try:
                with process_ids_lock:
                    process_ids = set(tracked_pids)
                windows, match_method, visible_windows_scanned, candidate_titles = _select_windows(
                    desktop, process_ids, baseline_handles,
                    args.window_title, args.all_windows, installer_path)
                _append_capture(args.output, report, session, capture_number, windows,
                                args.max_depth, args.max_components,
                                match_method, visible_windows_scanned, candidate_titles)
                current_ui_state = _semantic_ui_state(
                    windows, args.max_depth, args.max_components)
                print(f"Saved capture {capture_number}.")
            except Exception as exc:
                clickable_controls = []
                _append_capture_error(args.output, report, session, capture_number, exc)
                print(f"Capture failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
            try:
                clickable_controls = _collect_clickable_controls(
                    windows, args.max_depth, args.max_components)
                _print_clickable_controls(clickable_controls)
            except Exception as exc:
                clickable_controls = []
                print(f"Could not list interactive controls: {type(exc).__name__}: {exc}",
                      file=sys.stderr)
            continue

        if command.isdigit():
            try:
                number = int(command)
            except ValueError:
                number = 0
            if not 1 <= number <= len(clickable_controls):
                print(f"Choose a number from 1 to {len(clickable_controls)}.")
                continue

            if click_method is None:
                try:
                    click_method = _choose_click_method()
                except EOFError:
                    print("No click method selected; click skipped.")
                    continue
            selected_control = clickable_controls[number - 1]
            click_status = _click_control(
                selected_control, number, args.click_log,
                session["session_number"], capture_number, click_method)

            if click_method == "automation" and click_status in {"success", "failed"}:
                time.sleep(1.0)
                try:
                    with process_ids_lock:
                        process_ids = set(tracked_pids)
                    windows, match_method, visible_count, candidate_titles = _select_windows(
                        desktop, process_ids, baseline_handles,
                        args.window_title, args.all_windows, installer_path)
                    capture_number += 1
                    _append_capture(
                        args.output, report, session, capture_number, windows,
                        args.max_depth, args.max_components,
                        match_method, visible_count, candidate_titles)
                    verified_ui_state = _semantic_ui_state(
                        windows, args.max_depth, args.max_components)
                    clickable_controls = _collect_clickable_controls(
                        windows, args.max_depth, args.max_components)
                    print(f"Saved post-automation capture {capture_number}.")

                    if current_ui_state is None:
                        print("Could not compare the UI state; mouse fallback was skipped.")
                    elif verified_ui_state != current_ui_state:
                        print("The visible installer UI changed after the automation attempt; "
                              "mouse fallback was skipped.")
                    else:
                        retry_control = next((
                            (index, candidate)
                            for index, candidate in enumerate(clickable_controls, start=1)
                            if _same_control_target(selected_control, candidate)
                        ), None)
                        if retry_control is None:
                            print("The page appears unchanged, but the selected control was "
                                  "not found again; mouse fallback was skipped.")
                        else:
                            try:
                                answer = input(
                                    "The page appears unchanged. Try one mouse-simulation click "
                                    "on the same control? [y/N]: "
                                ).strip().casefold()
                            except EOFError:
                                answer = ""
                            if answer in {"y", "yes"}:
                                retry_number, retry_item = retry_control
                                retry_status = _click_control(
                                    retry_item, retry_number, args.click_log,
                                    session["session_number"], capture_number,
                                    "mouse", fallback_from="automation")
                                if retry_status == "success":
                                    time.sleep(0.5)
                                    with process_ids_lock:
                                        process_ids = set(tracked_pids)
                                    windows, match_method, visible_count, candidate_titles = _select_windows(
                                        desktop, process_ids, baseline_handles,
                                        args.window_title, args.all_windows, installer_path)
                                    capture_number += 1
                                    _append_capture(
                                        args.output, report, session, capture_number, windows,
                                        args.max_depth, args.max_components,
                                        match_method, visible_count, candidate_titles)
                                    verified_ui_state = _semantic_ui_state(
                                        windows, args.max_depth, args.max_components)
                                    clickable_controls = _collect_clickable_controls(
                                        windows, args.max_depth, args.max_components)
                                    print(f"Saved post-fallback capture {capture_number}; "
                                          f"UI changed: {verified_ui_state != current_ui_state}.")

                    current_ui_state = verified_ui_state
                    _print_clickable_controls(clickable_controls)
                except Exception as exc:
                    clickable_controls = []
                    current_ui_state = None
                    print(f"Could not verify the automation attempt; skipped mouse fallback: "
                          f"{type(exc).__name__}: {exc}", file=sys.stderr)
                continue

            try:
                with process_ids_lock:
                    process_ids = set(tracked_pids)
                windows, _match_method, _visible_count, _candidate_titles = _select_windows(
                    desktop, process_ids, baseline_handles,
                    args.window_title, args.all_windows, installer_path)
                current_ui_state = _semantic_ui_state(
                    windows, args.max_depth, args.max_components)
                clickable_controls = _collect_clickable_controls(
                    windows, args.max_depth, args.max_components)
                _print_clickable_controls(clickable_controls)
            except Exception as exc:
                clickable_controls = []
                print(f"Could not refresh controls after click: {type(exc).__name__}: {exc}",
                      file=sys.stderr)
            continue

        print("Enter N to scan, a listed number to click, or Q to quit.")

    stop_monitor.set()
    session["finished_at"] = datetime.now().astimezone().isoformat(timespec="milliseconds")
    try:
        _write_report(args.output, report)
    except OSError as exc:
        print(f"Could not finalize JSON report: {exc}", file=sys.stderr)
    print(f"Capture session finished. Report: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
