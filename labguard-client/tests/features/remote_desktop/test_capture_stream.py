from io import BytesIO
import sys
from types import ModuleType, SimpleNamespace

import pytest

from labguard_client.features.remote_desktop.capture import (
    MAX_STREAM_IMAGE_BYTES,
    ScreenStreamCapture,
    encode_screen_stream_packet,
)


def _encoded_frame(content: bytes) -> BytesIO:
    return BytesIO(len(content).to_bytes(4, "big") + content)


def test_screen_stream_capture_reads_a_framed_jpeg():
    image = b"\xff\xd8\xffjpeg\xff\xd9"
    capture = ScreenStreamCapture(None, _encoded_frame(image))

    assert capture.read_frame() == image


def test_screen_stream_capture_preserves_custom_cursor_image_and_hotspot():
    import base64
    import json

    encoded_image = base64.b64encode(b"\x89PNG\r\n\x1a\nimage").decode("ascii")
    cursor_state = {
        "cursor": "default",
        "image_base64": encoded_image,
        "hotspot_x": 4,
        "hotspot_y": 7,
    }
    capture = ScreenStreamCapture(None, None)

    capture._handle_helper_line(
        b"LG_CURSOR:" + json.dumps(cursor_state).encode("ascii"),
    )

    assert capture.cursor_state == cursor_state
    assert capture.cursor_type == "default"


def test_screen_stream_capture_closes_frame_pipe_before_waiting_for_helper():
    events = []

    class Reader:
        def close(self):
            events.append("reader_closed")

    class Writer:
        def write(self, content):
            events.append(content)
            return len(content)

        def flush(self):
            pass

        def close(self):
            events.append("writer_closed")

    class Process:
        def poll(self):
            return None

        def wait(self, timeout):
            assert timeout == 1
            assert events == [b'{"kind":"stop"}\n', "writer_closed", "reader_closed"]
            events.append("wait")
            return 0

        def terminate(self):
            raise AssertionError("a clean helper should not be terminated")

    process = Process()
    capture = ScreenStreamCapture(
        process,
        Reader(),
        input_writer=Writer(),
    )

    capture.stop()

    assert events == [b'{"kind":"stop"}\n', "writer_closed", "reader_closed", "wait"]


def test_screen_stream_packet_encodes_frame_identity_and_jpeg():
    from uuid import uuid4

    stream_id = uuid4()
    image = b"\xff\xd8\xffjpeg\xff\xd9"

    packet = encode_screen_stream_packet(stream_id, 7, image)

    assert packet[:4] == b"LGSC"
    assert packet[4:20] == stream_id.bytes
    assert int.from_bytes(packet[20:24], "big") == 7
    assert packet[24:] == image


def test_screen_stream_capture_rejects_oversized_frames():
    content = b"\xff\xd8\xff" + b"x" * MAX_STREAM_IMAGE_BYTES
    capture = ScreenStreamCapture(None, _encoded_frame(content))

    with pytest.raises(RuntimeError, match="screen_stream_frame_size_invalid"):
        capture.read_frame()


def test_remote_desktop_capture_writes_only_validated_input_to_helper():
    import json
    from uuid import uuid4

    class Writer:
        def __init__(self):
            self.content = bytearray()

        def write(self, content):
            self.content.extend(content)
            return len(content)

        def flush(self):
            pass

    writer = Writer()
    capture = ScreenStreamCapture(None, None, elevated_input_writer=writer)
    event = {
        "event_id": str(uuid4()),
        "kind": "pointer.button",
        "button": "left",
        "pressed": True,
    }

    capture.send_input_event(event)

    assert json.loads(writer.content) == event
    with pytest.raises(ValueError, match="remote_input_invalid"):
        capture.send_input_event({**event, "button": "unknown"})


def test_remote_desktop_capture_reports_when_the_helper_input_pipe_is_closed():
    from uuid import uuid4

    class ClosedWriter:
        def write(self, _content):
            raise BrokenPipeError

    capture = ScreenStreamCapture(
        None,
        None,
        elevated_input_writer=ClosedWriter(),
    )
    event = {
        "event_id": str(uuid4()),
        "kind": "pointer.move",
        "x": 0.5,
        "y": 0.5,
    }

    with pytest.raises(RuntimeError, match="remote_desktop_input_pipe_closed"):
        capture.send_input_event(event)


def test_remote_desktop_routes_pointer_and_keyboard_input_only_to_elevated_writer():
    import json
    from uuid import uuid4

    class Writer:
        def __init__(self):
            self.messages = []

        def write(self, content):
            self.messages.append(json.loads(content))
            return len(content)

        def flush(self):
            pass

    standard_writer = Writer()
    elevated_writer = Writer()
    capture = ScreenStreamCapture(
        None,
        None,
        input_writer=standard_writer,
        elevated_input_writer=elevated_writer,
    )
    pointer_event = {
        "event_id": str(uuid4()),
        "kind": "pointer.move",
        "x": 0.5,
        "y": 0.5,
    }
    clipboard_event = {
        "event_id": str(uuid4()),
        "kind": "clipboard.enabled",
        "enabled": True,
    }

    capture.send_input_event(pointer_event)
    capture.send_input_event(clipboard_event)

    assert elevated_writer.messages == [pointer_event]
    assert standard_writer.messages == [clipboard_event]


def test_remote_desktop_does_not_fall_back_to_standard_input_when_elevation_is_missing():
    from uuid import uuid4

    class Writer:
        def write(self, content):
            return len(content)

        def flush(self):
            pass

    capture = ScreenStreamCapture(None, None, input_writer=Writer())

    with pytest.raises(RuntimeError, match="remote_desktop_input_unavailable"):
        capture.send_input_event({
            "event_id": str(uuid4()),
            "kind": "pointer.move",
            "x": 0.5,
            "y": 0.5,
        })


def test_elevation_worker_uses_venv_python_instead_of_pythonservice(monkeypatch, tmp_path):
    from pathlib import Path
    from types import SimpleNamespace

    from labguard_client.core import python_runtime
    from labguard_client.features.remote_desktop import elevated_input

    interpreter = tmp_path / "Scripts" / "python.exe"
    expected_interpreter = Path(interpreter)
    monkeypatch.setattr(python_runtime.os, "name", "nt")
    monkeypatch.setattr(
        python_runtime,
        "sys",
        SimpleNamespace(
            prefix=str(tmp_path),
            base_prefix=str(tmp_path / "base"),
            executable=str(tmp_path / "Scripts" / "pythonservice.exe"),
        ),
    )
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda path: path == expected_interpreter,
    )

    assert elevated_input._python_executable() == str(expected_interpreter)


def test_remote_desktop_capture_receives_cursor_and_opted_in_clipboard_updates():
    import base64
    from uuid import uuid4

    class Writer:
        def write(self, content):
            return len(content)

        def flush(self):
            pass

    clipboard_payload = base64.b64encode("remote text".encode()).decode()
    errors = BytesIO(
        f"LG_CURSOR:pointer\nLG_CLIPBOARD:{clipboard_payload}\n".encode(),
    )
    capture = ScreenStreamCapture(
        None,
        None,
        input_writer=Writer(),
    )
    capture.send_input_event({
        "event_id": str(uuid4()),
        "kind": "clipboard.enabled",
        "enabled": True,
    })

    capture._handle_helper_line(errors.readline().rstrip(b"\r\n"))
    capture._handle_helper_line(errors.readline().rstrip(b"\r\n"))

    assert capture.cursor_type == "pointer"
    assert capture.take_clipboard_payload() == clipboard_payload
    assert capture.take_clipboard_payload() is None


def test_desktop_state_monitor_reads_clipboard_only_when_opted_in(monkeypatch):
    import base64
    import ctypes
    import sys
    import threading
    from io import StringIO
    from types import ModuleType, SimpleNamespace
    from labguard_client.features.remote_desktop import input as remote_input
    from labguard_client.features.remote_desktop import helper

    class StopAfterOnePoll:
        def __init__(self):
            self.waits = 0

        def wait(self, _timeout):
            self.waits += 1
            return self.waits > 1

    clipboard = ModuleType("win32clipboard")
    clipboard.CF_UNICODETEXT = 13
    clipboard.OpenClipboard = lambda: None
    clipboard.CloseClipboard = lambda: None
    clipboard.IsClipboardFormatAvailable = lambda _format: True
    clipboard.GetClipboardData = lambda _format: "remote text"
    constants = ModuleType("win32con")
    constants.CF_UNICODETEXT = 13
    monkeypatch.setitem(sys.modules, "win32clipboard", clipboard)
    monkeypatch.setitem(sys.modules, "win32con", constants)
    monkeypatch.setattr(
        remote_input,
        "get_windows_cursor_state",
        lambda: {"cursor": "text"},
    )
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(GetClipboardSequenceNumber=lambda: 7)),
        raising=False,
    )
    stderr = StringIO()
    monkeypatch.setattr(sys, "stderr", stderr)
    enabled = threading.Event()
    enabled.set()

    helper._monitor_desktop_state(StopAfterOnePoll(), enabled)

    output = stderr.getvalue()
    assert 'LG_CURSOR:{"cursor":"text"}' in output
    assert f"LG_CLIPBOARD:{base64.b64encode(b'remote text').decode()}" in output


def test_interactive_capture_transfers_parent_pipe_handles_to_capture(monkeypatch):
    import threading

    from labguard_client.features.remote_desktop import capture as capture_module
    from labguard_client.features.remote_desktop import elevated_input

    class Handle:
        def __init__(self):
            self.closed = False

        def Close(self):
            self.closed = True

    class FakePipeModule(ModuleType):
        def __init__(self):
            super().__init__("win32pipe")
            self.handles = []

        def CreatePipe(self, *_args):
            pair = (Handle(), Handle())
            self.handles.extend(pair)
            return pair

    pipes = FakePipeModule()
    win32api = ModuleType("win32api")
    win32api.GetCurrentProcess = lambda: Handle()
    win32api.SetHandleInformation = lambda *_args: None
    win32con = ModuleType("win32con")
    for name in (
        "HANDLE_FLAG_INHERIT", "TOKEN_ALL_ACCESS", "MAXIMUM_ALLOWED",
        "TokenPrimary", "TokenSessionId", "STARTF_USESHOWWINDOW",
        "STARTF_USESTDHANDLES", "SW_HIDE", "CREATE_NO_WINDOW",
        "CREATE_UNICODE_ENVIRONMENT",
    ):
        setattr(win32con, name, 1)
    win32process = ModuleType("win32process")
    win32process.STARTUPINFO = lambda: SimpleNamespace(
        dwFlags=0, wShowWindow=0, lpDesktop=None,
        hStdInput=None, hStdOutput=None, hStdError=None,
    )
    process_handle = Handle()
    thread_handle = Handle()
    win32process.CreateProcessAsUser = lambda *_args: (
        process_handle, thread_handle, 123, 123,
    )
    win32profile = ModuleType("win32profile")
    win32profile.CreateEnvironmentBlock = lambda *_args: {}
    win32security = ModuleType("win32security")
    win32security.TOKEN_ALL_ACCESS = 1
    win32security.SecurityImpersonation = 1
    win32security.TokenPrimary = 1
    win32security.TokenSessionId = 1
    user_token = Handle()
    primary_token = Handle()
    win32security.DuplicateTokenEx = lambda *_args: primary_token
    win32security.SetTokenInformation = lambda *_args: None
    win32ts = ModuleType("win32ts")
    requested_sessions = []

    def query_user_token(session_id):
        requested_sessions.append(session_id)
        return user_token

    win32ts.WTSQueryUserToken = query_user_token
    environment = {"USERPROFILE": "C:\\Users\\test"}
    pywintypes = ModuleType("pywintypes")
    pywintypes.SECURITY_ATTRIBUTES = lambda: SimpleNamespace(bInheritHandle=False)
    win32file = ModuleType("win32file")
    win32file.ReadFile = lambda *_args: (0, b"")
    for module in (
        win32api, win32con, win32process, win32profile, win32security,
        win32ts, pywintypes, win32file, pipes,
    ):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    win32profile.CreateEnvironmentBlock = lambda *_args: environment
    destroyed_environments = []
    win32profile.DestroyEnvironmentBlock = lambda value: destroyed_environments.append(value)

    def active_console_session_id():
        return 2

    active_console_session_id.restype = None
    monkeypatch.setattr(capture_module.os, "name", "nt")
    monkeypatch.setattr(capture_module, "_python_executable", lambda: "python.exe")
    monkeypatch.setattr(capture_module, "_current_process_session_id", lambda: 0)
    bridge_writer = object()
    bridge_process = object()
    bridge_cancel_event = threading.Event()
    monkeypatch.setattr(
        elevated_input,
        "start_elevated_input_bridge",
        lambda cancel_event: (
            (bridge_writer, bridge_process)
            if cancel_event is bridge_cancel_event
            else pytest.fail("capture must pass its cancellation event to the broker")
        ),
    )
    monkeypatch.setattr(
        capture_module.ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(
            WTSGetActiveConsoleSessionId=active_console_session_id,
        )),
        raising=False,
    )

    result = capture_module.start_screen_stream_capture(
        1280,
        720,
        40,
        interactive=True,
        cancel_event=bridge_cancel_event,
    )
    output_read, output_write, input_read, input_write, error_read, error_write = pipes.handles

    assert result.input_writer is input_write
    assert result.error_reader is error_read
    assert result.elevated_input_writer is bridge_writer
    assert result.elevated_process is bridge_process
    assert requested_sessions == [2]
    assert destroyed_environments == [environment]
    assert not input_write.closed
    assert not error_read.closed
    assert not output_read.closed
    assert output_write.closed
    assert input_read.closed
    assert error_write.closed


def test_remote_desktop_h264_sender_uses_higher_initial_bitrate():
    from aiortc.codecs.h264 import H264Encoder

    from labguard_client.features.remote_desktop.webrtc import (
        REMOTE_DESKTOP_H264_BITRATE,
        configure_h264_sender_bitrate,
    )

    class Sender:
        pass

    sender = Sender()
    configure_h264_sender_bitrate(sender)
    encoder = getattr(sender, "_RTCRtpSender__encoder")

    assert isinstance(encoder, H264Encoder)
    assert encoder.target_bitrate == REMOTE_DESKTOP_H264_BITRATE == 3_000_000
