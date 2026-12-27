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
  upload: (files: File[], onProgress: (progress: number) => void) =>
    new Promise<UploadFileResult[]>((resolve, reject) => {
      const body = new FormData();
      files.forEach((file) => body.append("files", file, file.name));
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${apiBaseUrl}/api/v1/files/upload`);
      xhr.withCredentials = true;
      const csrfToken = getCsrfToken();
      if (csrfToken) xhr.setRequestHeader("X-CSRF-Token", csrfToken);
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onProgress(Math.round((event.loaded / event.total) * 100));
      };
      xhr.onerror = () => reject(new ApiError("Could not reach the LabGuard server.", 0, "network_error"));
      xhr.onload = () => {
        let payload: unknown;
        try {
          payload = JSON.parse(xhr.responseText);
        } catch {
          payload = null;
        }
        if (xhr.status < 200 || xhr.status >= 300) {
          const detail = payload && typeof payload === "object" && "detail" in payload
            ? (payload as { detail?: { message?: string; code?: string } }).detail
            : undefined;
          reject(new ApiError(detail?.message ?? `Upload failed (${xhr.status}).`, xhr.status, detail?.code));
          return;
        }
        if (!Array.isArray(payload)) {
          reject(new ApiError("The server returned an invalid upload response.", xhr.status));
          return;
        }
        resolve(payload as UploadFileResult[]);
      };
      xhr.send(body);
    }),
};
