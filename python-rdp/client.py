"""
Remote-desktop client: run this on the PC you are sitting at.

    python client.py 192.168.1.50

Shows the host's screen in a window and forwards mouse/keyboard input.
"""

import argparse
import getpass
import io
import socket
import threading
import time
import tkinter as tk

from PIL import Image, ImageTk

from common import DEFAULT_PORT, auth_response, read_frame, read_message, send_message

# Tk keysym -> name the host understands
SPECIAL_KEYS = {
    "Return": "enter",
    "Escape": "esc",
    "Tab": "tab",
    "space": "space",
    "BackSpace": "backspace",
    "Delete": "delete",
    "Shift_L": "shift",
    "Shift_R": "shift",
    "Control_L": "ctrl",
    "Control_R": "ctrl",
    "Alt_L": "alt",
    "Alt_R": "alt",
    "Super_L": "win",
    "Super_R": "win",
    "Left": "left",
    "Right": "right",
    "Up": "up",
    "Down": "down",
    "Home": "home",
    "End": "end",
    "Prior": "page_up",
    "Next": "page_down",
    "Caps_Lock": "caps_lock",
    **{f"F{i}": f"f{i}" for i in range(1, 13)},
}

BUTTONS = {1: "left", 2: "middle", 3: "right"}


class Client:
    def __init__(self, sock: socket.socket, stream, view_only: bool):
        self.sock = sock
        self.stream = stream
        self.view_only = view_only
        self.latest_frame = None
        self.frame_lock = threading.Lock()
        self.connected = True
        self.display_rect = None  # (x, y, width, height) of the image
        self._last_move_sent = 0.0
        self._pressed_keys = set()

        self.root = tk.Tk()
        self.root.title("Python Remote Desktop"
                        + (" (view only)" if view_only else ""))
        self.canvas = tk.Canvas(self.root, width=1280, height=720,
                                bg="black", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self._photo = None
        self._image_item = self.canvas.create_image(0, 0, anchor="nw")

        self.canvas.bind("<Motion>", self.on_move)
        for number in BUTTONS:
            self.canvas.bind(f"<ButtonPress-{number}>", self.on_button_down)
            self.canvas.bind(f"<ButtonRelease-{number}>", self.on_button_up)
        self.canvas.bind("<MouseWheel>", self.on_scroll)
        self.root.bind("<KeyPress>", self.on_key_down)
        self.root.bind("<KeyRelease>", self.on_key_up)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.canvas.focus_set()

    # -- networking --------------------------------------------------------

    def send(self, message: dict):
        if self.view_only or not self.connected:
            return
        try:
            send_message(self.sock, message)
        except OSError:
            self.connected = False

    def receive_frames(self):
        try:
            while self.connected:
                frame = read_frame(self.stream)
                if frame is None:
                    break
                with self.frame_lock:
                    self.latest_frame = frame
        except (OSError, ValueError):
            pass
        self.connected = False

    # -- display ------------------------------------------------------------

    def draw_latest_frame(self):
        with self.frame_lock:
            frame, self.latest_frame = self.latest_frame, None
        if frame is not None:
            image = Image.open(io.BytesIO(frame)).convert("RGB")
            canvas_w = max(self.canvas.winfo_width(), 1)
            canvas_h = max(self.canvas.winfo_height(), 1)
            scale = min(canvas_w / image.width, canvas_h / image.height)
            width = max(1, round(image.width * scale))
            height = max(1, round(image.height * scale))
            if (width, height) != image.size:
                image = image.resize((width, height), Image.BILINEAR)
            x = (canvas_w - width) // 2
            y = (canvas_h - height) // 2
            self.display_rect = (x, y, width, height)
            self._photo = ImageTk.PhotoImage(image)
            self.canvas.coords(self._image_item, x, y)
            self.canvas.itemconfigure(self._image_item, image=self._photo)
        if self.connected:
            self.root.after(30, self.draw_latest_frame)
        else:
            self.root.title("Python Remote Desktop — disconnected")

    # -- input ---------------------------------------------------------------

    def normalized(self, event):
        if not self.display_rect:
            return None
        x, y, width, height = self.display_rect
        nx = (event.x - x) / width
        ny = (event.y - y) / height
        if 0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0:
            return {"x": nx, "y": ny}
        return None

    def on_move(self, event):
        now = time.monotonic()
        if now - self._last_move_sent < 0.03:  # cap at ~33 moves/sec
            return
        pos = self.normalized(event)
        if pos:
            self._last_move_sent = now
            self.send({"type": "mouse_move", **pos})

    def on_button_down(self, event):
        self.canvas.focus_set()
        pos = self.normalized(event)
        if pos:
            self.send({"type": "mouse_down",
                       "button": BUTTONS[event.num], **pos})

    def on_button_up(self, event):
        pos = self.normalized(event)
        if pos:
            self.send({"type": "mouse_up",
                       "button": BUTTONS[event.num], **pos})

    def on_scroll(self, event):
        pos = self.normalized(event)
        if pos:
            steps = int(event.delta / 120) or (1 if event.delta > 0 else -1)
            self.send({"type": "scroll", "dx": 0, "dy": steps, **pos})

    def key_name(self, event):
        if event.keysym in SPECIAL_KEYS:
            return SPECIAL_KEYS[event.keysym]
        if len(event.keysym) == 1:
            # Use the keysym (not event.char) so Ctrl+C sends "c" while
            # the host's Ctrl is held, instead of a control character.
            return f"char:{event.keysym.lower()}"
        if event.char and event.char.isprintable():
            return f"char:{event.char}"
        return None

    def on_key_down(self, event):
        name = self.key_name(event)
        if name and name not in self._pressed_keys:
            self._pressed_keys.add(name)
            self.send({"type": "key_down", "key": name})

    def on_key_up(self, event):
        name = self.key_name(event)
        if name:
            self._pressed_keys.discard(name)
            self.send({"type": "key_up", "key": name})

    # -- lifecycle -------------------------------------------------------------

    def close(self):
        self.connected = False
        try:
            self.sock.close()
        except OSError:
            pass
        self.root.destroy()

    def run(self):
        threading.Thread(target=self.receive_frames, daemon=True).start()
        self.root.after(30, self.draw_latest_frame)
        self.root.mainloop()


def main():
    parser = argparse.ArgumentParser(description="Python remote-desktop client")
    parser.add_argument("host", nargs="?", help="host PC's IP address")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--password", help="default: prompt (safer)")
    args = parser.parse_args()

    host = args.host or input("Host IP address: ").strip()
    password = args.password or getpass.getpass("Session password: ")

    sock = socket.create_connection((host, args.port), timeout=10)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.settimeout(None)
    stream = sock.makefile("rb")

    challenge = read_message(stream)
    if not challenge or challenge.get("type") != "auth_challenge":
        raise SystemExit("Unexpected reply from host.")
    send_message(sock, {
        "type": "auth",
        "response": auth_response(password, challenge["nonce"]),
    })
    result = read_message(stream)
    if not result or result.get("type") != "auth_ok":
        raise SystemExit("Wrong password.")
    if not result.get("system"):
        if result.get("admin"):
            print("Note: host is Administrator, not LocalSystem, so "
                  "elevated windows work but the UAC prompt itself "
                  "will be read-only (consent.exe runs as SYSTEM).")
        else:
            print("Warning: the host is not elevated, so UAC prompts "
                  "and elevated windows will be read-only.")

    Client(sock, stream, bool(result.get("view_only"))).run()


if __name__ == "__main__":
    main()
