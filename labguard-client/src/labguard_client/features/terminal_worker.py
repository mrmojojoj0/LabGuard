"""Launch terminal PTYs in the active Windows user's logon session."""
from __future__ import annotations

import argparse
import ctypes
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
from typing import Any

from labguard_client.features.terminal import (
    MAX_INPUT_BYTES,
    TerminalError,
    _close_pty,
    _shell_command,
)


_MAX_MESSAGE_BYTES = 512 * 1024
_MAX_WORKER_OUTPUT_CHARS = 32 * 1024
_WORKER_START_TIMEOUT = 300
_WORKER_MODULE = "labguard_client.features.terminal_worker"


def _read_message(reader) -> dict[str, Any]:
    line = reader.readline(_MAX_MESSAGE_BYTES + 1)
    if not line or len(line) > _MAX_MESSAGE_BYTES or not line.endswith(b"\n"):
        raise TerminalError("terminal_worker_message_invalid")
    try:
        payload = json.loads(line)
    except (ValueError, UnicodeDecodeError) as exc:
        raise TerminalError("terminal_worker_message_invalid") from exc
    if not isinstance(payload, dict):
        raise TerminalError("terminal_worker_message_invalid")
    return payload


def _write_message(connection: socket.socket, payload: dict[str, Any]) -> None:
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8") + b"\n"
    if len(encoded) > _MAX_MESSAGE_BYTES:
        raise TerminalError("terminal_worker_message_too_large")
    connection.sendall(encoded)


def _token_identity() -> tuple[str, bool, bool]:
    token = None
    try:
        import win32api
        import win32con
        import win32security

        token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        name, domain, _account_type = win32security.LookupAccountSid(None, sid)
        account = f"{domain}\\{name}" if domain else name
        elevated = bool(win32security.GetTokenInformation(
            token, win32security.TokenElevation))
        system_sid = win32security.CreateWellKnownSid(
            win32security.WinLocalSystemSid, None)
        is_system = (win32security.ConvertSidToStringSid(sid).casefold()
                     == win32security.ConvertSidToStringSid(system_sid).casefold())
    except Exception as exc:
        raise TerminalError("terminal_user_identity_unavailable") from exc
    finally:
        if token is not None:
            try:
                token.Close()
            except Exception:
                pass
    suffix = "elevated administrator" if elevated else "standard user"
    return f"{account} ({suffix})"[:128], elevated, is_system


def _python_executable() -> Path:
    candidate = Path(sys.prefix) / "Scripts" / "python.exe"
    if candidate.is_file():
        return candidate
    executable = Path(sys.executable)
    if executable.is_file() and executable.name.casefold() == "python.exe":
        return executable
    raise TerminalError("terminal_python_runtime_unavailable")


def _active_console_session_id() -> int:
    get_session_id = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    get_session_id.restype = ctypes.c_ulong
    session_id = int(get_session_id())
    if session_id in (0, 0xFFFFFFFF):
        raise TerminalError("terminal_interactive_user_unavailable")
    return session_id


class ActiveUserTerminal:
    """PTY-shaped proxy to a helper running with the selected Windows token."""

    def __init__(self, connection: socket.socket, reader, *, identity: str,
                 pid: int, process_handle=None, thread_handle=None) -> None:
        self.identity = identity
        self.pid = pid
        self._connection = connection
        self._reader = reader
        self._process_handle = process_handle
        self._thread_handle = thread_handle
        self._sequence = 0
        self._lock = threading.Lock()
        self._closed = False
        self._last_alive: bool | None = None
        self._last_exit_code: int | None = None

    @classmethod
    def start(cls, shell: str, execution_mode: str, cols: int, rows: int):
        if os.name != "nt":
            raise TerminalError("terminal_windows_required")
        if (shell not in {"CMD", "POWERSHELL"}
                or execution_mode not in {"CURRENT", "ELEVATED"}
                or type(cols) is not int or not 20 <= cols <= 240
                or type(rows) is not int or not 5 <= rows <= 100):
            raise TerminalError("terminal_worker_request_invalid")

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(_WORKER_START_TIMEOUT)
        secret = secrets.token_urlsafe(32)
        user_token = primary_token = environment = None
        process_handle = thread_handle = None
        connection = reader = None
        try:
            try:
                import win32con
                import win32process
                import win32profile
                import win32security
                import win32ts
            except ImportError as exc:
                raise TerminalError("terminal_windows_dependencies_missing") from exc

            user_token = win32ts.WTSQueryUserToken(_active_console_session_id())
            primary_token = win32security.DuplicateTokenEx(
                user_token,
                win32security.SecurityImpersonation,
                win32con.MAXIMUM_ALLOWED,
                win32security.TokenPrimary,
                None,
            )
            environment = win32profile.CreateEnvironmentBlock(primary_token, False)
            profile = environment.get("USERPROFILE")
            if not isinstance(profile, str) or not Path(profile).is_absolute():
                raise TerminalError("terminal_user_profile_unavailable")
            working_dir = Path(profile)
            python_executable = _python_executable()
            role = "elevate" if execution_mode == "ELEVATED" else "shell"
            command_args = [
                "-I", "-m", _WORKER_MODULE,
                "--worker-port", str(listener.getsockname()[1]),
                "--worker-secret", secret,
                "--worker-shell", shell,
                "--worker-mode", execution_mode,
                "--worker-role", role,
                "--worker-cols", str(cols),
                "--worker-rows", str(rows),
            ]
            command = subprocess.list2cmdline(command_args)
            startup = win32process.STARTUPINFO()
            startup.dwFlags |= win32con.STARTF_USESHOWWINDOW
            startup.wShowWindow = win32con.SW_HIDE
            startup.lpDesktop = r"winsta0\default"
            flags = (win32con.CREATE_NO_WINDOW
                     | getattr(win32con, "CREATE_UNICODE_ENVIRONMENT", 0))
            try:
                process_handle, thread_handle, _, _ = win32process.CreateProcessAsUser(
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
            except Exception as exc:
                if getattr(exc, "winerror", None) == 1314:
                    raise TerminalError("terminal_interactive_session_privilege_missing") from exc
                raise TerminalError("terminal_interactive_session_launch_failed") from exc

            try:
                connection, _address = listener.accept()
                connection.settimeout(30)
                reader = connection.makefile("rb")
                hello = _read_message(reader)
                authenticated = (
                    hello.get("type") in {"hello", "failed"}
                    and isinstance(hello.get("secret"), str)
                    and hmac.compare_digest(hello["secret"], secret)
                )
                if not authenticated:
                    _write_message(connection, {"accepted": False})
                    raise TerminalError("terminal_worker_authentication_failed")
                if hello.get("type") == "failed":
                    _write_message(connection, {"accepted": True})
                    error_code = hello.get("error_code")
                    if not isinstance(error_code, str) or not error_code.startswith("terminal_"):
                        error_code = "terminal_user_worker_start_failed"
                    raise TerminalError(error_code)

                identity = hello.get("identity")
                elevated = hello.get("elevated")
                pid = hello.get("pid")
                if (not isinstance(identity, str) or not identity
                        or type(elevated) is not bool
                        or type(pid) is not int or not 1 <= pid <= 0xFFFFFFFF):
                    _write_message(connection, {"accepted": False})
                    raise TerminalError("terminal_worker_identity_invalid")
                if execution_mode == "CURRENT" and "NT AUTHORITY\\SYSTEM" in identity.upper():
                    _write_message(connection, {"accepted": False})
                    raise TerminalError("terminal_interactive_user_required")
                if execution_mode == "ELEVATED" and not elevated:
                    _write_message(connection, {"accepted": False})
                    raise TerminalError("terminal_elevation_required")

                _write_message(connection, {"accepted": True})
                connection.settimeout(None)
                instance = cls(
                    connection,
                    reader,
                    identity=identity[:128],
                    pid=pid,
                    process_handle=process_handle,
                    thread_handle=thread_handle,
                )
                process_handle = thread_handle = None
                connection = reader = None
                return instance
            except socket.timeout as exc:
                raise TerminalError("terminal_user_worker_start_timeout") from exc
            except OSError as exc:
                raise TerminalError("terminal_user_worker_connection_failed") from exc
        except TerminalError:
            raise
        except Exception as exc:
            if getattr(exc, "winerror", None) == 1314:
                raise TerminalError(
                    "terminal_interactive_session_privilege_missing") from exc
            raise TerminalError("terminal_interactive_session_launch_failed") from exc
        finally:
            listener.close()
            if reader is not None:
                try:
                    reader.close()
                except OSError:
                    pass
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass
            if environment is not None:
                try:
                    win32profile.DestroyEnvironmentBlock(environment)
                except Exception:
                    pass
            for token in (primary_token, user_token):
                if token is not None:
                    try:
                        token.Close()
                    except Exception:
                        pass
            _close_handle(thread_handle)
            if process_handle is not None:
                _stop_process(process_handle)

    def _request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                raise TerminalError("terminal_user_worker_closed")
            self._sequence += 1
            try:
                _write_message(self._connection, {
                    "id": self._sequence,
                    "method": method,
                    "params": params or {},
                })
                response = _read_message(self._reader)
            except (OSError, TerminalError) as exc:
                raise TerminalError("terminal_user_worker_connection_failed") from exc
            if response.get("id") != self._sequence:
                raise TerminalError("terminal_worker_response_mismatch")
            if "error" in response:
                error_code = response.get("error")
                if isinstance(error_code, str) and error_code.startswith("terminal_"):
                    raise TerminalError(error_code)
                raise TerminalError("terminal_worker_operation_failed")
            result = response.get("result")
            if not isinstance(result, dict):
                raise TerminalError("terminal_worker_response_invalid")
            return result

    def read(self, blocking: bool = False):
        del blocking
        try:
            result = self._request("read")
        except TerminalError:
            self._last_alive = False
            raise
        alive = result.get("alive")
        self._last_alive = alive if type(alive) is bool else None
        exit_code = result.get("exit_code")
        self._last_exit_code = exit_code if type(exit_code) is int else None
        return result.get("data", "")

    def write(self, data: str) -> None:
        self._request("write", {"data": data})

    def set_size(self, cols: int, rows: int) -> None:
        self._request("resize", {"cols": cols, "rows": rows})

    def isalive(self) -> bool:
        if self._last_alive is not None:
            return self._last_alive
        return bool(self._request("isalive").get("alive"))

    def get_exitstatus(self) -> int:
        if self._last_exit_code is not None:
            return self._last_exit_code
        result = self._request("exitstatus")
        value = result.get("exit_code")
        if type(value) is not int:
            raise TerminalError("terminal_worker_exit_code_unavailable")
        return value

    def close(self) -> None:
        if self._closed:
            return
        try:
            self._request("close")
        except TerminalError:
            pass
        finally:
            self._closed = True
            try:
                self._reader.close()
            except OSError:
                pass
            try:
                self._connection.close()
            except OSError:
                pass
            _close_handle(self._thread_handle)
            if self._process_handle is not None:
                _wait_or_stop_process(self._process_handle)
                self._process_handle = None
                self._thread_handle = None


def _close_handle(handle) -> None:
    if handle is not None:
        try:
            handle.Close()
        except Exception:
            pass


def _stop_process(process_handle) -> None:
    try:
        import win32process

        win32process.TerminateProcess(process_handle, 1)
    except Exception:
        pass
    _close_handle(process_handle)


def _wait_or_stop_process(process_handle) -> None:
    try:
        import win32event
        import win32process

        if win32event.WaitForSingleObject(process_handle, 3000) != win32event.WAIT_OBJECT_0:
            win32process.TerminateProcess(process_handle, 1)
            win32event.WaitForSingleObject(process_handle, 3000)
    except Exception:
        pass
    _close_handle(process_handle)


def _report_failure(port: int, secret: str, error_code: str) -> None:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=15) as connection:
            reader = connection.makefile("rb")
            _write_message(connection, {
                "type": "failed", "secret": secret, "error_code": error_code,
            })
            _read_message(reader)
            reader.close()
    except Exception:
        logging.getLogger("labguard_client").warning(
            "Terminal helper could not report startup failure (%s)", error_code)


def _worker_bootstrap(port: int, secret: str, shell: str, cols: int, rows: int) -> int:
    """Use the active user's desktop to request a normal Windows UAC elevation."""
    try:
        _identity, _elevated, is_system = _token_identity()
        if is_system:
            raise TerminalError("terminal_interactive_user_required")
        try:
            import pythoncom
            import win32api
        except ImportError as exc:
            raise TerminalError("terminal_windows_dependencies_missing") from exc

        executable = _python_executable()
        elevated_executable = executable.with_name("pythonw.exe")
        if not elevated_executable.is_file():
            elevated_executable = executable
        args = subprocess.list2cmdline([
            "-I", "-m", _WORKER_MODULE,
            "--worker-port", str(port),
            "--worker-secret", secret,
            "--worker-shell", shell,
            "--worker-mode", "ELEVATED",
            "--worker-role", "shell",
            "--worker-cols", str(cols),
            "--worker-rows", str(rows),
        ])
        pythoncom.CoInitialize()
        try:
            result = win32api.ShellExecute(
                0, "runas", str(elevated_executable), args, str(Path.home()), 0)
        finally:
            pythoncom.CoUninitialize()
        if type(result) is int and result <= 32:
            raise TerminalError("terminal_elevation_start_failed")
        return 0
    except TerminalError as exc:
        _report_failure(port, secret, exc.code)
        return 1
    except Exception as exc:
        code = getattr(exc, "winerror", None)
        if code is None and getattr(exc, "args", None):
            first = exc.args[0]
            if type(first) is int:
                code = first
        error_code = (
            "terminal_elevation_cancelled" if code == 1223
            else "terminal_elevation_start_failed"
        )
        _report_failure(port, secret, error_code)
        return 1


def _worker_main(port: int, secret: str, shell: str, mode: str, cols: int, rows: int) -> int:
    pty = None
    connection = None
    reader = None
    try:
        from winpty import PTY

        identity, elevated, is_system = _token_identity()
        if is_system:
            raise TerminalError("terminal_interactive_user_required")
        if mode == "ELEVATED" and not elevated:
            raise TerminalError("terminal_elevation_required")
        executable, command_line = _shell_command(shell)
        pty = PTY(cols, rows)
        pty.spawn(executable, cmdline=command_line or None)
        pid = pty.pid
        if type(pid) is not int or not 1 <= pid <= 0xFFFFFFFF:
            raise TerminalError("terminal_process_start_failed")
        connection = socket.create_connection(("127.0.0.1", port), timeout=15)
        _write_message(connection, {
            "type": "hello",
            "secret": secret,
            "identity": identity,
            "elevated": elevated,
            "pid": pid,
        })
        reader = connection.makefile("rb")
        if not _read_message(reader).get("accepted"):
            return 2
        connection.settimeout(None)
        pending_output = ""
        while True:
            request = _read_message(reader)
            request_id = request.get("id")
            method, params = request.get("method"), request.get("params")
            if not isinstance(params, dict):
                response = {"id": request_id, "error": "terminal_worker_request_invalid"}
            elif method == "read" and params == {}:
                try:
                    if not pending_output:
                        data = pty.read(False)
                        if isinstance(data, bytes):
                            data = data.decode("utf-8", "replace")
                        pending_output = str(data or "")
                    data, pending_output = (
                        pending_output[:_MAX_WORKER_OUTPUT_CHARS],
                        pending_output[_MAX_WORKER_OUTPUT_CHARS:],
                    )
                    alive = bool(pty.isalive())
                    result = {"data": data, "alive": alive}
                    if not alive:
                        try:
                            result["exit_code"] = pty.get_exitstatus()
                        except Exception:
                            pass
                    response = {"id": request_id, "result": result}
                except Exception:
                    response = {"id": request_id, "error": "terminal_process_read_failed"}
            elif method == "write" and set(params) == {"data"}:
                data = params.get("data")
                if (not isinstance(data, str) or not data
                        or len(data.encode("utf-8")) > MAX_INPUT_BYTES):
                    response = {"id": request_id, "error": "terminal_input_invalid"}
                else:
                    pty.write(data)
                    response = {"id": request_id, "result": {"written": True}}
            elif method == "resize" and set(params) == {"cols", "rows"}:
                width, height = params.get("cols"), params.get("rows")
                if (type(width) is not int or not 20 <= width <= 240
                        or type(height) is not int or not 5 <= height <= 100):
                    response = {"id": request_id, "error": "terminal_dimensions_invalid"}
                else:
                    pty.set_size(width, height)
                    response = {"id": request_id, "result": {"resized": True}}
            elif method == "isalive" and params == {}:
                response = {"id": request_id, "result": {"alive": bool(pty.isalive())}}
            elif method == "exitstatus" and params == {}:
                response = {"id": request_id, "result": {"exit_code": pty.get_exitstatus()}}
            elif method == "close" and params == {}:
                _close_pty(pty)
                pty = None
                _write_message(connection, {"id": request_id, "result": {"closed": True}})
                return 0
            else:
                response = {"id": request_id, "error": "terminal_worker_request_invalid"}
            _write_message(connection, response)
    except TerminalError as exc:
        if connection is None:
            _report_failure(port, secret, exc.code)
        return 1
    except ImportError:
        if connection is None:
            _report_failure(port, secret, "terminal_pty_dependency_missing")
        return 1
    except Exception:
        logging.getLogger("labguard_client").warning("Terminal helper stopped unexpectedly")
        if connection is None:
            _report_failure(port, secret, "terminal_process_start_failed")
        return 1
    finally:
        if reader is not None:
            try:
                reader.close()
            except OSError:
                pass
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass
        _close_pty(pty)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-port", type=int, required=True)
    parser.add_argument("--worker-secret", required=True)
    parser.add_argument("--worker-shell", choices=("CMD", "POWERSHELL"), required=True)
    parser.add_argument("--worker-mode", choices=("CURRENT", "ELEVATED"), required=True)
    parser.add_argument("--worker-role", choices=("shell", "elevate"), required=True)
    parser.add_argument("--worker-cols", type=int, required=True)
    parser.add_argument("--worker-rows", type=int, required=True)
    args = parser.parse_args()
    if (not 1 <= args.worker_port <= 65535
            or not 20 <= args.worker_cols <= 240
            or not 5 <= args.worker_rows <= 100
            or (args.worker_role == "elevate" and args.worker_mode != "ELEVATED")):
        return 2
    if args.worker_role == "elevate":
        return _worker_bootstrap(
            args.worker_port, args.worker_secret, args.worker_shell,
            args.worker_cols, args.worker_rows)
    return _worker_main(
        args.worker_port, args.worker_secret, args.worker_shell, args.worker_mode,
        args.worker_cols, args.worker_rows)


if __name__ == "__main__":
    raise SystemExit(main())
