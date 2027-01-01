export type Role = "VIEWER" | "OPERATOR" | "LAB_ADMIN" | "SUPER_ADMIN";
export interface Admin {
  id: string;
  username: string;
  role: Role;
}
export interface Device {
  id: string;
  assigned_name: string | null;
  hostname: string;
  enrollment_state: string;
  enabled: boolean;
  agent_version: string | null;
}
export type TerminalShell = "POWERSHELL" | "CMD";
export type TerminalExecutionMode = "CURRENT" | "ELEVATED";
export interface TerminalSession {
  id: string;
  device_id: string;
  device_label: string;
  shell: TerminalShell;
  execution_mode: TerminalExecutionMode;
  reason: string | null;
  status: string;
  created_at: string;
  expires_at: string | null;
  identity: string | null;
  pid: number | null;
  error_code: string | null;
  exit_code: number | null;
}
export interface TerminalSessionOutput extends TerminalSession {
  output: string;
  cursor: number;
  truncated: boolean;
}
export interface DeviceStatus {
  device_id: string;
  agent_state: string;
  network_state: string;
  last_heartbeat_at: string | null;
  last_seen_at: string | null;
  changed_at: string;
  connected: boolean;
}
export interface RdpAccessRequest {
  id: string;
  device_id: string;
  hostname: string;
  username?: string | null;
  status: "PENDING" | "READY" | "FAILED" | "EXPIRED";
  error_code: string | null;
  created_at: string;
  expires_at: string;
  access_expires_at: string;
}
export interface ScreenshotCapture {
  id: string;
  device_id: string;
  device_name: string;
  status: "PENDING" | "READY" | "FAILED" | "EXPIRED";
  error_code: string | null;
  image_size_bytes: number | null;
  created_at: string;
  captured_at: string | null;
  expires_at: string;
  sha256: string | null;
}
export interface DeviceProcessEntry {
  pid: number;
  name: string;
  username: string | null;
  executable_path: string | null;
  cpu_percent: number | null;
  memory_bytes: number | null;
  created_at_us: number | null;
}
export type ProcessOperation = "LIST" | "TERMINATE" | "KILL";
export interface DeviceProcessRequest {
  id: string;
  device_id: string;
  operation: ProcessOperation;
  status: "PENDING" | "COMPLETE" | "FAILED" | "EXPIRED";
  target_pid: number | null;
  target_created_at_us: number | null;
  result_code: string | null;
  processes: DeviceProcessEntry[] | null;
  created_at: string;
  expires_at: string;
  completed_at: string | null;
}
export interface TelemetryPartition {
  device: string;
  mountpoint: string;
  filesystem: string | null;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  utilization_percent: number;
}
export interface TelemetryGPU {
  utilization_percent: number | null;
  dedicated_memory_used_bytes: number | null;
  adapters: Array<{
    name: string;
    driver_version: string | null;
  }>;
}
export interface StorageVolume {
  root: string;
  total_bytes: number | null;
  used_bytes: number | null;
  free_bytes: number | null;
}
export interface StorageEntry {
  path: string;
  parent_path: string;
  volume_root: string;
  name: string;
  size_bytes: number;
  depth: number;
  kind: "DIRECTORY" | "FILE";
  quarantinable: boolean;
}
export interface StorageQuarantineItem {
  quarantine_id: string;
  original_path: string;
  size_bytes: number;
  kind: "DIRECTORY" | "FILE";
  quarantined_at: string;
}
export interface StoragePurgeResult {
  quarantine_id: string;
  status: "PURGED" | "FAILED";
  result_code: string | null;
}
export type StorageOperation = "SCAN" | "SCAN_FOLDER" | "QUARANTINE" | "LIST_QUARANTINE" | "RESTORE" | "PURGE";
export interface StorageOperationResponse {
  request_id: string;
  device_id: string;
  action: StorageOperation;
  status: "COMPLETE" | "FAILED";
  result_code: string | null;
  collected_at: string;
  volumes: StorageVolume[];
  entries: StorageEntry[];
  quarantine_items: StorageQuarantineItem[];
  purge_results: StoragePurgeResult[];
  quarantine_id: string | null;
  original_path: string | null;
  size_bytes: number | null;
  kind: "DIRECTORY" | "FILE" | null;
  quarantined_at: string | null;
  truncated: boolean;
  partial: boolean;
  scanned_paths?: string[];
  scan_approach: "CURRENT" | "OPTIMIZED";
  duration_ms: number | null;
  batch_index: number;
  batch_count: number;
  scan_id?: string;
}
export interface TelemetryInterface {
  name: string;
  status: "UP" | "DOWN" | "UNKNOWN";
  mac_address: string | null;
  ipv4_addresses: string[];
  ipv6_addresses: string[];
  speed_mbps: number | null;
}
export interface LiveNetworkInterfacesResponse {
  device_id: string;
  collected_at: string;
  interfaces: TelemetryInterface[];
  error_code: "collection_failed" | null;
}

export interface DeviceShutdownResponse {
  request_id: string;
  device_id: string;
  status: "ACCEPTED" | "FAILED";
  scheduled_for: string | null;
  error_code: "shutdown_unavailable" | "shutdown_failed" | null;
}
export interface DeviceRestartResponse {
  request_id: string;
  device_id: string;
  status: "ACCEPTED" | "FAILED";
  scheduled_for: string | null;
  error_code: "restart_unavailable" | "restart_failed" | null;
}
export interface DeviceLockResponse {
  request_id: string;
  device_id: string;
  status: "ACCEPTED" | "FAILED";
  error_code: "lock_unavailable" | "lock_failed" | null;
}
export interface DeviceUnlockResponse {
  request_id: string;
  device_id: string;
  status: "ACCEPTED" | "FAILED";
  error_code: "unlock_unavailable" | "unlock_failed" | "unlock_requires_user_authentication" | null;
}
export interface FileUploadRecord {
  id: string;
  original_filename: string;
  file_size: number;
  uploaded_at: string;
  expires_at: string;
  uploaded_by: string | null;
  agent_version: string | null;
  status: "UPLOADED" | "EXPIRED" | "DELETED";
  error_code: string | null;
  message: string | null;
}
export interface FileDeliveryRecord {
  id: string;
  file_upload_id: string;
  device_id: string;
  device_name: string;
  purpose: "FILE" | "AGENT_UPDATE";
  target_version: string | null;
  status: "PENDING" | "TRANSFERRING" | "DELIVERED" | "FAILED" | "EXPIRED";
  attempts: number;
  result_code: string | null;
  target_path: string | null;
  created_at: string;
  expires_at: string;
  completed_at: string | null;
}
export interface TelemetryNetworkConnection {
  observed_at: string;
  direction: "INCOMING" | "OUTGOING" | "UNKNOWN";
  protocol: "TCP" | "UDP" | "ICMP";
  local_ip: string;
  local_port: number;
  remote_ip: string | null;
  remote_port: number | null;
  interface: string;
  state: string;
}
export interface WfpNetworkEvent {
  id: string; device_id: string; device_name: string; log_generation: string;
  event_record_id: number; event_id: number; event_time: string;
  event_kind: "PACKET_BLOCKED" | "CONNECTION_ALLOWED" | "CONNECTION_BLOCKED";
  direction: "INCOMING" | "OUTGOING" | "UNKNOWN";
  protocol: "TCP" | "UDP" | "ICMP" | "OTHER"; protocol_number: number;
  source_ip: string; source_port: number | null; destination_ip: string;
  destination_port: number | null; remote_ip: string; process_id: number | null;
  process_path: string | null; source: "WFP_EVENT";
  organization: { asn?: string; as_name?: string; as_domain?: string; country?: string } | null;
}
export interface WfpMonitoringState {
  device_id: string; device_name: string; status: "STARTING" | "ACTIVE" | "GAP" | "UNAVAILABLE";
  gap_reason: string | null; error_code: string | null; cursor_record_id: number; updated_at: string;
  stale: boolean;
}
export interface WfpNetworkEventsResponse {
  events: WfpNetworkEvent[]; total: number; limit: number; offset: number;
  monitoring: WfpMonitoringState[]; show_full_info: boolean; lookups_enabled: boolean;
}
export interface PublicNetworkConnection extends Omit<TelemetryNetworkConnection, "local_ip" | "remote_ip"> {
  device_id: string;
  device_name: string;
  remote_ip: string;
  organization: {
    asn: string | null;
    as_name: string | null;
    as_domain: string | null;
    country: string | null;
    country_code: string | null;
  } | null;
}
export interface NetworkConnectionsResponse {
  connections: PublicNetworkConnection[];
  lookups_enabled: boolean;
  public_ip_count: number;
}
export interface TelemetrySnapshot {
  collected_at: string;
  received_at: string;
  cpu: {
    processor_name: string | null;
    logical_processors: number;
    physical_cores: number | null;
    utilization_percent: number;
  };
  memory: {
    total_bytes: number;
    used_bytes: number;
    available_bytes: number;
    utilization_percent: number;
  };
  gpu?: TelemetryGPU;
  storage_partitions: TelemetryPartition[];
  operating_system: {
    edition: string | null;
    version: string | null;
    build_number: string | null;
    architecture: string;
    hostname: string;
    username: string | null;
    agent_account: string | null;
  };
  boot_time: string;
  uptime_seconds: number;
  network_interfaces: TelemetryInterface[];
  network_connections: TelemetryNetworkConnection[] | null;
}
export interface DeviceTelemetry {
  device_id: string;
  snapshot: TelemetrySnapshot | null;
  stale: boolean;
  stale_after_seconds: number;
}
export interface PeripheralDevice {
  device_key: string;
  name: string;
  category: string;
  is_storage: boolean;
  first_seen_at: string;
  last_seen_at: string;
}
export interface PeripheralEvent {
  id: string;
  device_key: string;
  name: string;
  category: string;
  is_storage: boolean;
  action: "CONNECTED" | "DISCONNECTED";
  occurred_at: string;
}
export interface PeripheralActivity {
  device_id: string;
  observed_at: string | null;
  stale: boolean;
  stale_after_seconds: number;
  connected: PeripheralDevice[];
  events: PeripheralEvent[];
}
export interface TelemetrySample {
  collected_at: string;
  received_at: string;
  cpu_percent: number;
  memory_percent: number;
  memory_used_bytes: number;
  memory_total_bytes: number;
  disk_percent: number | null;
  disk_used_bytes: number;
  disk_total_bytes: number;
}
export interface TelemetrySummary {
  reporting_devices: number;
  stale_devices: number;
  average_cpu_percent: number | null;
  average_memory_percent: number | null;
  average_disk_percent: number | null;
}
export interface SoftwareItem {
  id: string;
  device_id: string;
  software_key: string;
  entry_key: string;
  name: string;
  version: string | null;
  publisher: string | null;
  architecture: string;
  install_date: string | null;
  install_location: string | null;
  package_id: string | null;
  source: "WINDOWS_REGISTRY" | "WINGET" | "CHOCO";
  uninstaller_type?: "MSI" | "EXE" | null;
  silent_uninstaller_available?: boolean;
  discovery_sources?: Array<"WINDOWS_REGISTRY" | "WINGET" | "CHOCO">;
  installation_scope: "MACHINE" | "USER" | "UNKNOWN";
  first_seen_at: string;
  last_seen_at: string;
  device_name?: string | null;
  hostname?: string | null;
}
export interface SoftwareCollectionStatus {
  collection_id?: string;
  request_id?: string | null;
  status: "NEVER" | "IN_PROGRESS" | "COMPLETE" | "PARTIAL" | "FAILED" | "UNCHANGED";
  started_at: string | null;
  last_attempt_at?: string | null;
  last_attempt_status?: string;
  completed_at: string | null;
  last_successful_at: string | null;
  last_complete_at?: string | null;
  discovered_count: number;
  errors: string[];
  stale?: boolean;
}
export interface SoftwareSummary {
  unique_applications: number;
  total_installations: number;
  devices_with_successful_inventory: number;
  stale_devices: number;
  never_reported_devices: number;
  partial_devices: number;
  collecting_devices: number;
  most_common: Array<{
    software_key: string;
    name: string;
    publisher: string | null;
    installation_count: number;
    device_count: number;
    source: string;
  }>;
}
export interface SoftwarePageResult {
  items: SoftwareItem[];
  total: number;
  offset: number;
  limit: number;
  status?: SoftwareCollectionStatus;
}
export interface SoftwareAggregate {
  software_key: string;
  name: string;
  publisher: string | null;
  installation_count: number;
  device_count: number;
  source: string;
}
export interface SoftwareAggregatePage {
  items: SoftwareAggregate[];
  total: number;
  offset: number;
  limit: number;
}
export interface SoftwareCatalogPackage {
  id: string;
  display_name: string;
  package_id: string;
  package_manager: "WINGET" | "CHOCO" | "GUI";
  installer_file_id?: string | null;
  publisher: string | null;
  description: string | null;
  version_policy: "LATEST" | "PINNED" | "SELECTABLE";
  approved_version: string | null;
  supported_scopes: Array<"MACHINE" | "USER">;
  source: string;
  approved: boolean;
  approval_status: "PENDING" | "APPROVED" | "REJECTED" | "REVOKED";
  created_at: string;
  approved_at: string | null;
}
export interface WingetDiscoveryStatus {
  available: boolean;
  version: string | null;
  execution_identity: string | null;
  error: { code: string; message: string } | null;
}
export interface WingetDiscoveryResult {
  name: string;
  package_id: string;
  version: string | null;
  source: string;
  publisher?: string | null;
  catalog_status?: SoftwareCatalogPackage["approval_status"] | null;
  discovery_id: string;
  search_device_id: string;
}
export interface WingetPackageDetails {
  display_name: string;
  package_id: string;
  version: string | null;
  publisher: string | null;
  description: string | null;
  source: string;
}
export interface SoftwareJob {
  id: string;
  device_id: string;
  catalog_package_id: string | null;
  requested_by: string | null;
  action: "INSTALL" | "UNINSTALL";
  package_id: string;
  package_manager: "WINGET" | "CHOCO" | "GUI";
  requested_version: string | null;
  installation_scope: "MACHINE" | "USER";
  source: string;
  status: "PENDING" | "DISPATCHED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED" | "EXPIRED";
  progress_percent: number;
  progress_message: string | null;
  result_code: string | null;
  result_summary: string | null;
  error_message: string | null;
  created_at: string;
  expires_at: string;
  dispatched_at: string | null;
  accepted_at: string | null;
  started_at: string | null;
  completed_at: string | null;
}
export interface SoftwareJobsPage {
  items: SoftwareJob[];
  total: number;
  offset: number;
  limit: number;
}
export interface Room {
  id: string;
  name: string;
  description: string | null;
  grid_rows: number;
  grid_columns: number;
}
export interface Layout {
  room: Room;
  assignments: { device_id: string; row: number; column: number }[];
}
export interface EnrollmentCode {
  id: string;
  code: string;
  expires_at: string;
}
export interface AuditEvent {
  id: string;
  actor_type: string;
  actor_id: string | null;
  action: string;
  target_type: string;
  target_id: string | null;
  result: string;
  occurred_at: string;
  metadata: Record<string, unknown>;
}
export interface ApiErrorShape {
  error?: { code?: string; message?: string; details?: unknown };
  detail?: { code?: string; message?: string; details?: unknown } | string;
}
