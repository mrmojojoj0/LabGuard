from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

PHYSICAL_GATE_MAX_AGE_SECONDS = 5


@dataclass(frozen=True)
class TerminalGateReading:
    """Fresh result from a trusted, site-specific physical interlock provider."""

    enabled: bool
    observed_at: datetime
    source: str


async def physical_gate_status(application, device_id: UUID) -> dict:
    provider = getattr(application.state, "terminal_physical_gate_provider", None)
    if not callable(provider):
        return {
            "enabled": False,
            "reason": "physical_gate_not_configured",
            "source": None,
            "observed_at": None,
        }

    try:
        reading = provider(device_id)
        if inspect.isawaitable(reading):
            reading = await reading
        if (not isinstance(reading, TerminalGateReading)
                or type(reading.enabled) is not bool
                or not isinstance(reading.observed_at, datetime)
                or reading.observed_at.tzinfo is None
                or not isinstance(reading.source, str)
                or not reading.source.strip()
                or len(reading.source) > 80):
            return {
                "enabled": False,
                "reason": "physical_gate_invalid",
                "source": None,
                "observed_at": None,
            }

        observed_at = reading.observed_at.astimezone(UTC)
        age_seconds = (datetime.now(UTC) - observed_at).total_seconds()
        if age_seconds < -2 or age_seconds > PHYSICAL_GATE_MAX_AGE_SECONDS:
            return {
                "enabled": False,
                "reason": "physical_gate_stale",
                "source": reading.source,
                "observed_at": observed_at.isoformat(),
            }
        return {
            "enabled": reading.enabled,
            "reason": None if reading.enabled else "physical_gate_disabled",
            "source": reading.source,
            "observed_at": observed_at.isoformat(),
        }
    except Exception as exc:
        logging.getLogger("labguard_server.terminal").warning(
            "Physical terminal gate check failed (%s)", type(exc).__name__)
        return {
            "enabled": False,
            "reason": "physical_gate_unavailable",
            "source": None,
            "observed_at": None,
        }
