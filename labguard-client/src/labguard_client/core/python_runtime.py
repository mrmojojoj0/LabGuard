import os
from pathlib import Path
import sys


def get_python_executable() -> Path:
    if os.name != "nt":
        return Path(sys.executable)

    candidates = []
    prefix = Path(sys.prefix)
    if prefix != Path(sys.base_prefix):
        candidates.append(prefix / "Scripts" / "python.exe")

    executable = Path(sys.executable)
    if executable.name.casefold() == "python.exe":
        candidates.append(executable)
    candidates.append(Path(sys.base_prefix) / "python.exe")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("Could not locate the active Python interpreter")
