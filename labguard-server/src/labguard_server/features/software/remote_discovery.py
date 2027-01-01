from __future__ import annotations

from time import monotonic
from uuid import UUID, uuid4

from labguard_server.features.software.discovery import WingetPackage

DISCOVERY_TTL_SECONDS = 15 * 60
MAX_DISCOVERY_RESULTS = 256


def store_search_results(application, device_id: UUID, packages: list[WingetPackage]) -> UUID:
    now = monotonic()
    cache = application.state.winget_discovery_cache
    for key, value in list(cache.items()):
        if value["expires_at"] <= now:
            cache.pop(key, None)
    while len(cache) >= MAX_DISCOVERY_RESULTS:
        cache.pop(next(iter(cache)))

    discovery_id = uuid4()
    cache[str(discovery_id)] = {
        "device_id": device_id,
        "expires_at": now + DISCOVERY_TTL_SECONDS,
        "packages": {
            package.package_id.casefold(): {
                "display_name": package.name,
                "package_id": package.package_id,
                "version": package.version,
                "publisher": package.publisher,
                "description": None,
                "source": package.source,
            }
            for package in packages
        },
    }
    return discovery_id


def discovered_package(application, discovery_id: UUID, package_id: str) -> dict[str, str | None] | None:
    cache = application.state.winget_discovery_cache
    key = str(discovery_id)
    result = cache.get(key)
    if result is None:
        return None
    if result["expires_at"] <= monotonic():
        cache.pop(key, None)
        return None
    package = result["packages"].get(package_id.casefold())
    return dict(package) if package is not None else None
