from labguard_server.core.schemas import TelemetrySnapshotIn


def _telemetry_payload() -> dict:
    return {
        "collected_at": "2026-01-01T00:00:00+00:00",
        "cpu": {
            "processor_name": "Test CPU",
            "logical_processors": 8,
            "physical_cores": 4,
            "utilization_percent": 20.0,
        },
        "memory": {
            "total_bytes": 16_000_000_000,
            "used_bytes": 8_000_000_000,
            "available_bytes": 8_000_000_000,
            "utilization_percent": 50.0,
        },
        "storage_partitions": [],
        "operating_system": {
            "architecture": "AMD64",
            "hostname": "GPU-TEST-PC",
        },
        "boot_time": "2025-12-31T00:00:00+00:00",
        "uptime_seconds": 86_400,
        "network_interfaces": [],
    }


def test_gpu_telemetry_accepts_metrics_and_defaults_for_older_clients():
    legacy = TelemetrySnapshotIn.model_validate(_telemetry_payload())
    assert legacy.gpu.adapters == []
    assert legacy.gpu.utilization_percent is None

    payload = _telemetry_payload()
    payload["gpu"] = {
        "utilization_percent": 37.5,
        "dedicated_memory_used_bytes": 536_870_912,
        "adapters": [{"name": "Test Graphics Adapter", "driver_version": "42.1"}],
    }
    parsed = TelemetrySnapshotIn.model_validate(payload)

    assert parsed.gpu.utilization_percent == 37.5
    assert parsed.gpu.dedicated_memory_used_bytes == 536_870_912
    assert parsed.gpu.adapters[0].name == "Test Graphics Adapter"
