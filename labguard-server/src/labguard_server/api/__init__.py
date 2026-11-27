"""REST API package; keep the router import stable for the application entry point."""

from .rest import router

__all__ = ["router"]
