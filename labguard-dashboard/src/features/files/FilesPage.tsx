import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileArchive, FileUp, RotateCcw, Send, ShieldCheck, Trash2 } from "lucide-react";
import { Button, Empty, PageHeader, Panel, QueryError, Skeleton, StatusBadge } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { canManageLabs } from "../auth/api";
import { useAuth } from "../auth/AuthProvider";
import { filesApi } from "./api";
import { devicesApi } from "../devices/api";
import type { FileDeliveryRecord, FileUploadRecord } from "../../lib/types";

type QueuedFile = { key: string; file: File; error?: string };
const ACCEPTED_FILES = ".exe,.msi,.msix,.appx,.zip";
const ACCEPTED_FILES_WITH_WHEELS = `${ACCEPTED_FILES},.whl`;
const MAX_BATCH_FILES = 50;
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

function formatDate(value: string) {
  return new Date(value).toLocaleString();
}

export function FilesPage() {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  const toast = useToast();
  const inputRef = useRef<HTMLInputElement>(null);
  const [queue, setQueue] = useState<QueuedFile[]>([]);
  const [progress, setProgress] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [deliveryFile, setDeliveryFile] = useState<FileUploadRecord | null>(null);
  const [deliveryPurpose, setDeliveryPurpose] = useState<"FILE" | "AGENT_UPDATE">("FILE");
  const [selectedDeviceIds, setSelectedDeviceIds] = useState<string[]>([]);
  const uploads = useQuery({ queryKey: ["files"], queryFn: filesApi.list });
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list, enabled: !!deliveryFile });
  const deliveries = useQuery({
    queryKey: ["file-deliveries", deliveryFile?.id],
    queryFn: () => filesApi.deliveries(deliveryFile!.id),
    enabled: !!deliveryFile,
    refetchInterval: 3000,
  });
  const upload = useMutation({
    mutationFn: (items: QueuedFile[]) => filesApi.upload(items.map((item) => item.file), setProgress),
    onMutate: (items) => {
      setProgress(0);
      setQueue((current) => current.map((item) =>
        items.some((uploading) => uploading.key === item.key) ? { ...item, error: undefined } : item));
    },
    onSuccess: async (results, items) => {
      const uploaded = results.filter((result) => result.status === "UPLOADED").length;
      const resultByKey = new Map(items.map((item, index) => [item.key, results[index]]));
      setQueue((current) => current.flatMap((item) => {
        const result = resultByKey.get(item.key);
        if (!result) return [item];
        if (result.status === "UPLOADED") return [];
        return [{ ...item, error: result.message ?? result.error_code ?? "Upload failed." }];
      }));
      await queryClient.invalidateQueries({ queryKey: ["files"] });
      const failed = results.length - uploaded;
      toast(failed ? `${uploaded} uploaded, ${failed} failed. Retry the failed files below.` : `${uploaded} file${uploaded === 1 ? "" : "s"} uploaded.`,
        failed ? "error" : "success");
    },
    onError: (error: Error, items) => {
      setQueue((current) => current.map((item) => items.some((failed) => failed.key === item.key)
        ? { ...item, error: error.message } : item));
      toast(`Upload failed. ${error.message}`, "error");
    },
  });
  const remove = useMutation({
    mutationFn: filesApi.remove,
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["files"] });
      toast("File deleted.");
    },
    onError: (error: Error) => toast(`File could not be deleted. ${error.message}`, "error"),
  });
  const download = useMutation({
    mutationFn: (file: FileUploadRecord) => filesApi.download(file.id),
    onSuccess: (blob, file) => {
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = file.original_filename;
      anchor.click();
      URL.revokeObjectURL(url);
    },
    onError: (error: Error) => toast(`File could not be downloaded. ${error.message}`, "error"),
  });
  const sendToDevices = useMutation({
    mutationFn: ({ file, deviceIds, purpose }: { file: FileUploadRecord; deviceIds: string[]; purpose: "FILE" | "AGENT_UPDATE" }) =>
      filesApi.sendToDevices(file.id, deviceIds, purpose),
    onSuccess: async (records, { file, purpose }) => {
      await queryClient.invalidateQueries({ queryKey: ["file-deliveries", file.id] });
      toast(`${purpose === "AGENT_UPDATE" ? "Client update" : "File delivery"} queued for ${records.length} device${records.length === 1 ? "" : "s"}.`);
    },
    onError: (error: Error) => toast(`Could not send file to devices. ${error.message}`, "error"),
  });

  const addFiles = (selected: FileList | File[]) => {
    let incoming = Array.from(selected);
    if (admin?.role !== "SUPER_ADMIN" && incoming.some((file) => file.name.toLowerCase().endsWith(".whl"))) {
      toast("Only a Super Admin can upload client update wheels.", "error");
      incoming = incoming.filter((file) => !file.name.toLowerCase().endsWith(".whl"));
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

  if (!canManageLabs(admin?.role)) {
    return <><PageHeader eyebrow="FILE MANAGEMENT" title="File uploads" /><Panel><p className="m-0 text-xs text-[var(--color-muted)]">LAB_ADMIN access is required to manage uploaded files.</p></Panel></>;
  }

  return <>
    <PageHeader eyebrow="FILE MANAGEMENT" title="File uploads" description="Upload installer files to the LabGuard server. Uploaded files are automatically deleted after 24 hours." />
    <Panel>
      <div
        className={`rounded-xl border border-dashed p-6 text-center transition-colors ${dragging ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)]" : "border-[var(--color-border-strong)]"}`}
        onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => { event.preventDefault(); setDragging(false); addFiles(event.dataTransfer.files); }}
      >
        <FileUp className="mx-auto mb-2 text-[var(--color-primary)]" size={24} />
        <p className="mb-1 text-[11px] font-semibold text-[var(--color-foreground)]">Choose files or drag them here</p>
        <p className="mb-3 text-[12px] text-[var(--color-muted)]">EXE, MSI, MSIX, APPX, ZIP{admin?.role === "SUPER_ADMIN" ? ", or a LabGuard client WHL for OTA updates" : ""} · up to {MAX_BATCH_FILES} files per batch</p>
        <input ref={inputRef} className="hidden" type="file" multiple accept={admin?.role === "SUPER_ADMIN" ? ACCEPTED_FILES_WITH_WHEELS : ACCEPTED_FILES}
          onChange={(event) => { if (event.target.files) addFiles(event.target.files); event.target.value = ""; }} />
        <Button disabled={upload.isPending} onClick={() => inputRef.current?.click()}>
          <FileArchive size={14} /> Select files
        </Button>
      </div>
      {queue.length > 0 && <div className="mt-4">
        <div className="mb-2 flex items-center justify-between gap-3">
          <h2 className="m-0 text-[11px] font-bold">Upload queue ({queue.length})</h2>
          <div className="flex gap-2">
            {failedFiles.length > 0 && <Button disabled={upload.isPending} onClick={() => startUpload(failedFiles)}><RotateCcw size={13} /> Retry failed ({failedFiles.length})</Button>}
            {readyFiles.length > 0 && <Button disabled={upload.isPending} onClick={() => startUpload(readyFiles)}><FileUp size={13} /> Upload{readyFiles.length > 1 ? ` ${readyFiles.length} files` : " file"}</Button>}
          </div>
        </div>
        {upload.isPending && <div className="mb-3" aria-label="Upload progress">
          <div className="mb-1 flex justify-between text-[12px] text-[var(--color-muted)]"><span>Uploading files…</span><span>{progress}%</span></div>
          <progress className="h-2 w-full accent-[var(--color-primary)]" max={100} value={progress} />
        </div>}
        <ul className="m-0 divide-y divide-[var(--color-border)] p-0">
          {queue.map((item) => <li key={item.key} className="flex items-center justify-between gap-3 py-2 text-[12px]">
            <span className="min-w-0 truncate">{item.file.name} <span className="text-[var(--color-muted)]">({formatSize(item.file.size)})</span></span>
            <span className={item.error ? "shrink-0 text-red-600" : "shrink-0 text-[var(--color-muted)]"}>{item.error ? `Failed: ${item.error}` : upload.isPending ? "Uploading" : "Ready"}</span>
          </li>)}
        </ul>
      </div>}
    </Panel>

    <Panel>
      <div className="mb-3 flex items-center justify-between"><h2 className="m-0 text-[13px] font-bold">Uploaded files</h2><span className="text-[12px] text-[var(--color-muted)]">Stored on this server · expire after 24 hours</span></div>
      {uploads.isError && <QueryError error={uploads.error} />}
      {uploads.isLoading ? <Skeleton rows={5} /> : uploads.data?.length ? (
        <div className="overflow-auto">
          <table className="w-full min-w-[760px] border-collapse">
            <thead><tr>{["File name", "Size", "Uploaded", "Expires", "Status", "Actions"].map((label) => <th key={label} className="border-b border-[var(--color-border)] px-3 py-2 text-left text-[12px] font-semibold text-[var(--color-muted)]">{label}</th>)}</tr></thead>
            <tbody>{uploads.data.map((file) => <tr key={file.id}>
              <td className="max-w-[280px] truncate border-b border-[var(--color-border)] px-3 py-2.5 text-[12px]" title={file.original_filename}>{file.original_filename}{file.agent_version && <span className="ml-2 inline-flex rounded bg-[var(--color-primary-soft)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--color-primary)]">Client v{file.agent_version}</span>}</td>
              <td className="border-b border-[var(--color-border)] px-3 py-2.5 text-[12px] text-[var(--color-muted)]">{formatSize(file.file_size)}</td>
              <td className="border-b border-[var(--color-border)] px-3 py-2.5 text-[12px] text-[var(--color-muted)]">{formatDate(file.uploaded_at)}</td>
              <td className="border-b border-[var(--color-border)] px-3 py-2.5 text-[12px] text-[var(--color-muted)]">{formatDate(file.expires_at)}</td>
              <td className="border-b border-[var(--color-border)] px-3 py-2.5"><StatusBadge value={file.status} /></td>
              <td className="border-b border-[var(--color-border)] px-3 py-2.5"><div className="flex gap-1">
                {file.status === "UPLOADED" && <Button disabled={download.isPending} aria-label={`Download ${file.original_filename}`} onClick={() => download.mutate(file)}><Download size={13} /></Button>}
                {file.status === "UPLOADED" && !file.agent_version && <Button aria-label={`Send ${file.original_filename} to devices`} onClick={() => { setDeliveryFile(file); setDeliveryPurpose("FILE"); setSelectedDeviceIds([]); }}><Send size={13} /> Send</Button>}
                {file.status === "UPLOADED" && file.agent_version && admin?.role === "SUPER_ADMIN" && <Button aria-label={`Deploy LabGuard client ${file.agent_version}`} onClick={() => { setDeliveryFile(file); setDeliveryPurpose("AGENT_UPDATE"); setSelectedDeviceIds([]); }}><ShieldCheck size={13} /> Deploy update</Button>}
                {file.status !== "DELETED" && <Button disabled={remove.isPending} aria-label={`Delete ${file.original_filename}`} className="text-red-700" onClick={() => { if (window.confirm(`Delete ${file.original_filename}?`)) remove.mutate(file.id); }}><Trash2 size={13} /></Button>}
              </div></td>
            </tr>)}</tbody>
          </table>
        </div>
      ) : <Empty title="No uploaded files" detail="Select one or more installer files above to begin." />}
    </Panel>

    {deliveryFile && <Panel>
      <div className="mb-3 flex items-center justify-between gap-3">
        <div><h2 className="m-0 text-[13px] font-bold">{deliveryPurpose === "AGENT_UPDATE" ? `Deploy LabGuard Agent ${deliveryFile.agent_version}` : `Send ${deliveryFile.original_filename} to devices`}</h2>
          <p className="mb-0 mt-1 text-[12px] text-[var(--color-muted)]">{deliveryPurpose === "AGENT_UPDATE" ? "The service downloads the verified wheel, installs it as LocalSystem, then restarts. Only updater-capable clients can receive OTA updates." : "Files are saved as uploaded to the active user's Downloads\\LabGuard folder. If no user is signed in, they go to the agent service account's profile. Files are not executed."}</p></div>
        <Button onClick={() => { setDeliveryFile(null); setDeliveryPurpose("FILE"); setSelectedDeviceIds([]); }}>Close</Button>
      </div>
      {devices.isError && <QueryError error={devices.error} />}
      {devices.isLoading ? <Skeleton rows={3} /> : (devices.data ?? []).filter((device) => device.enabled && device.enrollment_state === "APPROVED").length ?
        <div className="max-h-48 space-y-1 overflow-auto">
          {(devices.data ?? []).filter((device) => device.enabled && device.enrollment_state === "APPROVED").map((device) => {
            const checked = selectedDeviceIds.includes(device.id);
            return <label key={device.id} className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[12px] hover:bg-[var(--color-surface-subtle)]">
              <input type="checkbox" checked={checked} onChange={() => setSelectedDeviceIds((current) => checked ? current.filter((id) => id !== device.id) : [...current, device.id])} />
              <span>{device.assigned_name || device.hostname}{deliveryPurpose === "AGENT_UPDATE" && <span className="ml-1 text-[var(--color-muted)]">(v{device.agent_version ?? "unknown"})</span>}</span>
            </label>;
          })}
        </div> : <Empty title="No approved devices" detail="Only approved and enabled devices can receive files." />}
      <div className="mt-3"><Button disabled={!selectedDeviceIds.length || sendToDevices.isPending || selectedDeviceIds.length > 50}
        onClick={() => {
          if (deliveryPurpose === "AGENT_UPDATE" && !window.confirm(`Deploy LabGuard Agent ${deliveryFile.agent_version} to ${selectedDeviceIds.length} device${selectedDeviceIds.length === 1 ? "" : "s"}? Each selected service will restart.`)) return;
          sendToDevices.mutate({ file: deliveryFile, deviceIds: selectedDeviceIds, purpose: deliveryPurpose });
        }}>
        <Send size={13} /> {deliveryPurpose === "AGENT_UPDATE" ? "Deploy update" : "Send"} to {selectedDeviceIds.length} device{selectedDeviceIds.length === 1 ? "" : "s"}
      </Button><span className="ml-2 text-[12px] text-[var(--color-muted)]">Select up to 50. Offline devices receive the file when they reconnect.</span></div>
      <div className="mt-4 border-t border-[var(--color-border)] pt-3">
        <h3 className="mb-2 mt-0 text-[11px] font-bold">Delivery status</h3>
        {deliveries.isError && <QueryError error={deliveries.error} />}
        {deliveries.isLoading ? <Skeleton rows={2} /> : deliveries.data?.length ? <ul className="m-0 space-y-1 p-0">
          {deliveries.data.map((item: FileDeliveryRecord) => <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <span>{item.device_name}</span><span className="flex items-center gap-2"><StatusBadge value={item.status} />{item.result_code && <span className="text-[var(--color-muted)]">{item.result_code}</span>}</span>
            {item.target_path && <code className="w-full truncate text-[12px] text-[var(--color-muted)]" title={item.target_path}>{item.target_path}</code>}
          </li>)}
        </ul> : <p className="m-0 text-[12px] text-[var(--color-muted)]">No delivery requests yet.</p>}
      </div>
    </Panel>}
  </>;
}
