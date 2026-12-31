import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  Clock3,
  Download,
  File,
  FileArchive,
  FileUp,
  Monitor,
  RotateCcw,
  Search,
  Send,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import {
  Button,
  Empty,
  PageHeader,
  Panel,
  QueryError,
  Skeleton,
  StatusBadge,
} from "../../components/ui";
import { useToast } from "../../components/Toast";
import { canManageLabs } from "../auth/api";
import { useAuth } from "../auth/AuthProvider";
import { filesApi } from "./api";
import type { UploadProgress } from "./api";
import { devicesApi } from "../devices/api";
import type { FileDeliveryRecord, FileUploadRecord } from "../../lib/types";

type QueuedFile = { key: string; file: File; error?: string };
type DeliveryPurpose = "FILE" | "AGENT_UPDATE";

const ACCEPTED_FILES = ".exe,.msi,.msix,.appx,.zip";
const ACCEPTED_FILES_WITH_WHEELS = `${ACCEPTED_FILES},.whl`;
const MAX_BATCH_FILES = 50;
const MAX_DELIVERY_DEVICES = 50;
let nextQueueFileId = 0;

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let size = bytes / 1024;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit++;
  }
  return `${size.toFixed(1)} ${units[unit]}`;
}

function formatTransferRate(bytesPerSecond: number) {
  if (bytesPerSecond < 1024) return `${Math.round(bytesPerSecond)} B/s`;
  if (bytesPerSecond < 1024 * 1024)
    return `${(bytesPerSecond / 1024).toFixed(1)} KB/s`;
  return `${(bytesPerSecond / (1024 * 1024)).toFixed(1)} MB/s`;
}

function formatDate(value: string) {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? date.toLocaleString() : value;
}

function expiryLabel(value: string) {
  const expires = new Date(value).getTime();
  if (!Number.isFinite(expires)) return `Expires ${value}`;
  const minutes = Math.round((expires - Date.now()) / 60_000);
  if (minutes <= 0) return "Expired";
  if (minutes < 60) return `Expires in ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `Expires in ${hours}h ${rest}m` : `Expires in ${hours}h`;
}

function fileExtension(name: string) {
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : "";
}

function FileTypeIcon({
  name,
  agentVersion,
}: {
  name: string;
  agentVersion?: string | null;
}) {
  const extension = fileExtension(name);
  const Icon =
    agentVersion || extension === "whl"
      ? ShieldCheck
      : extension === "zip"
        ? FileArchive
        : File;
  return (
    <span className="relative grid h-11 w-11 shrink-0 place-items-center rounded-2xl border border-[var(--color-border)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
      <Icon size={19} aria-hidden="true" />
      {extension && (
        <span className="absolute -bottom-1.5 left-1/2 -translate-x-1/2 rounded-full border border-[var(--color-border)] bg-[var(--color-surface)] px-1 text-[8px] font-bold uppercase leading-3 text-[var(--color-muted)]">
          {extension}
        </span>
      )}
    </span>
  );
}

export function FilesPage() {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement>(null);
  const dragDepthRef = useRef(0);
  const modalCloseRef = useRef<HTMLButtonElement>(null);
  const deleteCancelRef = useRef<HTMLButtonElement>(null);
  const [queue, setQueue] = useState<QueuedFile[]>([]);
  const [progress, setProgress] = useState<UploadProgress>({
    percent: 0,
    bytesPerSecond: 0,
  });
  const [dragging, setDragging] = useState(false);
  const [deliveryFile, setDeliveryFile] = useState<FileUploadRecord | null>(
    null,
  );
  const [deliveryPurpose, setDeliveryPurpose] =
    useState<DeliveryPurpose>("FILE");
  const [selectedDeviceIds, setSelectedDeviceIds] = useState<string[]>([]);
  const [deviceSearch, setDeviceSearch] = useState("");
  const [confirmDeploy, setConfirmDeploy] = useState(false);
  const [deleteFile, setDeleteFile] = useState<FileUploadRecord | null>(null);

  const uploads = useQuery({ queryKey: ["files"], queryFn: filesApi.list });
  const devices = useQuery({
    queryKey: ["devices"],
    queryFn: devicesApi.list,
    enabled: !!deliveryFile,
  });
  const deliveries = useQuery({
    queryKey: ["file-deliveries", deliveryFile?.id],
    queryFn: () => filesApi.deliveries(deliveryFile!.id),
    enabled: !!deliveryFile,
    refetchInterval: 3000,
  });

  const upload = useMutation({
    mutationFn: (items: QueuedFile[]) =>
      filesApi.upload(
        items.map((item) => item.file),
        setProgress,
      ),
    onMutate: (items) => {
      setProgress({ percent: 0, bytesPerSecond: 0 });
      setQueue((current) =>
        current.map((item) =>
          items.some((uploading) => uploading.key === item.key)
            ? { ...item, error: undefined }
            : item,
        ),
      );
    },
    onSuccess: async (results, items) => {
      const uploaded = results.filter(
        (result) => result.status === "UPLOADED",
      ).length;
      const resultByKey = new Map(
        items.map((item, index) => [item.key, results[index]]),
      );
      setQueue((current) =>
        current.flatMap((item) => {
          const result = resultByKey.get(item.key);
          if (!result) return [item];
          if (result.status === "UPLOADED") return [];
          return [
            {
              ...item,
              error: result.message ?? result.error_code ?? "Upload failed.",
            },
          ];
        }),
      );
      await queryClient.invalidateQueries({ queryKey: ["files"] });
      const failed = results.length - uploaded;
      toast(
        failed
          ? `${uploaded} uploaded, ${failed} failed. Retry the failed files below.`
          : `${uploaded} file${uploaded === 1 ? "" : "s"} uploaded.`,
        failed ? "error" : "success",
      );
    },
    onError: (error: Error, items) => {
      setQueue((current) =>
        current.map((item) =>
          items.some((failed) => failed.key === item.key)
            ? { ...item, error: error.message }
            : item,
        ),
      );
      toast(`Upload failed. ${error.message}`, "error");
    },
  });

  const remove = useMutation({
    mutationFn: filesApi.remove,
    onSuccess: async (_result, fileId) => {
      await queryClient.invalidateQueries({ queryKey: ["files"] });
      if (deliveryFile?.id === fileId) closeDelivery();
      setDeleteFile(null);
      toast("File deleted.");
    },
    onError: (error: Error) =>
      toast(`File could not be deleted. ${error.message}`, "error"),
  });

  const download = useMutation({
    mutationFn: (file: FileUploadRecord) => filesApi.download(file.id),
    onSuccess: (blob, file) => {
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = file.original_filename;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    },
    onError: (error: Error) =>
      toast(`File could not be downloaded. ${error.message}`, "error"),
  });

  const sendToDevices = useMutation({
    mutationFn: ({
      file,
      deviceIds,
      purpose,
    }: {
      file: FileUploadRecord;
      deviceIds: string[];
      purpose: DeliveryPurpose;
    }) => filesApi.sendToDevices(file.id, deviceIds, purpose),
    onSuccess: async (records, { file, purpose }) => {
      await queryClient.invalidateQueries({
        queryKey: ["file-deliveries", file.id],
      });
      setSelectedDeviceIds([]);
      setConfirmDeploy(false);
      toast(
        `${purpose === "AGENT_UPDATE" ? "Client update" : "File delivery"} queued for ${records.length} device${records.length === 1 ? "" : "s"}.`,
      );
    },
    onError: (error: Error) =>
      toast(`Could not send file to devices. ${error.message}`, "error"),
  });

  const eligibleDevices = useMemo(
    () =>
      (devices.data ?? []).filter(
        (device) => device.enabled && device.enrollment_state === "APPROVED",
      ),
    [devices.data],
  );
  const filteredDevices = useMemo(() => {
    const needle = deviceSearch.trim().toLowerCase();
    if (!needle) return eligibleDevices;
    return eligibleDevices.filter((device) =>
      `${device.assigned_name ?? ""} ${device.hostname} ${device.id} ${device.agent_version ?? ""}`
        .toLowerCase()
        .includes(needle),
    );
  }, [deviceSearch, eligibleDevices]);

  const closeDelivery = () => {
    if (sendToDevices.isPending) return;
    setDeliveryFile(null);
    setDeliveryPurpose("FILE");
    setSelectedDeviceIds([]);
    setDeviceSearch("");
    setConfirmDeploy(false);
  };

  const openDelivery = (file: FileUploadRecord, purpose: DeliveryPurpose) => {
    setDeliveryFile(file);
    setDeliveryPurpose(purpose);
    setSelectedDeviceIds([]);
    setDeviceSearch("");
    setConfirmDeploy(false);
  };

  useEffect(() => {
    if (!deliveryFile && !deleteFile) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (deleteFile && !remove.isPending) setDeleteFile(null);
      else if (deliveryFile && !sendToDevices.isPending) closeDelivery();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", onKeyDown);
    };
    // closeDelivery reads the latest pending state through the render closure.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deliveryFile, deleteFile, remove.isPending, sendToDevices.isPending]);

  useEffect(() => {
    if (deliveryFile) modalCloseRef.current?.focus();
  }, [deliveryFile]);

  useEffect(() => {
    if (deleteFile) deleteCancelRef.current?.focus();
  }, [deleteFile]);

  const addFiles = (selected: FileList | File[]) => {
    let incoming = Array.from(selected);
    if (
      admin?.role !== "SUPER_ADMIN" &&
      incoming.some((file) => file.name.toLowerCase().endsWith(".whl"))
    ) {
      toast("Only a Super Admin can upload client update wheels.", "error");
      incoming = incoming.filter(
        (file) => !file.name.toLowerCase().endsWith(".whl"),
      );
    }
    const accepted = new Set(
      (admin?.role === "SUPER_ADMIN"
        ? ACCEPTED_FILES_WITH_WHEELS
        : ACCEPTED_FILES
      )
        .split(",")
        .map((extension) => extension.slice(1)),
    );
    const unsupported = incoming.filter(
      (file) => !accepted.has(fileExtension(file.name)),
    );
    if (unsupported.length) {
      toast(
        `${unsupported.length} unsupported file${unsupported.length === 1 ? "" : "s"} skipped.`,
        "error",
      );
      incoming = incoming.filter((file) =>
        accepted.has(fileExtension(file.name)),
      );
    }
    if (!incoming.length) return;
    if (queue.length + incoming.length > MAX_BATCH_FILES) {
      toast(`Select up to ${MAX_BATCH_FILES} files per batch.`, "error");
      return;
    }
    const queuedFiles = incoming.map((file) => ({
      key: `queued-file-${++nextQueueFileId}`,
      file,
    }));
    setQueue((current) => [...current, ...queuedFiles]);
  };

  const startUpload = (items = queue) => {
    if (!items.length || upload.isPending) return;
    upload.mutate(items);
  };

  const failedFiles = queue.filter((item) => item.error);
  const readyFiles = queue.filter((item) => !item.error);
  const uploadingKeys = new Set(
    upload.isPending ? (upload.variables ?? []).map((item) => item.key) : [],
  );
  const allFilteredSelected =
    filteredDevices.length > 0 &&
    filteredDevices.every((device) => selectedDeviceIds.includes(device.id));

  const toggleDevice = (deviceId: string, checked: boolean) => {
    setConfirmDeploy(false);
    setSelectedDeviceIds((current) =>
      checked
        ? current.filter((id) => id !== deviceId)
        : [...current, deviceId],
    );
  };

  const toggleFilteredDevices = () => {
    setConfirmDeploy(false);
    if (allFilteredSelected) {
      const filteredIds = new Set(filteredDevices.map((device) => device.id));
      setSelectedDeviceIds((current) =>
        current.filter((id) => !filteredIds.has(id)),
      );
      return;
    }
    setSelectedDeviceIds((current) => {
      const next = [...current];
      for (const device of filteredDevices) {
        if (next.length >= MAX_DELIVERY_DEVICES) break;
        if (!next.includes(device.id)) next.push(device.id);
      }
      return next;
    });
  };

  if (!canManageLabs(admin?.role)) {
    return (
      <>
        <PageHeader eyebrow="FILE MANAGEMENT" title="File uploads" />
        <Panel>
          <p className="m-0 text-xs text-[var(--color-muted)]">
            LAB_ADMIN access is required to manage uploaded files.
          </p>
        </Panel>
      </>
    );
  }

  return (
    <>
      <PageHeader
        eyebrow="FILE MANAGEMENT"
        title="File uploads"
        description="Upload installer files to the LabGuard server. Uploaded files are automatically deleted after 24 hours."
      />

      <Panel className="mb-5">
        <div
          className={`rounded-3xl border border-dashed px-5 py-5 text-center transition sm:px-8 ${
            dragging
              ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] ring-4 ring-[var(--color-primary)]/10"
              : "border-[var(--color-border-strong)] bg-[var(--color-surface-subtle)]/50"
          }`}
          onDragEnter={(event) => {
            event.preventDefault();
            dragDepthRef.current += 1;
            setDragging(true);
          }}
          onDragOver={(event) => event.preventDefault()}
          onDragLeave={(event) => {
            event.preventDefault();
            dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
            if (dragDepthRef.current === 0) setDragging(false);
          }}
          onDrop={(event) => {
            event.preventDefault();
            dragDepthRef.current = 0;
            setDragging(false);
            addFiles(event.dataTransfer.files);
          }}
        >
          <span className="mx-auto mb-3 grid h-14 w-14 place-items-center rounded-2xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
            <FileUp size={26} aria-hidden="true" />
          </span>
          <p className="mb-1 text-sm font-bold text-[var(--color-foreground)]">
            {dragging
              ? "Drop files to add them"
              : "Choose files or drag them here"}
          </p>
          <p className="mx-auto mb-4 max-w-md text-[12px] leading-relaxed text-[var(--color-muted)]">
            EXE, MSI, MSIX, APPX, ZIP
            {admin?.role === "SUPER_ADMIN"
              ? ", or a LabGuard client WHL for OTA updates"
              : ""}{" "}
            · up to {MAX_BATCH_FILES} files per batch
          </p>
          <input
            ref={inputRef}
            className="hidden"
            type="file"
            multiple
            accept={
              admin?.role === "SUPER_ADMIN"
                ? ACCEPTED_FILES_WITH_WHEELS
                : ACCEPTED_FILES
            }
            onChange={(event) => {
              if (event.target.files) addFiles(event.target.files);
              event.target.value = "";
            }}
          />
          <Button
            disabled={upload.isPending}
            onClick={() => inputRef.current?.click()}
          >
            <FileArchive size={14} aria-hidden="true" /> Select files
          </Button>
        </div>

        {queue.length > 0 && (
          <div className="mt-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="m-0 text-[13px] font-bold text-[var(--color-foreground)]">
                  Upload queue
                </h2>
                <p className="m-0 mt-0.5 text-[12px] text-[var(--color-muted)]">
                  {queue.length} file{queue.length === 1 ? "" : "s"} ·{" "}
                  {formatSize(
                    queue.reduce((sum, item) => sum + item.file.size, 0),
                  )}
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                {failedFiles.length > 0 && (
                  <Button
                    disabled={upload.isPending}
                    onClick={() => startUpload(failedFiles)}
                  >
                    <RotateCcw size={13} aria-hidden="true" /> Retry failed (
                    {failedFiles.length})
                  </Button>
                )}
                {readyFiles.length > 0 && (
                  <Button
                    disabled={upload.isPending}
                    onClick={() => startUpload(readyFiles)}
                  >
                    <FileUp size={13} aria-hidden="true" /> Upload
                    {readyFiles.length > 1
                      ? ` ${readyFiles.length} files`
                      : " file"}
                  </Button>
                )}
              </div>
            </div>

            {upload.isPending && (
              <div className="mb-3" aria-label="Upload progress">
                <div className="mb-1.5 flex justify-between text-[12px] text-[var(--color-muted)]">
                  <span>Uploading files…</span>
                  <span className="font-semibold text-[var(--color-foreground)]">
                    {formatTransferRate(progress.bytesPerSecond)} · {progress.percent}%
                  </span>
                </div>
                <div
                  className="h-2 overflow-hidden rounded-full bg-[var(--color-surface-subtle)]"
                  role="progressbar"
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-valuenow={progress.percent}
                >
                  <div
                    className="h-full rounded-full bg-[var(--color-primary)] transition-[width] duration-300"
                    style={{
                      width: `${Math.min(100, Math.max(0, progress.percent))}%`,
                    }}
                  />
                </div>
              </div>
            )}

            <ul className="m-0 grid list-none gap-2 p-0">
              {queue.map((item) => {
                const uploading = uploadingKeys.has(item.key);
                return (
                  <li
                    key={item.key}
                    className={`flex items-center gap-3 rounded-2xl border px-3 py-2.5 ${
                      item.error
                        ? "border-[var(--color-danger)]/30 bg-[var(--color-danger-soft)]/50"
                        : "border-[var(--color-border)] bg-[var(--color-surface)]"
                    }`}
                  >
                    <FileTypeIcon name={item.file.name} />
                    <span className="min-w-0 flex-1">
                      <span className="block break-words text-[12px] font-semibold leading-snug text-[var(--color-foreground)]">
                        {item.file.name}
                      </span>
                      <span
                        className={`mt-0.5 block text-[11px] ${item.error ? "text-[var(--color-danger)]" : "text-[var(--color-muted)]"}`}
                      >
                        {formatSize(item.file.size)} ·{" "}
                        {item.error
                          ? `Failed: ${item.error}`
                          : uploading
                            ? "Uploading…"
                            : "Ready"}
                      </span>
                    </span>
                    <button
                      type="button"
                      aria-label={`Remove ${item.file.name} from queue`}
                      title="Remove from queue"
                      disabled={uploading}
                      onClick={() =>
                        setQueue((current) =>
                          current.filter((queued) => queued.key !== item.key),
                        )
                      }
                      className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-[var(--color-muted)] outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-40"
                    >
                      <X size={16} aria-hidden="true" />
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </Panel>

      <Panel>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="m-0 text-[13px] font-bold text-[var(--color-foreground)]">
              Uploaded files
            </h2>
            <p className="m-0 mt-0.5 text-[12px] text-[var(--color-muted)]">
              Stored on this server · expire after 24 hours
            </p>
          </div>
          {uploads.data && (
            <span className="rounded-full bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-semibold text-[var(--color-muted)]">
              {uploads.data.length} file{uploads.data.length === 1 ? "" : "s"}
            </span>
          )}
        </div>

        {uploads.isError && <QueryError error={uploads.error} />}
        {uploads.isLoading ? (
          <Skeleton rows={5} />
        ) : uploads.data?.length ? (
          <ul className="m-0 grid list-none gap-2 p-0">
            {uploads.data.map((file) => (
              <li
                key={file.id}
                className="flex flex-col gap-3 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3 transition hover:border-[var(--color-border-strong)] sm:flex-row sm:items-center"
              >
                <div className="flex min-w-0 flex-1 items-center gap-3">
                  <FileTypeIcon
                    name={file.original_filename}
                    agentVersion={file.agent_version}
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <strong
                        className="break-words text-[13px] leading-snug text-[var(--color-foreground)]"
                        title={file.original_filename}
                      >
                        {file.original_filename}
                      </strong>
                      {file.agent_version && (
                        <span className="inline-flex rounded-full bg-[var(--color-primary-soft)] px-2 py-0.5 text-[10px] font-bold text-[var(--color-primary)]">
                          Client v{file.agent_version}
                        </span>
                      )}
                      <StatusBadge value={file.status} />
                    </div>
                    <p className="m-0 mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-[var(--color-muted)]">
                      <span>{formatSize(file.file_size)}</span>
                      <span aria-hidden="true">·</span>
                      <span title={formatDate(file.uploaded_at)}>
                        Uploaded {formatDate(file.uploaded_at)}
                      </span>
                      <span aria-hidden="true">·</span>
                      <span
                        className="inline-flex items-center gap-1"
                        title={formatDate(file.expires_at)}
                      >
                        <Clock3 size={11} aria-hidden="true" />{" "}
                        {expiryLabel(file.expires_at)}
                      </span>
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-1.5 sm:pl-0 sm:flex-col">
                  {file.status === "UPLOADED" && !file.agent_version && (
                    <Button
                      aria-label={`Send ${file.original_filename} to devices`}
                      onClick={() => openDelivery(file, "FILE")}
                    >
                      <Send size={13} aria-hidden="true" /> Send
                    </Button>
                  )}
                  {file.status === "UPLOADED" &&
                    file.agent_version &&
                    admin?.role === "SUPER_ADMIN" && (
                      <Button
                        aria-label={`Deploy LabGuard client ${file.agent_version}`}
                        onClick={() => openDelivery(file, "AGENT_UPDATE")}
                      >
                        <ShieldCheck size={13} aria-hidden="true" /> Deploy
                        update
                      </Button>
                    )}
                  <div className="flex gap-1.5">
                    {file.status === "UPLOADED" && (
                      <button
                        type="button"
                        disabled={download.isPending}
                        aria-label={`Download ${file.original_filename}`}
                        title="Download"
                        onClick={() => download.mutate(file)}
                        className="grid h-9 w-9 place-items-center rounded-full border border-[var(--color-border)] text-[var(--color-muted)] outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-40"
                      >
                        <Download size={15} aria-hidden="true" />
                      </button>
                    )}
                    {file.status !== "DELETED" && (
                      <button
                        type="button"
                        disabled={remove.isPending}
                        aria-label={`Delete ${file.original_filename}`}
                        title="Delete"
                        onClick={() => setDeleteFile(file)}
                        className="grid h-9 w-9 place-items-center rounded-full border border-[var(--color-border)] text-[var(--color-danger)] outline-none transition hover:bg-[var(--color-danger-soft)] focus-visible:ring-2 focus-visible:ring-[var(--color-danger)] disabled:opacity-40"
                      >
                        <Trash2 size={15} aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <Empty
            title="No uploaded files"
            detail="Select one or more installer files above to begin."
          />
        )}
      </Panel>

      {deliveryFile && (
        <div
          className="fixed inset-0 z-[100] flex items-end justify-center bg-slate-950/45 backdrop-blur-sm sm:items-center sm:p-4"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeDelivery();
          }}
        >
          <section
            className="flex max-h-[92dvh] w-full max-w-2xl flex-col overflow-hidden rounded-t-3xl border border-[var(--color-border)] bg-[var(--color-surface)] shadow-2xl sm:max-h-[88dvh] sm:rounded-3xl"
            role="dialog"
            aria-modal="true"
            aria-labelledby="file-delivery-title"
            aria-describedby="file-delivery-description"
          >
            <header className="flex shrink-0 items-start gap-3 border-b border-[var(--color-border)] p-5 pb-4">
              <span className="grid h-11 w-11 shrink-0 place-items-center rounded-2xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                {deliveryPurpose === "AGENT_UPDATE" ? (
                  <ShieldCheck size={20} aria-hidden="true" />
                ) : (
                  <Send size={20} aria-hidden="true" />
                )}
              </span>
              <div className="min-w-0 flex-1">
                <h2
                  id="file-delivery-title"
                  className="m-0 text-base font-bold leading-snug text-[var(--color-foreground)]"
                >
                  {deliveryPurpose === "AGENT_UPDATE"
                    ? `Deploy LabGuard Agent ${deliveryFile.agent_version}`
                    : "Send file to devices"}
                </h2>
                <p className="m-0 mt-1 break-words text-[12px] text-[var(--color-muted)]">
                  {deliveryFile.original_filename} ·{" "}
                  {formatSize(deliveryFile.file_size)}
                </p>
              </div>
              <button
                ref={modalCloseRef}
                type="button"
                aria-label="Close"
                disabled={sendToDevices.isPending}
                onClick={closeDelivery}
                className="grid h-9 w-9 shrink-0 place-items-center rounded-full text-[var(--color-muted)] outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-40"
              >
                <X size={17} aria-hidden="true" />
              </button>
            </header>

            <div className="min-h-0 flex-1 overflow-y-auto p-5 pt-4">
              <p
                id="file-delivery-description"
                className="m-0 rounded-2xl bg-[var(--color-surface-subtle)] px-3.5 py-3 text-[12px] leading-relaxed text-[var(--color-muted)]"
              >
                {deliveryPurpose === "AGENT_UPDATE"
                  ? "The service downloads the verified wheel, installs it as LocalSystem, then restarts. Only updater-capable clients can receive OTA updates."
                  : "Files are saved as uploaded to the active user's Downloads\\LabGuard folder. If no user is signed in, they go to the agent service account's profile. Files are not executed."}
              </p>

              <div className="mb-3 mt-5 flex flex-wrap items-center justify-between gap-2">
                <h3 className="m-0 text-[13px] font-bold text-[var(--color-foreground)]">
                  Choose devices
                </h3>
                <span className="text-[12px] text-[var(--color-muted)]">
                  {selectedDeviceIds.length} of {MAX_DELIVERY_DEVICES} selected
                </span>
              </div>

              {devices.isError && <QueryError error={devices.error} />}
              {devices.isLoading ? (
                <Skeleton rows={3} />
              ) : eligibleDevices.length ? (
                <>
                  <div className="mb-3 flex flex-col gap-2 sm:flex-row">
                    <label className="relative min-w-0 flex-1">
                      <Search
                        size={15}
                        aria-hidden="true"
                        className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--color-muted)]"
                      />
                      <input
                        type="search"
                        value={deviceSearch}
                        onChange={(event) =>
                          setDeviceSearch(event.target.value)
                        }
                        placeholder="Search devices…"
                        aria-label="Search devices"
                        className="h-10 w-full rounded-xl border border-[var(--color-border-strong)] bg-[var(--color-surface)] pl-9 pr-3 text-base text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)] focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary)]/25 sm:text-sm"
                      />
                    </label>
                    <button
                      type="button"
                      onClick={toggleFilteredDevices}
                      className="h-10 shrink-0 rounded-xl border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-3.5 text-[13px] font-semibold text-[var(--color-foreground)] outline-none transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                    >
                      {allFilteredSelected ? "Clear selection" : "Select all"}
                    </button>
                  </div>

                  {filteredDevices.length ? (
                    <div className="grid max-h-72 gap-1.5 overflow-y-auto pr-1">
                      {filteredDevices.map((device) => {
                        const checked = selectedDeviceIds.includes(device.id);
                        const disabled =
                          !checked &&
                          selectedDeviceIds.length >= MAX_DELIVERY_DEVICES;
                        return (
                          <label
                            key={device.id}
                            className={`flex min-h-12 cursor-pointer items-center gap-3 rounded-2xl border px-3 py-2 transition ${
                              checked
                                ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)]/60 ring-1 ring-[var(--color-primary)]/30"
                                : "border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"
                            } ${disabled ? "cursor-not-allowed opacity-50" : ""}`}
                          >
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={disabled}
                              onChange={() => toggleDevice(device.id, checked)}
                              className="h-4 w-4 shrink-0 accent-[var(--color-primary)]"
                            />
                            <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-[var(--color-surface-subtle)] text-[var(--color-primary)]">
                              <Monitor size={16} aria-hidden="true" />
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="block break-words text-[13px] font-semibold leading-snug text-[var(--color-foreground)]">
                                {device.assigned_name || device.hostname}
                              </span>
                              {(device.assigned_name ||
                                deliveryPurpose === "AGENT_UPDATE") && (
                                <span className="mt-0.5 block break-words text-[11px] text-[var(--color-muted)]">
                                  {device.assigned_name ? device.hostname : ""}
                                  {device.assigned_name &&
                                  deliveryPurpose === "AGENT_UPDATE"
                                    ? " · "
                                    : ""}
                                  {deliveryPurpose === "AGENT_UPDATE"
                                    ? `Agent v${device.agent_version ?? "unknown"}`
                                    : ""}
                                </span>
                              )}
                            </span>
                            {checked && (
                              <Check
                                size={16}
                                aria-hidden="true"
                                className="shrink-0 text-[var(--color-primary)]"
                              />
                            )}
                          </label>
                        );
                      })}
                    </div>
                  ) : (
                    <p className="m-0 rounded-2xl border border-dashed border-[var(--color-border-strong)] px-4 py-6 text-center text-[12px] text-[var(--color-muted)]">
                      No devices match “{deviceSearch.trim()}”.
                    </p>
                  )}
                </>
              ) : (
                <Empty
                  title="No approved devices"
                  detail="Only approved and enabled devices can receive files."
                />
              )}

              {confirmDeploy && deliveryPurpose === "AGENT_UPDATE" && (
                <div
                  className="mt-4 flex gap-3 rounded-2xl border border-[var(--color-warning)]/40 bg-[var(--color-warning-soft)] px-3.5 py-3 text-[12px] leading-relaxed text-[var(--color-foreground)]"
                  role="alert"
                >
                  <AlertTriangle
                    size={17}
                    aria-hidden="true"
                    className="mt-0.5 shrink-0 text-[var(--color-warning)]"
                  />
                  <span>
                    Deploy LabGuard Agent {deliveryFile.agent_version} to{" "}
                    {selectedDeviceIds.length} device
                    {selectedDeviceIds.length === 1 ? "" : "s"}? Each selected
                    service will restart.
                  </span>
                </div>
              )}

              <div className="mt-5 border-t border-[var(--color-border)] pt-4">
                <div className="mb-2 flex items-center justify-between gap-3">
                  <h3 className="m-0 text-[12px] font-bold text-[var(--color-foreground)]">
                    Delivery status
                  </h3>
                  <span className="text-[11px] text-[var(--color-muted)]">
                    Updates automatically
                  </span>
                </div>
                {deliveries.isError && <QueryError error={deliveries.error} />}
                {deliveries.isLoading ? (
                  <Skeleton rows={2} />
                ) : deliveries.data?.length ? (
                  <ul className="m-0 grid max-h-48 list-none gap-1.5 overflow-y-auto p-0 pr-1">
                    {deliveries.data.map((item: FileDeliveryRecord) => (
                      <li
                        key={item.id}
                        className="rounded-xl bg-[var(--color-surface-subtle)] px-3 py-2 text-[12px]"
                      >
                        <span className="flex flex-wrap items-center justify-between gap-2">
                          <span className="min-w-0 break-words font-semibold text-[var(--color-foreground)]">
                            {item.device_name}
                          </span>
                          <span className="flex shrink-0 items-center gap-2">
                            <StatusBadge value={item.status} />
                            {item.result_code && (
                              <span className="text-[var(--color-muted)]">
                                {item.result_code}
                              </span>
                            )}
                          </span>
                        </span>
                        {item.target_path && (
                          <code
                            className="mt-1 block truncate text-[11px] text-[var(--color-muted)]"
                            title={item.target_path}
                          >
                            {item.target_path}
                          </code>
                        )}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="m-0 text-[12px] text-[var(--color-muted)]">
                    No delivery requests yet.
                  </p>
                )}
              </div>
            </div>

            <footer className="shrink-0 border-t border-[var(--color-border)] bg-[var(--color-surface)] p-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-5">
              <p className="m-0 mb-3 text-[11px] leading-relaxed text-[var(--color-muted)]">
                Select up to {MAX_DELIVERY_DEVICES}. Offline devices receive the
                file when they reconnect.
              </p>
              <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
                <button
                  type="button"
                  disabled={sendToDevices.isPending}
                  onClick={() =>
                    confirmDeploy ? setConfirmDeploy(false) : closeDelivery()
                  }
                  className="inline-flex h-10 items-center justify-center rounded-xl border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-4 text-[13px] font-semibold text-[var(--color-foreground)] outline-none transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50"
                >
                  {confirmDeploy ? "Back" : "Cancel"}
                </button>
                <Button
                  disabled={
                    !selectedDeviceIds.length ||
                    sendToDevices.isPending ||
                    selectedDeviceIds.length > MAX_DELIVERY_DEVICES
                  }
                  onClick={() => {
                    if (deliveryPurpose === "AGENT_UPDATE" && !confirmDeploy) {
                      setConfirmDeploy(true);
                      return;
                    }
                    sendToDevices.mutate({
                      file: deliveryFile,
                      deviceIds: selectedDeviceIds,
                      purpose: deliveryPurpose,
                    });
                  }}
                >
                  <Send size={13} aria-hidden="true" />
                  {sendToDevices.isPending
                    ? "Sending…"
                    : confirmDeploy
                      ? `Confirm deploy to ${selectedDeviceIds.length} device${selectedDeviceIds.length === 1 ? "" : "s"}`
                      : `${deliveryPurpose === "AGENT_UPDATE" ? "Deploy update" : "Send"} to ${selectedDeviceIds.length} device${selectedDeviceIds.length === 1 ? "" : "s"}`}
                </Button>
              </div>
            </footer>
          </section>
        </div>
      )}

      {deleteFile && (
        <div
          className="fixed inset-0 z-[110] grid place-items-end bg-slate-950/45 p-3 backdrop-blur-sm sm:place-items-center sm:p-4"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !remove.isPending)
              setDeleteFile(null);
          }}
        >
          <section
            className="w-full max-w-md rounded-3xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="delete-file-title"
            aria-describedby="delete-file-description"
          >
            <span className="mb-3 grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-danger-soft)] text-[var(--color-danger)]">
              <Trash2 size={20} aria-hidden="true" />
            </span>
            <h2
              id="delete-file-title"
              className="m-0 text-base font-bold text-[var(--color-foreground)]"
            >
              Delete this file?
            </h2>
            <p
              id="delete-file-description"
              className="mb-0 mt-2 break-words text-[13px] leading-relaxed text-[var(--color-muted)]"
            >
              {deleteFile.original_filename} will be removed from the server.
              Devices that already received it keep their copy.
            </p>
            <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <button
                ref={deleteCancelRef}
                type="button"
                disabled={remove.isPending}
                onClick={() => setDeleteFile(null)}
                className="inline-flex h-10 items-center justify-center rounded-xl border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-4 text-[13px] font-semibold text-[var(--color-foreground)] outline-none transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={remove.isPending}
                onClick={() => remove.mutate(deleteFile.id)}
                className="inline-flex h-10 items-center justify-center gap-1.5 rounded-xl bg-[var(--color-danger)] px-4 text-[13px] font-semibold text-white outline-none transition hover:opacity-90 focus-visible:ring-2 focus-visible:ring-[var(--color-danger)] disabled:opacity-50"
              >
                <Trash2 size={14} aria-hidden="true" />{" "}
                {remove.isPending ? "Deleting…" : "Delete file"}
              </button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
