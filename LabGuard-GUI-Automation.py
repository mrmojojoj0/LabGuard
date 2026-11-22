"""Interactive-session installer UI worker. All decisions come from LabGuard server."""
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
    "i agree", "i accept", "accept license", "accept the license", "accept licence",
    "accept the licence", "accept terms", "accept the terms", "accept conditions",
    "accept the conditions", "accept agreement", "accept the agreement",
    "agree to license", "agree to the license", "agree to licence", "agree to the licence",
    "agree to terms", "agree to the terms", "agree to conditions", "agree to the conditions",
    "agree to agreement", "agree to the agreement", "i agree to the terms of service",
    "accept the terms of service",
}
SAFE_UNINSTALL = {"next", "continue", "proceed", "uninstall", "finish", "done", "complete"}
NO_ACTION_RETRY_SECONDS = 5
MAX_NO_ACTION_RETRIES = 6
NEGATIVE = re.compile(r"\b(?:do not accept|do not agree|reject|decline|disagree)\b", re.I)
POSITIVE = re.compile(r"\b(?:i accept|i agree|accept (?:the )?(?:license|licence|terms|agreement)|agree to (?:the )?(?:license|licence|terms|agreement))\b", re.I)
OPTIONS = {
    "path": (True, re.compile(r"add .*\bpath\b|add .*environment variables?|\bpath\b environment variable", re.I)),
    "all_users": (False, re.compile(r"install for all users|for everyone|\ball users\b", re.I)),
    "desktop_shortcut": (False, re.compile(r"desktop (?:icon|shortcut)|create a desktop icon", re.I)),
    "start_menu": (False, re.compile(r"start menu shortcut|start menu folder", re.I)),
    "vscode_editor": (True, re.compile(r"register code as an editor", re.I)),
    "vscode_context": (False, re.compile(r"open with code|explorer (?:file|directory) context menu", re.I)),
}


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
        return control.element_info.control_type
    except Exception:
        return ""


def _control_id(index: int) -> str:
    return f"c{index}"


def _normalized_button_label(label: str) -> str:
    value = re.sub(r"\s+", " ", label.replace("&", "")).strip().casefold()
    return re.sub(r"\s*(?:>+|\.{3}|…)\s*$", "", value).strip()


def _toggle_state(control):
    try:
        return control.get_toggle_state() if _kind(control) == "CheckBox" else (1 if control.is_selected() else 0)
    except Exception:
        return None


def _safe_click(control, observation: dict) -> bool:
    label = _normalized_button_label(_label(control))
    allowed = SAFE_INSTALL if observation["operation"] == "INSTALL" else SAFE_UNINSTALL
    if observation["operation"] == "INSTALL":
        allowed = SAFE_INSTALL | SAFE_LICENSE_CONSENT
    return (_kind(control) == "Button" and label in allowed
            and bool(control.is_enabled()) and bool(control.is_visible()))


def _license_gate(window) -> str | None:
    try:
        controls = window.descendants()
    except Exception:
        return "installer_controls_unavailable"
    negative_available = False
    positive_available = False
    for control in controls:
        kind, label = _kind(control), _label(control)
        if kind not in {"CheckBox", "RadioButton"} or not label:
            continue
        if NEGATIVE.search(label):
            negative_available = True
            if _toggle_state(control) == 1:
                return "license_rejection_selected"
        if POSITIVE.search(label):
            positive_available = True
            state = _toggle_state(control)
            if state == 0:
                try:
                    control.click_input()
                    time.sleep(0.2)
                except Exception:
                    return "license_consent_unavailable"
            elif state is None:
                return "license_state_unknown"
    if negative_available and not positive_available:
        return "license_choice_requires_manual_review"
    return None


def _set_optional_options(window) -> None:
    try:
        controls = window.descendants()
    except Exception:
        return
    for control in controls:
        if _kind(control) not in {"CheckBox", "RadioButton"}:
            continue
        label = _label(control)
        if not label or NEGATIVE.search(label) or POSITIVE.search(label):
            continue
        for _name, (wanted, pattern) in OPTIONS.items():
            if not wanted or not pattern.search(label):
                continue
            if _toggle_state(control) == 0:
                try:
                    control.click_input()
                except Exception:
                    pass
            break


def _snapshot(window, index: int, job: dict, process_ids: set[int]) -> dict:
    candidates = []
    page_text = []
    for control_index, control in enumerate(window.descendants()):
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
    return {"job_id": job["job_id"], "operation": job["action"], "package_id": job["package_id"],
            "installer_identity": str(job.get("installer_identity") or Path(job["installer_filename"]).name)[:256],
            "window_title": _window_title(window), "page_text": " | ".join(page_text)[:2000],
            "previous_action": job.get("previous_action"), "controls": controls}


def _view_signature(observation: dict) -> str:
    view = {key: value for key, value in observation.items() if key != "previous_action"}
    return json.dumps(view, sort_keys=True, separators=(",", ":"))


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
        for window in windows:
            if window.process_id() not in known_pids:
                continue
            root = _window_handle(window)
            popup = win32gui.GetLastActivePopup(root) if root else 0
            if popup and popup not in seen:
                try:
                    wrapper = desktop.window(handle=popup).wrapper_object()
                    if wrapper.is_visible() and _window_belongs_to_job(wrapper, known_pids):
                        result.append(wrapper)
                        seen.add(popup)
                except Exception:
                    continue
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
        if not isinstance(product_code, str) or not re.fullmatch(
                r"\{[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}\}", product_code):
            return {"status": "FAILED", "result_code": "gui_uninstall_unsupported",
                    "message": "This application does not have a supported Windows Installer uninstaller."}
        log_path = Path(os.environ.get("TEMP", str(Path.home()))) / "LabGuard-GUI-Uninstall.log"
        command = ["msiexec.exe", "/x", product_code]
        cwd = str(log_path.parent)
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
    known_pids = {installer.pid}
    deadline = time.monotonic() + min(7200, int(config["timeout_seconds"]))
    desktop = Desktop(backend="uia")
    previous_signature = None
    action_count = 0
    no_action_signature = None
    no_action_retries = 0
    window_seen = False
    last_click_label = ""
    no_window_since = None
    result = None
    try:
        with socket.create_connection((config["host"], int(config["port"])), timeout=15) as sock:
            sock.settimeout(15)
            hello = _send_recv(sock, {"type": "hello", "secret": config["secret"]})
            if not hello.get("accepted"):
                raise RuntimeError("agent_bridge_auth_failed")
            while time.monotonic() < deadline:
                try:
                    root = psutil.Process(installer.pid)
                    known_pids.update(child.pid for child in root.children(recursive=True))
                except (psutil.Error, OSError):
                    pass
                candidates = []
                visible_windows = desktop.windows(visible_only=True)
                visible_windows = _active_owned_popups(desktop, visible_windows, known_pids)
                for window in visible_windows:
                    try:
                        if window.is_visible() and _window_belongs_to_job(window, known_pids):
                            candidates.append(window)
                    except Exception:
                        continue
                candidates = _prefer_foreground_dialog(candidates)
                if not candidates:
                    if (window_seen and last_click_label.casefold() in {"finish", "done", "complete"}
                            and no_window_since is None):
                        no_window_since = time.monotonic()
                    if (no_window_since is not None and time.monotonic() - no_window_since >= 3):
                        return {"status": "UI_COMPLETE", "result_code": "installer_finish_closed",
                                "actions": action_count}
                    if window_seen and installer.poll() is not None:
                        return {"status": "UI_COMPLETE", "result_code": "installer_window_closed",
                                "actions": action_count}
                    if installer.poll() is not None and not window_seen:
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
                gate_error = _license_gate(window)
                if gate_error:
                    return {"status": "MANUAL", "result_code": gate_error,
                            "message": "Review the installer license choice manually."}
                _set_optional_options(window)
                observation = _snapshot(window, action_count, config["job"], known_pids)
                signature = json.dumps(observation, sort_keys=True, separators=(",", ":"))
                response = _send_recv(sock, {"type": "observation", "payload": observation})
                if not response.get("accepted"):
                    logging.warning("Server rejected GUI observation for window %r", observation["window_title"])
                    return {"status": "FAILED", "result_code": "gui_observation_rejected",
                            "message": "The server rejected the installer interface observation."}
                action = response.get("action")
                if not isinstance(action, dict) or action.get("kind") != "CLICK":
                    reason = response.get("reason") or (action.get("reason") if isinstance(action, dict) else None)
                    buttons = [item["label"] for item in observation["controls"]
                               if item["control_type"] == "Button"]
                    if _is_completion_page(observation):
                        logging.info("Installer completion page detected after %r; leaving Close untouched",
                                     observation.get("previous_action"))
                        return {"status": "UI_COMPLETE", "result_code": "installer_completion_page",
                                "actions": action_count}
                    logging.warning("No GUI click selected window=%r reason=%r buttons=%r",
                                    observation["window_title"], reason, buttons)
                    logging.info("Installer page text: %s", observation.get("page_text", "")[:1000])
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
                        message = ("The LLM did not select a safe installer button on this page. "
                                   f"Visible buttons: {', '.join(buttons)[:500] or 'none'}")
                        code = "gui_action_not_approved"
                    return {"status": "MANUAL", "result_code": code, "message": message}
                control_index = action.get("control_id", "")
                if not re.fullmatch(r"c\d{1,8}", control_index):
                    return {"status": "MANUAL", "result_code": "invalid_gui_control", "message": "The selected control was invalid."}
                control_position = int(control_index[1:])
                controls = window.descendants()
                if control_position >= len(controls):
                    continue
                control = controls[control_position]
                if _snapshot(window, action_count, config["job"], known_pids) != observation or not _safe_click(control, observation):
                    continue
                if _label(control).casefold() != str(action.get("label", "")).casefold():
                    continue
                before = _view_signature(observation)
                try:
                    control.click_input()
                    action_count += 1
                    last_click_label = str(action.get("label", ""))
                    config["job"]["previous_action"] = str(action.get("label"))[:128]
                    logging.info("Clicked validated control %s (%s)", action.get("label"), control_index)
                except Exception:
                    _send_recv(sock, {"type": "action_result", "job_id": config["job"]["job_id"],
                        "fingerprint": response.get("fingerprint"), "success": False, "expected_transition": False})
                    return {"status": "MANUAL", "result_code": "gui_click_failed", "message": "The installer control could not be activated."}
                transition = False
                until = time.monotonic() + 20
                while time.monotonic() < until:
                    time.sleep(0.4)
                    try:
                        refreshed_desktop = Desktop(backend="uia")
                        refreshed = refreshed_desktop.windows(visible_only=True)
                        refreshed = _active_owned_popups(refreshed_desktop, refreshed, known_pids)
                        current = next((item for item in refreshed
                            if _window_belongs_to_job(item, known_pids) and item.is_visible()), None)
                        if current is None or _window_title(current) != observation["window_title"] or current.element_info.runtime_id != window.element_info.runtime_id:
                            transition = True
                            break
                        new_obs = _snapshot(current, action_count, config["job"], known_pids)
                        if _view_signature(new_obs) != before:
                            transition = True
                            break
                    except Exception:
                        continue
                _send_recv(sock, {"type": "action_result", "job_id": config["job"]["job_id"],
                    "fingerprint": response.get("fingerprint"), "success": transition,
                    "expected_transition": transition})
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
    parser.add_argument("--worker-json", required=True)
    parser.add_argument("--result-path")
    parser.add_argument("--elevated-retry", action="store_true")
    args = parser.parse_args()
    config = {}
    try:
        raw = base64.urlsafe_b64decode(args.worker_json.encode("ascii"))
        config = json.loads(raw)
        if not isinstance(config, dict) or not isinstance(config.get("secret"), str):
            raise ValueError
        default_output = Path(os.environ.get("TEMP", str(Path.home()))) / f"LabGuard-GUI-{config.get('job', {}).get('job_id', 'unknown')}.json"
        config["_result_path"] = str(Path(args.result_path).resolve()) if args.result_path else str(default_output)
        config["_elevation_attempted"] = bool(args.elevated_retry)
        result = run_worker(config)
    except Exception as exc:
        logging.exception("GUI automation worker failed")
        result = {"status": "FAILED", "result_code": "gui_worker_error",
                  "message": str(exc)[:300]}
    output = Path(config.get("_result_path") or
        (Path(os.environ.get("TEMP", str(Path.home()))) / f"LabGuard-GUI-{config.get('job', {}).get('job_id', 'unknown')}.json"))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, separators=(",", ":")), encoding="utf-8")
    return 0 if result.get("status") in {"UI_COMPLETE", "MANUAL"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
