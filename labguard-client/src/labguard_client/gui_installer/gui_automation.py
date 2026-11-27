"""Interactive installer worker for server-reviewed, context-aware GUI actions."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import ctypes.wintypes

SAFE_INSTALL = {"next", "continue", "proceed", "install", "install now",
                "start installation", "finish", "done", "complete"}
SAFE_LICENSE_CONSENT = {
    "accept", "agree", "i agree", "i accept", "accept license", "accept the license", "accept licence",
    "accept the licence", "accept terms", "accept the terms", "accept conditions",
    "accept the conditions", "accept agreement", "accept the agreement",
    "i accept license", "i accept the license", "i accept licence", "i accept the licence",
    "i accept terms", "i accept the terms", "i accept conditions", "i accept the conditions",
    "i accept agreement", "i accept the agreement",
    "agree to license", "agree to the license", "agree to licence", "agree to the licence",
    "agree to terms", "agree to the terms", "agree to conditions", "agree to the conditions",
    "agree to agreement", "agree to the agreement", "i agree to the terms of service",
    "i agree to license", "i agree to the license", "i agree to licence", "i agree to the licence",
    "i agree to terms", "i agree to the terms", "i agree to conditions", "i agree to the conditions",
    "i agree to agreement", "i agree to the agreement",
    "i agree to the license agreement",
    "accept the terms of service",
}
SAFE_UNINSTALL = {"uninstall"}
IGNORED_INSTALL_BUTTONS = {"browse"}
OPTION_NEGATIVE = re.compile(
    r"\b(?:do not|don't|dont|cannot|can't|won't|will not|never|without)\b.{0,80}\b(?:add|create|register|desktop|path|environment|shortcut|icon)\b"
    r"|\bno\s+(?:desktop|path|shortcut|icon)\b",
    re.I,
)
SENSITIVE_TOGGLE = re.compile(
    r"\b(?:security|firewall|antivirus|defender|protection|telemetry|diagnostic|"
    r"data collection|usage data|privacy|send|share|upload|driver|certificate|"
    r"credential|password|administrator|admin privileges|all users|everyone|"
    r"current user|per-user|install for (?:the )?user|system[- ]wide|machine[- ]wide|"
    r"user data|personal|profile|settings|configuration|context menu|shell extension|"
    r"explorer integration|right-click|delete|erase|wipe|format|"
    r"clear data|remove data|remove files|uninstall|reboot|restart)\b", re.I,
)
MACHINE_SCOPE_CHOICE = re.compile(
    r"\b(?:all users|for all users|for everyone|machine[- ]wide|system[- ]wide|"
    r"install(?:ation)? for (?:the )?machine|for this computer|entire computer)\b", re.I)
USER_SCOPE_CHOICE = re.compile(
    r"\b(?:current user|just me|only me|per-user|install(?:ation)? for (?:the )?user|"
    r"for this user)\b", re.I)
INSTALL_SCOPE_HINT = re.compile(
    r"\b(?:all users|for everyone|machine[- ]wide|system[- ]wide|current user|just me|"
    r"only me|per-user|for this computer|install(?:ation)? for (?:the )?(?:user|machine))\b", re.I)
INSTALL_SCOPE_PAGE_CONTEXT = re.compile(
    r"\b(?:install(?:ation)?\s+(?:scope|type)|scope of (?:the )?installation|"
    r"choose where to install|choose who (?:can|should) use)\b|"
    r"\bwhere should .{1,60} be installed\b", re.I)
BLOCKED_BUTTON = re.compile(
    r"\b(?:cancel|back|close|exit|quit|restart|reboot|repair|yes|no|ok|okay|"
    r"decline|reject|deny|not now)\b", re.I)
SENSITIVE_BUTTON = re.compile(
    r"\b(?:allow|grant|trust|permission|security|privacy|telemetry|driver|firewall|"
    r"credential|password|certificate|disable protection)\b", re.I)
INSTALL_BLOCKED_BUTTON = re.compile(
    r"\b(?:uninstall|remove|delete|launch|run|open|browse|format|wipe|"
    r"change (?:the )?(?:install|installation) (?:directory|folder|location)|"
    r"select (?:a )?(?:directory|folder|location))\b", re.I)
UNINSTALL_BLOCKED_BUTTON = re.compile(
    r"\b(?:install|launch|run|open|browse|format|wipe|erase|delete|repair|modify|"
    r"reinstall|clear|reset|remove (?:personal|user|profile|account|settings|"
    r"configuration|files|folders|directories|data|everything|all|leftovers))\b", re.I)
SENSITIVE_CONFIRMATION_CONTEXT = re.compile(
    r"\b(?:overwrite|replace|delete|erase|clear|format)\b.{0,100}\b(?:existing|"
    r"files?|data|settings|profile|directory|folder)\b|"
    r"\b(?:target|destination)\s+(?:directory|folder)\b.{0,100}\b(?:already exists|"
    r"exist|overwrite|replace)\b",
    re.I,
)
LICENSE_ACCEPTANCE = re.compile(
    r"\b(?:accept|agree)\b.*\b(?:license|licence|terms?|agreement|conditions?|eula)\b|"
    r"\b(?:license|licence|terms?|agreement|conditions?|eula)\b.*\b(?:accept|agree)\b",
    re.I,
)
CONSENT_VERB = re.compile(r"\b(?:accept|agree)\b", re.I)
NO_ACTION_RETRY_SECONDS = 5
MAX_NO_ACTION_RETRIES = 6
NEGATIVE = re.compile(r"\b(?:do not accept|do not agree|reject|decline|disagree)\b", re.I)
POSITIVE = re.compile(r"\b(?:i accept|i agree|accept (?:the )?(?:license|licence|terms|agreement)|agree to (?:the )?(?:license|licence|terms|agreement))\b", re.I)
LICENSE_PAGE_HINT = re.compile(r"\b(?:license|licence)\s+agreement\b|\bterms\s+(?:of\s+service|and\s+conditions)\b", re.I)
class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.wintypes.DWORD), ("fMask", ctypes.wintypes.ULONG),
        ("hwnd", ctypes.wintypes.HWND), ("lpVerb", ctypes.wintypes.LPCWSTR),
        ("lpFile", ctypes.wintypes.LPCWSTR), ("lpParameters", ctypes.wintypes.LPCWSTR),
        ("lpDirectory", ctypes.wintypes.LPCWSTR), ("nShow", ctypes.c_int),
        ("hInstApp", ctypes.wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
        ("lpClass", ctypes.wintypes.LPCWSTR), ("hkeyClass", ctypes.wintypes.HKEY),
        ("dwHotKey", ctypes.wintypes.DWORD), ("hIcon", ctypes.wintypes.HANDLE),
        ("hProcess", ctypes.wintypes.HANDLE),
    ]


class _GuiElevationRequired(RuntimeError):
    """Raised when UIPI prevents this worker from interacting with a window."""


def _is_gui_privilege_error(exc: BaseException) -> bool:
    message = str(exc).casefold()
    return ("not enough rights to use win32api.setcursorpos" in message
            or "run the script as administrator" in message)


def _retry_worker_elevated(config: dict) -> dict:
    """Restart this worker through the normal Windows UAC consent prompt."""
    result_path = Path(config["_result_path"])
    script = Path(__file__).resolve()
    elevated_config = {key: value for key, value in config.items()
                       if not key.startswith("_")}
    encoded = base64.urlsafe_b64encode(
        json.dumps(elevated_config, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    parameters = subprocess.list2cmdline([
        str(script), "--worker-json", encoded, "--result-path", str(result_path), "--elevated-retry",
    ])
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = sys.executable
    info.lpParameters = parameters
    info.lpDirectory = str(script.parent)
    info.nShow = 1
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = ctypes.wintypes.BOOL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == 1223:
            return {"status": "FAILED", "result_code": "installer_elevation_cancelled",
                    "message": "Administrator approval was cancelled at the Windows UAC prompt."}
        return {"status": "FAILED", "result_code": "installer_elevation_failed",
                "message": f"Windows could not start the elevated installer worker (error {error})."}
    try:
        wait = ctypes.WinDLL("kernel32", use_last_error=True).WaitForSingleObject
        wait.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.DWORD]
        wait.restype = ctypes.wintypes.DWORD
        wait_result = wait(info.hProcess, min(0xFFFFFFFE, int(config["timeout_seconds"]) * 1000))
        if wait_result == 0x00000102:
            return {"status": "FAILED", "result_code": "gui_worker_timeout",
                    "message": "The elevated GUI installer exceeded the allowed runtime."}
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {"status": "FAILED", "result_code": "gui_elevated_worker_result_missing",
                    "message": "The elevated GUI worker ended without returning a result."}
        return result if isinstance(result, dict) else {
            "status": "FAILED", "result_code": "gui_worker_result_invalid",
            "message": "The elevated GUI worker returned an invalid result."}
    finally:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(info.hProcess)


def _label(control) -> str:
    try:
        return re.sub(r"\s+", " ", control.window_text() or control.element_info.name or "").strip()
    except Exception:
        return ""


def _kind(control) -> str:
    try:
        kind = control.element_info.control_type
    except Exception:
        # Win32's provider raises for custom classes such as Inno Setup's
        # TNewRadioButton. Class-name detection below still identifies them.
        kind = ""
    try:
        class_name = re.sub(r"[^a-z0-9]", "",
                            str(control.element_info.class_name or "").casefold())
    except Exception:
        class_name = ""
    # Inno Setup creates custom Win32 classes for standard wizard controls.
    # pywinauto reports these as "unknown" even though they have native HWNDs.
    if "tnewradiobutton" in class_name:
        return "RadioButton"
    if "tnewcheckbox" in class_name:
        return "CheckBox"
    if "tnewbutton" in class_name or class_name.endswith("tbutton"):
        return "Button"
    if any(name in class_name for name in
           ("tnewstatictext", "tnewlabel", "tlabel", "tricheditviewer", "trichedit")):
        return "Text"
    # Decode standard Win32 button style bits when the provider reports only
    # the generic Button type.
    if kind == "Button":
        try:
            button_style = int(control.element_info.style) & 0xF
        except Exception:
            button_style = -1
        if button_style in {2, 3, 5, 6}:
            return "CheckBox"
        if button_style in {4, 9}:
            return "RadioButton"
    return kind


def _control_id(index: int) -> str:
    return f"c{index}"


def _normalized_button_label(label: str) -> str:
    value = re.sub(r"\s+", " ", label.replace("&", "")).strip().casefold()
    return re.sub(r"\s*(?:>+|\.{3}|…)\s*$", "", value).strip()


def _class_name(control) -> str:
    try:
        return re.sub(r"[^a-z0-9]", "",
                      str(control.element_info.class_name or "").casefold())
    except Exception:
        return ""


def _button_style(control):
    try:
        return int(control.element_info.style) & 0xF
    except Exception:
        return None


def _native_button_message(control, message: int):
    """Send a bounded BM_* message and return (delivered, result)."""
    try:
        import ctypes
        import ctypes.wintypes
        send_message = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
        send_message.argtypes = [ctypes.wintypes.HWND, ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM, ctypes.wintypes.LPARAM, ctypes.wintypes.UINT,
            ctypes.wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        send_message.restype = ctypes.wintypes.LPARAM
        result = ctypes.c_size_t()
        delivered = send_message(int(control.handle), message, 0, 0, 0x0002, 500,
                                 ctypes.byref(result))
        return bool(delivered), int(result.value)
    except Exception:
        return False, 0


def _toggle_state(control):
    kind = _kind(control)
    class_name = _class_name(control)
    inno_class = any(name in class_name for name in ("tnewcheckbox", "tnewradiobutton"))
    style = _button_style(control)
    native_styles = {"CheckBox": {2, 3, 5, 6}, "RadioButton": {4, 9}}

    # Probe BM_GETCHECK only if the custom HWND uses a standard button style.
    # Otherwise Windows may return a permanent zero for a custom window proc.
    if inno_class and style in native_styles.get(kind, set()):
        delivered, state = _native_button_message(control, 0x00F0)  # BM_GETCHECK
        if delivered and state in {0, 1, 2}:
            return state

    accessors = ("get_toggle_state", "get_check_state") if kind == "CheckBox" else (
        "is_selected", "get_check_state")
    for accessor_name in accessors:
        accessor = getattr(control, accessor_name, None)
        if not callable(accessor):
            continue
        try:
            value = accessor()
            normalized = (1 if value else 0) if isinstance(value, bool) else value
            # UIA may report a default false value for a custom VCL radio.
            if inno_class and style not in native_styles.get(kind, set()):
                if normalized in {1, 2, True}:
                    return 1
                continue
            return normalized
        except Exception:
            continue
    return None


def _safe_click(control, observation: dict, selected=None) -> bool:
    kind = _kind(control)
    label = _normalized_button_label(_label(control))
    try:
        if not control.is_enabled() or not control.is_visible():
            return False
    except Exception:
        return False
    if kind == "Button":
        if (not label or NEGATIVE.search(label) or BLOCKED_BUTTON.search(label)
                or SENSITIVE_BUTTON.search(label)
                or SENSITIVE_CONFIRMATION_CONTEXT.search(
                    f"{observation.get('window_title', '')} {observation.get('page_text', '')}")):
            return False
        if re.search(r"\b(?:accept|agree)\b", label):
            return (_is_license_review_page(observation)
                    and _is_affirmative_license_label(label))
        blocked = (INSTALL_BLOCKED_BUTTON if observation["operation"] == "INSTALL"
                   else UNINSTALL_BLOCKED_BUTTON)
        return not blocked.search(label)
    if kind not in {"CheckBox", "RadioButton"} or selected is not True:
        return False
    if not _safe_toggle_label(label, observation):
        return False
    state = _toggle_state(control)
    return (state == 0 if kind == "CheckBox" else state != 1)


def _is_affirmative_license_label(label: str) -> bool:
    normalized = _normalized_button_label(label)
    return (normalized in SAFE_LICENSE_CONSENT
            or (not NEGATIVE.search(normalized) and bool(LICENSE_ACCEPTANCE.search(normalized))))


def _safe_toggle_label(label: str, observation: dict) -> bool:
    if NEGATIVE.search(label) or OPTION_NEGATIVE.search(label):
        return False
    if _is_affirmative_license_label(label) and _is_license_review_page(observation):
        return True
    if CONSENT_VERB.search(label):
        return False
    if observation.get("operation") == "INSTALL" and INSTALL_SCOPE_HINT.search(label):
        return _install_scope_kind(label, observation) == observation.get("installation_scope")
    context = f"{observation.get('window_title', '')} {observation.get('page_text', '')}"
    return not (LICENSE_ACCEPTANCE.search(label) or SENSITIVE_TOGGLE.search(label)
                or (_is_license_review_page(observation) and LICENSE_CHOICE.search(label))
                or SENSITIVE_CONFIRMATION_CONTEXT.search(context))


def _install_scope_kind(label: str, observation: dict) -> str | None:
    if not INSTALL_SCOPE_HINT.search(label):
        return None
    page_context = f"{observation.get('window_title', '')} {observation.get('page_text', '')}"
    explicit_label_context = re.search(
        r"\binstall(?:ation)?\s+for\b|\b(?:machine|system)[- ]wide\b|\bper-user\b",
        label, re.I)
    if not explicit_label_context and not INSTALL_SCOPE_PAGE_CONTEXT.search(page_context):
        return None
    if MACHINE_SCOPE_CHOICE.search(label):
        return "MACHINE"
    if USER_SCOPE_CHOICE.search(label):
        return "USER"
    return None


def _activate_toggle(control) -> bool:
    """Select a permitted checkbox/radio without accidentally toggling it off."""
    kind = _kind(control)
    state = _toggle_state(control)
    if state == 1:
        return True
    if kind == "CheckBox" and state != 0:
        return False
    if kind not in {"CheckBox", "RadioButton"}:
        return False

    class_name = _class_name(control)
    inno_radio = "tnewradiobutton" in class_name

    def wait_for_selected() -> int | None:
        until = time.monotonic() + 0.75
        current = _toggle_state(control)
        while current != 1 and time.monotonic() < until:
            time.sleep(0.05)
            current = _toggle_state(control)
        return current

    # Inno Setup's custom radio may expose a SelectionItem method that returns
    # without changing its HWND. A real click is idempotent for a radio button.
    if inno_radio:
        try:
            control.click_input()
        except Exception as exc:
            if _is_gui_privilege_error(exc):
                raise _GuiElevationRequired(str(exc)) from exc
            logging.warning("Inno radio click failed label=%r hwnd=%s error=%s: %s",
                            _label(control)[:120], getattr(control, "handle", None),
                            type(exc).__name__, exc)
            return False
        after_click = wait_for_selected()
        if after_click == 1:
            return True
        # If the custom control has no readable state, allow the server-approved
        # affirmative radio to proceed; the caller will verify page transition.
        if after_click is None:
            return True
        delivered, _ = _native_button_message(control, 0x00F5)  # BM_CLICK
        after_message = wait_for_selected()
        if after_message == 1:
            return True
        logging.warning("Inno radio remained unchecked label=%r hwnd=%s style=%s "
                        "bm_click_delivered=%s state=%r",
                        _label(control)[:120], getattr(control, "handle", None),
                        _button_style(control), delivered, after_message)
        return False

    method_name = "check" if kind == "CheckBox" else "select"
    method = getattr(control, method_name, None)
    activation_error = None
    try:
        if callable(method):
            method()
        else:
            control.click_input()
    except Exception as exc:
        activation_error = exc
    if wait_for_selected() == 1:
        return True

    # Only click a checkbox while its state is still known to be unchecked.
    current = _toggle_state(control)
    if kind == "CheckBox" and current != 0:
        if activation_error:
            logging.warning("Checkbox activation state unknown label=%r hwnd=%s error=%s: %s",
                            _label(control)[:120], getattr(control, "handle", None),
                            type(activation_error).__name__, activation_error)
        return False
    try:
        control.click_input()
    except Exception as exc:
        if _is_gui_privilege_error(exc):
            raise _GuiElevationRequired(str(exc)) from exc
        logging.warning("Toggle click failed label=%r type=%s hwnd=%s error=%s: %s",
                        _label(control)[:120], kind, getattr(control, "handle", None),
                        type(exc).__name__, exc)
        return False
    after_click = wait_for_selected()
    return after_click == 1 or (kind == "RadioButton" and after_click is None)


def _resolve_action_sequence(window, action: dict, observation: dict):
    raw_actions = action.get("actions")
    if raw_actions is None and isinstance(action.get("control_id"), str):
        raw_actions = [action]
    if not isinstance(raw_actions, list) or not 1 <= len(raw_actions) <= 8:
        return None
    controls = window.descendants()
    if observation.get("operation") == "INSTALL":
        def action_control(item):
            if not isinstance(item, dict):
                return None
            control_id = item.get("control_id")
            if not isinstance(control_id, str) or not re.fullmatch(r"c\d{1,8}", control_id):
                return None
            position = int(control_id[1:])
            return controls[position] if position < len(controls) else None

        def is_safe_forward_button(item) -> bool:
            control = action_control(item)
            if (control is None or item.get("control_type") != "Button"
                    or _kind(control) != "Button"
                    or _normalized_button_label(_label(control))
                    != _normalized_button_label(str(item.get("label", "")))):
                return False
            return _safe_click(control, observation, item.get("selected"))

        seen_forward_labels = set()
        deduplicated_actions = []
        duplicate_forward_button = False
        for item in raw_actions:
            if is_safe_forward_button(item):
                label = _normalized_button_label(_label(action_control(item)))
                if label in seen_forward_labels:
                    duplicate_forward_button = True
                    continue
                seen_forward_labels.add(label)
            deduplicated_actions.append(item)
        if duplicate_forward_button:
            raw_actions = deduplicated_actions
            logging.warning(
                "Dropped duplicate forward-button actions with the same label")

        if any(is_safe_forward_button(item) for item in raw_actions):
            filtered_actions = []
            dropped_browse = False
            for item in raw_actions:
                control = action_control(item)
                if (control is not None and item.get("control_type") == "Button"
                        and _kind(control) == "Button"
                        and _normalized_button_label(_label(control))
                        == _normalized_button_label(str(item.get("label", "")))
                        and _normalized_button_label(_label(control))
                        in IGNORED_INSTALL_BUTTONS):
                    dropped_browse = True
                    continue
                filtered_actions.append(item)
            if dropped_browse:
                raw_actions = filtered_actions
                logging.warning(
                    "Dropped Browse from installer action sequence; keeping the approved forward action")
    resolved = []
    seen_ids = set()
    for item in raw_actions:
        if not isinstance(item, dict):
            return None
        control_id = item.get("control_id")
        if (not isinstance(control_id, str) or not re.fullmatch(r"c\d{1,8}", control_id)
                or control_id in seen_ids):
            return None
        seen_ids.add(control_id)
        position = int(control_id[1:])
        if position >= len(controls):
            return None
        control = controls[position]
        if (_kind(control) != item.get("control_type")
                or _normalized_button_label(_label(control))
                != _normalized_button_label(str(item.get("label", "")))
                or not _safe_click(control, observation, item.get("selected"))):
            return None
        resolved.append(item)
    if _is_license_review_page(observation):
        if (_license_consent_action_required(observation)
                and not any(item.get("control_type") in {"Button", "CheckBox", "RadioButton"}
                            and _is_affirmative_license_label(str(item.get("label", "")))
                            for item in resolved)):
            return None
    return resolved


def _resolve_elevated_action_sequence(window, action: dict, observation: dict):
    """Rebind approved labels if pywinauto enumerates HWND children differently."""
    resolved = _resolve_action_sequence(window, action, observation)
    if resolved:
        return resolved
    raw_actions = action.get("actions")
    if raw_actions is None and isinstance(action.get("control_id"), str):
        raw_actions = [action]
    if not isinstance(raw_actions, list) or not raw_actions:
        return None
    controls = window.descendants()
    rebound = []
    for item in raw_actions:
        if not isinstance(item, dict):
            return None
        matches = []
        expected_type = item.get("control_type")
        expected_label = _normalized_button_label(str(item.get("label", "")))
        for index, control in enumerate(controls):
            if (_kind(control) == expected_type
                    and _normalized_button_label(_label(control)) == expected_label
                    and _safe_click(control, observation, item.get("selected"))):
                matches.append(index)
        if len(matches) != 1:
            return None
        rebound.append({**item, "control_id": _control_id(matches[0])})
    rebound_action = dict(action)
    if action.get("actions") is None:
        rebound_action.update(rebound[0])
    else:
        rebound_action["actions"] = rebound
    return _resolve_action_sequence(window, rebound_action, observation)


def _perform_elevated_action_sequence(payload: dict) -> dict:
    """Run one already-approved action sequence against the existing wizard HWND."""
    try:
        from pywinauto import Desktop
        hwnd = int(payload["hwnd"])
        expected_pid = int(payload["pid"])
        title = str(payload["window_title"])
        backend = "win32" if payload.get("backend") == "win32" else "uia"
        job = payload["job"]
        observation = payload["observation"]
        action = payload["action"]
        known_pids = {int(pid) for pid in payload["process_ids"]}
        if expected_pid not in known_pids:
            return {"success": False, "error": "installer_process_not_owned"}

        desktop = Desktop(backend=backend)
        window = desktop.window(handle=hwnd).wrapper_object()
        try:
            window_pid = int(window.process_id())
        except Exception:
            window_pid = int(window.element_info.process_id)
        if (window_pid != expected_pid or _window_handle(window) != hwnd
                or _window_title(window) != title or not _window_is_visible(window)):
            return {"success": False, "error": "installer_window_changed"}

        current_observation = _snapshot(window, 0, job, known_pids)
        if (_page_identity_signature(current_observation)
                != _page_identity_signature(observation)):
            return {"success": False, "error": "installer_page_changed"}
        sequence = _resolve_elevated_action_sequence(window, action, current_observation)
        if not sequence:
            return {"success": False, "error": "elevated_action_rejected"}

        expected_observation = observation
        completed_actions = 0
        clicked_toggle = False
        for item in sequence:
            current_observation = _snapshot(window, completed_actions, job, known_pids)
            if (_page_identity_signature(current_observation)
                    != _page_identity_signature(expected_observation)):
                return {"success": False, "error": "installer_page_changed"}
            controls = window.descendants()
            position = int(item["control_id"][1:])
            if position >= len(controls):
                return {"success": False, "error": "installer_control_missing"}
            control = controls[position]
            if (_kind(control) != item["control_type"]
                    or _normalized_button_label(_label(control))
                    != _normalized_button_label(item["label"])
                    or not _safe_click(control, expected_observation, item.get("selected"))):
                return {"success": False, "error": "elevated_action_rejected"}

            try:
                if item["control_type"] in {"CheckBox", "RadioButton"}:
                    if not _activate_toggle(control):
                        return {"success": False, "error": "toggle_state_not_confirmed"}
                    time.sleep(0.2)
                    refreshed = _snapshot(window, completed_actions + 1, job, known_pids)
                    refreshed_control = next((candidate for candidate in refreshed["controls"]
                        if candidate["control_id"] == item["control_id"]), None)
                    selected = (refreshed_control or {}).get("selected")
                    consent_radio = (item["control_type"] == "RadioButton"
                        and _is_affirmative_license_label(item["label"])
                        and _is_license_review_page(expected_observation))
                    selection_unknown = (item["control_type"] == "RadioButton"
                        and selected is None
                        and (consent_radio or _safe_toggle_label(
                            item["label"], expected_observation)))
                    if selected is not True and not selection_unknown:
                        return {"success": False, "error": "toggle_state_not_confirmed"}
                    expected_observation = refreshed
                    clicked_toggle = True
                else:
                    control.click_input()
                    completed_actions += 1
                    return {"success": True, "completed_actions": completed_actions,
                        "clicked_toggle": clicked_toggle, "button_clicked": True,
                        "expected_observation": expected_observation,
                        "last_action": item["label"]}
            except Exception as exc:
                return {"success": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
            completed_actions += 1

        return {"success": completed_actions > 0, "completed_actions": completed_actions,
            "clicked_toggle": clicked_toggle, "button_clicked": False,
            "expected_observation": expected_observation,
            "last_action": sequence[-1]["label"] if sequence else ""}
    except Exception as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


def _run_elevated_action_sequence(payload: dict, timeout_seconds: int) -> dict:
    """Ask for UAC consent, then replay only the server-approved HWND actions."""
    script = Path(__file__).resolve()
    temp_dir = Path(os.environ.get("TEMP", str(Path.home())))
    job_id = str(payload.get("job", {}).get("job_id", "unknown"))
    result_path = temp_dir / f"LabGuard-GUI-Action-{job_id}-{os.urandom(6).hex()}.json"
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    parameters = subprocess.list2cmdline([
        str(script), "--elevated-actions-json", encoded, "--result-path", str(result_path),
    ])
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = sys.executable
    info.lpParameters = parameters
    info.lpDirectory = str(script.parent)
    info.nShow = 1
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = ctypes.wintypes.BOOL
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        result_path.unlink(missing_ok=True)
        if error == 1223:
            return {"success": False, "cancelled": True,
                    "error": "Administrator approval was cancelled."}
        return {"success": False, "error": f"Could not start elevated GUI helper (Windows error {error})."}
    try:
        wait = ctypes.WinDLL("kernel32", use_last_error=True).WaitForSingleObject
        wait.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.DWORD]
        wait.restype = ctypes.wintypes.DWORD
        wait_result = wait(info.hProcess, min(0xFFFFFFFE, int(timeout_seconds) * 1000))
        if wait_result == 0x00000102:
            ctypes.WinDLL("kernel32", use_last_error=True).TerminateProcess(info.hProcess, 1)
            return {"success": False, "error": "Elevated GUI helper timed out."}
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {"success": False, "error": "Elevated GUI helper returned no result."}
        return result if isinstance(result, dict) else {
            "success": False, "error": "Elevated GUI helper returned an invalid result."}
    finally:
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(info.hProcess)
        result_path.unlink(missing_ok=True)


def _snapshot(window, index: int, job: dict, process_ids: set[int]) -> dict:
    candidates = []
    page_text = []
    for control_index, control in enumerate(window.descendants()):
        try:
            if not control.is_visible():
                continue
        except Exception:
            # The click validator also requires visibility. Omit controls whose
            # visibility cannot be established so the server cannot approve a
            # hidden page's stale controls.
            continue
        kind = _kind(control)
        label = _label(control)
        if not label:
            continue
        if kind == "Text":
            page_text.append(label)
        if kind not in {"Button", "CheckBox", "RadioButton", "Text", "Hyperlink"}:
            continue
        try:
            enabled = bool(control.is_enabled())
        except Exception:
            enabled = False
        state = _toggle_state(control) if kind in {"CheckBox", "RadioButton"} else None
        candidate = {"control_id": _control_id(control_index), "control_type": kind,
                     "label": label[:200], "enabled": enabled, "selected": bool(state) if state is not None else None}
        candidates.append(candidate)
    # Keep the payload bounded while ensuring actionable controls are represented.
    candidates.sort(key=lambda item: (item["control_type"] not in {"Button", "CheckBox", "RadioButton"},
                                      int(item["control_id"][1:])))
    controls = candidates[:64]
    package_identity = job.get("gui_package_identity")
    software_name = (package_identity.get("display_name")
                     if isinstance(package_identity, dict) else None)
    return {"job_id": job["job_id"], "operation": job["action"], "package_id": job["package_id"],
            "installer_identity": str(job.get("installer_identity") or Path(job["installer_filename"]).name)[:256],
            "software_name": str(software_name)[:256] if software_name else None,
            "installation_scope": job.get("installation_scope"),
            "window_title": _window_title(window), "page_text": " | ".join(page_text)[:2000],
            "previous_action": job.get("previous_action"),
            "previous_action_result": job.get("previous_action_result"),
            "controls": controls}


def _control_diagnostics(window) -> str:
    """Describe a bounded sample of a window's descendants for empty snapshots."""
    try:
        controls = window.descendants()
    except Exception as exc:
        return f"descendants_unavailable={type(exc).__name__}"
    type_counts = {}
    samples = []
    for control in controls:
        kind = _kind(control) or "unknown"
        type_counts[kind] = type_counts.get(kind, 0) + 1
        if len(samples) >= 12:
            continue
        try:
            class_name = str(control.element_info.class_name or "")[:80]
        except Exception:
            class_name = ""
        label = _label(control)[:100]
        samples.append(f"{kind}/{class_name!r}:{label!r}")
    return f"descendants={len(controls)} types={type_counts} sample={samples}"


def _snapshot_with_accessibility_fallback(window, index: int, job: dict,
                                          process_ids: set[int], win32_desktop):
    """Prefer UIA, then inspect the same owned HWND through Win32 controls."""
    observation = _snapshot(window, index, job, process_ids)
    if any(item["control_type"] in {"Button", "CheckBox", "RadioButton"}
           for item in observation["controls"]):
        return window, observation, "uia"

    handle = _window_handle(window)
    if handle is None:
        return window, observation, "uia"
    try:
        native_window = win32_desktop.window(handle=handle).wrapper_object()
        if (not _window_is_visible(native_window)
                or not _window_belongs_to_job(native_window, process_ids)):
            return window, observation, "uia"
        native_observation = _snapshot(native_window, index, job, process_ids)
    except Exception as exc:
        logging.info("Win32 control fallback unavailable hwnd=%s error=%s",
                     handle, type(exc).__name__)
        return window, observation, "uia"
    if any(item["control_type"] in {"Button", "CheckBox", "RadioButton"}
           for item in native_observation["controls"]):
        return native_window, native_observation, "win32"
    return native_window, native_observation, "win32"


def _is_license_review_page(observation: dict) -> bool:
    page = f"{observation.get('window_title', '')} {observation.get('page_text', '')}"
    if LICENSE_PAGE_HINT.search(page):
        return True
    for control in observation.get("controls", []):
        if control.get("control_type") not in {"Button", "CheckBox", "RadioButton"}:
            continue
        label = str(control.get("label", ""))
        if (POSITIVE.search(label) or NEGATIVE.search(label)
                or LICENSE_ACCEPTANCE.search(label)):
            return True
        if control.get("control_type") in {"CheckBox", "RadioButton"} and re.search(
                r"\b(?:license|licence|terms|agreement|conditions)\b", label, re.I):
            return True
    return False


def _license_consent_action_required(observation: dict) -> bool:
    if not _is_license_review_page(observation):
        return False
    if _is_affirmative_license_label(str(observation.get("previous_action", ""))):
        return False
    affirmative = [control for control in observation.get("controls", [])
        if control.get("control_type") in {"Button", "CheckBox", "RadioButton"}
        and not NEGATIVE.search(str(control.get("label", "")))
        and _is_affirmative_license_label(str(control.get("label", "")))]
    if any(control.get("control_type") in {"CheckBox", "RadioButton"}
           and control.get("selected") is True for control in affirmative):
        return False
    return True


def _view_signature(observation: dict) -> str:
    view = {key: value for key, value in observation.items() if key != "previous_action"}
    return json.dumps(view, sort_keys=True, separators=(",", ":"))


def _page_identity_signature(observation: dict) -> str:
    """Identify a wizard page without comparing privilege-sensitive toggle state."""
    actionable = [
                (item.get("control_type"),
         _normalized_button_label(str(item.get("label", ""))))
        for item in observation.get("controls", [])
        if item.get("control_type") in {"Button", "CheckBox", "RadioButton"}
    ]
    identity = {
        "job_id": observation.get("job_id"),
        "operation": observation.get("operation"),
        "package_id": observation.get("package_id"),
        "installer_identity": observation.get("installer_identity"),
        "window_title": observation.get("window_title"),
        "page_text": observation.get("page_text"),
        "controls": sorted(actionable),
    }
    return json.dumps(identity, sort_keys=True, separators=(",", ":"))


def _foreground_handle() -> int | None:
    try:
        import win32gui
        return int(win32gui.GetForegroundWindow()) or None
    except Exception:
        return None


def _window_handle(window) -> int | None:
    try:
        return int(window.handle)
    except (AttributeError, TypeError, ValueError):
        try:
            return int(window.element_info.handle)
        except (AttributeError, TypeError, ValueError):
            return None


def _window_is_visible(window) -> bool:
    handle = _window_handle(window)
    if handle is None:
        return bool(window.is_visible())
    import win32gui
    return bool(win32gui.IsWindowVisible(handle))


def _visible_top_level_windows(desktop) -> list:
    import win32gui
    windows = []

    def collect(handle, _data):
        if not win32gui.IsWindowVisible(handle):
            return True
        try:
            windows.append(desktop.window(handle=handle).wrapper_object())
        except Exception:
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return windows


def _window_title(window) -> str:
    try:
        title = window.window_text().strip()
    except Exception:
        title = ""
    if title:
        return title[:256]
    try:
        import win32gui
        class_name = win32gui.GetClassName(_window_handle(window))
    except Exception:
        class_name = ""
    return (f"Installer dialog ({class_name})" if class_name else "Installer dialog")[:256]


def _window_belongs_to_job(window, known_pids: set[int]) -> bool:
    try:
        if window.process_id() in known_pids:
            return True
        import win32con
        import win32gui
        import win32process
        owner = _window_handle(window)
        for _ in range(8):
            owner = win32gui.GetWindow(owner, win32con.GW_OWNER) if owner else 0
            if not owner:
                break
            _thread_id, owner_pid = win32process.GetWindowThreadProcessId(owner)
            if owner_pid in known_pids:
                return True
        return False
    except Exception:
        return False


def _refresh_process_tree(psutil, tracked_processes) -> set[int]:
    active = {}
    for process in tuple(tracked_processes.values()):
        try:
            if not process.is_running():
                continue
        except (psutil.Error, OSError):
            continue
        active[process.pid] = process
        try:
            descendants = process.children(recursive=True)
        except (psutil.Error, OSError):
            continue
        for child in descendants:
            try:
                if child.is_running():
                    active[child.pid] = child
            except (psutil.Error, OSError):
                continue
    tracked_processes.clear()
    tracked_processes.update(active)
    return set(active)


def _prefer_foreground_dialog(windows) -> list:
    """Put the active installer modal/dialog first, retaining process filtering."""
    foreground = _foreground_handle()
    def score(window):
        handle = _window_handle(window)
        is_foreground = handle is not None and handle == foreground
        is_dialog = False
        try:
            import win32gui
            is_dialog = win32gui.GetClassName(handle) == "#32770" if handle else False
        except Exception:
            pass
        return (is_foreground, is_dialog)
    return sorted(windows, key=score, reverse=True)


def _active_owned_popups(desktop, windows, known_pids: set[int]) -> list:
    """Resolve Win32's last active popup for installer windows, including untitled dialogs."""
    result = list(windows)
    seen = {_window_handle(window) for window in result}
    try:
        import win32gui
        for window in tuple(windows):
            if not _window_belongs_to_job(window, known_pids):
                continue
            root = _window_handle(window)
            for _ in range(8):
                popup = win32gui.GetLastActivePopup(root) if root else 0
                if not popup or popup == root or popup in seen:
                    break
                try:
                    wrapper = desktop.window(handle=popup).wrapper_object()
                    if _window_is_visible(wrapper) and _window_belongs_to_job(wrapper, known_pids):
                        result.append(wrapper)
                        seen.add(popup)
                        root = popup
                    else:
                        break
                except Exception:
                    break
    except Exception:
        pass
    return result


def _is_completion_page(observation: dict) -> bool:
    # Installers often show only Close/Cancel after the work has finished.
    # Close is intentionally not auto-clicked because it can be window chrome.
    previous = _normalized_button_label(str(observation.get("previous_action") or ""))
    operation = observation.get("operation")
    allowed = SAFE_INSTALL if operation == "INSTALL" else SAFE_UNINSTALL
    if operation not in {"INSTALL", "UNINSTALL"} or previous not in allowed:
        return False
    text = re.sub(r"\s+", " ", observation.get("page_text", "")).casefold()
    pattern = (r"\b(?:installation|setup)\s+(?:is\s+)?(?:complete|completed|finished|successful)\b"
               r"|\b(?:successfully\s+installed|has\s+been\s+installed|is\s+installed)\b")
    if operation == "UNINSTALL":
        pattern = (r"\b(?:uninstallation|uninstall|removal)\s+(?:is\s+)?(?:complete|completed|finished|successful)\b"
                   r"|\b(?:successfully\s+uninstalled|has\s+been\s+removed|is\s+uninstalled)\b")
    return bool(re.search(
        pattern, text,
    ))


def _send_recv(sock: socket.socket, value: dict) -> dict:
    sock.sendall(json.dumps(value, separators=(",", ":")).encode("utf-8") + b"\n")
    data = bytearray()
    while len(data) <= 64 * 1024:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("agent_bridge_closed")
        data.extend(chunk)
        if b"\n" in chunk:
            break
    if len(data) > 64 * 1024:
        raise ValueError("agent_response_too_large")
    result = json.loads(bytes(data).split(b"\n", 1)[0])
    if not isinstance(result, dict):
        raise ValueError("invalid_agent_response")
    return result


def run_worker(config: dict) -> dict:
    try:
        import psutil
        from pywinauto import Desktop
    except ImportError:
        return {"status": "FAILED", "result_code": "gui_dependencies_missing",
                "message": "Install client GUI dependencies: py -m pip install pywinauto psutil"}
    operation = config.get("job", {}).get("action")
    if operation == "INSTALL":
        supplied_path = Path(config["installer_path"])
        if supplied_path.is_symlink():
            return {"status": "FAILED", "result_code": "installer_path_invalid", "message": "The staged installer path is invalid."}
        installer_path = supplied_path.resolve(strict=True)
        if installer_path.suffix.lower() not in {".exe", ".msi"} or not installer_path.is_file():
            return {"status": "FAILED", "result_code": "installer_file_unavailable", "message": "The staged installer file is missing or unsupported."}
        with installer_path.open("rb") as installer_stream:
            actual_digest = hashlib.file_digest(installer_stream, "sha256").hexdigest()
        if not hmac.compare_digest(actual_digest, config.get("installer_sha256", "")):
            return {"status": "FAILED", "result_code": "installer_integrity_mismatch", "message": "The staged installer failed its integrity check."}
        log_path = installer_path.parent / "installer_automation.log"
        command = (["msiexec.exe", "/i", str(installer_path)]
                   if installer_path.suffix.lower() == ".msi" else [str(installer_path)])
        cwd = str(installer_path.parent)
    elif operation == "UNINSTALL":
        product_code = config.get("msi_product_code")
        log_path = Path(os.environ.get("TEMP", str(Path.home()))) / "LabGuard-GUI-Uninstall.log"
        if isinstance(product_code, str) and re.fullmatch(
                r"\{[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}\}", product_code):
            command = ["msiexec.exe", "/x", product_code]
            cwd = str(log_path.parent)
        else:
            uninstaller = config.get("uninstaller_path")
            if not isinstance(uninstaller, str):
                return {"status": "FAILED", "result_code": "gui_uninstall_unsupported",
                        "message": "This application does not have a validated MSI or standard uninstaller."}
            try:
                uninstaller_path = Path(uninstaller).resolve(strict=True)
            except (OSError, RuntimeError):
                return {"status": "FAILED", "result_code": "gui_uninstall_unsupported",
                        "message": "The application uninstaller could not be verified."}
            if uninstaller_path.is_symlink() or uninstaller_path.suffix.lower() != ".exe" or not uninstaller_path.is_file():
                return {"status": "FAILED", "result_code": "gui_uninstall_unsupported",
                        "message": "The application uninstaller is not a regular executable."}
            command = [str(uninstaller_path)]
            cwd = str(uninstaller_path.parent)
    else:
        return {"status": "FAILED", "result_code": "gui_operation_invalid", "message": "Unsupported GUI operation."}
    logging.basicConfig(filename=log_path, level=logging.INFO,
                        format="%(asctime)s | %(levelname)s | %(message)s")
    try:
        installer = subprocess.Popen(command, cwd=cwd, shell=False)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 740:
            if not config.get("_elevation_attempted"):
                return _retry_worker_elevated(config)
            return {"status": "FAILED", "result_code": "installer_requires_elevation",
                    "message": ("Windows requires administrator approval to run this installer. "
                                "Start it from the signed-in desktop and approve the UAC prompt.")}
        raise
    tracked_processes = {}
    try:
        tracked_processes[installer.pid] = psutil.Process(installer.pid)
    except (psutil.Error, OSError):
        pass
    deadline = time.monotonic() + min(7200, int(config["timeout_seconds"]))
    desktop = Desktop(backend="uia")
    win32_desktop = Desktop(backend="win32")
    previous_signature = None
    action_count = 0
    no_action_signature = None
    no_action_retries = 0
    window_seen = False
    last_click_label = ""
    no_window_since = None
    launcher_exit_logged = False
    untracked_foreground_pids = set()
    last_logged_page_text = ""
    logged_win32_handles = set()
    last_empty_control_diagnostic = None
    last_elevated_page_mismatch = None
    elevated_page_mismatch_count = 0
    result = None
    try:
        with socket.create_connection((config["host"], int(config["port"])), timeout=15) as sock:
            # The agent waits up to 170 seconds for the server's GUI decision.
            # Keep this socket timeout longer so the worker can return a useful
            # manual-intervention result if that wait still expires.
            sock.settimeout(180)
            hello = _send_recv(sock, {"type": "hello", "secret": config["secret"]})
            if not hello.get("accepted"):
                raise RuntimeError("agent_bridge_auth_failed")
            while time.monotonic() < deadline:
                known_pids = _refresh_process_tree(psutil, tracked_processes)
                if installer.poll() is None:
                    known_pids.add(installer.pid)
                elif known_pids and not launcher_exit_logged:
                    logging.info("Installer launcher exited; continuing to track owned child processes")
                    launcher_exit_logged = True
                candidates = []
                visible_windows = _visible_top_level_windows(desktop)
                visible_windows = _active_owned_popups(desktop, visible_windows, known_pids)
                for window in visible_windows:
                    try:
                        if _window_is_visible(window) and _window_belongs_to_job(window, known_pids):
                            candidates.append(window)
                    except Exception:
                        continue
                candidates = _prefer_foreground_dialog(candidates)
                if not candidates:
                    foreground = _foreground_handle()
                    if foreground:
                        for window in visible_windows:
                            if _window_handle(window) != foreground:
                                continue
                            try:
                                process_id = window.process_id()
                            except Exception:
                                break
                            if (process_id not in known_pids
                                    and process_id not in untracked_foreground_pids):
                                try:
                                    process_name = psutil.Process(process_id).name()
                                except (psutil.Error, OSError):
                                    process_name = "unknown"
                                logging.info(
                                    "Foreground window process is outside installer tree "
                                    "pid=%s name=%s",
                                    process_id, process_name)
                                untracked_foreground_pids.add(process_id)
                            break
                    if (window_seen and last_click_label.casefold() in {"finish", "done", "complete"}
                            and no_window_since is None):
                        no_window_since = time.monotonic()
                    if (no_window_since is not None and time.monotonic() - no_window_since >= 3):
                        return {"status": "UI_COMPLETE", "result_code": "installer_finish_closed",
                                "actions": action_count}
                    if not known_pids and window_seen:
                        return {"status": "UI_COMPLETE", "result_code": "installer_window_closed",
                                "actions": action_count}
                    if not known_pids and not window_seen:
                        installer.poll()
                        return {"status": "FAILED", "result_code": f"installer_exit_{installer.returncode}",
                                "message": "Installer exited before a supported wizard window appeared."}
                    time.sleep(0.5)
                    continue
                window_seen = True
                no_window_since = None
                window = candidates[0]
                logging.info("Selected software wizard window title=%r pid=%s hwnd=%s foreground=%s",
                    _window_title(window), window.process_id(), _window_handle(window),
                    _window_handle(window) == _foreground_handle())
                window, observation, window_backend = _snapshot_with_accessibility_fallback(
                    window, action_count, config["job"], known_pids, win32_desktop)
                selected_handle = _window_handle(window)
                if window_backend == "win32" and selected_handle not in logged_win32_handles:
                    logging.info("Using Win32 accessibility for installer hwnd=%s title=%r",
                                 selected_handle, _window_title(window))
                    logged_win32_handles.add(selected_handle)
                observation = _snapshot(window, action_count, config["job"], known_pids)
                current_page_signature = _page_identity_signature(observation)
                if (last_elevated_page_mismatch is not None
                        and current_page_signature != last_elevated_page_mismatch):
                    last_elevated_page_mismatch = None
                    elevated_page_mismatch_count = 0
                actionable = any(item["control_type"] in {"Button", "CheckBox", "RadioButton"}
                                 for item in observation["controls"])
                if not actionable:
                    diagnostic_key = (selected_handle, window_backend,
                                      _control_diagnostics(window))
                    if diagnostic_key != last_empty_control_diagnostic:
                        logging.warning("No labeled actionable controls window=%r backend=%s details=%s",
                                        observation["window_title"], window_backend,
                                        diagnostic_key[2])
                        last_empty_control_diagnostic = diagnostic_key
                page_text = observation.get("page_text", "")
                if page_text and page_text != last_logged_page_text:
                    logging.info("Installer page text: %s", page_text[:1000])
                    last_logged_page_text = page_text
                if _is_license_review_page(observation):
                    logging.info("Sending installer license page to server for LLM review")
                signature = json.dumps(observation, sort_keys=True, separators=(",", ":"))
                try:
                    response = _send_recv(sock, {"type": "observation", "payload": observation})
                except (TimeoutError, socket.timeout, ConnectionError):
                    logging.warning("Server did not return a GUI decision before the bridge timed out")
                    return {"status": "MANUAL", "result_code": "gui_server_timeout",
                            "message": ("The server did not respond to the installer page in time. "
                                        "The installer remains open for manual review.")}
                if not response.get("accepted"):
                    logging.warning("Server rejected GUI observation for window %r", observation["window_title"])
                    return {"status": "FAILED", "result_code": "gui_observation_rejected",
                            "message": "The server rejected the installer interface observation."}
                action = response.get("action")
                action_kind = action.get("kind") if isinstance(action, dict) else None
                if action_kind == "FINISH":
                    return {"status": "UI_COMPLETE", "result_code": "llm_completion_decision",
                            "actions": action_count}
                if action_kind in {"ASK_USER", "MANUAL"}:
                    reason = str(action.get("reason") or "The installer needs user review.")[:1000]
                    return {"status": "MANUAL",
                            "result_code": ("gui_user_input_required" if action_kind == "ASK_USER"
                                             else "gui_manual_review_required"),
                            "message": reason}
                if action_kind == "WAIT":
                    logging.info("GUI agent requested a new observation after waiting: %s",
                                 str(action.get("reason") or "processing")[:240])
                    time.sleep(NO_ACTION_RETRY_SECONDS)
                    continue
                if not isinstance(action, dict) or action.get("kind") != "CLICK":
                    reason = response.get("reason") or (action.get("reason") if isinstance(action, dict) else None)
                    visible_controls = [item["label"] for item in observation["controls"]
                                        if item["control_type"] in {
                                            "Button", "CheckBox", "RadioButton"}]
                    if _is_completion_page(observation):
                        logging.info("Installer completion page detected after %r; leaving Close untouched",
                                     observation.get("previous_action"))
                        return {"status": "UI_COMPLETE", "result_code": "installer_completion_page",
                                "actions": action_count}
                    if _is_license_review_page(observation):
                        return {"status": "MANUAL", "result_code": "license_action_not_approved",
                                "message": ("The server LLM did not approve a safe action on the license page. "
                                            "The installer was left open for manual review.")}
                    logging.warning("No GUI action selected window=%r reason=%r controls=%r",
                                    observation["window_title"], reason, visible_controls)
                    if no_action_signature != signature:
                        no_action_signature = signature
                        no_action_retries = 0
                    if no_action_retries < MAX_NO_ACTION_RETRIES:
                        no_action_retries += 1
                        logging.info("No safe GUI action; rechecking page in %s seconds (retry %s/%s)",
                                     NO_ACTION_RETRY_SECONDS, no_action_retries, MAX_NO_ACTION_RETRIES)
                        time.sleep(NO_ACTION_RETRY_SECONDS)
                        continue
                    if isinstance(reason, str) and reason.startswith("llm_"):
                        message = (f"The server LLM request failed ({reason}). Check the server LLM endpoint, "
                                   "model, API key, and server logs.")
                        code = "gui_llm_unavailable"
                    else:
                        message = ("The LLM did not select a safe installer control on this page. "
                                   f"Visible controls: {', '.join(visible_controls)[:500] or 'none'}")
                        code = "gui_action_not_approved"
                    return {"status": "MANUAL", "result_code": code, "message": message}
                if _snapshot(window, action_count, config["job"], known_pids) != observation:
                    continue
                sequence = _resolve_action_sequence(window, action, observation)
                if not sequence:
                    logging.warning(
                        "Server-approved installer action could not be resolved locally "
                        "window=%r action=%s visible_controls=%s",
                        observation["window_title"],
                        json.dumps(action, ensure_ascii=False, separators=(",", ":"))[:1200],
                        json.dumps(observation["controls"], ensure_ascii=False,
                                   separators=(",", ":"))[:2000])
                    return {"status": "MANUAL", "result_code": "invalid_gui_action_sequence",
                            "message": "The installer action sequence was not safe to execute."}
                expected_observation = observation
                clicked_toggle = False
                button_clicked = False
                elevated_helper_used = False
                for item in sequence:
                    current_observation = _snapshot(window, action_count, config["job"], known_pids)
                    if _view_signature(current_observation) != _view_signature(expected_observation):
                        break
                    controls = window.descendants()
                    position = int(item["control_id"][1:])
                    if position >= len(controls):
                        break
                    control = controls[position]
                    if (_kind(control) != item["control_type"]
                            or _normalized_button_label(_label(control))
                            != _normalized_button_label(item["label"])
                            or not _safe_click(control, expected_observation, item.get("selected"))):
                        break
                    try:
                        if item["control_type"] in {"CheckBox", "RadioButton"}:
                            if not _activate_toggle(control):
                                raise RuntimeError("toggle_state_not_confirmed")
                        else:
                            control.click_input()
                        action_count += 1
                        last_elevated_page_mismatch = None
                        elevated_page_mismatch_count = 0
                        last_click_label = item["label"]
                        config["job"]["previous_action"] = item["label"][:128]
                        logging.info("Clicked validated control %s (%s)",
                                     item["label"], item["control_id"])
                    except Exception as exc:
                        try:
                            toggle_state = _toggle_state(control)
                        except Exception:
                            toggle_state = "unavailable"
                        logging.warning(
                            "GUI control activation failed label=%r id=%s type=%s class=%s "
                            "hwnd=%s state=%r error=%s: %s",
                            item.get("label", "")[:120], item.get("control_id"),
                            item.get("control_type"), _class_name(control),
                            getattr(control, "handle", None), toggle_state,
                            type(exc).__name__, exc)
                        if (isinstance(exc, _GuiElevationRequired)
                                or _is_gui_privilege_error(exc)):
                            try:
                                target_pid = int(window.process_id())
                            except Exception:
                                target_pid = int(window.element_info.process_id)
                            elevated_payload = {
                                "hwnd": _window_handle(window),
                                "pid": target_pid,
                                "window_title": _window_title(window),
                                "backend": window_backend,
                                "process_ids": sorted(known_pids),
                                "job": config["job"],
                                "observation": expected_observation,
                                "action": action,
                            }
                            logging.info(
                                "Requesting UAC approval to control elevated installer hwnd=%s pid=%s",
                                elevated_payload["hwnd"], target_pid)
                            elevated = _run_elevated_action_sequence(
                                elevated_payload, max(30, int(config["timeout_seconds"])))
                            if elevated.get("success"):
                                last_elevated_page_mismatch = None
                                elevated_page_mismatch_count = 0
                                action_count += int(elevated.get("completed_actions", 0))
                                last_click_label = str(elevated.get("last_action") or item["label"])
                                config["job"]["previous_action"] = last_click_label[:128]
                                expected_observation = elevated.get(
                                    "expected_observation", expected_observation)
                                clicked_toggle = bool(elevated.get("clicked_toggle"))
                                button_clicked = bool(elevated.get("button_clicked"))
                                elevated_helper_used = True
                                logging.info(
                                    "Elevated helper completed approved GUI actions count=%s "
                                    "button_clicked=%s",
                                    elevated.get("completed_actions", 0), button_clicked)
                                break
                            logging.warning("Elevated GUI action helper failed: %s",
                                            elevated.get("error", "unknown error"))
                            elevated_error = str(elevated.get("error", ""))
                            if elevated_error in {"installer_page_changed", "installer_window_changed"}:
                                mismatch_signature = _page_identity_signature(observation)
                                if mismatch_signature == last_elevated_page_mismatch:
                                    elevated_page_mismatch_count += 1
                                else:
                                    last_elevated_page_mismatch = mismatch_signature
                                    elevated_page_mismatch_count = 1
                                if elevated_page_mismatch_count <= 3:
                                    logging.info(
                                        "Installer changed while UAC was open; rechecking current page "
                                        "(retry %s/3)", elevated_page_mismatch_count)
                                    # Do not record this as a failed activation. Re-snapshot so
                                    # the server can reconcile any toggle the helper completed.
                                    break
                                return {"status": "MANUAL",
                                    "result_code": "installer_page_changed_during_elevation",
                                    "message": ("The installer kept changing while administrator "
                                        "approval was open. Review the current installer page manually.")}
                            _send_recv(sock, {"type": "action_result",
                                "job_id": config["job"]["job_id"],
                                "fingerprint": response.get("fingerprint"),
                                "success": False, "expected_transition": False})
                            if elevated.get("cancelled"):
                                return {"status": "MANUAL",
                                    "result_code": "gui_elevation_cancelled",
                                    "message": "Administrator approval was cancelled; finish this installer page manually."}
                            return {"status": "MANUAL",
                                "result_code": "gui_privilege_boundary",
                                "message": ("Windows blocked automation of this elevated installer. "
                                    "Approve the administrator prompt or finish this page manually.")}
                        _send_recv(sock, {"type": "action_result", "job_id": config["job"]["job_id"],
                            "fingerprint": response.get("fingerprint"), "success": False,
                            "expected_transition": False})
                        return {"status": "MANUAL", "result_code": "gui_click_failed",
                                "message": "The installer control could not be activated."}
                    if item["control_type"] in {"CheckBox", "RadioButton"}:
                        time.sleep(0.2)
                        refreshed_observation = _snapshot(
                            window, action_count, config["job"], known_pids)
                        refreshed_control = next((candidate for candidate in
                            refreshed_observation["controls"]
                            if candidate["control_id"] == item["control_id"]), None)
                        refreshed_selected = (refreshed_control or {}).get("selected")
                        state = refreshed_selected
                        consent_radio = (item["control_type"] == "RadioButton"
                            and _is_affirmative_license_label(item["label"])
                            and _is_license_review_page(expected_observation))
                        selection_confirmed = state == 1 or refreshed_selected is True
                        selection_unknown = (item["control_type"] == "RadioButton"
                            and state is None and refreshed_selected is None
                            and (consent_radio or _safe_toggle_label(
                                item["label"], expected_observation)))
                        if not selection_confirmed and not selection_unknown:
                            _send_recv(sock, {"type": "action_result", "job_id": config["job"]["job_id"],
                                "fingerprint": response.get("fingerprint"), "success": False,
                                "expected_transition": False})
                            return {"status": "MANUAL", "result_code": "gui_toggle_failed",
                                    "message": "The installer option could not be selected."}
                        # Selecting a radio button also deselects the previously
                        # selected choice in its group. Use the fresh snapshot so
                        # the following approved action (usually Next) sees that
                        # state change instead of treating it as an unexpected page.
                        expected_observation = refreshed_observation
                        clicked_toggle = True
                    else:
                        button_clicked = True
                        break
                if not button_clicked:
                    if clicked_toggle:
                        config["job"]["previous_action_result"] = "selection_confirmed"
                        _send_recv(sock, {"type": "action_result", "job_id": config["job"]["job_id"],
                            "fingerprint": response.get("fingerprint"), "success": True,
                            "expected_transition": True})
                    continue
                before = (_page_identity_signature(expected_observation)
                          if elevated_helper_used else _view_signature(expected_observation))
                transition = False
                until = time.monotonic() + 20
                while time.monotonic() < until:
                    time.sleep(0.4)
                    try:
                        refreshed_desktop = (win32_desktop if window_backend == "win32"
                                             else Desktop(backend="uia"))
                        refreshed = refreshed_desktop.windows(visible_only=True)
                        refreshed = _active_owned_popups(refreshed_desktop, refreshed, known_pids)
                        current = next((item for item in refreshed
                            if _window_belongs_to_job(item, known_pids) and item.is_visible()), None)
                        if (current is None
                                or _window_handle(current) != _window_handle(window)
                                or _window_title(current) != observation["window_title"]):
                            transition = True
                            break
                        new_obs = _snapshot(current, action_count, config["job"], known_pids)
                        current_signature = (_page_identity_signature(new_obs)
                            if elevated_helper_used else _view_signature(new_obs))
                        if current_signature != before:
                            transition = True
                            break
                    except Exception:
                        continue
                _send_recv(sock, {"type": "action_result", "job_id": config["job"]["job_id"],
                    "fingerprint": response.get("fingerprint"), "success": transition,
                    "expected_transition": transition})
                config["job"]["previous_action_result"] = (
                    "transitioned" if transition else "no_transition")
                if not transition:
                    return {"status": "MANUAL", "result_code": "installer_page_did_not_change",
                            "message": "The installer did not advance; manual review is required."}
            return {"status": "FAILED", "result_code": "gui_automation_timeout",
                    "message": "The installer exceeded the allowed automation time."}
    finally:
        # Never terminate the installer on a manual-intervention or timeout result.
        # The logged-in user remains able to finish the wizard.
        pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-json")
    parser.add_argument("--elevated-actions-json")
    parser.add_argument("--result-path")
    parser.add_argument("--elevated-retry", action="store_true")
    args = parser.parse_args()
    config = {}
    output = (Path(args.result_path).resolve() if args.result_path else
        Path(os.environ.get("TEMP", str(Path.home()))) / "LabGuard-GUI-worker-result.json")
    try:
        if args.elevated_actions_json:
            raw = base64.urlsafe_b64decode(args.elevated_actions_json.encode("ascii"))
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("invalid elevated GUI action payload")
            result = _perform_elevated_action_sequence(payload)
        else:
            if not args.worker_json:
                raise ValueError("missing GUI worker payload")
            raw = base64.urlsafe_b64decode(args.worker_json.encode("ascii"))
            config = json.loads(raw)
            if not isinstance(config, dict) or not isinstance(config.get("secret"), str):
                raise ValueError("invalid GUI worker payload")
            default_output = Path(os.environ.get("TEMP", str(Path.home()))) / f"LabGuard-GUI-{config.get('job', {}).get('job_id', 'unknown')}.json"
            output = (Path(args.result_path).resolve() if args.result_path
                      else default_output)
            config["_result_path"] = str(output)
            config["_elevation_attempted"] = bool(args.elevated_retry)
            result = run_worker(config)
    except Exception as exc:
        logging.exception("GUI automation worker failed")
        result = {"status": "FAILED", "result_code": "gui_worker_error",
                  "message": str(exc)[:300]}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, separators=(",", ":")), encoding="utf-8")
    return 0 if (result.get("success")
        or result.get("status") in {"UI_COMPLETE", "MANUAL"}) else 1


if __name__ == "__main__":
    raise SystemExit(main())
