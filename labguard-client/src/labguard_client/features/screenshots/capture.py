from __future__ import annotations

import ctypes
import base64
import binascii
import errno
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from uuid import UUID

from labguard_client.core.python_runtime import get_python_executable
from labguard_client.features.remote_desktop.input import (
    CURSOR_STYLES,
    MAX_CLIPBOARD_BYTES,
    MAX_CURSOR_IMAGE_BASE64_LENGTH,
    MAX_CURSOR_IMAGE_BYTES,
    apply_remote_input,
    validate_remote_input,
)

MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_STREAM_IMAGE_BYTES = 2040 * 1024
SCREEN_STREAM_TARGET_FPS = 24
SCREEN_STREAM_PACKET_HEADER = b"LGSC"
HELPER_STOP_TIMEOUT_MS = 1000
HELPER_STOP_TIMEOUT_SECONDS = 1
logger = logging.getLogger("labguard_client.remote_desktop")


def _is_closed_pipe_error(exc: Exception) -> bool:
    return (
        isinstance(exc, BrokenPipeError)
        or getattr(exc, "winerror", None) in {109, 232, 233}
        or getattr(exc, "errno", None) == errno.EPIPE
    )


def encode_screen_stream_packet(
    stream_id: UUID,
    frame_number: int,
    content: bytes,
) -> bytes:
    if (
        not isinstance(stream_id, UUID)
        or type(frame_number) is not int
        or not 1 <= frame_number <= 0xFFFFFFFF
        or not isinstance(content, bytes)
        or len(content) > MAX_STREAM_IMAGE_BYTES
        or not content.startswith(b"\xff\xd8\xff")
        or not content.endswith(b"\xff\xd9")
    ):
        raise ValueError("screen_stream_frame_invalid")
    return (
        SCREEN_STREAM_PACKET_HEADER
        + stream_id.bytes
        + frame_number.to_bytes(4, "big")
        + content
    )


def _python_executable() -> str:
    return str(get_python_executable())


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
    def __init__(self, process, reader, *, win32_handles: bool = False,
                 input_writer=None, error_reader=None,
                 elevated_input_writer=None, elevated_process=None):
        self.process = process
        self.reader = reader
        self.win32_handles = win32_handles
        self.input_writer = input_writer
        self.elevated_input_writer = elevated_input_writer
        self.elevated_process = elevated_process
        self.error_reader = error_reader
        self.stopped = False
        self.input_lock = threading.Lock()
        self.state_lock = threading.Lock()
        self._cursor_state: dict[str, int | str] = {"cursor": "default"}
        self._clipboard_enabled = False
        self._clipboard_payload: str | None = None
        self.error_thread = None
        if error_reader is not None:
            self.error_thread = threading.Thread(
                target=self._drain_errors,
                name="LabGuardRemoteDesktopErrors",
                daemon=True,
            )
            self.error_thread.start()

    def _drain_errors(self) -> None:
        try:
            if self.win32_handles:
                import win32file
                buffer = bytearray()
                dropping_line = False
                while True:
                    _result, chunk = win32file.ReadFile(self.error_reader, 4096)
                    if not chunk:
                        break
                    if dropping_line:
                        if b"\n" not in chunk:
                            continue
                        chunk = chunk.split(b"\n", 1)[1]
                        dropping_line = False
                    buffer.extend(chunk)
                    while b"\n" in buffer:
                        line, _, remainder = buffer.partition(b"\n")
                        buffer = bytearray(remainder)
                        if line:
                            self._handle_helper_line(line)
                    if len(buffer) > 48 * 1024:
                        buffer.clear()
                        dropping_line = True
                        logger.warning("Remote desktop helper emitted an oversized status line")
                if buffer:
                    self._handle_helper_line(buffer)
                return
            for line in self.error_reader:
                self._handle_helper_line(line.rstrip(b"\r\n"))
        except Exception as exc:
            if not self.stopped:
                logger.warning(
                    "Could not read remote desktop helper diagnostics (%s)",
                    type(exc).__name__,
                )

    def _handle_helper_line(self, line: bytes) -> None:
        if line.startswith(b"LG_DESKTOP:"):
            try:
                state = json.loads(
                    line[len(b"LG_DESKTOP:"):].decode("ascii"),
                )
            except (UnicodeDecodeError, json.JSONDecodeError):
                logger.warning("Remote desktop helper emitted invalid desktop state")
                return
            name = state.get("name") if isinstance(state, dict) else None
            if isinstance(name, str) and name:
                logger.info("Remote Desktop input desktop changed to %s", name)
            else:
                logger.warning("Remote desktop helper emitted invalid desktop state")
            return
        if line.startswith(b"LG_DESKTOP_ERROR:"):
            operation = line[len(b"LG_DESKTOP_ERROR:"):].decode("ascii", "replace")
            logger.warning("Remote Desktop could not follow the input desktop (%s)", operation)
            return
        if line.startswith(b"LG_CURSOR:"):
            raw_state = line[len(b"LG_CURSOR:"):].decode("ascii", "ignore")
            try:
                cursor_state = json.loads(raw_state)
            except json.JSONDecodeError:
                cursor_state = {"cursor": raw_state}
            if not isinstance(cursor_state, dict):
                logger.warning("Remote desktop helper emitted an invalid cursor state")
                return
            cursor_type = cursor_state.get("cursor")
            if not isinstance(cursor_type, str) or cursor_type not in CURSOR_STYLES:
                logger.warning("Remote desktop helper emitted an unknown cursor style")
                return
            if set(cursor_state) == {"cursor"}:
                normalized_state = {"cursor": cursor_type}
            elif set(cursor_state) == {
                "cursor", "image_base64", "hotspot_x", "hotspot_y",
            }:
                encoded_image = cursor_state["image_base64"]
                hotspot_x = cursor_state["hotspot_x"]
                hotspot_y = cursor_state["hotspot_y"]
                if (
                    not isinstance(encoded_image, str)
                    or len(encoded_image) > MAX_CURSOR_IMAGE_BASE64_LENGTH
                    or type(hotspot_x) is not int
                    or type(hotspot_y) is not int
                    or not 0 <= hotspot_x < 256
                    or not 0 <= hotspot_y < 256
                ):
                    logger.warning("Remote desktop helper emitted invalid cursor image metadata")
                    return
                try:
                    image_bytes = base64.b64decode(encoded_image, validate=True)
                except (binascii.Error, ValueError):
                    logger.warning("Remote desktop helper emitted an invalid cursor image")
                    return
                if (
                    len(image_bytes) > MAX_CURSOR_IMAGE_BYTES
                    or not image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
                ):
                    logger.warning("Remote desktop helper emitted an invalid cursor image")
                    return
                normalized_state = {
                    "cursor": cursor_type,
                    "image_base64": encoded_image,
                    "hotspot_x": hotspot_x,
                    "hotspot_y": hotspot_y,
                }
            else:
                logger.warning("Remote desktop helper emitted an invalid cursor state")
                return
            with self.state_lock:
                self._cursor_state = normalized_state
            return
        if line.startswith(b"LG_CLIPBOARD:"):
            encoded = line[len(b"LG_CLIPBOARD:"):]
            try:
                decoded = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                logger.warning("Remote desktop helper emitted an invalid clipboard update")
                return
            if len(decoded) > MAX_CLIPBOARD_BYTES:
                logger.warning("Remote desktop helper emitted an oversized clipboard update")
                return
            with self.state_lock:
                if self._clipboard_enabled:
                    self._clipboard_payload = encoded.decode("ascii")
            return
        if line:
            logger.warning(
                "Remote desktop helper: %s",
                line.decode("utf-8", "replace")[:500],
            )

    @property
    def cursor_type(self) -> str:
        with self.state_lock:
            return str(self._cursor_state["cursor"])

    @property
    def cursor_state(self) -> dict[str, int | str]:
        with self.state_lock:
            return dict(self._cursor_state)

    @property
    def clipboard_enabled(self) -> bool:
        with self.state_lock:
            return self._clipboard_enabled

    def take_clipboard_payload(self) -> str | None:
        with self.state_lock:
            payload = self._clipboard_payload
            self._clipboard_payload = None
            return payload if self._clipboard_enabled else None

    def restore_clipboard_payload(self, payload: str) -> None:
        with self.state_lock:
            if self._clipboard_enabled and self._clipboard_payload is None:
                self._clipboard_payload = payload

    def send_input_event(self, payload: dict) -> None:
        event = validate_remote_input(payload)
        encoded = (json.dumps(event, separators=(",", ":")) + "\n").encode("utf-8")
        if len(encoded) > 48 * 1024:
            raise ValueError("remote_input_invalid")
        with self.input_lock:
            elevated_kinds = {
                "pointer.move",
                "pointer.button",
                "pointer.wheel",
                "keyboard.key",
                "keyboard.text",
            }
            writer = self.input_writer
            if (event["kind"] in elevated_kinds
                    and self.elevated_input_writer is not None):
                writer = self.elevated_input_writer
            if self.stopped or writer is None:
                raise RuntimeError("remote_desktop_input_unavailable")
            try:
                if self.win32_handles and writer is self.input_writer:
                    import win32file
                    result, written = win32file.WriteFile(writer, encoded)
                    if result != 0 or written != len(encoded):
                        raise RuntimeError("remote_desktop_input_write_failed")
                else:
                    written = writer.write(encoded)
                    if written != len(encoded):
                        raise RuntimeError("remote_desktop_input_write_failed")
                    writer.flush()
                if event["kind"] == "clipboard.enabled":
                    with self.state_lock:
                        self._clipboard_enabled = event["enabled"]
                        if not event["enabled"]:
                            self._clipboard_payload = None
            except Exception as exc:
                logger.warning(
                    "Remote Desktop input write failed "
                    "(type=%s winerror=%s errno=%s)",
                    type(exc).__name__,
                    getattr(exc, "winerror", None),
                    getattr(exc, "errno", None),
                )
                if _is_closed_pipe_error(exc):
                    raise RuntimeError("remote_desktop_input_pipe_closed") from exc
                raise RuntimeError("remote_desktop_input_write_failed") from exc

    def _read_exact(self, size: int) -> bytes:
        content = bytearray()
        while len(content) < size:
            reader = self.reader
            if reader is None:
                raise RuntimeError("screen_stream_helper_stopped")
            try:
                if self.win32_handles:
                    import win32file
                    _result, chunk = win32file.ReadFile(
                        reader, size - len(content),
                    )
                else:
                    chunk = reader.read(size - len(content))
            except Exception as exc:
                if _is_closed_pipe_error(exc):
                    raise RuntimeError("screen_stream_helper_stopped") from exc
                raise
            if not chunk:
                raise RuntimeError("screen_stream_helper_stopped")
            content.extend(chunk)
        return bytes(content)

    def _close_reader(self) -> None:
        reader = self.reader
        if reader is None:
            return
        if self.win32_handles:
            reader.Close()
        else:
            reader.close()
        self.reader = None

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
        with self.input_lock:
            if self.stopped:
                return
            self.stopped = True
            writers = (
                (self.input_writer, self.win32_handles),
                (self.elevated_input_writer, False),
            )
            graceful = any(writer is not None for writer, _native in writers)
            for writer, native in writers:
                if writer is None:
                    continue
                try:
                    command = b'{"kind":"stop"}\n'
                    if native:
                        import win32file
                        win32file.WriteFile(writer, command)
                        writer.Close()
                    else:
                        writer.write(command)
                        writer.flush()
                        writer.close()
                except Exception as exc:
                    if not _is_closed_pipe_error(exc):
                        logger.warning(
                            "Could not request graceful remote desktop shutdown (%s)",
                            type(exc).__name__,
                        )
        if self.win32_handles:
            import win32event
            import win32process
            try:
                try:
                    # The helper may be blocked writing a frame after its reader stops.
                    self._close_reader()
                except Exception as exc:
                    logger.warning(
                        "Could not close remote desktop frame pipe (%s)",
                        type(exc).__name__,
                    )
                if (not graceful and win32event.WaitForSingleObject(
                    self.process, 0,
                ) == win32event.WAIT_TIMEOUT):
                    win32process.TerminateProcess(self.process, 0)
                result = win32event.WaitForSingleObject(
                    self.process,
                    HELPER_STOP_TIMEOUT_MS,
                )
                if result == win32event.WAIT_TIMEOUT:
                    win32process.TerminateProcess(self.process, 0)
                    result = win32event.WaitForSingleObject(
                        self.process,
                        HELPER_STOP_TIMEOUT_MS,
                    )
                    if result == win32event.WAIT_TIMEOUT:
                        raise RuntimeError("screen_stream_helper_stop_timeout")
            finally:
                self.process.Close()
                if self.error_reader is not None:
                    self.error_reader.Close()
            self._stop_elevated_process()
            return
        try:
            # Closing the pipe lets a helper blocked in stdout.write exit cleanly.
            self._close_reader()
        except Exception as exc:
            logger.warning(
                "Could not close remote desktop frame pipe (%s)",
                type(exc).__name__,
            )
        if self.process.poll() is None:
            if not graceful:
                self.process.terminate()
            try:
                self.process.wait(timeout=HELPER_STOP_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=HELPER_STOP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=HELPER_STOP_TIMEOUT_SECONDS)
        if self.error_reader is not None:
            self.error_reader.close()
        if self.error_thread is not None:
            self.error_thread.join(timeout=1)
        self._stop_elevated_process()

    def _stop_elevated_process(self) -> None:
        process = self.elevated_process
        if process is None:
            return
        self.elevated_process = None
        try:
            if process.poll() is None:
                try:
                    process.wait(timeout=HELPER_STOP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=HELPER_STOP_TIMEOUT_SECONDS)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=HELPER_STOP_TIMEOUT_SECONDS)
        except Exception as exc:
            logger.warning(
                "Could not stop the elevated Remote Desktop input helper (%s)",
                type(exc).__name__,
            )
        finally:
            close = getattr(process, "close", None)
            if close is not None:
                close()


def start_screen_stream_capture(width: int, height: int, quality: int,
                                *, interactive: bool = False,
                                max_frame_bytes: int = MAX_STREAM_IMAGE_BYTES,
                                cancel_event=None) -> ScreenStreamCapture:
    if os.name != "nt":
        raise RuntimeError("unsupported_platform")
    if (width, height) not in {(1280, 720), (1920, 1080)}:
        raise ValueError("screen_stream_resolution_invalid")
    if type(quality) is not int or not 20 <= quality <= 80:
        raise ValueError("screen_stream_quality_invalid")
    if type(max_frame_bytes) is not int or not 512 * 1024 <= max_frame_bytes <= MAX_STREAM_IMAGE_BYTES:
        raise ValueError("screen_stream_frame_limit_invalid")
    try:
        import win32api
        import win32con
        import win32pipe
        import win32process
        import win32profile
        import win32security
        import win32ts
        import pywintypes
    except ImportError as exc:
        raise RuntimeError("windows_capture_dependencies_missing") from exc

    from labguard_client.features.software.management import (
        running_as_local_system,
    )

    system_desktop_mode = interactive and running_as_local_system()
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
    if interactive:
        command.append("--interactive")
    if system_desktop_mode:
        command.append("--follow-input-desktop")
    command.extend(["--max-frame-bytes", str(max_frame_bytes)])
    if _current_process_session_id() != 0:
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE if interactive else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE if interactive else subprocess.DEVNULL,
                bufsize=0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise RuntimeError(_win_error(exc)) from exc
        if process.stdout is None:
            process.terminate()
            raise RuntimeError("screen_stream_output_unavailable")
        capture = ScreenStreamCapture(
            process,
            process.stdout,
            input_writer=process.stdin if interactive else None,
            error_reader=process.stderr if interactive else None,
        )
        if interactive and not system_desktop_mode:
            return _attach_elevated_input_bridge(capture, cancel_event)
        return capture

    get_console_session = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId
    get_console_session.restype = ctypes.c_ulong
    session_id = get_console_session()
    if session_id in (0, 0xFFFFFFFF):
        raise RuntimeError("no_active_session")

    user_token = system_token = primary_token = environment = None
    process_handle = thread_handle = read_pipe = write_pipe = None
    input_read_pipe = input_write_pipe = error_read_pipe = error_write_pipe = None
    try:
        if system_desktop_mode:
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
        else:
            user_token = win32ts.WTSQueryUserToken(session_id)
            primary_token = win32security.DuplicateTokenEx(
                user_token,
                win32security.SecurityImpersonation,
                win32con.MAXIMUM_ALLOWED,
                win32security.TokenPrimary,
                None,
            )
        environment = win32profile.CreateEnvironmentBlock(primary_token, False)
        attributes = pywintypes.SECURITY_ATTRIBUTES()
        attributes.bInheritHandle = True
        read_pipe, write_pipe = win32pipe.CreatePipe(attributes, 0)
        win32api.SetHandleInformation(
            read_pipe, win32con.HANDLE_FLAG_INHERIT, 0,
        )
        if interactive:
            input_read_pipe, input_write_pipe = win32pipe.CreatePipe(attributes, 0)
            error_read_pipe, error_write_pipe = win32pipe.CreatePipe(attributes, 0)
            win32api.SetHandleInformation(
                input_write_pipe, win32con.HANDLE_FLAG_INHERIT, 0,
            )
            win32api.SetHandleInformation(
                error_read_pipe, win32con.HANDLE_FLAG_INHERIT, 0,
            )
        startup = win32process.STARTUPINFO()
        startup.dwFlags |= (
            win32con.STARTF_USESHOWWINDOW | win32con.STARTF_USESTDHANDLES
        )
        startup.wShowWindow = win32con.SW_HIDE
        startup.lpDesktop = r"winsta0\default"
        startup.hStdInput = input_read_pipe if interactive else write_pipe
        startup.hStdOutput = write_pipe
        startup.hStdError = error_write_pipe if interactive else write_pipe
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
        if input_read_pipe is not None:
            input_read_pipe.Close()
            input_read_pipe = None
        if error_write_pipe is not None:
            error_write_pipe.Close()
            error_write_pipe = None
        parent_input_writer = input_write_pipe
        input_write_pipe = None
        parent_error_reader = error_read_pipe
        error_read_pipe = None
        capture = ScreenStreamCapture(
            process_handle,
            read_pipe,
            win32_handles=True,
            input_writer=parent_input_writer,
            error_reader=parent_error_reader,
        )
    except Exception as exc:
        raise RuntimeError(_win_error(exc)) from exc
    finally:
        for handle in (
            write_pipe, input_read_pipe, input_write_pipe, error_read_pipe,
            error_write_pipe, thread_handle, primary_token, user_token,
            system_token,
        ):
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
        if process_handle is None and read_pipe is not None:
            read_pipe.Close()
    if interactive and not system_desktop_mode:
        return _attach_elevated_input_bridge(capture, cancel_event)
    return capture


def _attach_elevated_input_bridge(capture, cancel_event):
    from labguard_client.features.remote_desktop.elevated_input import (
        start_elevated_input_bridge,
    )

    try:
        writer, process = start_elevated_input_bridge(cancel_event)
    except Exception:
        capture.stop()
        raise
    capture.elevated_input_writer = writer
    capture.elevated_process = process
    return capture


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
