from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import ctypes
from pathlib import Path
from uuid import UUID

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_STREAM_IMAGE_BYTES = 512 * 1024
SCREEN_STREAM_TARGET_FPS = 24
SCREEN_STREAM_PACKET_HEADER = b"LGSC"


def _python_executable() -> str:
    candidate = Path(sys.prefix) / "Scripts" / "python.exe" if os.name == "nt" else Path(sys.executable)
    return str(candidate if candidate.is_file() else Path(sys.executable))


def _capture_in_current_session(capture_id: UUID, timeout: int) -> bytes:
    output = Path(tempfile.gettempdir()) / f"LabGuard-{capture_id}.jpg"
    created = False
    try:
        try:
            result = subprocess.run([_python_executable(), "-m", "labguard_client.features.screenshots.helper", str(capture_id)],
                timeout=timeout, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("capture_timeout") from exc
        if result.returncode != 0:
            raise RuntimeError(_helper_error(result.returncode))
        created = True
        try:
            content = output.read_bytes()
        except OSError as exc:
            raise RuntimeError("screenshot_output_unavailable") from exc
        _validate_image(content)
        return content
    finally:
        if created:
            output.unlink(missing_ok=True)


def _validate_image(content: bytes) -> None:
    if len(content) < 4 or len(content) > MAX_IMAGE_BYTES:
        raise RuntimeError("image_size_invalid")
    if not content.startswith(b"\xff\xd8\xff") or not content.endswith(b"\xff\xd9"):
        raise RuntimeError("image_invalid")


class ScreenStreamCapture:
    def __init__(self, process, reader, *, win32_handles: bool = False):
        self.process = process
        self.reader = reader
        self.win32_handles = win32_handles
        self.stopped = False

    def _read_exact(self, size: int) -> bytes:
        content = bytearray()
        while len(content) < size:
            if self.win32_handles:
                import win32file
                _result, chunk = win32file.ReadFile(self.reader, size - len(content))
            else:
                chunk = self.reader.read(size - len(content))
            if not chunk:
                raise RuntimeError("screen_stream_helper_stopped")
            content.extend(chunk)
        return bytes(content)

    def read_frame(self) -> bytes:
        header = self._read_exact(4)
        size = int.from_bytes(header, "big")
        if size < 4 or size > MAX_STREAM_IMAGE_BYTES:
            raise RuntimeError("screen_stream_frame_size_invalid")
        content = self._read_exact(size)
        if not content.startswith(b"\xff\xd8\xff") or not content.endswith(b"\xff\xd9"):
            raise RuntimeError("screen_stream_frame_invalid")
        return content

    def stop(self) -> None:
        if self.stopped:
            return
        self.stopped = True
        if self.win32_handles:
            import win32event
            import win32process
            if win32event.WaitForSingleObject(self.process, 0) == win32event.WAIT_TIMEOUT:
                win32process.TerminateProcess(self.process, 0)
            try:
                result = win32event.WaitForSingleObject(self.process, 3000)
                if result == win32event.WAIT_TIMEOUT:
                    raise RuntimeError("screen_stream_helper_stop_timeout")
            finally:
                self.reader.Close()
                self.process.Close()
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        if self.reader is not None:
            self.reader.close()


def start_screen_stream_capture(width: int, height: int, quality: int) -> ScreenStreamCapture:
    if os.name != "nt":
        raise RuntimeError("unsupported_platform")
    if (width, height) not in {(1280, 720), (1920, 1080)}:
        raise ValueError("screen_stream_resolution_invalid")
    if type(quality) is not int or not 20 <= quality <= 80:
        raise ValueError("screen_stream_quality_invalid")
    try:
        import win32api
        import win32con
        import win32pipe
        import win32process
        import win32profile
        import win32security
        import pywintypes
    except ImportError as exc:
        raise RuntimeError("windows_capture_dependencies_missing") from exc

    python_executable = _python_executable()
    command = [
        python_executable,
        "-m",
        "labguard_client.features.screenshots.helper",
        "--stream",
        str(width),
        str(height),
        str(quality),
    ]
    if _current_process_session_id() != 0:
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise RuntimeError(_win_error(exc)) from exc
        if process.stdout is None:
            process.terminate()
            raise RuntimeError("screen_stream_output_unavailable")
        return ScreenStreamCapture(process, process.stdout)

    get_console_session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    get_console_session.restype = ctypes.c_ulong
    session_id = get_console_session()
    if session_id == 0xFFFFFFFF:
        raise RuntimeError("no_active_session")

    system_token = primary_token = None
    process_handle = thread_handle = read_pipe = write_pipe = None
    try:
        system_token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32security.TOKEN_ALL_ACCESS,
        )
        primary_token = win32security.DuplicateTokenEx(
            system_token,
            win32security.SecurityImpersonation,
            win32con.MAXIMUM_ALLOWED,
            win32security.TokenPrimary,
            None,
        )
        win32security.SetTokenInformation(
            primary_token, win32security.TokenSessionId, session_id,
        )
        environment = win32profile.CreateEnvironmentBlock(primary_token, False)
        attributes = pywintypes.SECURITY_ATTRIBUTES()
        attributes.bInheritHandle = True
        read_pipe, write_pipe = win32pipe.CreatePipe(attributes, 0)
        win32api.SetHandleInformation(
            read_pipe, win32con.HANDLE_FLAG_INHERIT, 0,
        )
        startup = win32process.STARTUPINFO()
        startup.dwFlags |= (
            win32con.STARTF_USESHOWWINDOW | win32con.STARTF_USESTDHANDLES
        )
        startup.wShowWindow = win32con.SW_HIDE
        startup.lpDesktop = r"winsta0\default"
        startup.hStdInput = write_pipe
        startup.hStdOutput = write_pipe
        startup.hStdError = write_pipe
        flags = win32con.CREATE_NO_WINDOW | getattr(
            win32con, "CREATE_UNICODE_ENVIRONMENT", 0,
        )
        process_handle, thread_handle, _pid, _tid = win32process.CreateProcessAsUser(
            primary_token,
            python_executable,
            subprocess.list2cmdline(command),
            None,
            None,
            True,
            flags,
            environment,
            None,
            startup,
        )
        write_pipe.Close()
        write_pipe = None
        return ScreenStreamCapture(process_handle, read_pipe, win32_handles=True)
    except Exception as exc:
        raise RuntimeError(_win_error(exc)) from exc
    finally:
        for handle in (write_pipe, thread_handle, primary_token, system_token):
            if handle is not None:
                try:
                    handle.Close()
                except Exception:
                    pass
        if process_handle is None and read_pipe is not None:
            read_pipe.Close()


def _helper_error(exit_code: int) -> str:
    return {10: "screenshot_dependency_missing", 11: "desktop_capture_failed",
            12: "screenshot_temp_conflict", 13: "screenshot_temp_unavailable"}.get(
                exit_code, f"screenshot_helper_error_{exit_code}")


def _win_error(exc: BaseException) -> str:
    code = getattr(exc, "winerror", None)
    if code == 1314:
        return "required_windows_privilege_missing"
    if code == 5:
        return "desktop_access_denied"
    if code in {2, 3}:
        return "python_runtime_unavailable"
    if isinstance(code, int) and 0 <= code <= 65535:
        return f"windows_error_{code}"
    return "windows_capture_setup_failed"


def _current_process_session_id() -> int:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    process_id_to_session_id = kernel32.ProcessIdToSessionId
    process_id_to_session_id.argtypes = (ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong))
    process_id_to_session_id.restype = ctypes.c_int
    session_id = ctypes.c_ulong()
    if not process_id_to_session_id(os.getpid(), ctypes.byref(session_id)):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(session_id.value)


def capture_screenshot(capture_id: UUID, timeout: int = 20) -> bytes:
    if os.name != "nt":
        raise RuntimeError("unsupported_platform")
    try:
        import win32api
        import win32con
        import win32process
        import win32profile
        import win32security
    except ImportError as exc:
        raise RuntimeError("windows_capture_dependencies_missing") from exc

    current_session = _current_process_session_id()
    if current_session != 0:
        return _capture_in_current_session(capture_id, timeout)

    get_console_session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    get_console_session.restype = ctypes.c_ulong
    session_id = get_console_session()
    if session_id == 0xFFFFFFFF:
        raise RuntimeError("no_active_session")
    system_token = None
    primary_token = None
    process_handle = thread_handle = None
    output = None
    output_created = False
    try:
        try:
            system_token = win32security.OpenProcessToken(win32api.GetCurrentProcess(),
                win32security.TOKEN_ALL_ACCESS)
            # pywin32 orders these as (token, impersonation level, desired
            # access, token type, token attributes), unlike the Win32 C API.
            primary_token = win32security.DuplicateTokenEx(system_token,
                win32security.SecurityImpersonation, win32con.MAXIMUM_ALLOWED,
                win32security.TokenPrimary, None)
            win32security.SetTokenInformation(primary_token, win32security.TokenSessionId, session_id)
            environment = win32profile.CreateEnvironmentBlock(primary_token, False)
        except Exception as exc:
            raise RuntimeError(_win_error(exc)) from exc
        temp_dir = environment.get("TEMP") or environment.get("TMP")
        if not temp_dir:
            raise RuntimeError("system_temp_unavailable")
        output = Path(temp_dir) / f"LabGuard-{capture_id}.jpg"
        python_executable = _python_executable()
        command = subprocess.list2cmdline([python_executable, "-m", "labguard_client.features.screenshots.helper", str(capture_id)])
        startup = win32process.STARTUPINFO()
        startup.dwFlags |= win32con.STARTF_USESHOWWINDOW
        startup.wShowWindow = win32con.SW_HIDE
        desktop = r"winsta0\default"
        startup.lpDesktop = desktop
        flags = win32con.CREATE_NO_WINDOW | getattr(win32con, "CREATE_UNICODE_ENVIRONMENT", 0)
        try:
            process_handle, thread_handle, _pid, _tid = win32process.CreateProcessAsUser(
                primary_token, python_executable, command, None, None, False, flags,
                environment, None, startup)
        except Exception as exc:
            raise RuntimeError(_win_error(exc)) from exc
        wait_result = win32event_wait(process_handle, int(timeout * 1000))
        if not wait_result:
            win32process.TerminateProcess(process_handle, 1)
            raise RuntimeError("capture_timeout")
        exit_code = win32process.GetExitCodeProcess(process_handle)
        if exit_code != 0:
            raise RuntimeError(_helper_error(exit_code))
        output_created = True
        try:
            content = output.read_bytes()
        except OSError as exc:
            raise RuntimeError("screenshot_output_unavailable") from exc
        _validate_image(content)
        return content
    finally:
        if output_created and output is not None:
            output.unlink(missing_ok=True)
        for handle in (thread_handle, process_handle, primary_token, system_token):
            if handle is not None:
                try:
                    handle.Close()
                except Exception:
                    pass


def win32event_wait(handle, timeout_ms: int) -> bool:
    import win32event
    return win32event.WaitForSingleObject(handle, timeout_ms) == win32event.WAIT_OBJECT_0
