from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import urlsplit
import ipaddress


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
    telemetry_retention_days: int = 30
    telemetry_stale_after_seconds: int = 120
    telemetry_min_interval_seconds: float = 10.0
    software_inventory_refresh_cooldown_seconds: int = 300
    software_inventory_min_interval_seconds: float = 10.0
    software_inventory_stale_after_seconds: int = 604800
    software_inventory_retention_days: int = 90
    chocolatey_source_url: str | None = None
    software_job_max_runtime_seconds: int = 1800
    ipinfo_token: str | None = None
    screenshot_storage_dir: str = "data/screenshots"
    file_upload_max_size_mb: int = 102400
    camera_encryption_key: str | None = None
    camera_detection_model: str = "data/models/ssd_mobilenet_v1_12.onnx"
    camera_evidence_dir: str = str(Path(__file__).resolve().parents[2] / "data" / "camera-evidence")
    camera_sample_interval_seconds: int = 10
    camera_event_retention_days: int = 30
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_api_key: str | None = None
    llm_timeout_seconds: int = 30
    gui_llm_model: str | None = None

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
            telemetry_retention_days=int(os.getenv("TELEMETRY_RETENTION_DAYS", "30")),
            telemetry_stale_after_seconds=int(os.getenv("TELEMETRY_STALE_AFTER_SECONDS", "120")),
            telemetry_min_interval_seconds=float(os.getenv("TELEMETRY_MIN_INTERVAL_SECONDS", "10")),
            software_inventory_refresh_cooldown_seconds=int(os.getenv("SOFTWARE_INVENTORY_REFRESH_COOLDOWN_SECONDS", "300")),
            software_inventory_min_interval_seconds=float(os.getenv("SOFTWARE_INVENTORY_MIN_INTERVAL_SECONDS", "10")),
            software_inventory_stale_after_seconds=int(os.getenv("SOFTWARE_INVENTORY_STALE_AFTER_SECONDS", "604800")),
            software_inventory_retention_days=int(os.getenv("SOFTWARE_INVENTORY_RETENTION_DAYS", "90")),
            chocolatey_source_url=os.getenv("CHOCOLATEY_SOURCE_URL") or None,
            software_job_max_runtime_seconds=int(os.getenv("SOFTWARE_JOB_MAX_RUNTIME_SECONDS", "1800")),
            ipinfo_token=os.getenv("IPINFO_TOKEN") or None,
            screenshot_storage_dir=os.getenv("SCREENSHOT_STORAGE_DIR",
                str(Path(__file__).resolve().parents[2] / "data" / "screenshots")),
            file_upload_max_size_mb=int(os.getenv("FILE_UPLOAD_MAX_SIZE_MB", "102400")),
            camera_encryption_key=os.getenv("CAMERA_ENCRYPTION_KEY") or None,
            camera_detection_model=os.getenv("CAMERA_DETECTION_MODEL", "data/models/ssd_mobilenet_v1_12.onnx"),
            camera_evidence_dir=os.getenv("CAMERA_EVIDENCE_DIR",
                str(Path(__file__).resolve().parents[2] / "data" / "camera-evidence")),
            camera_sample_interval_seconds=int(os.getenv("CAMERA_SAMPLE_INTERVAL_SECONDS", "10")),
            camera_event_retention_days=int(os.getenv("CAMERA_EVENT_RETENTION_DAYS", "30")),
            llm_base_url=os.getenv("LLM_BASE_URL") or None,
            llm_model=os.getenv("LLM_MODEL") or None,
            gui_llm_model=os.getenv("GUI_LLM_MODEL") or None,
            llm_api_key=os.getenv("LLM_API_KEY") or None,
            llm_timeout_seconds=int(os.getenv("LLM_TIMEOUT_SECONDS", "30")),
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
        if not (1 <= self.telemetry_retention_days <= 3650 and 1 <= self.telemetry_stale_after_seconds <= 86400
                and 1 <= self.telemetry_min_interval_seconds <= 3600):
            raise RuntimeError("Telemetry retention, stale threshold, and minimum interval are outside supported bounds")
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
        if self.chocolatey_source_url:
            parsed = urlsplit(self.chocolatey_source_url)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
                    or parsed.query or parsed.fragment):
                raise RuntimeError("CHOCOLATEY_SOURCE_URL must be an HTTP or HTTPS URL without credentials, query, or fragment")
        if not 5 <= self.llm_timeout_seconds <= 120:
            raise RuntimeError("LLM_TIMEOUT_SECONDS must be between 5 and 120")
        if bool(self.llm_base_url) != bool(self.llm_model):
            raise RuntimeError("LLM_BASE_URL and LLM_MODEL must be configured together")
        if self.gui_llm_model and not self.llm_base_url:
            raise RuntimeError("GUI_LLM_MODEL requires the shared LLM endpoint to be configured")
        if self.gui_llm_model and len(self.gui_llm_model) > 128:
            raise RuntimeError("GUI_LLM_MODEL must be bounded to 128 characters")
        if self.llm_base_url:
            parsed = urlsplit(self.llm_base_url)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
                    or parsed.password or parsed.query or parsed.fragment):
                raise RuntimeError("LLM_BASE_URL must be an HTTP(S) URL without credentials, query, or fragment")
            try:
                is_loopback = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                is_loopback = parsed.hostname.casefold() == "localhost"
            if parsed.scheme != "https" and not is_loopback:
                raise RuntimeError("Remote LLM endpoints must use HTTPS; HTTP is allowed only on loopback")
            if not is_loopback and not self.llm_api_key:
                raise RuntimeError("LLM_API_KEY is required for remote LLM endpoints")
            if len(self.llm_model) > 128 or len(self.llm_base_url) > 512:
                raise RuntimeError("LLM model and endpoint must be bounded")
