import { api, apiBaseUrl, apiBlob } from "../../lib/api";
import type {
  Device,
  DeviceProcessRequest,
  ProcessOperation,
  DeviceStatus,
  DeviceShutdownResponse,
  DeviceRestartResponse,
  DeviceLockResponse,
  DeviceUnlockResponse,
  DeviceTelemetry,
  StorageOperationResponse,
  PeripheralActivity,
  RdpAccessRequest,
  ScreenshotCapture,
  TelemetrySample,
  TelemetrySummary,
  TerminalExecutionMode,
  TerminalSession,
  TerminalShell,
} from "../../lib/types";

export type RemoteDesktopIceServer = {
  urls: string | string[];
  username?: string;
  credential?: string;
};

export const devicesApi = {
  list: () => api<Device[]>("/devices"),
  rename: (id: string, assigned_name: string) =>
    api<Device>(`/devices/${id}`, { method: "PATCH", body: JSON.stringify({ assigned_name }) }),
  status: (id: string) => api<DeviceStatus>(`/devices/${id}/status`),
  remove: (id: string) => api<void>(`/devices/${id}`, { method: "DELETE" }),
  shutdown: (id: string) => api<DeviceShutdownResponse>(`/devices/${id}/shutdown`, {
    method: "POST", body: JSON.stringify({}),
  }),
  restart: (id: string) => api<DeviceRestartResponse>(`/devices/${id}/restart`, {
    method: "POST", body: JSON.stringify({}),
  }),
  lock: (id: string) => api<DeviceLockResponse>(`/devices/${id}/lock`, {
    method: "POST", body: JSON.stringify({}),
  }),
  unlock: (id: string) => api<DeviceUnlockResponse>(`/devices/${id}/unlock`, {
    method: "POST", body: JSON.stringify({}),
  }),
  statuses: async (devices: Device[]) =>
    Promise.all(
      devices.map(async (d) => {
        try {
          return await devicesApi.status(d.id);
        } catch {
          return null;
        }
      }),
    ),
  telemetry: (id: string) => api<DeviceTelemetry>(`/devices/${id}/telemetry`),
  peripherals: (id: string, limit = 100) =>
    api<PeripheralActivity>(`/devices/${id}/peripherals?limit=${limit}`),
  telemetryHistory: (id: string, limit = 120) =>
    api<{ device_id: string; samples: TelemetrySample[] }>(
      `/devices/${id}/telemetry/history?limit=${limit}`,
    ),
  telemetrySummary: () => api<TelemetrySummary>("/telemetry/summary"),
  requestRdp: (id: string) => api<RdpAccessRequest>(`/devices/${id}/rdp/requests`, { method: "POST", body: JSON.stringify({}) }),
  rdpRequest: (deviceId: string, requestId: string) =>
    api<RdpAccessRequest>(`/devices/${deviceId}/rdp/requests/${requestId}`),
  requestProcessOperation: (deviceId: string, operation: ProcessOperation,
                            process?: { target_pid: number; target_created_at_us: number }) =>
    api<DeviceProcessRequest>(`/devices/${deviceId}/process-requests`, {
      method: "POST", body: JSON.stringify({ operation, ...(process ?? {}) }),
    }),
  processRequest: (deviceId: string, requestId: string) =>
    api<DeviceProcessRequest>(`/devices/${deviceId}/process-requests/${requestId}`),
  screenshots: (deviceId?: string) => api<ScreenshotCapture[]>(
    `/screenshots?limit=100${deviceId ? `&device_id=${encodeURIComponent(deviceId)}` : ""}`,
  ),
  requestScreenshot: (deviceId: string) =>
    api<ScreenshotCapture>(`/devices/${deviceId}/screenshots`, { method: "POST", body: "{}" }),
  screenshotImage: (captureId: string) =>
    apiBlob(`/screenshots/${captureId}/image`),
  deleteScreenshot: (captureId: string) =>
    api<void>(`/screenshots/${captureId}`, { method: "DELETE" }),
  startScreenStream: (deviceId: string, settings: {
    resolution: "720p" | "1080p";
    quality: number;
    transport: "mjpeg" | "webrtc";
  }) =>
    api<{
      stream_id: string;
      target_fps: number;
      recorded: false;
      resolution: "720p" | "1080p";
      quality: number;
      transport: "mjpeg" | "webrtc";
    }>(
      `/devices/${deviceId}/screen-stream`,
      { method: "POST", body: JSON.stringify(settings) },
    ),
  screenStreamUrl: (deviceId: string, streamId: string) =>
    `${apiBaseUrl}/api/v1/devices/${encodeURIComponent(deviceId)}/screen-stream/${encodeURIComponent(streamId)}`,
  negotiateScreenStream: (deviceId: string, streamId: string, offer: { type: "offer"; sdp: string }) =>
    api<{ type: "answer"; sdp: string }>(
      `/devices/${deviceId}/screen-stream/${encodeURIComponent(streamId)}/offer`,
      { method: "POST", body: JSON.stringify(offer) },
    ),
  stopScreenStream: (deviceId: string, streamId: string) =>
    api<void>(
      `/devices/${deviceId}/screen-stream/${encodeURIComponent(streamId)}/stop`,
      { method: "POST", body: "{}", keepalive: true },
    ),
  startRemoteDesktop: (
    deviceId: string,
    settings: {
      authorized: true;
      resolution: "720p" | "1080p";
      quality: number;
      video_transport: "webrtc" | "mjpeg";
    },
  ) => api<{
    session_id: string;
    expires_at: string;
    resolution: "720p" | "1080p";
    quality: number;
    video_transport: "webrtc" | "mjpeg";
    ice_servers?: RemoteDesktopIceServer[];
    recorded: false;
  }>(`/devices/${deviceId}/remote-desktop`, {
    method: "POST",
    body: JSON.stringify(settings),
  }),
  negotiateRemoteDesktop: (
    deviceId: string,
    sessionId: string,
    offer: { type: "offer"; sdp: string },
  ) => api<{ type: "answer"; sdp: string }>(
    `/devices/${deviceId}/remote-desktop/${encodeURIComponent(sessionId)}/offer`,
    { method: "POST", body: JSON.stringify(offer) },
  ),
  remoteDesktopVideoUrl: (deviceId: string, sessionId: string) =>
    `${apiBaseUrl}/api/v1/devices/${encodeURIComponent(deviceId)}/remote-desktop/${encodeURIComponent(sessionId)}/video`,
  sendRemoteDesktopInput: (
    deviceId: string,
    sessionId: string,
    events: Record<string, unknown>[],
  ) => api<{ accepted: number }>(
    `/devices/${deviceId}/remote-desktop/${encodeURIComponent(sessionId)}/input`,
    { method: "POST", body: JSON.stringify({ events }) },
  ),
  remoteDesktopState: (deviceId: string, sessionId: string) =>
    api<{
      cursor: {
        kind?: string;
        cursor?: string;
        image_base64?: string;
        hotspot_x?: number;
        hotspot_y?: number;
      };
      input_desktop_name: string;
      input_desktop_error: string | null;
      clipboard_text_base64: string | null;
      input_results: { accepted?: boolean; code?: string }[];
    }>(`/devices/${deviceId}/remote-desktop/${encodeURIComponent(sessionId)}/state`),
  setRemoteDesktopClipboardSharing: (
    deviceId: string,
    sessionId: string,
    enabled: boolean,
  ) => api<{ enabled: boolean }>(
    `/devices/${deviceId}/remote-desktop/${encodeURIComponent(sessionId)}/clipboard`,
    { method: "PUT", body: JSON.stringify({ enabled }) },
  ),
  stopRemoteDesktop: (deviceId: string, sessionId: string) =>
    api<void>(
      `/devices/${deviceId}/remote-desktop/${encodeURIComponent(sessionId)}/stop`,
      { method: "POST", body: "{}", keepalive: true },
    ),
  scanStorage: (deviceId: string) =>
    api<StorageOperationResponse>(`/devices/${deviceId}/storage/scans`, {
      method: "POST",
      body: "{}",
    }),
  loadStorageScanCache: (deviceId: string) =>
    api<StorageOperationResponse>(`/devices/${deviceId}/storage/scans/latest`, {
      method: "POST",
      body: "{}",
    }),
  scanStorageFolder: (
    deviceId: string,
    scanId: string,
    path: string,
  ) =>
    api<StorageOperationResponse>(`/devices/${deviceId}/storage/scans/folder`, {
      method: "POST",
      body: JSON.stringify({
        scan_id: scanId,
        path,
      }),
    }),
  downloadStorageFile: (deviceId: string, scanId: string, path: string) =>
    apiBlob(`/devices/${deviceId}/storage/download`, {
      method: "POST",
      body: JSON.stringify({ scan_id: scanId, path }),
    }),
  startStorageFolderDownload: (deviceId: string, scanId: string, path: string) =>
    api<{ request_id: string; download_url: string }>(
      `/devices/${deviceId}/storage/download-folder`, {
        method: "POST",
        body: JSON.stringify({ scan_id: scanId, path }),
      },
    ),
  storageFolderDownloadUrl: (path: string) => `${apiBaseUrl}/api/v1${path}`,
  quarantineStorageEntry: (deviceId: string, scanId: string, path: string) =>
    api<StorageOperationResponse>(`/devices/${deviceId}/storage/quarantine`, {
      method: "POST", body: JSON.stringify({ scan_id: scanId, path }),
    }),
  listStorageQuarantine: (deviceId: string) =>
    api<StorageOperationResponse>(`/devices/${deviceId}/storage/quarantine/list`, {
      method: "POST", body: "{}",
    }),
  restoreStorageQuarantine: (deviceId: string, quarantineId: string) =>
    api<StorageOperationResponse>(`/devices/${deviceId}/storage/quarantine/restore`, {
      method: "POST", body: JSON.stringify({ quarantine_id: quarantineId }),
    }),
  purgeStorageQuarantine: (deviceId: string, quarantineIds: string[]) =>
    api<StorageOperationResponse>(`/devices/${deviceId}/storage/quarantine/purge`, {
      method: "POST", body: JSON.stringify({ quarantine_ids: quarantineIds }),
    }),
  terminalSessions: () =>
    api<{ sessions: TerminalSession[] }>("/terminal/sessions"),
  openTerminal: (request: {
    device_id: string;
    shell: TerminalShell;
    execution_mode: TerminalExecutionMode;
    cols: number;
    rows: number;
  }) => api<TerminalSession>("/terminal/sessions", {
    method: "POST", body: JSON.stringify(request),
  }),
  terminalOutputStream: (sessionId: string, after: number) =>
    new EventSource(
      `${apiBaseUrl}/api/v1/terminal/sessions/${encodeURIComponent(sessionId)}/stream?after=${after}`,
      { withCredentials: true },
    ),
  sendTerminalInput: (sessionId: string, data: string) =>
    api<{ accepted: boolean }>(`/terminal/sessions/${sessionId}/input`, {
      method: "POST", body: JSON.stringify({ data }),
    }),
  resizeTerminal: (sessionId: string, cols: number, rows: number) =>
    api<{ accepted: boolean }>(`/terminal/sessions/${sessionId}/resize`, {
      method: "POST", body: JSON.stringify({ cols, rows }),
    }),
  closeTerminal: (sessionId: string) =>
    api<TerminalSession>(`/terminal/sessions/${sessionId}/close`, { method: "POST", body: "{}" }),
};
