"""Launch an EXE and save visible window titles and HWNDs when N is entered."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from typing import Any


DEFAULT_OUTPUT = Path(__file__).with_name("gui_hwnd.txt")


def _get_executable(argument_path: Path | None) -> Path:
    raw_path = str(argument_path) if argument_path else input("Enter the EXE file path: ")
    path = Path(raw_path.strip().strip('"').strip()).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.casefold() != ".exe":
        raise ValueError("Choose an existing .exe file.")
    return path


def _window_handle(window: Any) -> int | None:
    try:
        return int(window.handle)
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", nargs="?", type=Path, help="path to an .exe file")
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"path to the output text file (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--window-title",
        help="select visible windows by title substring",
    )
    args = parser.parse_args()

    if sys.platform != "win32":
        parser.error("gui_hwnd.py is for Windows.")

    try:
        executable = _get_executable(args.executable)
        from pywinauto import Desktop

        desktop = Desktop(backend="win32")
        baseline_handles = {
            handle
            for window in desktop.windows(visible_only=True)
            if (handle := _window_handle(window)) is not None
        }
    except ImportError:
        print("Install the GUI inspection dependency with: py -m pip install pywinauto",
              file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"Could not prepare the EXE: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Could not inspect existing windows: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 2

    if args.output.resolve() == executable:
        print("The output file must not overwrite the EXE.", file=sys.stderr)
        return 2

    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen([str(executable)], cwd=str(executable.parent))
    except OSError as exc:
        print(f"Could not launch {executable}: {exc}", file=sys.stderr)
        return 1
    try:
        args.output.write_text("", encoding="utf-8")
    except OSError as exc:
        print(f"Could not initialize output file {args.output}: {exc}", file=sys.stderr)
        return 1

    print(f"Launched {executable.name} (process ID {process.pid}).")
    print(f"Window title and HWND captures will be saved to: {args.output.resolve()}")
    print("Advance the window manually. Enter N to capture; enter Q to quit.")

    while True:
        try:
            command = input("[N] Capture  [Q] Quit: ").strip().casefold()
        except EOFError:
            break
        if command in {"q", "quit", "exit"}:
            break
        if command != "n":
            print("Enter N to capture or Q to quit.")
            continue

        try:
            windows = desktop.windows(visible_only=True)
        except Exception as exc:
            print(f"Could not enumerate visible windows: {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            continue

        if args.window_title:
            selected = []
            for window in windows:
                try:
                    title = window.window_text()
                except Exception:
                    continue
                if args.window_title.casefold() in title.casefold():
                    selected.append(window)
        else:
            selected = []
            for window in windows:
                try:
                    if int(window.process_id()) == process.pid:
                        selected.append(window)
                except Exception:
                    continue
            if not selected:
                selected = [
                    window for window in windows
                    if (handle := _window_handle(window)) is not None
                    and handle not in baseline_handles
                ]

        rows = []
        for window in selected:
            try:
                title = " ".join(window.window_text().split()) or "(untitled window)"
                handle = _window_handle(window)
                if handle is None:
                    raise OSError("the window handle is unavailable")
                rows.append(f"{title}\t0x{handle:X}")
            except Exception as exc:
                print(f"Could not read a window title or HWND: {exc}", file=sys.stderr)

        if not rows:
            print("No matching visible windows found. Try --window-title to select one.")
            continue

        try:
            with args.output.open("a", encoding="utf-8", newline="\n") as output:
                output.write("\n".join(rows) + "\n")
        except OSError as exc:
            print(f"Could not write window list to {args.output}: {exc}", file=sys.stderr)
            return 1
        print(f"Saved {len(rows)} window(s).")

    print(f"Capture session finished. Window list: {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
