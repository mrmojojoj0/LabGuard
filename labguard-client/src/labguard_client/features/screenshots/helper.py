"""Small user-session worker used by the elevated Windows service."""
import sys
import os
import tempfile
import io
import struct
import time
from pathlib import Path
from uuid import UUID

MAX_STREAM_FRAME_BYTES = 2040 * 1024
STREAM_FPS = 24
STREAM_FALLBACK_QUALITY_REDUCTION = 10


def _stream_frames(width: int, height: int, quality: int) -> int:
    if (width, height) not in {(1280, 720), (1920, 1080)} or not 20 <= quality <= 80:
        return 2
    previous_stderr = sys.stderr
    sys.stderr = open(os.devnull, "w", encoding="utf-8")
    try:
        try:
            from PIL import Image, ImageGrab
        except ImportError:
            return 10

        interval = 1 / STREAM_FPS
        next_frame_at = time.perf_counter()
        while True:
            image = ImageGrab.grab(all_screens=True)
            image.thumbnail((width, height), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.convert("RGB").save(output, "JPEG", quality=quality)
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
    except Exception:
        return 11
    finally:
        sys.stderr.close()
        sys.stderr = previous_stderr


def main() -> int:
    if len(sys.argv) == 5 and sys.argv[1] == "--stream":
        try:
            width, height, quality = map(int, sys.argv[2:])
        except ValueError:
            return 2
        return _stream_frames(width, height, quality)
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
