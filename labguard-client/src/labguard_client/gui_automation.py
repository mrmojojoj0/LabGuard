"""Compatibility import for the GUI installer worker's former module path."""
from labguard_client.gui_installer import gui_automation as _worker

__all__ = tuple(name for name in dir(_worker) if not name.startswith("__"))
globals().update({name: getattr(_worker, name) for name in __all__})

if __name__ == "__main__":
    raise SystemExit(_worker.main())
