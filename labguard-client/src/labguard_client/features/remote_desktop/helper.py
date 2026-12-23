"""Small user-session worker used by the elevated Windows service."""
import sys
import os
import tempfile
import io
import json
import base64
import struct
import time
import threading
from pathlib import Path
from uuid import UUID

MAX_STREAM_FRAME_BYTES = 2040 * 1024
STREAM_FPS = 24
STREAM_FALLBACK_QUALITY_REDUCTION = 10


def _stream_frames(width: int, height: int, quality: int,
                   interactive: bool = False,
                   follow_input_desktop: bool = False,
                   max_frame_bytes: int = MAX_STREAM_FRAME_BYTES) -> int:
    if ((width, height) not in {(1280, 720), (1920, 1080)}
            or not 20 <= quality <= 80
            or type(max_frame_bytes) is not int
            or not 512 * 1024 <= max_frame_bytes <= MAX_STREAM_FRAME_BYTES):
        return 2
    previous_stderr = sys.stderr
    if not interactive:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    stop_event = threading.Event()
    pressed_keys: set[str] = set()
    pressed_buttons: set[str] = set()
    clipboard_enabled = threading.Event()
    input_thread = None
    desktop_monitor_thread = None
    stream_quality = quality
    capture_retry_delay = 0.1
    last_capture_retry_log = 0.0
    try:
        try:
            from PIL import Image, ImageGrab
        except ImportError:
            return 10

        if interactive:
            from labguard_client.features.remote_desktop.desktop import (
                InputDesktopSwitcher,
            )

            input_thread = threading.Thread(
                target=_read_remote_input,
                args=(stop_event, pressed_keys, pressed_buttons, clipboard_enabled,
                      follow_input_desktop),
                name="LabGuardRemoteDesktopInput",
                daemon=True,
            )
            input_thread.start()
            desktop_monitor_thread = threading.Thread(
                target=_monitor_desktop_state,
                args=(stop_event, clipboard_enabled, follow_input_desktop),
                name="LabGuardRemoteDesktopState",
                daemon=True,
            )
            desktop_monitor_thread.start()
            capture_desktop = (
                InputDesktopSwitcher() if follow_input_desktop else None
            )
        else:
            capture_desktop = None

        interval = 1 / STREAM_FPS
        next_frame_at = time.perf_counter()
        while not stop_event.is_set():
            try:
                if capture_desktop is not None:
                    capture_desktop.follow_input_desktop()
                image = ImageGrab.grab(all_screens=True)
                image.thumbnail((width, height), Image.Resampling.LANCZOS)
                while True:
                    output = io.BytesIO()
                    image.convert("RGB").save(
                        output, "JPEG", quality=stream_quality,
                    )
                    content = output.getvalue()
                    if len(content) <= max_frame_bytes:
                        break
                    if stream_quality <= 10:
                        return 14
                    stream_quality = max(
                        10,
                        stream_quality - STREAM_FALLBACK_QUALITY_REDUCTION,
                    )
            except Exception as exc:
                if not interactive:
                    raise
                now = time.monotonic()
                if now - last_capture_retry_log >= 5:
                    print(
                        f"screen_capture_retry:{type(exc).__name__}",
                        file=sys.stderr,
                        flush=True,
                    )
                    last_capture_retry_log = now
                stop_event.wait(capture_retry_delay)
                capture_retry_delay = min(capture_retry_delay * 2, 2.0)
                next_frame_at = time.perf_counter()
                continue
            capture_retry_delay = 0.1
            if len(content) > MAX_STREAM_FRAME_BYTES:
                return 14
            sys.stdout.buffer.write(struct.pack(">I", len(content)))
            sys.stdout.buffer.write(content)
            sys.stdout.buffer.flush()
            next_frame_at += interval
            delay = next_frame_at - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                next_frame_at = time.perf_counter()
    except OSError as exc:
        if (
            isinstance(exc, BrokenPipeError)
            or getattr(exc, "winerror", None) in {109, 232, 233}
        ):
            return 0
        if interactive:
            print(
                f"screen_capture_error:{type(exc).__name__}"
                f":winerror={getattr(exc, 'winerror', None)}"
                f":errno={getattr(exc, 'errno', None)}",
                file=sys.stderr,
                flush=True,
            )
        return 11
    except Exception as exc:
        if interactive:
            print(
                f"screen_capture_error:{type(exc).__name__}",
                file=sys.stderr,
                flush=True,
            )
        return 11
    finally:
        stop_event.set()
        if desktop_monitor_thread is not None:
            desktop_monitor_thread.join(timeout=1)
        if interactive and input_thread is not None:
            input_thread.join(timeout=1)
            try:
                from labguard_client.features.remote_desktop.input import release_remote_input
                release_remote_input(pressed_keys, pressed_buttons)
            except Exception as exc:
                print(
                    f"input_release_error:{type(exc).__name__}",
                    file=sys.stderr,
                    flush=True,
                )
        if not interactive:
            sys.stderr.close()
            sys.stderr = previous_stderr


def _read_remote_input(stop_event: threading.Event,
                       pressed_keys: set[str],
                       pressed_buttons: set[str],
                       clipboard_enabled: threading.Event,
                       follow_input_desktop: bool = False) -> None:
    from labguard_client.features.remote_desktop.input import (
        apply_remote_input,
        validate_remote_input,
    )
    switcher = None
    if follow_input_desktop:
        from labguard_client.features.remote_desktop.desktop import (
            InputDesktopSwitcher,
        )

        switcher = InputDesktopSwitcher()

    while not stop_event.is_set():
        line = sys.stdin.buffer.readline(48 * 1024 + 1)
        if not line:
            stop_event.set()
            break
        if len(line) > 48 * 1024 or not line.endswith(b"\n"):
            print("input_message_too_large", file=sys.stderr, flush=True)
            stop_event.set()
            break
        try:
            payload = json.loads(line)
            if payload == {"kind": "stop"}:
                stop_event.set()
                break
            event = validate_remote_input(payload)
        except (ValueError, TypeError) as exc:
            print(
                f"input_event_rejected:{type(exc).__name__}",
                file=sys.stderr,
                flush=True,
            )
            continue
        if event["kind"] == "clipboard.enabled":
            if event["enabled"]:
                clipboard_enabled.set()
            else:
                clipboard_enabled.clear()
        try:
            if switcher is not None:
                switcher.follow_input_desktop()
            if event["kind"] == "clipboard.write" and not clipboard_enabled.is_set():
                raise ValueError("clipboard_sharing_disabled")
            apply_remote_input(event)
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
        except Exception as exc:
            print(
                f"input_apply_failed:{type(exc).__name__}:{str(exc)[:96]}",
                file=sys.stderr,
                flush=True,
            )


def _monitor_desktop_state(stop_event: threading.Event,
                           clipboard_enabled: threading.Event,
                           follow_input_desktop: bool = False) -> None:
    from labguard_client.features.remote_desktop.input import (
        MAX_CLIPBOARD_BYTES,
        get_windows_cursor_state,
    )

    previous_cursor = None
    previous_clipboard_sequence = None
    next_clipboard_check = 0.0
    last_cursor_error = None
    last_cursor_error_at = 0.0
    last_clipboard_error = None
    last_clipboard_error_at = 0.0
    was_clipboard_enabled = False
    from labguard_client.features.remote_desktop.desktop import (
        InputDesktopSwitcher,
    )

    switcher = InputDesktopSwitcher()
    while not stop_event.wait(0.1):
        # Observe only: following the secure desktop makes clipboard and
        # cursor reads fail there, and a thread that created a clipboard
        # window may be unable to switch back. Capture and input threads
        # are the ones that follow.
        switcher.observe_input_desktop()
        if switcher.current_name.lower() != "default":
            continue
        try:
            cursor_state = get_windows_cursor_state()
            if cursor_state != previous_cursor:
                print(
                    "LG_CURSOR:" + json.dumps(cursor_state, separators=(",", ":")),
                    file=sys.stderr,
                    flush=True,
                )
                previous_cursor = cursor_state
        except Exception as exc:
            error = type(exc).__name__
            now = time.monotonic()
            if error != last_cursor_error or now - last_cursor_error_at >= 5:
                print(f"cursor_read_failed:{error}", file=sys.stderr, flush=True)
                last_cursor_error = error
                last_cursor_error_at = now

        now = time.monotonic()
        is_clipboard_enabled = clipboard_enabled.is_set()
        if is_clipboard_enabled and not was_clipboard_enabled:
            previous_clipboard_sequence = None
        was_clipboard_enabled = is_clipboard_enabled
        if not is_clipboard_enabled or now < next_clipboard_check:
            continue
        next_clipboard_check = now + 0.5
        try:
            import ctypes
            import win32clipboard
            import win32con

            sequence = ctypes.windll.user32.GetClipboardSequenceNumber()
            if sequence == previous_clipboard_sequence:
                continue
            win32clipboard.OpenClipboard()
            try:
                if not win32clipboard.IsClipboardFormatAvailable(
                    win32con.CF_UNICODETEXT,
                ):
                    previous_clipboard_sequence = sequence
                    continue
                text = win32clipboard.GetClipboardData(
                    win32con.CF_UNICODETEXT,
                )
            finally:
                win32clipboard.CloseClipboard()
            previous_clipboard_sequence = sequence
            if not isinstance(text, str):
                continue
            encoded = text.encode("utf-8")
            if len(encoded) > MAX_CLIPBOARD_BYTES:
                print("clipboard_text_too_large", file=sys.stderr, flush=True)
                continue
            payload = base64.b64encode(encoded).decode("ascii")
            print(f"LG_CLIPBOARD:{payload}", file=sys.stderr, flush=True)
        except Exception as exc:
            error = type(exc).__name__
            now = time.monotonic()
            if error != last_clipboard_error or now - last_clipboard_error_at >= 5:
                print(f"clipboard_read_failed:{error}", file=sys.stderr, flush=True)
                last_clipboard_error = error
                last_clipboard_error_at = now


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "--elevated-input-broker":
        try:
            port = int(sys.argv[2])
        except ValueError:
            return 2
        from labguard_client.features.remote_desktop.elevated_input import (
            run_elevated_input_broker,
        )

        return run_elevated_input_broker(port, sys.argv[3])
    if len(sys.argv) == 4 and sys.argv[1] == "--elevated-input-worker":
        try:
            port = int(sys.argv[2])
        except ValueError:
            return 2
        from labguard_client.features.remote_desktop.elevated_input import (
            run_elevated_input_worker,
        )

        return run_elevated_input_worker(port, sys.argv[3])
    if len(sys.argv) >= 5 and sys.argv[1] == "--stream":
        try:
            width, height, quality = map(int, sys.argv[2:5])
            max_frame_bytes = MAX_STREAM_FRAME_BYTES
            interactive = False
            follow_input_desktop = False
            options = iter(sys.argv[5:])
            for option in options:
                if option == "--interactive":
                    if interactive:
                        return 2
                    interactive = True
                elif option == "--follow-input-desktop":
                    if follow_input_desktop:
                        return 2
                    follow_input_desktop = True
                elif option == "--max-frame-bytes":
                    max_frame_bytes = int(next(options))
                else:
                    return 2
        except (ValueError, StopIteration):
            return 2
        if follow_input_desktop and not interactive:
            return 2
        return _stream_frames(
            width,
            height,
            quality,
            interactive=interactive,
            follow_input_desktop=follow_input_desktop,
            max_frame_bytes=max_frame_bytes,
        )
    if len(sys.argv) != 2:
        return 2
    try:
        capture_id = UUID(sys.argv[1])
    except ValueError:
        return 2
    try:
        from PIL import Image, ImageGrab
    except ImportError:
        return 10
    try:
        image = ImageGrab.grab(all_screens=True)
        image.thumbnail((1920, 1080), Image.Resampling.LANCZOS)
    except Exception:
        return 11
    output = Path(tempfile.gettempdir()) / f"LabGuard-{capture_id}.jpg"
    try:
        descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return 12
    except OSError:
        return 13
    try:
        with os.fdopen(descriptor, "wb") as stream:
            image.convert("RGB").save(stream, "JPEG", quality=65, optimize=True)
        return 0
    except Exception:
        output.unlink(missing_ok=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
