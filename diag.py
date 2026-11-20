
from pywinauto import Desktop
import psutil

desktop = Desktop(backend="uia")

print("\n=== VISIBLE WINDOWS ===")

for w in desktop.windows(visible_only=True):
    try:
        print(
            "Title:", repr(w.window_text()),
            "| PID:", w.process_id(),
            "| Process:", psutil.Process(w.process_id()).name()
        )
    except Exception:
        pass

print("\n=== INSTALLER PROCESSES ===")

for p in psutil.process_iter(["pid", "name"]):
    try:
        name = p.info["name"] or ""

        if any(x in name.lower() for x in [
            "setup", "code", "vscode", "inno", "install"
        ]):
            print(p.info)
    except Exception:
        pass
