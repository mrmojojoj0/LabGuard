"""Compatibility module for existing Windows Service registrations."""

from labguard_client.platform.windows import service as _service

__all__ = tuple(name for name in dir(_service) if not name.startswith("__"))
globals().update({name: getattr(_service, name) for name in __all__})
