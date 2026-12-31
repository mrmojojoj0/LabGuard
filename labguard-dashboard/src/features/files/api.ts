import { ApiError, api, apiBaseUrl, getCsrfToken } from "../../lib/api";
import type { FileDeliveryRecord, FileUploadRecord } from "../../lib/types";

export interface UploadFileResult {
  id: string | null;
  original_filename: string;
  file_size: number | null;
  uploaded_at: string | null;
  expires_at: string | null;
  uploaded_by?: string | null;
  agent_version: string | null;
  status: "UPLOADED" | "FAILED" | "EXPIRED" | "DELETED";
  error_code: string | null;
  message: string | null;
}

export interface UploadProgress {
  percent: number;
  bytesPerSecond: number;
}

interface UploadSession {
  upload_id: string;
  chunk_size: number;
}

type UploadSessionResponse = UploadSession | UploadFileResult;

function uploadChunk(
  uploadId: string,
  chunkIndex: number,
  chunk: Blob,
  onProgress: (loaded: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(
      "PUT",
      `${apiBaseUrl}/api/v1/files/upload-sessions/${uploadId}/chunks/${chunkIndex}`,
    );
    xhr.withCredentials = true;
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    const csrfToken = getCsrfToken();
    if (csrfToken) xhr.setRequestHeader("X-CSRF-Token", csrfToken);
    xhr.upload.onprogress = (event) => onProgress(event.loaded);
    xhr.onerror = () =>
      reject(new ApiError("Could not reach the LabGuard server.", 0, "network_error"));
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve();
        return;
      }
      let detail: { message?: string; code?: string } | undefined;
      try {
        const payload = JSON.parse(xhr.responseText) as {
          detail?: { message?: string; code?: string };
          error?: { message?: string; code?: string };
        };
        detail = payload.error ?? payload.detail;
      } catch {
        detail = undefined;
      }
      reject(
        new ApiError(
          detail?.message ?? `Upload failed (${xhr.status}).`,
          xhr.status,
          detail?.code,
        ),
      );
    };
    xhr.send(chunk);
  });
}

export const filesApi = {
  list: () => api<FileUploadRecord[]>("/files"),
  remove: (id: string) => api<void>(`/files/${id}`, { method: "DELETE" }),
  deliveries: (id: string) => api<FileDeliveryRecord[]>(`/files/${id}/deliveries`),
  sendToDevices: (id: string, device_ids: string[], purpose: "FILE" | "AGENT_UPDATE" = "FILE") =>
    api<FileDeliveryRecord[]>(`/files/${id}/deliveries`, {
      method: "POST", body: JSON.stringify({ device_ids, purpose }),
    }),
  download: async (id: string) => {
    const response = await fetch(`${apiBaseUrl}/api/v1/files/${id}/download`, {
      credentials: "include",
    });
    if (!response.ok) {
      throw new ApiError(`Could not download this file (${response.status}).`, response.status);
    }
    return response.blob();
  },
  upload: async (files: File[], onProgress: (progress: UploadProgress) => void) => {
    const totalBytes = files.reduce((total, file) => total + file.size, 0);
    let completedBytes = 0;
    let speedBytesPerSecond = 0;
    let lastSampleAt = performance.now();
    let lastSampleBytes = 0;
    const results: UploadFileResult[] = [];
    const reportProgress = (uploadedBytes: number) => {
      const now = performance.now();
      const elapsed = now - lastSampleAt;
      if (elapsed >= 500 && uploadedBytes >= lastSampleBytes) {
        const sampleSpeed = ((uploadedBytes - lastSampleBytes) / elapsed) * 1000;
        speedBytesPerSecond = speedBytesPerSecond === 0
          ? sampleSpeed
          : speedBytesPerSecond * 0.7 + sampleSpeed * 0.3;
        lastSampleAt = now;
        lastSampleBytes = uploadedBytes;
      }
      onProgress({
        percent: totalBytes > 0
          ? Math.round((uploadedBytes / totalBytes) * 100)
          : 0,
        bytesPerSecond: speedBytesPerSecond,
      });
    };
    for (const file of files) {
      const session = await api<UploadSessionResponse>("/files/upload-sessions", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, file_size: file.size }),
      });
      if ("status" in session) {
        results.push(session);
        completedBytes += file.size;
        reportProgress(completedBytes);
        continue;
      }
      const chunkCount = Math.ceil(file.size / session.chunk_size);
      for (let chunkIndex = 0; chunkIndex < chunkCount; chunkIndex++) {
        const start = chunkIndex * session.chunk_size;
        const chunk = file.slice(start, Math.min(start + session.chunk_size, file.size));
        await uploadChunk(session.upload_id, chunkIndex, chunk, (loaded) => {
          reportProgress(completedBytes + start + loaded);
        });
      }
      const result = await api<UploadFileResult>(
        `/files/upload-sessions/${session.upload_id}/complete`,
        { method: "POST" },
      );
      results.push(result);
      completedBytes += file.size;
      reportProgress(completedBytes);
    }
    return results;
  },
};
