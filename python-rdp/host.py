"""
Remote-desktop host: run this on the Windows PC you want to control.

    python host.py

It asks for a password, prints this PC's local IP address, then waits for
one client at a time. Screen frames go to the client as JPEG images;
mouse/keyboard events come back and are replayed with pynput.

LAN / trusted-network prototype only: frames are not encrypted yet, so do
not port-forward this to the internet. Use it on your own Wi-Fi, or over a
private network such as Tailscale.
"""

import argparse
import getpass
import hmac
import io
import json
import os
import secrets
import socket
import sys
import threading
import time

import mss
from PIL import Image
from pynput import keyboard, mouse

from common import (DEFAULT_PORT, auth_key, auth_response_from_key,
                    read_message, send_frame, send_message)
from win_desktop import (InputDesktopSwitcher, is_admin, is_system,
                         relaunch_as_admin)

SPECIAL_KEYS = {
    "enter": keyboard.Key.enter,
    "esc": keyboard.Key.esc,
    "tab": keyboard.Key.tab,
    "space": keyboard.Key.space,
    "backspace": keyboard.Key.backspace,
    "delete": keyboard.Key.delete,
    "shift": keyboard.Key.shift,
    "ctrl": keyboard.Key.ctrl,
    "alt": keyboard.Key.alt,
    "win": keyboard.Key.cmd,
    "left": keyboard.Key.left,
    "right": keyboard.Key.right,
    "up": keyboard.Key.up,
    "down": keyboard.Key.down,
    "home": keyboard.Key.home,
    "end": keyboard.Key.end,
    "page_up": keyboard.Key.page_up,
    "page_down": keyboard.Key.page_down,
    "caps_lock": keyboard.Key.caps_lock,
    **{f"f{i}": getattr(keyboard.Key, f"f{i}") for i in range(1, 13)},
}

BUTTONS = {
    "left": mouse.Button.left,
    "middle": mouse.Button.middle,
    "right": mouse.Button.right,
}


def local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # No packet is actually sent; this just picks the LAN interface.
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return socket.gethostbyname(socket.gethostname())
    finally:
        sock.close()



def new_capture():
    """mss renamed mss.mss() to mss.MSS(); support both."""
    factory = getattr(mss, "MSS", None) or mss.mss
    return factory()


class Host:
    def __init__(self, key: bytes, fps: float, quality: int,
                 max_width: int, view_only: bool):
        self.key = key
        self.frame_interval = 1.0 / fps
        self.quality = quality
        self.max_width = max_width
        self.view_only = view_only
        self.mouse = mouse.Controller()
        self.keyboard = keyboard.Controller()
        self._pressed_keys = set()
        self._pressed_buttons = set()
        self._lock = threading.Lock()
        self._auth_failures = {}  # ip -> (failure count, locked-until time)

    # -- input replay -----------------------------------------------------

    def _move_mouse(self, monitor, message):
        x = min(max(float(message.get("x", 0)), 0.0), 1.0)
        y = min(max(float(message.get("y", 0)), 0.0), 1.0)
        self.mouse.position = (
            monitor["left"] + x * (monitor["width"] - 1),
            monitor["top"] + y * (monitor["height"] - 1),
        )

    def _key(self, name: str):
        if name.startswith("char:") and len(name) == 6:
            return name[5]
        return SPECIAL_KEYS.get(name)

    def handle_input(self, monitor, message):
        if self.view_only:
            return
        kind = message.get("type")
        with self._lock:
            if kind == "mouse_move":
                self._move_mouse(monitor, message)
            elif kind in ("mouse_down", "mouse_up"):
                self._move_mouse(monitor, message)
                button = BUTTONS.get(message.get("button", "left"))
                if button is None:
                    return
                if kind == "mouse_down":
                    self.mouse.press(button)
                    self._pressed_buttons.add(button)
                else:
                    self.mouse.release(button)
                    self._pressed_buttons.discard(button)
            elif kind == "scroll":
                self._move_mouse(monitor, message)
                self.mouse.scroll(int(message.get("dx", 0)),
                                  int(message.get("dy", 0)))
            elif kind in ("key_down", "key_up"):
                key = self._key(str(message.get("key", "")))
                if key is None:
                    return
                if kind == "key_down":
                    self.keyboard.press(key)
                    self._pressed_keys.add(key)
                else:
                    self.keyboard.release(key)
                    self._pressed_keys.discard(key)

    def release_everything(self):
        """Avoid stuck keys/buttons if the client disconnects mid-press."""
        with self._lock:
            for key in list(self._pressed_keys):
                try:
                    self.keyboard.release(key)
                except Exception:
                    pass
            for button in list(self._pressed_buttons):
                try:
                    self.mouse.release(button)
                except Exception:
                    pass
            self._pressed_keys.clear()
            self._pressed_buttons.clear()

    # -- one client session ------------------------------------------------

    def serve_client(self, conn: socket.socket, address):
        # Slow down password guessing: the service version listens all the
        # time, so unlimited instant retries would be an open invitation.
        failures, locked_until = self._auth_failures.get(address[0], (0, 0.0))
        if time.monotonic() < locked_until:
            send_message(conn, {"type": "auth_failed"})
            print(f"Rejected {address[0]}: locked out after failed logins")
            return

        stream = conn.makefile("rb")
        nonce = secrets.token_hex(16)
        send_message(conn, {"type": "auth_challenge", "nonce": nonce})
        reply = read_message(stream)
        expected = auth_response_from_key(self.key, nonce)
        given = str((reply or {}).get("response", ""))
        if not hmac.compare_digest(given, expected):
            failures += 1
            locked_until = time.monotonic() + 60 if failures >= 5 else 0.0
            self._auth_failures[address[0]] = (failures, locked_until)
            time.sleep(1)  # make each guess cost a second
            send_message(conn, {"type": "auth_failed"})
            print(f"Rejected {address[0]}: wrong password "
                  f"({failures} failure(s))")
            return

        self._auth_failures.pop(address[0], None)
        send_message(conn, {"type": "auth_ok", "view_only": self.view_only,
                            "admin": is_admin() or is_system(),
                            "system": is_system()})
        print(f"Client connected: {address[0]}"
              f"{' (view only)' if self.view_only else ''}")

        alive = threading.Event()
        alive.set()

        sct = new_capture()
        monitor = dict(sct.monitors[1])  # primary monitor

        def read_input():
            # This thread must follow the input desktop itself, or its
            # synthetic input stays on Default while UAC is showing.
            switcher = InputDesktopSwitcher()
            try:
                while alive.is_set():
                    message = read_message(stream)
                    if message is None:
                        break
                    switcher.follow_input_desktop()
                    self.handle_input(monitor, message)
            except (OSError, ValueError):
                pass
            finally:
                alive.clear()

        reader = threading.Thread(target=read_input, daemon=True)
        reader.start()

        capture_desktop = InputDesktopSwitcher()
        try:
            while alive.is_set():
                started = time.monotonic()
                if capture_desktop.follow_input_desktop():
                    # Device contexts belong to the old desktop; recreate.
                    sct.close()
                    sct = new_capture()
                    monitor.update(sct.monitors[1])
                try:
                    shot = sct.grab(monitor)
                except Exception:
                    # Grabbing can fail while Windows is mid-switch to or
                    # from the secure desktop; skip a frame and retry.
                    time.sleep(0.1)
                    continue
                image = Image.frombytes("RGB", shot.size, shot.rgb)
                if image.width > self.max_width:
                    height = round(image.height * self.max_width / image.width)
                    image = image.resize((self.max_width, height),
                                         Image.LANCZOS)
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=self.quality)
                send_frame(conn, buffer.getvalue())
                elapsed = time.monotonic() - started
                time.sleep(max(0.0, self.frame_interval - elapsed))
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            alive.clear()
            sct.close()
            self.release_everything()
            print(f"Client disconnected: {address[0]}")


def main():
    parser = argparse.ArgumentParser(description="Python remote-desktop host")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--password", help="default: prompt (safer)")
    parser.add_argument("--fps", type=float, default=15)
    parser.add_argument("--quality", type=int, default=60,
                        help="JPEG quality 1-95")
    parser.add_argument("--max-width", type=int, default=1280,
                        help="downscale frames wider than this")
    parser.add_argument("--view-only", action="store_true",
                        help="client can watch but not control")
    parser.add_argument("--elevate", action="store_true",
                        help="relaunch as Administrator if not already")
    parser.add_argument("--config",
                        help="JSON config with password_hash/port (service mode)")
    parser.add_argument("--log-file",
                        help="append stdout/stderr to this file (service mode)")
    args = parser.parse_args()

    if args.log_file:
        log = open(args.log_file, "a", buffering=1, encoding="utf-8")
        sys.stdout = log
        sys.stderr = log

    config = {}
    if args.config:
        with open(args.config, encoding="utf-8") as fh:
            config = json.load(fh)
        # Explicit CLI values win; config only fills in defaults.
        if args.port == DEFAULT_PORT and "port" in config:
            args.port = int(config["port"])

    if is_system():
        print("Running as LocalSystem: UAC secure desktop should be "
              "visible and controllable.")
    elif not is_admin():
        if args.elevate:
            if relaunch_as_admin(sys.argv[1:]):
                print("Relaunching as Administrator...")
                return
            print("Elevation was declined; continuing without it.")
        print("Warning: host is not running as Administrator, so it cannot "
              "control elevated windows or UAC prompts.")
        print("Tip: start it with  python host.py --elevate")
    else:
        print("Running as Administrator: elevated windows are "
              "controllable, but the UAC prompt itself (consent.exe, "
              "SYSTEM integrity) will still be read-only. Clicking it "
              "needs the LocalSystem service (see README, UAC section).")

    if config.get("password_hash"):
        key = bytes.fromhex(str(config["password_hash"]))
        if len(key) != 32:
            raise SystemExit("config password_hash must be 64 hex characters.")
    else:
        password = args.password or getpass.getpass("Set a session password: ")
        if len(password) < 6:
            raise SystemExit("Use a password of at least 6 characters.")
        key = auth_key(password)

    host = Host(key, args.fps, args.quality, args.max_width,
                args.view_only)

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind(("0.0.0.0", args.port))
    except OSError as exc:
        raise SystemExit(
            f"Cannot listen on port {args.port}: {exc}. "
            "Another host (or the service) is probably already running; "
            "stop it first.")
    server.listen(1)

    print(f"Host ready. Connect the client to:  {local_ip()}  (port {args.port})")
    print("If Windows Firewall asks, allow Python on Private networks.")
    print("Press Ctrl+C to stop.")
    try:
        while True:
            conn, address = server.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with conn:
                host.serve_client(conn, address)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.close()


if __name__ == "__main__":
    main()
