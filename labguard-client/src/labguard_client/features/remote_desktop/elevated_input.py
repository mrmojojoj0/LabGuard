from __future__ import annotations

import ctypes
import json
import logging
import os
import socket
import struct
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
BROKER_TIMEOUT_SECONDS = 30
MAX_INPUT_LINE_BYTES = 48 * 1024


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


def _tcp_client_process_id(connection: socket.socket) -> int:
    from ctypes import wintypes

    class TcpRowOwnerPid(ctypes.Structure):
        _fields_ = [
            ("state", wintypes.DWORD),
            ("local_address", wintypes.DWORD),
            ("local_port", wintypes.DWORD),
            ("remote_address", wintypes.DWORD),
            ("remote_port", wintypes.DWORD),
            ("process_id", wintypes.DWORD),
        ]

    ip_helper = ctypes.WinDLL("iphlpapi", use_last_error=True)
    get_tcp_table = ip_helper.GetExtendedTcpTable
    get_tcp_table.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.BOOL,
        wintypes.ULONG,
        ctypes.c_int,
        wintypes.ULONG,
    )
    get_tcp_table.restype = wintypes.ULONG
    required_size = wintypes.ULONG()
    result = get_tcp_table(
        None, ctypes.byref(required_size), False, socket.AF_INET, 5, 0,
    )
    if result != 122:
        raise OSError(result, "Could not query local TCP process ownership")
    table = ctypes.create_string_buffer(required_size.value)
    result = get_tcp_table(
        table,
        ctypes.byref(required_size),
        False,
        socket.AF_INET,
        5,
        0,
    )
    if result != 0:
        raise OSError(result, "Could not query local TCP process ownership")

    local = connection.getsockname()
    remote = connection.getpeername()
    local_address = struct.unpack("=I", socket.inet_aton(local[0]))[0]
    remote_address = struct.unpack("=I", socket.inet_aton(remote[0]))[0]
    local_port = local[1]
    remote_port = remote[1]
    count = ctypes.cast(table, ctypes.POINTER(wintypes.DWORD)).contents.value
    rows = ctypes.cast(
        ctypes.addressof(table) + ctypes.sizeof(wintypes.DWORD),
        ctypes.POINTER(TcpRowOwnerPid),
    )
    for index in range(count):
        row = rows[index]
        if (
            row.state == 5
            and row.local_address == remote_address
            and row.remote_address == local_address
            and socket.ntohs(row.local_port & 0xFFFF) == remote_port
            and socket.ntohs(row.remote_port & 0xFFFF) == local_port
        ):
            return int(row.process_id)
    raise RuntimeError("remote_desktop_peer_process_unavailable")


def start_elevated_input_bridge(cancel_event=None):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.25)
    port = listener.getsockname()[1]
    command = [
        sys.executable,
        "-I",
        "-m",
        "labguard_client.features.screenshots.helper",
        "--elevated-input-broker",
        str(port),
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
            if process.poll() is not None:
                raise RuntimeError("remote_desktop_elevation_failed")
            if time.monotonic() >= deadline:
                raise RuntimeError("remote_desktop_elevation_timeout")
            try:
                connection, _address = listener.accept()
                if _tcp_client_process_id(connection) != process.pid:
                    connection.close()
                    connection = None
                    continue
                break
            except socket.timeout:
                continue
        connection.settimeout(5)
        handshake_reader, payload = _read_handshake(connection)
        if (
            not isinstance(payload, dict)
            or payload.get("type") not in {"hello", "failed"}
        ):
            raise RuntimeError("remote_desktop_elevation_authentication_failed")
        if payload.get("type") == "failed":
            code = payload.get("code")
            if code == "uac_cancelled":
                raise RuntimeError("remote_desktop_uac_cancelled")
            if code == "elevation_timeout":
                raise RuntimeError("remote_desktop_elevation_timeout")
            if code == "elevation_required":
                raise RuntimeError("remote_desktop_elevation_required")
            raise RuntimeError("remote_desktop_elevation_failed")
        if payload.get("type") != "hello" or payload.get("elevated") is not True:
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


def run_elevated_input_broker(port: int) -> int:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(0.25)
    worker_port = listener.getsockname()[1]
    worker_connection = None
    parent_connection = None
    worker_reader = None
    worker_process = None
    process_handle = None
    deadline = time.monotonic() + BROKER_TIMEOUT_SECONDS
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
            str(worker_port),
        ]
        info = ShellExecuteInfo()
        info.cbSize = ctypes.sizeof(info)
        info.fMask = 0x00000040
        info.lpVerb = "runas"
        info.lpFile = sys.executable
        info.lpParameters = subprocess.list2cmdline(worker_args)
        info.lpDirectory = str(Path(sys.executable).resolve().parent)
        info.nShow = 0

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
        shell32.ShellExecuteExW.restype = wintypes.BOOL
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            code = "uac_cancelled" if error == 1223 else "elevation_failed"
            _report_broker_failure(port, code)
            return 1

        if not info.hProcess:
            _report_broker_failure(port, "elevation_failed")
            return 1
        process_handle = info.hProcess
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
        kernel32.GetProcessId.restype = wintypes.DWORD
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        worker_process = int(kernel32.GetProcessId(process_handle))
        if not worker_process:
            _report_broker_failure(port, "elevation_failed")
            return 1
        while True:
            if time.monotonic() >= deadline:
                _report_broker_failure(port, "elevation_timeout")
                return 1
            result = kernel32.WaitForSingleObject(process_handle, 0)
            if result != 0x00000102:
                _report_broker_failure(port, "elevation_failed")
                return 1
            try:
                worker_connection, _address = listener.accept()
                if _tcp_client_process_id(worker_connection) != worker_process:
                    worker_connection.close()
                    worker_connection = None
                    continue
                break
            except socket.timeout:
                continue
        worker_connection.settimeout(5)
        worker_reader, payload = _read_handshake(worker_connection)
        if payload.get("type") == "failed":
            _report_broker_failure(port, payload.get("code", "elevation_failed"))
            return 1
        if payload != {"type": "hello", "elevated": True}:
            _report_broker_failure(port, "elevation_required")
            return 1
        worker_reader.close()
        worker_reader = None
        parent_connection = socket.create_connection(
            ("127.0.0.1", port),
            timeout=10,
        )
        parent_connection.sendall(b'{"type":"hello","elevated":true}\n')
        parent_reader = parent_connection.makefile("rb", buffering=0)
        if parent_reader.readline(128) != b'{"accepted":true}\n':
            parent_reader.close()
            return 1
        parent_reader.close()
        worker_connection.sendall(b'{"accepted":true}\n')
        worker_connection.settimeout(None)
        parent_connection.settimeout(None)
        while True:
            content = parent_connection.recv(4096)
            if not content:
                break
            worker_connection.sendall(content)
        kernel32.WaitForSingleObject(process_handle, 3000)
        return 0
    except Exception:
        logger.exception("Could not launch the elevated Remote Desktop input helper")
        _report_broker_failure(port, "elevation_failed")
        return 1
    finally:
        listener.close()
        if worker_reader is not None:
            worker_reader.close()
        if worker_connection is not None:
            worker_connection.close()
        if parent_connection is not None:
            parent_connection.close()
        if process_handle is not None:
            _close_process_handle(process_handle)


def _report_broker_failure(port: int, code: str) -> None:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
            connection.sendall((
                json.dumps({
                    "type": "failed",
                    "code": code,
                }, separators=(",", ":")) + "\n"
            ).encode("utf-8"))
    except OSError:
        logger.warning("Could not report Remote Desktop UAC result")


def _is_elevated() -> bool:
    try:
        from ctypes import wintypes

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.IsUserAnAdmin.argtypes = []
        shell32.IsUserAnAdmin.restype = wintypes.BOOL
        return bool(shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def run_elevated_input_worker(port: int) -> int:
    connection = None
    reader = None
    try:
        if not _is_elevated():
            _report_broker_failure(port, "elevation_required")
            return 1
        connection = socket.create_connection(("127.0.0.1", port), timeout=10)
        connection.settimeout(10)
        connection.sendall((
            json.dumps({
                "type": "hello",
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
