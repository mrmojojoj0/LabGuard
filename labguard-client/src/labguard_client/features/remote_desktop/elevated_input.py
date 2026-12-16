from __future__ import annotations

import ctypes
import hmac
import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

from labguard_client.features.remote_desktop.input import (
    apply_remote_input,
    release_remote_input,
    validate_remote_input,
)

logger = logging.getLogger("labguard_client.remote_desktop")
BROKER_TIMEOUT_SECONDS = 300
MAX_INPUT_LINE_BYTES = 48 * 1024


def _python_executable() -> str:
    candidate = (
        Path(sys.prefix) / "Scripts" / "python.exe"
        if os.name == "nt"
        else Path(sys.executable)
    )
    return str(candidate if candidate.is_file() else Path(sys.executable))


class _SocketInputWriter:
    def __init__(self, connection: socket.socket):
        self.connection = connection
        self.closed = False

    def write(self, content: bytes) -> int:
        self.connection.sendall(content)
        return len(content)

    def flush(self) -> None:
        return

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        self.connection.close()


class _WindowsBrokerProcess:
    def __init__(self, process_handle, process_id: int):
        self.process_handle = process_handle
        self.pid = process_id
        self.closed = False

    def poll(self):
        import win32event
        import win32process

        result = win32event.WaitForSingleObject(self.process_handle, 0)
        if result == win32event.WAIT_TIMEOUT:
            return None
        return int(win32process.GetExitCodeProcess(self.process_handle))

    def wait(self, timeout=None):
        import win32event
        import win32process

        milliseconds = (
            win32event.INFINITE if timeout is None else max(0, int(timeout * 1000))
        )
        result = win32event.WaitForSingleObject(self.process_handle, milliseconds)
        if result == win32event.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired("elevated_input_broker", timeout)
        return int(win32process.GetExitCodeProcess(self.process_handle))

    def terminate(self):
        import win32process

        if self.poll() is None:
            win32process.TerminateProcess(self.process_handle, 1)

    kill = terminate

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.process_handle.Close()


def _process_session_id() -> int:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_session_id = kernel32.ProcessIdToSessionId
    get_session_id.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    get_session_id.restype = wintypes.BOOL
    session_id = wintypes.DWORD()
    if not get_session_id(os.getpid(), ctypes.byref(session_id)):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(session_id.value)


def _close_process_handle(handle) -> None:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle(handle)


def _launch_broker_in_active_session(command: list[str]):
    if _process_session_id() != 0:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return process

    try:
        import win32api
        import win32con
        import win32profile
        import win32process
        import win32security
        import win32ts
    except ImportError as exc:
        raise RuntimeError("remote_desktop_elevation_dependencies_missing") from exc

    get_console_session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    get_console_session.restype = ctypes.c_ulong
    session_id = int(get_console_session())
    if session_id in (0, 0xFFFFFFFF):
        raise RuntimeError("remote_desktop_interactive_user_unavailable")

    user_token = primary_token = environment = None
    process_handle = thread_handle = None
    try:
        user_token = win32ts.WTSQueryUserToken(session_id)
        primary_token = win32security.DuplicateTokenEx(
            user_token,
            win32security.SecurityImpersonation,
            win32con.MAXIMUM_ALLOWED,
            win32security.TokenPrimary,
            None,
        )
        environment = win32profile.CreateEnvironmentBlock(primary_token, False)
        startup = win32process.STARTUPINFO()
        startup.dwFlags |= win32con.STARTF_USESHOWWINDOW
        startup.wShowWindow = win32con.SW_HIDE
        startup.lpDesktop = r"winsta0\default"
        flags = win32con.CREATE_NO_WINDOW | getattr(
            win32con, "CREATE_UNICODE_ENVIRONMENT", 0,
        )
        process_handle, thread_handle, process_id, _tid = (
            win32process.CreateProcessAsUser(
                primary_token,
                command[0],
                subprocess.list2cmdline(command),
                None,
                None,
                False,
                flags,
                environment,
                str(Path(command[0]).resolve().parent),
                startup,
            )
        )
        thread_handle.Close()
        thread_handle = None
        result = _WindowsBrokerProcess(process_handle, int(process_id))
        process_handle = None
        return result
    except Exception as exc:
        if getattr(exc, "winerror", None) == 1314:
            raise RuntimeError(
                "remote_desktop_interactive_session_privilege_missing",
            ) from exc
        raise RuntimeError("remote_desktop_elevation_broker_start_failed") from exc
    finally:
        for handle in (thread_handle, process_handle, primary_token, user_token):
            if handle is not None:
                try:
                    handle.Close()
                except Exception:
                    pass
        if environment is not None:
            try:
                win32profile.DestroyEnvironmentBlock(environment)
            except Exception:
                pass


def _read_handshake(connection: socket.socket) -> tuple[object, object]:
    reader = connection.makefile("rb", buffering=0)
    line = reader.readline(MAX_INPUT_LINE_BYTES + 1)
    if (
        not line
        or len(line) > MAX_INPUT_LINE_BYTES
        or not line.endswith(b"\n")
    ):
        reader.close()
        raise RuntimeError("remote_desktop_elevation_handshake_invalid")
    try:
        payload = json.loads(line)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        reader.close()
        raise RuntimeError("remote_desktop_elevation_handshake_invalid") from exc
    return reader, payload


def start_elevated_input_bridge(cancel_event=None):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    listener.settimeout(0.25)
    port = listener.getsockname()[1]
    secret = secrets.token_urlsafe(32)
    python_executable = _python_executable()
    command = [
        python_executable,
        "-I",
        "-m",
        "labguard_client.features.screenshots.helper",
        "--elevated-input-broker",
        str(port),
        secret,
    ]
    process = None
    connection = None
    handshake_reader = None
    completed = False
    deadline = time.monotonic() + BROKER_TIMEOUT_SECONDS
    try:
        process = _launch_broker_in_active_session(command)
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("remote_desktop_start_cancelled")
            if time.monotonic() >= deadline:
                raise RuntimeError("remote_desktop_elevation_timeout")
            try:
                connection, _address = listener.accept()
            except socket.timeout:
                continue
            connection.settimeout(5)
            handshake_reader, payload = _read_handshake(connection)
            if (
                not isinstance(payload, dict)
                or not isinstance(payload.get("secret"), str)
                or not hmac.compare_digest(payload["secret"], secret)
            ):
                raise RuntimeError("remote_desktop_elevation_authentication_failed")
            message_type = payload.get("type")
            if message_type == "status":
                status = payload.get("status")
                if status not in {
                    "uac_launch_requested",
                    "uac_approved_worker_launched",
                }:
                    raise RuntimeError("remote_desktop_elevation_handshake_invalid")
                logger.info("Remote Desktop elevation status: %s", status)
                connection.sendall(b'{"accepted":true}\n')
                handshake_reader.close()
                handshake_reader = None
                connection.close()
                connection = None
                continue
            if message_type == "failed":
                code = payload.get("code")
                if code == "uac_cancelled":
                    raise RuntimeError("remote_desktop_uac_cancelled")
                if code == "elevation_timeout":
                    raise RuntimeError("remote_desktop_elevation_timeout")
                if code == "elevation_required":
                    raise RuntimeError("remote_desktop_elevation_required")
                if isinstance(code, str) and code.startswith("elevation_failed_"):
                    suffix = code[len("elevation_failed_"):][:32]
                    raise RuntimeError(
                        f"remote_desktop_elevation_failed_windows_{suffix}",
                    )
                raise RuntimeError("remote_desktop_elevation_failed")
            if message_type != "hello" or payload.get("elevated") is not True:
                raise RuntimeError("remote_desktop_elevation_required")
            connection.sendall(b'{"accepted":true}\n')
            connection.settimeout(None)
            handshake_reader.close()
            handshake_reader = None
            writer = _SocketInputWriter(connection)
            connection = None
            completed = True
            return writer, process
    except socket.timeout as exc:
        raise RuntimeError("remote_desktop_elevation_timeout") from exc
    except OSError as exc:
        raise RuntimeError("remote_desktop_elevation_broker_failed") from exc
    finally:
        listener.close()
        if handshake_reader is not None:
            handshake_reader.close()
        if connection is not None:
            connection.close()
        if not completed and process is not None:
            _stop_broker_process(process)


def _stop_broker_process(process) -> None:
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
    except OSError:
        logger.warning("Could not stop the Remote Desktop UAC broker")
    finally:
        close = getattr(process, "close", None)
        if close is not None:
            close()


def run_elevated_input_broker(port: int, secret: str) -> int:
    process_handle = None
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

        worker_args = [
            "-I",
            "-m",
            "labguard_client.features.screenshots.helper",
            "--elevated-input-worker",
            str(port),
            secret,
        ]
        info = ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x00000040
        info.lpVerb = "runas"
        info.lpFile = _python_executable()
        info.lpParameters = subprocess.list2cmdline(worker_args)
        info.lpDirectory = str(Path(info.lpFile).resolve().parent)
        info.nShow = 0

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        _report_broker_status(port, secret, "uac_launch_requested")
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            code = "uac_cancelled" if error == 1223 else f"elevation_failed_{error}"
            logger.info(
                "Remote Desktop UAC launch returned Windows error %s",
                error,
            )
            _report_broker_failure(port, secret, code)
            return 1

        _report_broker_status(port, secret, "uac_approved_worker_launched")
        if not info.hProcess:
            _report_broker_failure(port, secret, "elevation_failed")
            return 1
        process_handle = info.hProcess
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
        kernel32.GetProcessId.restype = wintypes.DWORD
        if not kernel32.GetProcessId(process_handle):
            _report_broker_failure(port, secret, "elevation_failed")
            return 1
        return 0
    except Exception as exc:
        logger.exception(
            "Could not launch the elevated Remote Desktop input helper (%s)",
            type(exc).__name__,
        )
        _report_broker_failure(port, secret, "elevation_failed")
        return 1
    finally:
        if process_handle is not None:
            _close_process_handle(process_handle)


def _report_broker_failure(port: int, secret: str, code: str) -> None:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
            connection.sendall((
                json.dumps({
                    "type": "failed",
                    "secret": secret,
                    "code": code,
                }, separators=(",", ":")) + "\n"
            ).encode("utf-8"))
    except OSError:
        logger.warning("Could not report Remote Desktop UAC result")


def _report_broker_status(port: int, secret: str, status: str) -> None:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
            connection.settimeout(5)
            connection.sendall((
                json.dumps({
                    "type": "status",
                    "secret": secret,
                    "status": status,
                }, separators=(",", ":")) + "\n"
            ).encode("utf-8"))
            reader = connection.makefile("rb", buffering=0)
            try:
                if reader.readline(128) != b'{"accepted":true}\n':
                    raise RuntimeError("remote_desktop_elevation_status_rejected")
            finally:
                reader.close()
    except (OSError, RuntimeError):
        logger.warning("Could not report Remote Desktop elevation progress")


def _is_elevated() -> bool:
    try:
        from ctypes import wintypes

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.IsUserAnAdmin.argtypes = []
        shell32.IsUserAnAdmin.restype = wintypes.BOOL
        return bool(shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def run_elevated_input_worker(port: int, secret: str) -> int:
    connection = None
    reader = None
    try:
        if not _is_elevated():
            _report_broker_failure(port, secret, "elevation_required")
            return 1
        connection = socket.create_connection(("127.0.0.1", port), timeout=10)
        connection.settimeout(10)
        connection.sendall((
            json.dumps({
                "type": "hello",
                "secret": secret,
                "elevated": True,
            }, separators=(",", ":")) + "\n"
        ).encode("utf-8"))
        reader = connection.makefile("rb", buffering=0)
        line = reader.readline(128)
        if line != b'{"accepted":true}\n':
            return 1
        connection.settimeout(None)
        _process_input_lines(reader)
        return 0
    except (OSError, ValueError):
        logger.warning("Elevated Remote Desktop input channel stopped")
        return 1
    finally:
        if reader is not None:
            reader.close()
        if connection is not None:
            connection.close()


def _process_input_lines(reader, *, win32api=None, win32con=None) -> None:
    pressed_keys: set[str] = set()
    pressed_buttons: set[str] = set()
    try:
        while True:
            line = reader.readline(MAX_INPUT_LINE_BYTES + 1)
            if not line or len(line) > MAX_INPUT_LINE_BYTES or not line.endswith(b"\n"):
                return
            try:
                payload = json.loads(line)
                if payload == {"kind": "stop"}:
                    return
                event = validate_remote_input(payload)
                if event["kind"] not in {
                    "pointer.move",
                    "pointer.button",
                    "pointer.wheel",
                    "keyboard.key",
                    "keyboard.text",
                }:
                    logger.warning("Rejected unsupported elevated Remote Desktop input")
                    continue
                apply_remote_input(
                    event,
                    win32api=win32api,
                    win32con=win32con,
                )
                if event["kind"] == "keyboard.key":
                    if event["pressed"]:
                        pressed_keys.add(event["code"])
                    else:
                        pressed_keys.discard(event["code"])
                elif event["kind"] == "pointer.button":
                    if event["pressed"]:
                        pressed_buttons.add(event["button"])
                    else:
                        pressed_buttons.discard(event["button"])
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                logger.warning(
                    "Rejected malformed elevated Remote Desktop input (%s)",
                    type(exc).__name__,
                )
    finally:
        try:
            release_remote_input(pressed_keys, pressed_buttons)
        except Exception as exc:
            logger.warning(
                "Could not release elevated Remote Desktop input (%s)",
                type(exc).__name__,
            )
