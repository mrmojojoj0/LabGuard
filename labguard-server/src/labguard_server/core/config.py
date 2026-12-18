from dataclasses import dataclass
import os
from pathlib import Path


def _environment_urls(name: str) -> tuple[str, ...]:
    return tuple(value.strip() for value in os.getenv(name, "").split(",") if value.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    session_secret: str | None
    cookie_secure: bool = True
    session_ttl_hours: int = 8
    enrollment_code_ttl_minutes: int = 15
    app_env: str = "production"
    log_level: str = "INFO"
    heartbeat_interval_seconds: float = 10.0
    delayed_after_seconds: float = 30.0
    offline_after_seconds: float = 60.0
    device_challenge_ttl_seconds: int = 30
    device_ticket_ttl_seconds: int = 30
    telemetry_stale_after_seconds: int = 120
    software_inventory_refresh_cooldown_seconds: int = 300
    software_inventory_min_interval_seconds: float = 10.0
    software_inventory_stale_after_seconds: int = 604800
    software_inventory_retention_days: int = 90
    software_job_max_runtime_seconds: int = 1800
    ipinfo_token: str | None = None
    screenshot_storage_dir: str = "data/screenshots"
    storage_download_dir: str | None = None
    file_upload_max_size_mb: int = 102400
    camera_encryption_key: str | None = None
    camera_detection_model: str = "data/models/ssd_mobilenet_v1_12.onnx"
    camera_evidence_dir: str = str(Path(__file__).resolve().parents[2] / "data" / "camera-evidence")
    camera_sample_interval_seconds: int = 10
    camera_event_retention_days: int = 30
    webrtc_stun_urls: tuple[str, ...] = ()
    webrtc_turn_urls: tuple[str, ...] = ()
    webrtc_turn_shared_secret: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv("DATABASE_URL"),
            session_secret=os.getenv("SESSION_SECRET"),
            cookie_secure=os.getenv("SESSION_COOKIE_SECURE", "true").lower() == "true",
            session_ttl_hours=int(os.getenv("SESSION_TTL_HOURS", "8")),
            enrollment_code_ttl_minutes=int(os.getenv("ENROLLMENT_CODE_TTL_MINUTES", "15")),
            app_env=os.getenv("APP_ENV", "production"),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            heartbeat_interval_seconds=float(os.getenv("HEARTBEAT_INTERVAL_SECONDS", "10")),
            delayed_after_seconds=float(os.getenv("DEVICE_DELAYED_AFTER_SECONDS", "30")),
            offline_after_seconds=float(os.getenv("DEVICE_OFFLINE_AFTER_SECONDS", "60")),
            device_challenge_ttl_seconds=int(os.getenv("DEVICE_CHALLENGE_TTL_SECONDS", "30")),
            device_ticket_ttl_seconds=int(os.getenv("DEVICE_TICKET_TTL_SECONDS", "30")),
            telemetry_stale_after_seconds=int(os.getenv("TELEMETRY_STALE_AFTER_SECONDS", "120")),
            software_inventory_refresh_cooldown_seconds=int(os.getenv("SOFTWARE_INVENTORY_REFRESH_COOLDOWN_SECONDS", "300")),
            software_inventory_min_interval_seconds=float(os.getenv("SOFTWARE_INVENTORY_MIN_INTERVAL_SECONDS", "10")),
            software_inventory_stale_after_seconds=int(os.getenv("SOFTWARE_INVENTORY_STALE_AFTER_SECONDS", "604800")),
            software_inventory_retention_days=int(os.getenv("SOFTWARE_INVENTORY_RETENTION_DAYS", "90")),
            software_job_max_runtime_seconds=int(os.getenv("SOFTWARE_JOB_MAX_RUNTIME_SECONDS", "1800")),
            ipinfo_token=os.getenv("IPINFO_TOKEN") or None,
            screenshot_storage_dir=os.getenv("SCREENSHOT_STORAGE_DIR",
                str(Path(__file__).resolve().parents[2] / "data" / "screenshots")),
            storage_download_dir=os.getenv("STORAGE_DOWNLOAD_DIR") or None,
            file_upload_max_size_mb=int(os.getenv("FILE_UPLOAD_MAX_SIZE_MB", "102400")),
            camera_encryption_key=os.getenv("CAMERA_ENCRYPTION_KEY") or None,
            camera_detection_model=os.getenv("CAMERA_DETECTION_MODEL", "data/models/ssd_mobilenet_v1_12.onnx"),
            camera_evidence_dir=os.getenv("CAMERA_EVIDENCE_DIR",
                str(Path(__file__).resolve().parents[2] / "data" / "camera-evidence")),
            camera_sample_interval_seconds=int(os.getenv("CAMERA_SAMPLE_INTERVAL_SECONDS", "10")),
            camera_event_retention_days=int(os.getenv("CAMERA_EVENT_RETENTION_DAYS", "30")),
            webrtc_stun_urls=_environment_urls("LABGUARD_WEBRTC_STUN_URLS"),
            webrtc_turn_urls=_environment_urls("LABGUARD_WEBRTC_TURN_URLS"),
            webrtc_turn_shared_secret=os.getenv("LABGUARD_WEBRTC_TURN_SHARED_SECRET") or None,
        )

    def validate(self) -> None:
        if not self.database_url:
            raise RuntimeError("DATABASE_URL must be configured")
        if not self.session_secret or len(self.session_secret) < 32:
            raise RuntimeError("SESSION_SECRET must contain at least 32 characters")
        if self.session_ttl_hours < 1 or self.enrollment_code_ttl_minutes < 1:
            raise RuntimeError("Session and enrollment expiration values must be positive")
        if not (0 < self.heartbeat_interval_seconds < self.delayed_after_seconds < self.offline_after_seconds):
            raise RuntimeError("Require 0 < heartbeat interval < delayed threshold < offline threshold")
        if self.device_challenge_ttl_seconds < 1 or self.device_ticket_ttl_seconds < 1:
            raise RuntimeError("Device challenge and ticket TTLs must be positive")
        if not 1 <= self.telemetry_stale_after_seconds <= 86400:
            raise RuntimeError("Telemetry stale threshold is outside supported bounds")
        if not (30 <= self.software_inventory_refresh_cooldown_seconds <= 86400
                and 1 <= self.software_inventory_min_interval_seconds <= 60
                and 3600 <= self.software_inventory_stale_after_seconds <= 2_592_000
                and 1 <= self.software_inventory_retention_days <= 3650):
            raise RuntimeError("Software inventory cooldown, stale threshold, and retention are outside supported bounds")
        if not 60 <= self.software_job_max_runtime_seconds <= 7200:
            raise RuntimeError("Software job timeout must be between 60 and 7200 seconds")
        if not 1 <= self.file_upload_max_size_mb <= 102400:
            raise RuntimeError("File upload limit must be between 1 and 102400 MiB")
        if not 2 <= self.camera_sample_interval_seconds <= 300:
            raise RuntimeError("Camera sample interval must be between 2 and 300 seconds")
        if not 1 <= self.camera_event_retention_days <= 3650:
            raise RuntimeError("Camera detection retention must be between 1 and 3650 days")
        if len(self.webrtc_stun_urls) > 1 or len(self.webrtc_turn_urls) > 1:
            raise RuntimeError("Configure at most one WebRTC STUN URL and one TURN URL")
        for url in self.webrtc_stun_urls:
            if not _valid_ice_url(url, {"stun", "stuns"}):
                raise RuntimeError("WebRTC STUN URLs must use stun: or stuns:")
        for url in self.webrtc_turn_urls:
            if not _valid_ice_url(url, {"turn", "turns"}):
                raise RuntimeError("WebRTC TURN URLs must use turn: or turns:")
        if self.webrtc_turn_urls and (
            self.webrtc_turn_shared_secret is None
            or len(self.webrtc_turn_shared_secret) < 32
        ):
            raise RuntimeError(
                "WebRTC TURN requires a shared secret of at least 32 characters",
            )
        if self.webrtc_turn_shared_secret and not self.webrtc_turn_urls:
            raise RuntimeError("A WebRTC TURN shared secret requires TURN URLs")


def _valid_ice_url(url: str, schemes: set[str]) -> bool:
    if not isinstance(url, str) or len(url) > 512 or any(ch.isspace() for ch in url):
        return False
    scheme, separator, address = url.partition(":")
    return bool(
        separator
        and scheme.lower() in schemes
        and address
        and "@" not in address
        and "," not in address
    )
