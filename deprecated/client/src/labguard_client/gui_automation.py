"""Deprecated compatibility import for the archived GUI installer worker."""
try:
    from labguard_client.deprecated.gui_installer import gui_automation as _worker
except ModuleNotFoundError as exc:
    if not (exc.name or "").startswith("labguard_client.deprecated"):
        raise
    raise ImportError(
        "Client GUI automation is deprecated and is omitted from installed builds.") from exc

__all__ = tuple(name for name in dir(_worker)
    if not name.startswith("__") and name != "main")
globals().update({name: getattr(_worker, name) for name in __all__})
