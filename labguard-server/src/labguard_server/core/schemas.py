from datetime import datetime
from ipaddress import IPv4Address, IPv6Address
from datetime import date
import json
import re
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StrictBool, StrictInt, StrictStr, field_validator, model_validator


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class EnrollmentCodeOut(BaseModel):
    id: UUID
    code: str
    expires_at: datetime


class EnrollmentRequestIn(BaseModel):
    enrollment_code: str = Field(min_length=8, max_length=8, pattern=r"^[A-HJ-NP-Z2-9]{8}$")
    device_id: UUID
    public_key: str = Field(min_length=32, max_length=4096)
    hostname: str = Field(min_length=1, max_length=255)
    agent_version: str | None = Field(default=None, max_length=50)


class DeviceChallengeRequest(BaseModel):
    device_id: UUID


class DeviceTicketRequest(BaseModel):
    challenge_id: UUID
    device_id: UUID
    signature: str = Field(min_length=80, max_length=256)


class DeviceApproval(BaseModel):
    assigned_name: str = Field(min_length=1, max_length=100)


class DeviceRename(BaseModel):
    assigned_name: str = Field(min_length=1, max_length=100)

    @field_validator("assigned_name")
    @classmethod
    def non_blank_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Device name cannot be blank")
        return value


class DeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    assigned_name: str | None
    hostname: str
    enrollment_state: str
    enabled: bool
    agent_version: str | None


class RdpAccessRequestOut(BaseModel):
    id: UUID
    device_id: UUID
    hostname: str
    username: str | None
    status: Literal["PENDING", "READY", "FAILED", "EXPIRED"]
    error_code: str | None
    created_at: datetime
    expires_at: datetime
    access_expires_at: datetime


class RdpAccessResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    status: Literal["READY", "FAILED"]
    error_code: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[a-z0-9_:-]+$")
    username: StrictStr | None = Field(default=None, max_length=256)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value):
        if value is not None and (not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("RDP username must contain printable characters")
        return value


class ProcessEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pid: StrictInt = Field(ge=0, le=2_147_483_647)
    name: StrictStr = Field(min_length=1, max_length=256)
    username: StrictStr | None = Field(default=None, max_length=256)
    executable_path: StrictStr | None = Field(default=None, max_length=1024)
    cpu_percent: FiniteFloat | None = Field(default=None, ge=0, le=10000)
    memory_bytes: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)
    created_at_us: StrictInt | None = Field(default=None, ge=1, le=2**63 - 1)


class ProcessRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["LIST", "TERMINATE", "KILL"]
    target_pid: StrictInt | None = Field(default=None, ge=1, le=2_147_483_647)
    target_created_at_us: StrictInt | None = Field(default=None, ge=1, le=2**63 - 1)

    @model_validator(mode="after")
    def operation_target_matches(self):
        if self.operation == "LIST" and (self.target_pid is not None or self.target_created_at_us is not None):
            raise ValueError("List requests cannot contain a target process")
        if self.operation != "LIST" and (self.target_pid is None or self.target_created_at_us is None):
            raise ValueError("Termination requests require PID and creation time")
        return self


class ProcessRequestOut(BaseModel):
    id: UUID
    device_id: UUID
    operation: Literal["LIST", "TERMINATE", "KILL"]
    status: Literal["PENDING", "COMPLETE", "FAILED", "EXPIRED"]
    target_pid: int | None
    target_created_at_us: int | None
    result_code: str | None
    processes: list[ProcessEntry] | None
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None


class ProcessResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    batch_index: StrictInt = Field(default=0, ge=0, le=124)
    batch_count: StrictInt = Field(default=1, ge=1, le=125)
    processes: list[ProcessEntry] = Field(default_factory=list, max_length=8)
    result_code: Literal["request_expired", "process_list_failed", "process_list_truncated", "terminated", "killed", "process_not_found",
                         "pid_reused", "access_denied", "invalid_process_identity",
                         "protected_process", "terminate_timeout", "kill_timeout",
                         "operation_failed"] | None = None

    @model_validator(mode="after")
    def batch_is_valid(self):
        if self.batch_index >= self.batch_count:
            raise ValueError("Process result batch index exceeds batch count")
        if self.result_code not in (None, "request_expired", "process_list_failed", "process_list_truncated") and (
                self.batch_count != 1 or self.batch_index != 0 or self.processes):
            raise ValueError("Process action results cannot contain process batches")
        if self.result_code == "process_list_failed" and (self.batch_count != 1 or self.processes):
            raise ValueError("Failed process listings cannot contain process entries")
        return self


class ScreenshotChunkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: UUID
    chunk_index: StrictInt = Field(ge=0, le=127)
    chunk_count: StrictInt = Field(ge=1, le=128)
    data: StrictStr = Field(min_length=4, max_length=44_000, pattern=r"^[A-Za-z0-9+/]+={0,2}$")

    @model_validator(mode="after")
    def chunk_is_in_range(self):
        if self.chunk_index >= self.chunk_count:
            raise ValueError("Screenshot chunk index must be less than chunk count")
        return self


class ScreenshotCaptureFailedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: UUID
    error_code: StrictStr = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_:-]+$")


class ExamPolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Restrictions are persisted as desired policy. Actual endpoint enforcement is
    # capability-reported by the agent and must never be inferred from this record.
    network_mode: Literal["MONITOR", "ALLOW_LIST"] = "MONITOR"
    allowed_networks: list[StrictStr] = Field(default_factory=list, max_length=64)
    restricted_apps: list[StrictStr] = Field(default_factory=list, max_length=64)
    restrict_browsers: StrictBool = False
    restricted_browsers: list[StrictStr] = Field(default_factory=list, max_length=16)
    block_usb_storage: StrictBool = False
    screenshot_on_violation: StrictBool = True

    @field_validator("allowed_networks")
    @classmethod
    def valid_networks(cls, values):
        from ipaddress import ip_network
        normalized = []
        for value in values:
            try:
                normalized.append(str(ip_network(value, strict=False)))
            except ValueError as exc:
                raise ValueError("Allowed networks must be IPv4 or IPv6 CIDR ranges") from exc
        return list(dict.fromkeys(normalized))

    @field_validator("restricted_apps", "restricted_browsers")
    @classmethod
    def valid_executable_names(cls, values):
        result = []
        for value in values:
            name = value.strip().casefold()
            if (not name or len(name) > 128 or "/" in name or "\\" in name
                    or not re.fullmatch(r"[a-z0-9_.-]+", name)):
                raise ValueError("Restrictions must use executable names such as app.exe")
            if not name.endswith(".exe"):
                name += ".exe"
            if name not in result:
                result.append(name)
        return result

    @model_validator(mode="after")
    def allow_list_needs_entries(self):
        if self.network_mode == "ALLOW_LIST" and not self.allowed_networks:
            raise ValueError("Allow-list network mode requires at least one CIDR range")
        # Store the executable match list with the policy, but let administrators
        # choose it through one supported toggle rather than entering process names.
        self.restricted_browsers = ["msedge.exe", "chrome.exe", "firefox.exe"] if self.restrict_browsers else []
        self.screenshot_on_violation = True
        return self


class ExamCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=160)
    room_id: UUID
    device_ids: list[UUID] = Field(min_length=1, max_length=250)
    starts_at: datetime
    ends_at: datetime
    policy: ExamPolicyIn = Field(default_factory=ExamPolicyIn)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value):
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("Exam title must contain printable characters")
        return value

    @model_validator(mode="after")
    def valid_schedule(self):
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("Exam schedule timestamps must include a timezone")
        if self.ends_at <= self.starts_at:
            raise ValueError("Exam end must be after its start")
        if len(set(self.device_ids)) != len(self.device_ids):
            raise ValueError("Each device may be selected once")
        return self


class BrowserProcessCountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+\.exe$")
    count: StrictInt = Field(ge=1, le=1000)


class ExamBrowserScanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scan_id: UUID
    browsers: list[BrowserProcessCountIn] = Field(max_length=8)


class ExamOut(BaseModel):
    id: UUID
    room_id: UUID
    room_name: str
    title: str
    starts_at: datetime
    ends_at: datetime
    status: Literal["SCHEDULED", "ACTIVE", "COMPLETED", "CANCELLED"]
    device_ids: list[UUID]
    policy: ExamPolicyIn
    created_at: datetime
    updated_at: datetime
    violations: int = 0


class RoomCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    grid_rows: int = Field(default=5, ge=1, le=100)
    grid_columns: int = Field(default=10, ge=1, le=100)


class RoomPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    grid_rows: int | None = Field(default=None, ge=1, le=100)
    grid_columns: int | None = Field(default=None, ge=1, le=100)


class RoomOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    description: str | None
    grid_rows: int
    grid_columns: int


class LabCameraCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    stream_uri: StrictStr = Field(min_length=10, max_length=2048)

    @field_validator("name")
    @classmethod
    def trim_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Camera name cannot be blank")
        return value

    @field_validator("stream_uri")
    @classmethod
    def validate_rtsp_uri(cls, value: str) -> str:
        value = value.strip()
        parsed = urlsplit(value)
        if parsed.scheme not in {"rtsp", "rtsps"} or not parsed.hostname or parsed.fragment or any(ord(ch) < 32 for ch in value):
            raise ValueError("Enter a valid RTSP or RTSPS camera stream URL")
        return value


class LabCameraPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    stream_uri: StrictStr | None = Field(default=None, min_length=10, max_length=2048)
    enabled: StrictBool | None = None

    @field_validator("name")
    @classmethod
    def trim_patch_name(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("Camera name cannot be blank")
        return value

    @field_validator("stream_uri")
    @classmethod
    def validate_patch_uri(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        parsed = urlsplit(value)
        if parsed.scheme not in {"rtsp", "rtsps"} or not parsed.hostname or parsed.fragment or any(ord(ch) < 32 for ch in value):
            raise ValueError("Enter a valid RTSP or RTSPS camera stream URL")
        return value


class LabCameraOut(BaseModel):
    id: UUID
    room_id: UUID
    room_name: str
    name: str
    enabled: bool
    state: str
    error_code: str | None
    last_frame_at: datetime | None
    stream_configured: bool = True


class LabCameraDetectionOut(BaseModel):
    id: UUID
    camera_id: UUID
    room_id: UUID
    camera_name: str
    room_name: str
    label: str
    count: int
    confidence: float
    occurred_at: datetime


class CellAssignment(BaseModel):
    device_id: UUID
    row: int = Field(ge=0)
    column: int = Field(ge=0)


class RoomLayout(BaseModel):
    rows: int = Field(ge=1, le=100)
    columns: int = Field(ge=1, le=100)
    assignments: list[CellAssignment] = Field(max_length=1000)

    @model_validator(mode="after")
    def cells_are_unique(self):
        cells = [(item.row, item.column) for item in self.assignments]
        devices = [item.device_id for item in self.assignments]
        if len(set(cells)) != len(cells):
            raise ValueError("Each grid cell may contain at most one device")
        if len(set(devices)) != len(devices):
            raise ValueError("A device may appear only once in a layout")
        return self

    @field_validator("assignments")
    @classmethod
    def bounded_assignments(cls, value):
        return value


class LayoutOut(BaseModel):
    room: RoomOut
    assignments: list[CellAssignment]


class TelemetryCPU(BaseModel):
    model_config = ConfigDict(extra="forbid")
    processor_name: str | None = Field(default=None, max_length=256)
    logical_processors: StrictInt = Field(ge=1, le=512)
    physical_cores: StrictInt | None = Field(default=None, ge=1, le=512)
    utilization_percent: FiniteFloat = Field(ge=0, le=100)

    @model_validator(mode="after")
    def physical_not_above_logical(self):
        if self.physical_cores is not None and self.physical_cores > self.logical_processors:
            raise ValueError("physical core count cannot exceed logical processor count")
        return self


class TelemetryMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    total_bytes: StrictInt = Field(ge=1, le=2**53)
    used_bytes: StrictInt = Field(ge=0, le=2**53)
    available_bytes: StrictInt = Field(ge=0, le=2**53)
    utilization_percent: FiniteFloat = Field(ge=0, le=100)

    @model_validator(mode="after")
    def counts_fit_total(self):
        if self.used_bytes > self.total_bytes or self.available_bytes > self.total_bytes:
            raise ValueError("memory byte counts cannot exceed total memory")
        return self


class TelemetryGPUAdapter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: StrictStr = Field(min_length=1, max_length=256)
    driver_version: StrictStr | None = Field(default=None, max_length=128)


class TelemetryGPU(BaseModel):
    model_config = ConfigDict(extra="forbid")
    utilization_percent: FiniteFloat | None = Field(default=None, ge=0, le=100)
    dedicated_memory_used_bytes: StrictInt | None = Field(default=None, ge=0, le=2**53)
    adapters: list[TelemetryGPUAdapter] = Field(default_factory=list, max_length=16)


class TelemetryPartition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device: str = Field(max_length=256)
    mountpoint: str = Field(max_length=1024)
    filesystem: str | None = Field(default=None, max_length=64)
    total_bytes: StrictInt = Field(ge=0, le=2**53)
    used_bytes: StrictInt = Field(ge=0, le=2**53)
    free_bytes: StrictInt = Field(ge=0, le=2**53)
    utilization_percent: FiniteFloat = Field(ge=0, le=100)

    @model_validator(mode="after")
    def counts_fit_total(self):
        if self.used_bytes > self.total_bytes or self.free_bytes > self.total_bytes:
            raise ValueError("partition byte counts cannot exceed total capacity")
        return self


class TelemetryOperatingSystem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    edition: str | None = Field(default=None, max_length=128)
    version: str | None = Field(default=None, max_length=128)
    build_number: str | None = Field(default=None, max_length=64)
    architecture: str = Field(min_length=1, max_length=64)
    hostname: str = Field(min_length=1, max_length=255)
    username: str | None = Field(default=None, max_length=256)
    agent_account: str | None = Field(default=None, max_length=256)

    @field_validator("username")
    @classmethod
    def username_is_printable(cls, value):
        if value is not None and (not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("Username must contain printable characters")
        return value

    @field_validator("agent_account")
    @classmethod
    def agent_account_is_printable(cls, value):
        if value is not None and (not value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("Agent account must contain printable characters")
        return value


class TelemetryNetworkInterface(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    status: str = Field(pattern=r"^(UP|DOWN|UNKNOWN)$")
    mac_address: str | None = Field(default=None, max_length=32)
    ipv4_addresses: list[IPv4Address] = Field(default_factory=list, max_length=32)
    ipv6_addresses: list[IPv6Address] = Field(default_factory=list, max_length=32)
    speed_mbps: FiniteFloat | None = Field(default=None, ge=0, le=10_000_000)


class LiveNetworkInterfacesResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    collected_at: datetime
    interfaces: list[TelemetryNetworkInterface] = Field(max_length=64)
    error_code: Literal["collection_failed"] | None = None


class LiveNetworkInterfacesOut(BaseModel):
    device_id: UUID
    collected_at: datetime
    interfaces: list[TelemetryNetworkInterface]
    error_code: Literal["collection_failed"] | None = None


class StorageVolumeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root: StrictStr = Field(min_length=1, max_length=1024)
    total_bytes: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)
    used_bytes: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)
    free_bytes: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)


class StorageEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: StrictStr = Field(min_length=1, max_length=1024)
    parent_path: StrictStr = Field(min_length=1, max_length=1024)
    volume_root: StrictStr = Field(min_length=1, max_length=1024)
    name: StrictStr = Field(min_length=1, max_length=256)
    size_bytes: StrictInt = Field(ge=0, le=2**63 - 1)
    depth: StrictInt = Field(ge=1, le=10)
    kind: Literal["DIRECTORY", "FILE"]
    quarantinable: StrictBool


class StorageQuarantineItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quarantine_id: UUID
    original_path: StrictStr = Field(min_length=1, max_length=1024)
    size_bytes: StrictInt = Field(ge=0, le=2**63 - 1)
    kind: Literal["DIRECTORY", "FILE"]
    quarantined_at: datetime


class StorageQuarantineCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scan_id: UUID
    path: StrictStr = Field(min_length=1, max_length=1024)


class StorageScanCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: StrictStr | None = Field(default=None, min_length=1, max_length=1024)
    # Accepted from stale dashboards during rollout; the server always selects OPTIMIZED.
    scan_approach: Literal["CURRENT", "OPTIMIZED"] | None = None


class StorageFolderScanCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scan_id: UUID
    path: StrictStr = Field(min_length=1, max_length=1024)
    # Accepted from stale dashboards during rollout; the server always selects OPTIMIZED.
    scan_approach: Literal["CURRENT", "OPTIMIZED"] | None = None


class StorageDownloadCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scan_id: UUID
    path: StrictStr = Field(min_length=1, max_length=1024)


class StorageDownloadChunkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    chunk_index: StrictInt = Field(ge=0, le=51_199)
    chunk_count: StrictInt = Field(ge=0, le=51_200)
    data: StrictStr = Field(min_length=1, max_length=710_000)


class StorageDownloadCompleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    chunk_count: StrictInt = Field(ge=0, le=51_200)
    size_bytes: StrictInt = Field(ge=0, le=25 * 1024 * 1024 * 1024)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


class StorageDownloadFailedIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    error_code: Literal[
        "file_too_large", "folder_too_large", "folder_too_many_files",
        "file_changed", "path_not_allowed", "path_not_found",
        "not_a_regular_file_or_directory", "request_expired",
        "storage_access_denied", "storage_file_busy", "storage_operation_failed",
    ]


class StorageFolderDownloadStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    uncompressed_size: StrictInt = Field(ge=0, le=2**63 - 1)
    file_count: StrictInt = Field(ge=0, le=2**31 - 1)


class StorageFolderDownloadChunkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    chunk_index: StrictInt = Field(ge=0, le=11_999)
    data: StrictStr = Field(min_length=1, max_length=710_000)


class StorageFolderDownloadCompleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    chunk_count: StrictInt = Field(ge=0, le=12_000)
    size_bytes: StrictInt = Field(ge=0, le=5 * 1024 * 1024 * 1024 + 128 * 1024 * 1024)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


class StorageRestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quarantine_id: UUID


class StoragePurgeCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quarantine_ids: list[UUID] = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def unique_quarantine_ids(self):
        if len(set(self.quarantine_ids)) != len(self.quarantine_ids):
            raise ValueError("Quarantine IDs must be unique")
        return self


class StoragePurgeResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quarantine_id: UUID
    status: Literal["PURGED", "FAILED"]
    result_code: Literal[
        "request_expired", "quarantine_not_found", "quarantine_path_invalid",
        "quarantine_purge_failed", "quarantine_index_write_failed",
        "quarantine_index_temp_cleanup_failed", "quarantine_index_invalid",
        "quarantine_index_unavailable", "path_not_allowed",
    ] | None = None

    @model_validator(mode="after")
    def status_matches_result(self):
        if (self.status == "PURGED") != (self.result_code is None):
            raise ValueError("Purge status and result code do not match")
        return self


class StorageOperationResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    action: Literal[
        "SCAN", "SCAN_FOLDER", "QUARANTINE", "LIST_QUARANTINE", "RESTORE", "PURGE",
    ]
    status: Literal["COMPLETE", "FAILED"]
    result_code: Literal[
        "no_fixed_volumes", "no_mounted_volumes", "path_not_allowed", "path_not_found",
        "not_a_regular_file_or_directory", "path_type_changed",
        "quarantine_index_unavailable", "quarantine_index_invalid", "invalid_request",
        "storage_state_unavailable",
        "quarantine_index_write_failed", "quarantine_index_temp_cleanup_failed",
        "quarantine_destination_exists", "quarantine_path_invalid", "quarantine_failed", "quarantine_not_found",
        "quarantine_purge_failed",
        "restore_target_exists", "restore_failed", "request_expired",
        "storage_operation_failed", "storage_result_too_large",
        "storage_cache_unavailable", "storage_cache_invalid",
        "storage_cache_write_failed",
    ] | None = None
    collected_at: datetime
    volumes: list[StorageVolumeIn] = Field(default_factory=list, max_length=64)
    entries: list[StorageEntryIn] = Field(default_factory=list, max_length=20)
    quarantine_items: list[StorageQuarantineItemIn] = Field(default_factory=list, max_length=20)
    purge_results: list[StoragePurgeResultIn] = Field(default_factory=list, max_length=20)
    quarantine_id: UUID | None = None
    original_path: StrictStr | None = Field(default=None, max_length=1024)
    size_bytes: StrictInt | None = Field(default=None, ge=0, le=2**63 - 1)
    kind: Literal["DIRECTORY", "FILE"] | None = None
    quarantined_at: datetime | None = None
    truncated: StrictBool = False
    partial: StrictBool = False
    scanned_paths: list[StrictStr] = Field(default_factory=list, max_length=32)
    scan_approach: Literal["CURRENT", "OPTIMIZED"] = "OPTIMIZED"
    duration_ms: StrictInt | None = Field(default=None, ge=0)
    batch_index: StrictInt = Field(default=0, ge=0, le=999)
    batch_count: StrictInt = Field(default=1, ge=1, le=1000)

    @model_validator(mode="after")
    def batch_and_action_fields_match(self):
        if self.batch_index >= self.batch_count:
            raise ValueError("Storage result batch index exceeds batch count")
        if (self.status == "COMPLETE") != (self.result_code is None):
            raise ValueError("Storage result status and result code do not match")
        if self.action not in {"SCAN", "SCAN_FOLDER"} and (self.volumes or self.entries):
            raise ValueError("Only storage scans can include volumes or folders")
        if (self.action not in {"SCAN", "SCAN_FOLDER"} and self.scanned_paths
                or any(not path or len(path) > 1024 for path in self.scanned_paths)):
            raise ValueError("Only storage scans can include scanned paths")
        if self.batch_index != 0 and self.scanned_paths:
            raise ValueError("Only the first storage batch can include scanned paths")
        if self.action != "LIST_QUARANTINE" and self.quarantine_items:
            raise ValueError("Only quarantine listings can include quarantine items")
        if self.action != "PURGE" and self.purge_results:
            raise ValueError("Only purge operations can include purge results")
        if self.action == "PURGE" and self.status == "COMPLETE" and not self.purge_results:
            raise ValueError("Completed purge operations require per-item results")
        if self.action not in {"QUARANTINE", "RESTORE"} and (
                self.quarantine_id is not None or self.original_path is not None
                or self.size_bytes is not None or self.kind is not None
                or self.quarantined_at is not None):
            raise ValueError("Only quarantine operations can include a target result")
        if (self.status == "COMPLETE" and self.action in {"QUARANTINE", "RESTORE"}
                and (self.quarantine_id is None or self.original_path is None
                     or self.size_bytes is None or self.kind is None)):
            raise ValueError("Completed quarantine operations require a target result")
        if self.status == "COMPLETE" and self.action == "QUARANTINE" and self.quarantined_at is None:
            raise ValueError("Completed quarantine operations require a timestamp")
        if self.action == "RESTORE" and self.quarantined_at is not None:
            raise ValueError("Restore results cannot include a quarantine timestamp")
        return self


class DeviceShutdownResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    error_code: Literal["shutdown_unavailable", "shutdown_failed"] | None = None

    @model_validator(mode="after")
    def status_matches_error(self):
        if (self.status == "ACCEPTED") != (self.error_code is None):
            raise ValueError("Shutdown status and error code do not match")
        return self


class DeviceShutdownOut(BaseModel):
    request_id: UUID
    device_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    scheduled_for: datetime | None = None
    error_code: Literal["shutdown_unavailable", "shutdown_failed"] | None = None


class DeviceRestartResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    error_code: Literal["restart_unavailable", "restart_failed"] | None = None

    @model_validator(mode="after")
    def status_matches_error(self):
        if (self.status == "ACCEPTED") != (self.error_code is None):
            raise ValueError("Restart status and error code do not match")
        return self


class DeviceRestartOut(BaseModel):
    request_id: UUID
    device_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    scheduled_for: datetime | None = None
    error_code: Literal["restart_unavailable", "restart_failed"] | None = None


class DeviceLockResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    error_code: Literal["lock_unavailable", "lock_failed"] | None = None

    @model_validator(mode="after")
    def status_matches_error(self):
        if (self.status == "ACCEPTED") != (self.error_code is None):
            raise ValueError("Lock status and error code do not match")
        return self


class DeviceLockOut(BaseModel):
    request_id: UUID
    device_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    error_code: Literal["lock_unavailable", "lock_failed"] | None = None


class DeviceUnlockResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    error_code: Literal[
        "unlock_unavailable", "unlock_failed", "unlock_requires_user_authentication",
    ] | None = None

    @model_validator(mode="after")
    def status_matches_error(self):
        if (self.status == "ACCEPTED") != (self.error_code is None):
            raise ValueError("Unlock status and error code do not match")
        return self


class DeviceUnlockOut(BaseModel):
    request_id: UUID
    device_id: UUID
    status: Literal["ACCEPTED", "FAILED"]
    error_code: Literal[
        "unlock_unavailable", "unlock_failed", "unlock_requires_user_authentication",
    ] | None = None


class FileUploadOut(BaseModel):
    id: UUID | None
    original_filename: str
    file_size: int | None
    uploaded_at: datetime | None
    expires_at: datetime | None
    uploaded_by: str | None = None
    agent_version: str | None = None
    status: Literal["UPLOADED", "FAILED", "EXPIRED", "DELETED"]
    error_code: str | None = None
    message: str | None = None


class FileUploadSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: StrictStr = Field(min_length=1, max_length=255)
    file_size: StrictInt = Field(ge=0, le=2**63 - 1)


class FileDeliveryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_ids: list[UUID] = Field(min_length=1, max_length=50)
    purpose: Literal["FILE", "AGENT_UPDATE"] = "FILE"

    @model_validator(mode="after")
    def unique_devices(self):
        if len(set(self.device_ids)) != len(self.device_ids):
            raise ValueError("Device targets must be unique")
        return self


class FileDeliveryOut(BaseModel):
    id: UUID
    file_upload_id: UUID
    device_id: UUID
    device_name: str
    purpose: Literal["FILE", "AGENT_UPDATE"]
    target_version: str | None
    status: Literal["PENDING", "TRANSFERRING", "DELIVERED", "FAILED", "EXPIRED"]
    attempts: int
    result_code: str | None
    target_path: str | None
    created_at: datetime
    expires_at: datetime
    completed_at: datetime | None


class FileDeliveryResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delivery_id: UUID
    status: Literal["DELIVERED", "FAILED"]
    result_code: str | None = Field(default=None, max_length=64)
    target_path: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def result_matches_status(self):
        if self.status == "DELIVERED" and (not self.target_path or self.result_code is not None):
            raise ValueError("Successful delivery requires a path and no error code")
        if self.status == "FAILED" and (self.target_path is not None or not self.result_code):
            raise ValueError("Failed delivery requires an error code and no path")
        return self


class TelemetryNetworkConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_at: datetime
    direction: Literal["INCOMING", "OUTGOING", "UNKNOWN"]
    protocol: Literal["TCP", "UDP", "ICMP"]
    local_ip: IPv4Address | IPv6Address
    local_port: StrictInt = Field(ge=0, le=65535)
    remote_ip: IPv4Address | IPv6Address | None = None
    remote_port: StrictInt | None = Field(default=None, ge=0, le=65535)
    interface: StrictStr = Field(min_length=1, max_length=128)
    state: StrictStr = Field(min_length=1, max_length=32)

    @field_validator("observed_at")
    @classmethod
    def timestamp_has_timezone(cls, value):
        if value.tzinfo is None:
            raise ValueError("Network connection timestamp must include a timezone")
        return value


class WfpConnectionEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_record_id: StrictInt = Field(ge=1, le=2**63 - 1)
    event_id: Literal[5152, 5156, 5157]
    event_time: datetime
    event_kind: Literal["PACKET_BLOCKED", "CONNECTION_ALLOWED", "CONNECTION_BLOCKED"]
    direction: Literal["INCOMING", "OUTGOING", "UNKNOWN"]
    protocol: Literal["TCP", "UDP", "ICMP", "OTHER"]
    protocol_number: StrictInt = Field(ge=0, le=255)
    source_ip: IPv4Address | IPv6Address
    source_port: StrictInt | None = Field(default=None, ge=0, le=65535)
    destination_ip: IPv4Address | IPv6Address
    destination_port: StrictInt | None = Field(default=None, ge=0, le=65535)
    process_id: StrictInt | None = Field(default=None, ge=0, le=4_294_967_295)
    process_path: StrictStr | None = Field(default=None, max_length=1024)

    @model_validator(mode="after")
    def event_fields_are_consistent(self):
        if self.event_time.tzinfo is None:
            raise ValueError("WFP event timestamp must include a timezone")
        expected = {5152: "PACKET_BLOCKED", 5156: "CONNECTION_ALLOWED", 5157: "CONNECTION_BLOCKED"}[self.event_id]
        if self.event_kind != expected:
            raise ValueError("WFP event kind does not match event ID")
        return self


class WfpEventBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    log_generation: UUID
    cursor_record_id: StrictInt = Field(ge=0, le=2**63 - 1)
    status: Literal["STARTING", "ACTIVE", "GAP", "UNAVAILABLE"]
    gap_reason: Literal["CURSOR_INVALID", "SECURITY_LOG_CLEARED", "SECURITY_LOG_ROLLOVER"] | None = None
    error_code: StrictStr | None = Field(default=None, max_length=64, pattern=r"^[A-Z0-9_:-]+$")
    events: list[WfpConnectionEventIn] = Field(default_factory=list, max_length=25)

    @model_validator(mode="after")
    def cursor_covers_events(self):
        ids = [event.event_record_id for event in self.events]
        if ids != sorted(set(ids)) or (ids and self.cursor_record_id < ids[-1]):
            raise ValueError("WFP event IDs must be unique, ordered, and covered by the cursor")
        if self.status == "GAP" and self.gap_reason is None:
            raise ValueError("WFP gaps require a reason")
        return self


class PeripheralEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_key: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    name: StrictStr = Field(min_length=1, max_length=256)
    category: Literal["EXTERNAL_DRIVE", "USB_PERIPHERAL", "INPUT_DEVICE", "BLUETOOTH",
                      "CAMERA_OR_SCANNER", "PRINTER", "MODEM"]
    is_storage: StrictBool

    @field_validator("name")
    @classmethod
    def printable_name(cls, value):
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Peripheral name must contain printable characters")
        return value


class PeripheralSnapshotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collected_at: datetime
    peripherals: list[PeripheralEntryIn] = Field(max_length=256)

    @model_validator(mode="after")
    def valid_snapshot(self):
        if self.collected_at.tzinfo is None:
            raise ValueError("Peripheral snapshot timestamp must include a timezone")
        keys = [item.device_key for item in self.peripherals]
        if len(set(keys)) != len(keys):
            raise ValueError("Peripheral snapshot keys must be unique")
        return self


class TelemetrySnapshotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collected_at: datetime
    cpu: TelemetryCPU
    memory: TelemetryMemory
    gpu: TelemetryGPU = Field(default_factory=TelemetryGPU)
    storage_partitions: list[TelemetryPartition] = Field(max_length=64)
    operating_system: TelemetryOperatingSystem
    boot_time: datetime
    uptime_seconds: FiniteFloat = Field(ge=0, le=2**53)
    network_interfaces: list[TelemetryNetworkInterface] = Field(max_length=64)
    network_connections: list[TelemetryNetworkConnection] | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def timestamps_have_timezone(self):
        if self.collected_at.tzinfo is None or self.boot_time.tzinfo is None:
            raise ValueError("telemetry timestamps must include a timezone")
        return self


class SoftwareInventoryEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_key: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    name: StrictStr = Field(min_length=1, max_length=256)
    version: StrictStr | None = Field(default=None, max_length=128)
    publisher: StrictStr | None = Field(default=None, max_length=256)
    architecture: StrictStr = Field(min_length=1, max_length=32)
    install_date: StrictStr | None = Field(default=None, max_length=10, pattern=r"^\d{4}-\d{2}-\d{2}$")
    install_location: StrictStr | None = Field(default=None, max_length=1024)
    package_id: StrictStr | None = Field(default=None, max_length=256)
    source: Literal["WINDOWS_REGISTRY", "WINGET", "CHOCO"]
    discovery_sources: list[Literal["WINDOWS_REGISTRY", "WINGET", "CHOCO"]] = Field(default_factory=list, max_length=3)
    installation_scope: Literal["MACHINE", "USER", "UNKNOWN"]
    uninstaller_type: Literal["MSI", "EXE"] | None = None
    silent_uninstaller_available: StrictBool = False

    @field_validator("install_date")
    @classmethod
    def valid_install_date(cls, value):
        if value is not None:
            date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def registry_uninstaller_metadata(self):
        if (self.uninstaller_type is not None
                and (self.source not in {"WINDOWS_REGISTRY", "WINGET"}
                     or (self.source != "WINDOWS_REGISTRY"
                         and "WINDOWS_REGISTRY" not in self.discovery_sources)
                     or self.installation_scope == "UNKNOWN")):
            raise ValueError("uninstaller metadata requires a scoped registry entry")
        if (self.silent_uninstaller_available
                and (self.source not in {"WINDOWS_REGISTRY", "WINGET"}
                     or (self.source != "WINDOWS_REGISTRY"
                         and "WINDOWS_REGISTRY" not in self.discovery_sources)
                     or self.uninstaller_type not in {"MSI", "EXE"}
                     or self.installation_scope != "MACHINE")):
            raise ValueError("silent uninstall requires a supported machine-scope registry entry")
        return self


class SoftwareInventoryBatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_id: UUID
    request_id: UUID | None = None
    job_id: UUID | None = None
    inventory_version: StrictInt = Field(ge=1, le=1)
    started_at: datetime
    batch_index: StrictInt = Field(ge=0, le=255)
    batch_count: StrictInt = Field(ge=1, le=256)
    collection_status: Literal["COMPLETE", "PARTIAL"]
    inventory_digest: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    unchanged: StrictBool = False
    errors: list[StrictStr] = Field(default_factory=list, max_length=20)
    entries: list[SoftwareInventoryEntryIn] = Field(default_factory=list, max_length=100)

    @field_validator("errors")
    @classmethod
    def safe_error_codes(cls, values):
        if any(len(value) > 160 or not re.fullmatch(r"[a-z0-9_:-]+", value) for value in values):
            raise ValueError("inventory errors must be bounded diagnostic codes")
        return values

    @model_validator(mode="after")
    def batch_metadata_is_consistent(self):
        if self.started_at.tzinfo is None:
            raise ValueError("inventory start time must include a timezone")
        if self.batch_index >= self.batch_count:
            raise ValueError("batch index must be less than batch count")
        keys = [entry.entry_key for entry in self.entries]
        if len(keys) != len(set(keys)):
            raise ValueError("a batch cannot contain duplicate entries")
        if self.unchanged and (self.batch_count != 1 or self.batch_index != 0 or self.entries or self.errors
                               or self.job_id is not None or self.collection_status != "COMPLETE"):
            raise ValueError("unchanged inventory must be one empty complete batch")
        return self


class SoftwareDiscoveryResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    version: StrictStr | None = Field(default=None, max_length=64)
    output: StrictStr = Field(default="", max_length=56 * 1024)
    error_code: Literal[
        "winget_unavailable", "winget_timeout", "winget_execution_failed",
        "winget_output_too_large", "winget_command_failed",
    ] | None = None


class SoftwareCatalogPackageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: StrictStr = Field(min_length=1, max_length=256)
    package_id: StrictStr = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
    package_manager: Literal["WINGET", "GUI"]
    publisher: StrictStr | None = Field(default=None, max_length=256)
    description: StrictStr | None = Field(default=None, max_length=1000)
    version_policy: Literal["LATEST", "PINNED", "SELECTABLE"] = "LATEST"
    approved_version: StrictStr | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
    supported_scopes: list[Literal["MACHINE", "USER"]] = Field(min_length=1, max_length=2)
    installer_file_id: UUID | None = None

    @model_validator(mode="after")
    def validate_package_policy(self):
        if len(self.supported_scopes) != len(set(self.supported_scopes)):
            raise ValueError("supported scopes must be unique")
        if self.version_policy == "PINNED" and not self.approved_version:
            raise ValueError("pinned packages require an approved version")
        if self.version_policy != "PINNED" and self.approved_version is not None:
            raise ValueError("only pinned packages can set an approved version")
        if self.package_manager == "GUI" and self.installer_file_id is None:
            raise ValueError("GUI packages must reference an uploaded installer")
        if self.package_manager != "GUI" and self.installer_file_id is not None:
            raise ValueError("only GUI packages can reference an uploaded installer")
        return self


class WingetCatalogImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    package_id: StrictStr = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
    source: StrictStr = Field(default="winget", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    discovery_id: UUID | None = None
    supported_scopes: list[Literal["MACHINE", "USER"]] = Field(default_factory=lambda: ["MACHINE"], min_length=1, max_length=2)

    @model_validator(mode="after")
    def unique_scopes(self):
        if len(self.supported_scopes) != len(set(self.supported_scopes)):
            raise ValueError("supported scopes must be unique")
        return self


class SoftwareJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["INSTALL", "UNINSTALL"]
    uninstall_method: Literal["WINGET", "SILENT", "GUI"] | None = None
    catalog_package_id: UUID | None = None
    installer_file_id: UUID | None = None
    package_manager: Literal["WINGET"] | None = None
    package_id: StrictStr | None = Field(default=None, min_length=1, max_length=256,
                                           pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
    discovery_id: UUID | None = None
    source: StrictStr | None = Field(default=None, min_length=1, max_length=64,
                                     pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    installation_scope: Literal["MACHINE", "USER"] = "MACHINE"
    version: StrictStr | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
    inventory_item_id: UUID | None = None
    expires_in_seconds: StrictInt = Field(default=1800, ge=60, le=86400)

    @model_validator(mode="after")
    def action_parameters_match(self):
        if self.action == "INSTALL":
            if self.uninstall_method is not None:
                raise ValueError("uninstall method is only valid for uninstall jobs")
            if self.inventory_item_id is not None:
                raise ValueError("install jobs cannot specify an inventory item")
            direct_fields = (self.package_manager, self.package_id, self.source)
            if self.installer_file_id is not None:
                if (self.catalog_package_id is not None or any(value is not None for value in direct_fields)
                        or self.version is not None or self.discovery_id is not None):
                    raise ValueError("uploaded installers cannot be combined with catalog or WinGet fields")
            elif self.catalog_package_id is None and any(value is None for value in direct_fields):
                raise ValueError("install jobs require a catalog package or a complete direct WinGet identity")
            if self.catalog_package_id is not None and (self.installer_file_id is not None
                    or any(value is not None for value in direct_fields) or self.discovery_id is not None):
                raise ValueError("catalog and direct package identities cannot be combined")
            if self.discovery_id is not None and self.package_id is None:
                raise ValueError("discovery identity requires a direct WinGet package")
            if self.source is not None and self.source.casefold() != "winget":
                raise ValueError("direct WinGet jobs must use the winget source")
        if self.action == "UNINSTALL":
            if self.inventory_item_id is None or self.version is not None or self.installer_file_id is not None:
                raise ValueError("uninstall jobs require an inventory item and do not accept a version")
            if any(value is not None for value in (self.package_manager, self.package_id, self.source, self.discovery_id)):
                raise ValueError("uninstall identity is derived from the selected inventory item")
        return self


class GuiInteractionAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sequence: StrictInt = Field(ge=1, le=250)
    control_id: StrictStr = Field(min_length=1, max_length=96)
    control_type: Literal["Button", "CheckBox", "RadioButton", "Edit"]
    text: StrictStr = Field(max_length=500)
    current_state: Literal[
        "enabled", "disabled", "checked", "unchecked", "indeterminate",
        "selected", "not selected", "unknown",
    ]
    action: Literal["none", "click", "set_state", "select", "set_text"]
    desired_state: Literal["checked", "unchecked", "selected"] | None = None
    text_value: StrictStr | None = Field(default=None, max_length=2048)

    @model_validator(mode="after")
    def action_matches_control(self):
        if self.control_type == "Button":
            if (self.action not in {"none", "click"} or self.desired_state is not None
                    or self.text_value is not None):
                raise ValueError("button actions must be none or click")
            if self.current_state != "enabled" and self.action != "none":
                raise ValueError("disabled buttons cannot be activated")
        elif self.control_type == "CheckBox":
            if self.action not in {"none", "set_state"} or self.text_value is not None:
                raise ValueError("checkbox actions must set their state")
            if self.action == "set_state" and self.desired_state not in {"checked", "unchecked"}:
                raise ValueError("checkbox actions require a checked or unchecked state")
            if self.action == "none" and self.desired_state is not None:
                raise ValueError("inactive checkbox actions cannot set a state")
        elif self.control_type == "RadioButton":
            if self.action not in {"none", "select"} or self.text_value is not None:
                raise ValueError("radio actions must select an option")
            if self.action == "select" and self.desired_state != "selected":
                raise ValueError("radio actions must select the option")
            if self.action == "none" and self.desired_state is not None:
                raise ValueError("inactive radio actions cannot set a state")
        else:
            if self.action not in {"none", "set_text"} or self.desired_state is not None:
                raise ValueError("edit actions must set text")
            if (self.action == "set_text") != (self.text_value is not None):
                raise ValueError("text actions require an explicit value")
            if self.action == "set_text" and self.current_state != "enabled":
                raise ValueError("disabled edit controls cannot receive text")
            if self.text_value is not None and "\x00" in self.text_value:
                raise ValueError("text values cannot contain null characters")
            if self.action == "none" and self.text_value is not None:
                raise ValueError("inactive edit actions cannot set text")
        return self


class GuiActionKnowledgeUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    status: Literal["approved"]
    ui_signature: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    interaction_sequence: list[GuiInteractionAction] = Field(max_length=250)
    expected_transition: StrictBool

    @model_validator(mode="after")
    def cache_cannot_store_text_entry(self):
        if any(item.control_type == "Edit" or item.action == "set_text"
               for item in self.interaction_sequence):
            raise ValueError("text entry actions cannot be stored in the GUI cache")
        return self


def _validate_gui_snapshot_tree(component_tree: dict) -> None:
    stack = [(component_tree, 0)]
    count = 0
    while stack:
        component, depth = stack.pop()
        count += 1
        if count > 1000 or depth > 20:
            raise ValueError("GUI snapshot component tree exceeds its limits")
        children = component.get("children", [])
        if not isinstance(children, list) or any(not isinstance(child, dict) for child in children):
            raise ValueError("GUI snapshot component children are invalid")
        stack.extend((child, depth + 1) for child in children)


class GuiObservationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: UUID
    session_id: UUID
    capture_id: StrictStr = Field(min_length=1, max_length=64)
    installer_identity: dict[StrictStr, StrictStr | None]
    snapshot: dict[str, Any]
    reason: Literal["unfamiliar_ui", "validation_failed", "waiting_idle"]

    @model_validator(mode="after")
    def snapshot_is_bounded(self):
        if len(json.dumps(self.snapshot, separators=(",", ":"), ensure_ascii=True).encode("utf-8")) > 48 * 1024:
            raise ValueError("GUI snapshot exceeds the size limit")
        tree = self.snapshot.get("component_tree")
        if not isinstance(tree, dict):
            raise ValueError("GUI snapshot requires a component tree")
        _validate_gui_snapshot_tree(tree)
        identity = self.installer_identity
        allowed = {"operation", "package_id", "display_name", "publisher", "version",
                   "filename", "sha256", "entry_key", "architecture",
                   "installation_scope", "uninstaller_type"}
        if set(identity) - allowed:
            raise ValueError("GUI snapshot contains unsupported identity fields")
        operation = identity.get("operation", "INSTALL")
        if operation == "INSTALL":
            filename = identity.get("filename")
            digest = identity.get("sha256")
            if (not filename or not re.fullmatch(r"[0-9a-f]{64}", digest or "")):
                raise ValueError("GUI snapshot requires a verified installer identity")
        elif operation == "UNINSTALL":
            if (not identity.get("display_name")
                    or not re.fullmatch(r"[0-9a-f]{64}", identity.get("entry_key") or "")
                    or identity.get("package_id") != identity.get("entry_key")
                    or identity.get("installation_scope") not in {"MACHINE", "USER"}
                    or identity.get("uninstaller_type") not in {"MSI", "EXE"}
                    or not re.fullmatch(r"[0-9a-f]{64}", identity.get("sha256") or "")):
                raise ValueError("GUI snapshot requires an exact registry uninstall identity")
        else:
            raise ValueError("GUI snapshot requires a supported software operation")
        return self


class GuiInteractionDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1, 2]
    request_id: UUID
    job_id: UUID
    session_id: UUID
    capture_id: StrictStr = Field(min_length=1, max_length=64)
    ui_signature: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    interaction_sequence: list[GuiInteractionAction] = Field(max_length=250)
    expected_transition: StrictBool
    status: Literal["approved", "manual", "ignored"]

    @model_validator(mode="after")
    def transition_matches_actions(self):
        if (any(item.control_type == "Edit" for item in self.interaction_sequence)
                and self.schema_version != 2):
            raise ValueError("editable text controls require GUI interaction schema version 2")
        if sum(len((item.text_value or "").encode("utf-8"))
               for item in self.interaction_sequence) > 8192:
            raise ValueError("combined text input exceeds its size limit")
        if any(item.control_type == "Button" and item.action == "click"
               for item in self.interaction_sequence) and not self.expected_transition:
            raise ValueError("button clicks require transition validation")
        if self.status in {"manual", "ignored"} and (
                self.expected_transition
                or any(item.action != "none" for item in self.interaction_sequence)):
            raise ValueError("manual and ignored decisions cannot include automated actions")
        return self


class GuiActionResultIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: UUID
    request_id: UUID | None = None
    session_id: UUID | None = None
    fingerprint: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    success: StrictBool
    expected_transition: StrictBool
    post_snapshot: dict[str, Any] | None = None
    error_code: StrictStr | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_:-]+$")

    @model_validator(mode="after")
    def post_snapshot_is_bounded(self):
        if self.post_snapshot is not None:
            encoded = json.dumps(
                self.post_snapshot, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
            if len(encoded) > 48 * 1024:
                raise ValueError("GUI post-action snapshot exceeds the size limit")
            if not isinstance(self.post_snapshot.get("component_tree"), dict):
                raise ValueError("GUI post-action snapshot requires a component tree")
            _validate_gui_snapshot_tree(self.post_snapshot["component_tree"])
        return self


class SoftwareJobEventIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: UUID
    progress_percent: StrictInt | None = Field(default=None, ge=0, le=100)
    progress_message: StrictStr | None = Field(default=None, max_length=256)
    result_code: StrictStr | None = Field(default=None, max_length=64, pattern=r"^[a-z0-9_:-]+$")
    result_summary: StrictStr | None = Field(default=None, max_length=1000)
    error_message: StrictStr | None = Field(default=None, max_length=500)

