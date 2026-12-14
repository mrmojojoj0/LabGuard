"""Small user-session worker used by the elevated Windows service."""
import sys
import os
import tempfile
import io
import json
import struct
import time
import threading
from pathlib import Path
from uuid import UUID

MAX_STREAM_FRAME_BYTES = 2040 * 1024
STREAM_FPS = 24
STREAM_FALLBACK_QUALITY_REDUCTION = 10


def _stream_frames(width: int, height: int, quality: int,
                   interactive: bool = False) -> int:
    if (width, height) not in {(1280, 720), (1920, 1080)} or not 20 <= quality <= 80:
        return 2
    previous_stderr = sys.stderr
    if not interactive:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    stop_event = threading.Event()
    pressed_keys: set[str] = set()
    pressed_buttons: set[str] = set()
    input_thread = None
    try:
        try:
            from PIL import Image, ImageGrab
        except ImportError:
            return 10

        if interactive:
            input_thread = threading.Thread(
                target=_read_remote_input,
                args=(stop_event, pressed_keys, pressed_buttons),
                name="LabGuardRemoteDesktopInput",
                daemon=True,
            )
            input_thread.start()

        interval = 1 / STREAM_FPS
        next_frame_at = time.perf_counter()
        while not stop_event.is_set():
            image = ImageGrab.grab(all_screens=True)
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.convert("RGB").save(output, "JPEG", quality=quality)
            content = output.getvalue()
            if len(content) > MAX_STREAM_FRAME_BYTES:
                output = io.BytesIO()
                image.convert("RGB").save(
                    output,
                    "JPEG",
                    quality=max(10, quality - STREAM_FALLBACK_QUALITY_REDUCTION),
                )
                content = output.getvalue()
            if len(content) > MAX_STREAM_FRAME_BYTES:
                image.thumbnail((960, 540), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                image.convert("RGB").save(
                    output,
                    "JPEG",
                    quality=max(10, quality - STREAM_FALLBACK_QUALITY_REDUCTION),
                )
                content = output.getvalue()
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
    except BrokenPipeError:
        return 0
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
                       pressed_buttons: set[str]) -> None:
    from labguard_client.features.remote_desktop.input import (
        apply_remote_input,
        validate_remote_input,
    )

    while not stop_event.is_set():
        line = sys.stdin.buffer.readline(4097)
        if not line:
            stop_event.set()
            break
        if len(line) > 4096 or not line.endswith(b"\n"):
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
        try:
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
                f"input_apply_failed:{type(exc).__name__}",
                file=sys.stderr,
                flush=True,
            )
            stop_event.set()
            break


def main() -> int:
    if (len(sys.argv) in {5, 6} and sys.argv[1] == "--stream"
            and (len(sys.argv) == 5 or sys.argv[5] == "--interactive")):
        try:
            width, height, quality = map(int, sys.argv[2:5])
        except ValueError:
            return 2
        return _stream_frames(
            width,
            height,
            quality,
            interactive=len(sys.argv) == 6,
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
