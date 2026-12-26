"""Run installer UI access locally or through an active-session worker."""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
from typing import Any

from labguard_client.core.python_runtime import get_python_executable
from labguard_client.features.software.gui_automation import (
    ActivitySample,
    CapturedUI,
    GuiAutomationError,
    LaunchedInstaller,
    apply_interaction_action,
    apply_mouse_fallback,
    capture_installer_ui,
    interactive_controls,
    launch_installer,
    launch_uninstaller,
    sample_process_tree,
)


_MAX_MESSAGE_BYTES = 4 * 1024 * 1024
_WORKER_START_TIMEOUT = 300
_WORKER_MODULE = "labguard_client.features.software.gui_session"


def active_console_user_profile() -> Path:
    if os.name != "nt":
        raise GuiAutomationError("windows_interactive_session_required")
    try:
        import win32profile
        import win32ts
    except ImportError as exc:
        raise GuiAutomationError("gui_windows_dependencies_missing") from exc

    get_session_id = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    get_session_id.restype = ctypes.c_ulong
    session_id = int(get_session_id())
    if session_id in (0, 0xFFFFFFFF):
        raise GuiAutomationError("interactive_user_session_unavailable")
    token = environment = None
    try:
        token = win32ts.WTSQueryUserToken(session_id)
        environment = win32profile.CreateEnvironmentBlock(token, False)
        profile = environment.get("USERPROFILE")
        if not isinstance(profile, str) or not Path(profile).is_absolute():
            raise GuiAutomationError("interactive_user_profile_unavailable")
        return Path(profile)
    except GuiAutomationError:
        raise
    except Exception as exc:
        if getattr(exc, "winerror", None) == 1314:
            raise GuiAutomationError("interactive_session_privilege_missing") from exc
        raise GuiAutomationError("interactive_user_profile_unavailable") from exc
    finally:
        if environment is not None:
            try:
                win32profile.DestroyEnvironmentBlock(environment)
            except Exception:
                pass
        if token is not None:
            try:
                token.Close()
            except Exception:
                pass


def active_console_user_sid() -> str:
    """Return the active console user's SID, or the current foreground user's SID."""
    if os.name != "nt":
        raise GuiAutomationError("windows_interactive_session_required")
    token = None
    try:
        import win32api
        import win32con
        import win32security
        session = ctypes.c_ulong()
        if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
            raise GuiAutomationError("interactive_user_identity_unavailable")
        if session.value == 0:
            import win32ts
            active_session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId()
            if active_session in (0, 0xFFFFFFFF):
                raise GuiAutomationError("interactive_user_session_unavailable")
            token = win32ts.WTSQueryUserToken(active_session)
        else:
            token = win32security.OpenProcessToken(
                win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        return win32security.ConvertSidToStringSid(sid)
    except GuiAutomationError:
        raise
    except Exception as exc:
        raise GuiAutomationError("interactive_user_identity_unavailable") from exc
    finally:
        if token is not None:
            try:
                token.Close()
            except Exception:
                pass


def _read_message(reader) -> dict[str, Any]:
    line = reader.readline(_MAX_MESSAGE_BYTES + 1)
    if not line or len(line) > _MAX_MESSAGE_BYTES or not line.endswith(b"\n"):
        raise GuiAutomationError("gui_worker_message_invalid")
    try:
        message = json.loads(line)
    except (ValueError, UnicodeDecodeError) as exc:
        raise GuiAutomationError("gui_worker_message_invalid") from exc
    if not isinstance(message, dict):
        raise GuiAutomationError("gui_worker_message_invalid")
    return message


def _write_message(connection: socket.socket, message: dict[str, Any]) -> None:
    encoded = json.dumps(message, separators=(",", ":"), ensure_ascii=True).encode("utf-8") + b"\n"
    if len(encoded) > _MAX_MESSAGE_BYTES:
        raise GuiAutomationError("gui_worker_message_too_large")
    connection.sendall(encoded)


def _activity_from_payload(payload: dict[str, Any]) -> ActivitySample:
    try:
        processes = tuple((int(pid), float(created_at))
                          for pid, created_at in payload.get("processes", []))
        return ActivitySample(
            float(payload["cpu_seconds"]),
            int(payload["read_bytes"]),
            int(payload["write_bytes"]),
            processes,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise GuiAutomationError("gui_worker_activity_invalid") from exc


class _WorkerState:
    def __init__(self, installer_identity: dict[str, Any]) -> None:
        self.installer_identity = installer_identity
        self.launched: LaunchedInstaller | None = None
        self.captured: CapturedUI | None = None

    def _interaction_control(self, action: dict[str, Any]) -> Any:
        if self.captured is None:
            raise GuiAutomationError("interaction_precondition_mismatch")
        control_id = action.get("control_id")
        matching_controls = [
            control for control in interactive_controls(
                self.captured.snapshot.get("component_tree"))
            if control["control_id"] == control_id
        ]
        if (len(matching_controls) != 1
                or matching_controls[0]["control_type"] != action.get("control_type")
                or matching_controls[0]["text"] != action.get("text")):
            raise GuiAutomationError("interaction_control_ambiguous")
        control = self.captured.controls.get(control_id)
        if control is None:
            raise GuiAutomationError("interaction_control_missing")
        return control

    @staticmethod
    def _verified_path(path_value: Any, expected_digest: Any) -> Path:
        if not isinstance(path_value, str) or not isinstance(expected_digest, str):
            raise GuiAutomationError("installer_identity_missing")
        path = Path(path_value)
        if path.is_symlink() or path.suffix.casefold() not in {".exe", ".msi", ".msix"}:
            raise GuiAutomationError("installer_file_unavailable")
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_file():
                raise GuiAutomationError("installer_file_unavailable")
            digest = hashlib.sha256()
            with resolved.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        except GuiAutomationError:
            raise
        except (OSError, ValueError) as exc:
            raise GuiAutomationError("installer_file_unavailable") from exc
        if not hmac.compare_digest(digest.hexdigest(), expected_digest):
            raise GuiAutomationError("installer_integrity_check_failed")
        return resolved

    def dispatch(self, method: Any, params: Any) -> Any:
        if not isinstance(method, str) or not isinstance(params, dict):
            raise GuiAutomationError("gui_worker_request_invalid")
        if method == "launch":
            operation = self.installer_identity.get("operation", "INSTALL")
            if operation == "INSTALL":
                path = self._verified_path(params.get("path"), params.get("sha256"))
                self.launched = launch_installer(path)
            elif operation == "UNINSTALL":
                target = self._verified_uninstaller(params.get("uninstaller"))
                self.launched = launch_uninstaller(target[0], target[1])
            else:
                raise GuiAutomationError("gui_operation_unsupported")
            return {"process_id": self.launched.process_id}
        if self.launched is None:
            raise GuiAutomationError("gui_installer_not_launched")
        if method == "cancel":
            return {"cancelled": self.launched.cancel()}
        if method == "poll":
            return {"exit_code": self.launched.poll()}
        if method == "sample":
            self._ensure_process_id(params.get("process_id"))
            activity = sample_process_tree(
                self.launched.process_id,
                _tracked_processes(params.get("tracked_processes")),
            )
            return {
                "cpu_seconds": activity.cpu_seconds,
                "read_bytes": activity.read_bytes,
                "write_bytes": activity.write_bytes,
                "processes": activity.processes,
            }
        if method == "capture":
            self._ensure_process_id(params.get("process_id"))
            self.captured = capture_installer_ui(
                self.launched.process_id,
                self.installer_identity,
                _tracked_processes(params.get("tracked_processes")),
            )
            return {
                "snapshot": self.captured.snapshot,
                "signature": self.captured.signature,
            }
        if method == "apply":
            if (self.captured is None
                    or params.get("signature") != self.captured.signature):
                raise GuiAutomationError("interaction_precondition_mismatch")
            action = params.get("action")
            if not isinstance(action, dict):
                raise GuiAutomationError("interaction_action_invalid")
            password_field = params.get("password_field", False)
            if type(password_field) is not bool:
                raise GuiAutomationError("interaction_action_invalid")
            window = self.captured.controls.get("root")
            return {"changed": apply_interaction_action(
                action, self._interaction_control(action), window,
                password_field=password_field)}
        if method == "mouse_fallback":
            if (self.captured is None
                    or params.get("signature") != self.captured.signature):
                raise GuiAutomationError("interaction_precondition_mismatch")
            action = params.get("action")
            if not isinstance(action, dict):
                raise GuiAutomationError("interaction_action_invalid")
            if action.get("control_type") != "Button" or action.get("action") != "click":
                raise GuiAutomationError("mouse_fallback_action_unsupported")
            window = self.captured.controls.get("root")
            if window is None:
                raise GuiAutomationError("mouse_fallback_window_missing")
            clicked = apply_mouse_fallback(
                action, self._interaction_control(action), window)
            return {"clicked": clicked}
        if method == "close":
            self.launched.close()
            return {"closed": True}
        raise GuiAutomationError("gui_worker_method_invalid")

    @staticmethod
    def _verified_uninstaller(value: Any) -> tuple[Path, tuple[str, ...]]:
        if not isinstance(value, dict) or set(value) != {"kind", "executable", "arguments"}:
            logging.getLogger("labguard_client").warning(
                "Registered uninstaller validation rejected reason=payload_shape")
            raise GuiAutomationError("registered_uninstaller_invalid:payload_shape")
        kind = value.get("kind")
        executable_value = value.get("executable")
        arguments = value.get("arguments")
        if (kind not in {"MSI", "EXE"} or not isinstance(executable_value, str)
                or not isinstance(arguments, list) or len(arguments) > 64
                or any(not isinstance(item, str) or len(item) > 1024
                       or any(char in item for char in ("\x00", "\r", "\n"))
                       for item in arguments)):
            logging.getLogger("labguard_client").warning(
                "Registered uninstaller validation rejected reason=payload_fields")
            raise GuiAutomationError("registered_uninstaller_invalid:payload_fields")
        path = Path(executable_value)
        if not path.is_absolute() or path.suffix.casefold() != ".exe" or path.is_symlink():
            raise GuiAutomationError("registered_uninstaller_unavailable")
        try:
            resolved = path.resolve(strict=True)
            if not resolved.is_file():
                raise GuiAutomationError("registered_uninstaller_unavailable")
        except (OSError, RuntimeError, ValueError) as exc:
            raise GuiAutomationError("registered_uninstaller_unavailable") from exc
        if kind == "MSI":
            product_code = arguments[1] if len(arguments) == 2 else ""
            if (resolved.name.casefold() != "msiexec.exe"
                    or not arguments or arguments[0].casefold() != "/x"
                    or not re.fullmatch(
                        r"\{[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\}",
                        product_code, re.I)):
                raise GuiAutomationError("registered_msi_command_invalid")
        elif resolved.name.casefold() == "msiexec.exe" or resolved.name.casefold() in {
                "cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe",
                "mshta.exe", "rundll32.exe", "regsvr32.exe", "bash.exe", "sh.exe",
                "python.exe", "pythonw.exe", "msiexec.exe"}:
            raise GuiAutomationError("registered_uninstaller_unsupported")
        return resolved, tuple(arguments)

    def _ensure_process_id(self, value: Any) -> None:
        if value != self.launched.process_id:
            raise GuiAutomationError("gui_installer_process_mismatch")


def _tracked_processes(value: Any) -> tuple[tuple[int, float], ...]:
    if not isinstance(value, list):
        raise GuiAutomationError("gui_worker_process_list_invalid")
    try:
        return tuple((int(pid), float(created_at)) for pid, created_at in value)
    except (TypeError, ValueError) as exc:
        raise GuiAutomationError("gui_worker_process_list_invalid") from exc


def _worker_parameters(port: int, secret: str, encoded_identity: str,
                       mode: str) -> str:
    if mode not in {"worker-bootstrap", "worker-elevated"}:
        raise GuiAutomationError("gui_worker_mode_invalid")
    return subprocess.list2cmdline([
        "-I", "-m", _WORKER_MODULE,
        "--worker-port", str(port),
        "--worker-secret", secret,
        "--worker-identity", encoded_identity,
        f"--{mode}",
    ])


def _shell_execute_elevated_worker(python_executable: Path, port: int,
                                   secret: str, encoded_identity: str,
                                   working_dir: Path) -> int:
    if os.name != "nt":
        raise GuiAutomationError("windows_interactive_session_required")
    try:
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
        info.fMask = 0x00000040  # SEE_MASK_NOCLOSEPROCESS
        info.lpVerb = "runas"
        info.lpFile = str(python_executable)
        info.lpParameters = _worker_parameters(
            port, secret, encoded_identity, "worker-elevated")
        info.lpDirectory = str(working_dir)
        info.nShow = 0  # Keep the Python console hidden; Windows still shows UAC.

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            if error == 1223:
                raise GuiAutomationError("gui_worker_elevation_cancelled")
            raise GuiAutomationError(f"gui_worker_elevation_failed_{error or 'unknown'}")

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
        kernel32.GetProcessId.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        if not info.hProcess or not kernel32.GetProcessId(info.hProcess):
            if info.hProcess:
                kernel32.CloseHandle(info.hProcess)
            raise GuiAutomationError("gui_worker_process_unavailable")
        return int(info.hProcess)
    except GuiAutomationError:
        raise
    except (AttributeError, OSError) as exc:
        raise GuiAutomationError("gui_worker_elevation_unavailable") from exc


def _close_native_handle(handle: int | None) -> None:
    if not handle:
        return
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(handle)
    except (AttributeError, OSError):
        pass


def _report_worker_launch_failure(port: int, secret: str, error: str) -> int:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
            connection.settimeout(5)
            reader = connection.makefile("rb")
            _write_message(connection, {
                "type": "launch_failed",
                "secret": secret,
                "error": error[:64],
            })
            return 0 if _read_message(reader).get("accepted") is True else 1
    except (OSError, GuiAutomationError, ValueError):
        logging.getLogger("labguard_client").warning(
            "Could not report elevated GUI worker startup failure")
        return 1


def _is_elevated_process() -> bool:
    if os.name != "nt":
        return False
    try:
        from ctypes import wintypes

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.IsUserAnAdmin.argtypes = []
        shell32.IsUserAnAdmin.restype = wintypes.BOOL
        return bool(shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _worker_bootstrap(port: int, secret: str, encoded_identity: str,
                      python_executable: Path, working_dir: Path) -> int:
    try:
        process_handle = _shell_execute_elevated_worker(
            python_executable, port, secret, encoded_identity, working_dir)
    except GuiAutomationError as exc:
        return _report_worker_launch_failure(port, secret, str(exc))
    _close_native_handle(process_handle)
    return 0


def _worker_main(port: int, secret: str, installer_identity: dict[str, Any]) -> int:
    if not _is_elevated_process():
        return _report_worker_launch_failure(
            port, secret, "gui_worker_elevation_required")
    state = _WorkerState(installer_identity)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=15) as connection:
            connection.settimeout(None)
            reader = connection.makefile("rb")
            _write_message(connection, {"type": "hello", "secret": secret})
            if not _read_message(reader).get("accepted"):
                return 2
            while True:
                request = _read_message(reader)
                request_id = request.get("id")
                try:
                    result = state.dispatch(request.get("method"), request.get("params"))
                    response = {"id": request_id, "result": result}
                except GuiAutomationError as exc:
                    response = {"id": request_id, "error": str(exc)}
                except OSError as exc:
                    error_code = getattr(exc, "winerror", None) or exc.errno or "unknown"
                    logging.getLogger("labguard_client").warning(
                        "Interactive GUI worker OS operation failed code=%s", error_code)
                    response = {
                        "id": request_id,
                        "error": f"gui_worker_os_error_{error_code}",
                    }
                except Exception as exc:
                    logging.getLogger("labguard_client").exception(
                        "Interactive GUI worker operation failed (%s)",
                        type(exc).__name__,
                    )
                    response = {"id": request_id, "error": "gui_worker_operation_failed"}
                _write_message(connection, response)
                if request.get("method") == "close" and "error" not in response:
                    return 0
    except (OSError, GuiAutomationError, ValueError) as exc:
        logging.getLogger("labguard_client").warning(
            "Interactive GUI worker bridge stopped (%s)", type(exc).__name__)
        return 3
    finally:
        if state.launched is not None:
            state.launched.close()


class GuiAutomationSession:
    """Keep UIA objects in the interactive process and expose bounded RPC calls."""

    def __init__(self, installer_path: Path | None, installer_sha256: str | None,
                 installer_identity: dict[str, Any], *, use_active_session: bool,
                 uninstaller_command: dict[str, Any] | None = None) -> None:
        self._installer_path = installer_path
        self._installer_sha256 = installer_sha256
        self._installer_identity = installer_identity
        self._uninstaller_command = uninstaller_command
        self._lock = threading.Lock()
        self._sequence = 0
        self._connection: socket.socket | None = None
        self._reader = None
        self._process_handle = None
        self._thread_handle = None
        self._elevated_process_handle: int | None = None
        if use_active_session:
            self._start_active_worker()
        else:
            self._start_elevated_worker()

    def launch(self) -> int:
        if self._uninstaller_command is not None:
            payload = {"uninstaller": self._uninstaller_command}
        else:
            if self._installer_path is None or self._installer_sha256 is None:
                raise GuiAutomationError("installer_identity_missing")
            payload = {
                "path": str(self._installer_path),
                "sha256": self._installer_sha256,
            }
        return int(self._request("launch", payload)["process_id"])

    def poll(self) -> int | None:
        return self._request("poll", {})["exit_code"]

    def cancel(self) -> bool:
        return bool(self._request("cancel", {})["cancelled"])

    def sample(self, process_id: int,
               tracked_processes: tuple[tuple[int, float], ...] = ()) -> ActivitySample:
        payload = self._request("sample", {
            "process_id": process_id,
            "tracked_processes": tracked_processes,
        })
        return _activity_from_payload(payload)

    def capture(self, process_id: int, tracked_processes=()) -> CapturedUI:
        payload = self._request("capture", {
            "process_id": process_id,
            "tracked_processes": tracked_processes,
        })
        return CapturedUI(payload["snapshot"], {}, payload["signature"])

    def apply(self, action: dict[str, Any], signature: str, *,
              password_field: bool = False) -> bool:
        return bool(self._request("apply", {
            "action": action,
            "signature": signature,
            "password_field": password_field,
        })["changed"])

    def mouse_fallback(self, action: dict[str, Any], signature: str) -> bool:
        return bool(self._request("mouse_fallback", {
            "action": action,
            "signature": signature,
        })["clicked"])

    def close(self) -> None:
        try:
            if self._connection is not None:
                try:
                    self._request("close", {})
                except (GuiAutomationError, OSError):
                    pass
        finally:
            self._close_worker_handles()

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._connection is None or self._reader is None:
                raise GuiAutomationError("gui_worker_connection_unavailable")
            self._sequence += 1
            request_id = self._sequence
            try:
                _write_message(self._connection, {
                    "id": request_id,
                    "method": method,
                    "params": params,
                })
                response = _read_message(self._reader)
            except OSError as exc:
                raise GuiAutomationError("gui_worker_communication_failed") from exc
            if response.get("id") != request_id:
                raise GuiAutomationError("gui_worker_response_mismatch")
            if "error" in response:
                raise GuiAutomationError(str(response["error"])[:128])
            result = response.get("result")
            if not isinstance(result, dict):
                raise GuiAutomationError("gui_worker_response_invalid")
            return result

    def _start_active_worker(self) -> None:
        if os.name != "nt":
            raise GuiAutomationError("windows_interactive_session_required")
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(_WORKER_START_TIMEOUT)
        secret = secrets.token_urlsafe(32)
        environment = None
        service_token = primary_token = None
        try:
            try:
                import win32api
                import win32con
                import win32profile
                import win32process
                import win32security
            except ImportError as exc:
                raise GuiAutomationError("gui_windows_dependencies_missing") from exc

            get_session_id = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
            get_session_id.restype = ctypes.c_ulong
            session_id = int(get_session_id())
            if session_id in (0, 0xFFFFFFFF):
                raise GuiAutomationError("interactive_user_session_unavailable")
            service_token = win32security.OpenProcessToken(
                win32api.GetCurrentProcess(), win32security.TOKEN_ALL_ACCESS)
            primary_token = win32security.DuplicateTokenEx(
                service_token,
                win32security.SecurityImpersonation,
                win32con.MAXIMUM_ALLOWED,
                win32security.TokenPrimary,
                None,
            )
            win32security.SetTokenInformation(
                primary_token, win32security.TokenSessionId, session_id)
            environment = win32profile.CreateEnvironmentBlock(primary_token, False)
            user_profile = active_console_user_profile()
            working_dir = user_profile / "Downloads" / "LabGuard"
            working_dir.mkdir(parents=True, exist_ok=True)
            if self._installer_path is not None:
                try:
                    self._installer_path.resolve(strict=True).relative_to(
                        working_dir.resolve(strict=True))
                except (OSError, ValueError) as exc:
                    raise GuiAutomationError("installer_user_session_mismatch") from exc

            try:
                python_executable = get_python_executable()
            except FileNotFoundError as exc:
                raise GuiAutomationError("gui_python_runtime_unavailable") from exc
            encoded_identity = base64.urlsafe_b64encode(
                json.dumps(self._installer_identity, separators=(",", ":")).encode("utf-8")
            ).decode("ascii")
            # The service token is already privileged; bypass the UAC bootstrap.
            command = subprocess.list2cmdline([
                str(python_executable), "-I", "-m", _WORKER_MODULE,
                "--worker-port", str(listener.getsockname()[1]),
                "--worker-secret", secret,
                "--worker-identity", encoded_identity,
                "--worker-service",
            ])
            startup = win32process.STARTUPINFO()
            startup.dwFlags |= win32con.STARTF_USESHOWWINDOW
            startup.wShowWindow = win32con.SW_HIDE
            startup.lpDesktop = r"winsta0\default"
            flags = (
                win32con.CREATE_NO_WINDOW
                | getattr(win32con, "CREATE_UNICODE_ENVIRONMENT", 0)
            )
            self._process_handle, self._thread_handle, _, _ = (
                win32process.CreateProcessAsUser(
                    primary_token,
                    str(python_executable),
                    command,
                    None,
                    None,
                    False,
                    flags,
                    environment,
                    str(working_dir),
                    startup,
                )
            )
            self._accept_worker(listener, secret)
        except GuiAutomationError:
            self._close_worker_handles()
            raise
        except Exception as exc:
            self._close_worker_handles()
            code = getattr(exc, "winerror", None)
            if code == 1314:
                raise GuiAutomationError("interactive_session_privilege_missing") from exc
            if code in (2, 3):
                raise GuiAutomationError("gui_python_runtime_unavailable") from exc
            if isinstance(exc, socket.timeout):
                raise GuiAutomationError("gui_worker_elevation_timeout") from exc
            raise GuiAutomationError("interactive_session_launch_failed") from exc
        finally:
            listener.close()
            if environment is not None:
                try:
                    win32profile.DestroyEnvironmentBlock(environment)
                except Exception:
                    pass
            for token in (primary_token, service_token):
                if token is not None:
                    try:
                        token.Close()
                    except Exception:
                        pass

    def _start_elevated_worker(self) -> None:
        if os.name != "nt":
            raise GuiAutomationError("windows_interactive_session_required")
        python_executable = Path(sys.executable)
        if not python_executable.is_file():
            raise GuiAutomationError("gui_python_runtime_unavailable")

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(_WORKER_START_TIMEOUT)
        secret = secrets.token_urlsafe(32)
        encoded_identity = base64.urlsafe_b64encode(
            json.dumps(self._installer_identity, separators=(",", ":")).encode("utf-8")
        ).decode("ascii")
        try:
            self._elevated_process_handle = _shell_execute_elevated_worker(
                python_executable,
                listener.getsockname()[1],
                secret,
                encoded_identity,
                python_executable.parent,
            )
            self._accept_worker(listener, secret)
        except GuiAutomationError:
            self._close_worker_handles()
            raise
        except Exception as exc:
            self._close_worker_handles()
            if isinstance(exc, socket.timeout):
                raise GuiAutomationError("gui_worker_elevation_timeout") from exc
            raise GuiAutomationError("gui_worker_elevation_failed") from exc
        finally:
            listener.close()

    def _accept_worker(self, listener: socket.socket, secret: str) -> None:
        connection, _ = listener.accept()
        reader = None
        try:
            connection.settimeout(30)
            reader = connection.makefile("rb")
            hello = _read_message(reader)
            authenticated = (
                isinstance(hello.get("secret"), str)
                and hmac.compare_digest(hello["secret"], secret)
            )
            if authenticated and hello.get("type") == "launch_failed":
                error_code = hello.get("error")
                if (not isinstance(error_code, str) or not error_code
                        or len(error_code) > 64
                        or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_:-"
                               for char in error_code)):
                    error_code = "gui_worker_start_failed"
                _write_message(connection, {"accepted": True})
                raise GuiAutomationError(error_code)

            accepted = authenticated and hello.get("type") == "hello"
            _write_message(connection, {"accepted": accepted})
            if not accepted:
                raise GuiAutomationError("gui_worker_authentication_failed")
            connection.settimeout(60)
            self._connection = connection
            self._reader = reader
        except Exception:
            if reader is not None:
                try:
                    reader.close()
                except OSError:
                    pass
            try:
                connection.close()
            except OSError:
                pass
            raise

    def _close_worker_handles(self) -> None:
        if self._connection is not None:
            try:
                if self._reader is not None:
                    self._reader.close()
                self._connection.close()
            except OSError:
                pass
            self._connection = None
            self._reader = None
        if self._thread_handle is not None:
            try:
                self._thread_handle.Close()
            except Exception:
                pass
            self._thread_handle = None
        if self._process_handle is not None:
            try:
                import win32event
                import win32process

                if win32event.WaitForSingleObject(self._process_handle, 5000) != win32event.WAIT_OBJECT_0:
                    win32process.TerminateProcess(self._process_handle, 1)
                    win32event.WaitForSingleObject(self._process_handle, 5000)
                self._process_handle.Close()
            except Exception:
                pass
            self._process_handle = None
        elevated_process_handle = getattr(self, "_elevated_process_handle", None)
        if elevated_process_handle is not None:
            try:
                from ctypes import wintypes

                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                kernel32.WaitForSingleObject.restype = wintypes.DWORD
                kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
                kernel32.TerminateProcess.restype = wintypes.BOOL
                if kernel32.WaitForSingleObject(elevated_process_handle, 5000) == 0x102:
                    kernel32.TerminateProcess(elevated_process_handle, 1)
                    kernel32.WaitForSingleObject(elevated_process_handle, 5000)
            except Exception:
                pass
            _close_native_handle(elevated_process_handle)
            self._elevated_process_handle = None


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-port", type=int, required=True)
    parser.add_argument("--worker-secret", required=True)
    parser.add_argument("--worker-identity", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--worker-bootstrap", action="store_true")
    mode.add_argument("--worker-elevated", action="store_true")
    mode.add_argument("--worker-service", action="store_true")
    args = parser.parse_args()
    try:
        identity = json.loads(base64.urlsafe_b64decode(args.worker_identity.encode("ascii")))
        if not isinstance(identity, dict):
            return 2
        if args.worker_bootstrap:
            return _worker_bootstrap(
                args.worker_port,
                args.worker_secret,
                args.worker_identity,
                Path(sys.executable),
                Path(sys.executable).parent,
            )
        return _worker_main(args.worker_port, args.worker_secret, identity)
    except (ValueError, UnicodeDecodeError):
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
