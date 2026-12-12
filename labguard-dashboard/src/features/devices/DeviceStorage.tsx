import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ChevronRight, Download, HardDrive, RefreshCw, RotateCcw, ShieldCheck, Trash2 } from "lucide-react";
import { Button, Panel, PanelTitle } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { devicesApi } from "./api";
import type {
  StorageEntry,
  StorageOperationResponse,
  StorageQuarantineItem,
} from "../../lib/types";

const chartColors = ["#4a83d4", "#20a078", "#c28b26", "#9b6bd3", "#d05b65", "#318ca5", "#d57939", "#66865b"];
const maxDownloadBytes = 25  * 1024 * 1024 * 1024;
const maxFolderDownloadBytes = 5 * 1024 * 1024 * 1024;
const pendingStorageCacheLoads = new Map<string, Promise<StorageOperationResponse>>();

function loadSavedStorageScan(deviceId: string) {
  const pending = pendingStorageCacheLoads.get(deviceId);
  if (pending) return pending;
  const request = devicesApi.loadStorageScanCache(deviceId);
  pendingStorageCacheLoads.set(deviceId, request);
  request.then(
    () => { if (pendingStorageCacheLoads.get(deviceId) === request) pendingStorageCacheLoads.delete(deviceId); },
    () => { if (pendingStorageCacheLoads.get(deviceId) === request) pendingStorageCacheLoads.delete(deviceId); },
  );
  return request;
}

function normalizedPath(value: string) {
  return value.replace(/[\\/]+$/, "").toLocaleLowerCase();
}

function isSameOrChildPath(path: string, root: string) {
  const normalizedPathValue = normalizedPath(path);
  const normalizedRoot = normalizedPath(root);
  return normalizedPathValue === normalizedRoot || normalizedPathValue.startsWith(`${normalizedRoot}\\`);
}

function hasCachedFolder(scan: StorageOperationResponse, path: string) {
  return (scan.scanned_paths ?? []).some((item) => normalizedPath(item) === normalizedPath(path));
}

function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return "Unavailable";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

function formatDuration(milliseconds: number): string {
  return milliseconds < 1000
    ? `${milliseconds} ms`
    : `${(milliseconds / 1000).toFixed(2)} s`;
}

function resultError(result: StorageOperationResponse) {
  const messages: Record<string, string> = {
    no_fixed_volumes: "No fixed storage volumes were found.",
    no_mounted_volumes: "No mounted storage volumes were found.",
    path_not_allowed: "That path is outside a mounted volume, is a volume root, or contains a link.",
    path_not_found: "That path no longer exists. Run a new scan.",
    not_a_regular_file_or_directory: "Only regular files and folders can be quarantined.",
    folder_too_large: "Folders larger than 5 GiB cannot be downloaded as a ZIP.",
    folder_too_many_files: "This folder contains too many entries to package safely.",
    path_type_changed: "The item's type changed since it was scanned. Scan it again before quarantining.",
    quarantine_index_unavailable: "The endpoint quarantine index could not be read.",
    quarantine_index_invalid: "The endpoint quarantine index is invalid; no files were moved.",
    storage_state_unavailable: "Persistent agent storage is unavailable on the endpoint.",
    storage_cache_unavailable: "No saved storage scan exists on the endpoint yet.",
    storage_cache_invalid: "The saved storage scan is invalid; scan mounted volumes again.",
    storage_cache_write_failed: "The latest storage scan could not be saved on the endpoint.",
    quarantine_index_write_failed: "The quarantine index could not be updated; a purge may already have completed. Refresh the list.",
    quarantine_destination_exists: "A quarantine destination already exists. Run a new scan.",
    quarantine_path_invalid: "The quarantine item failed path-safety checks.",
    quarantine_failed: "Windows could not move the item into quarantine.",
    quarantine_not_found: "The quarantined item is unavailable.",
    quarantine_purge_failed: "The item could not be permanently deleted.",
    quarantine_index_temp_cleanup_failed: "The quarantine index could not be safely updated.",
    restore_target_exists: "An item already exists at the original location. Nothing was restored.",
    restore_failed: "Windows could not restore the quarantined file or folder.",
    request_expired: "The request expired before the endpoint completed it.",
    storage_operation_failed: "The endpoint could not complete the storage operation.",
    storage_result_too_large: "The endpoint result exceeded the supported response size.",
    file_too_large: "Files larger than 25 GiB cannot be downloaded from Storage Explorer.",
    file_changed: "The file changed after it was scanned. Refresh the folder and try again.",
  };
  return messages[result.result_code ?? ""] ?? `Storage operation failed (${result.result_code ?? "unknown error"}).`;
}

function PieChart({ entries }: { entries: StorageEntry[] }) {
  const ranked = entries
    .filter((entry) => entry.size_bytes > 0)
    .sort((a, b) => b.size_bytes - a.size_bytes);
  const visible = ranked.slice(0, 8);
  const otherBytes = ranked.slice(8).reduce((sum, entry) => sum + entry.size_bytes, 0);
  const segments = [
    ...visible.map((entry, index) => ({ label: entry.name, value: entry.size_bytes, color: chartColors[index] })),
    ...(otherBytes ? [{ label: "Other folders", value: otherBytes, color: "#64748b" }] : []),
  ];
  const total = segments.reduce((sum, item) => sum + item.value, 0);
  let cursor = 0;
  const gradient = total
    ? `conic-gradient(${segments.map((item) => {
      const start = cursor;
      cursor += item.value / total * 100;
      return `${item.color} ${start}% ${cursor}%`;
    }).join(", ")})`
    : "conic-gradient(var(--color-border) 0% 100%)";

  return (
    <div className="flex flex-wrap items-center gap-5">
      <div
        role="img"
        aria-label={`Folder size chart for ${entries.length} folders`}
        className="h-40 w-40 shrink-0 rounded-full border border-[var(--color-border)]"
        style={{ background: gradient }}
      />
      <ul className="grid min-w-[180px] flex-1 gap-1.5 text-[11px]">
        {segments.map((item) => (
          <li className="flex items-center justify-between gap-3" key={item.label}>
            <span className="flex min-w-0 items-center gap-2 text-[var(--color-muted)]">
              <i className="h-2.5 w-2.5 shrink-0 rounded-sm" style={{ backgroundColor: item.color }} />
              <span className="truncate">{item.label.slice(0, 20)}{item.label.length > 20 ? "..." : ""}</span>
            </span>
            <strong className="shrink-0 text-[var(--color-foreground)]">{formatBytes(item.value)}</strong>
          </li>
        ))}
        {!segments.length && <li className="text-[var(--color-muted)]">No folder sizes to chart.</li>}
      </ul>
    </div>
  );
}

export function DeviceStorage({ deviceId, isOnline, isSuperAdmin }: {
  deviceId: string;
  isOnline: boolean;
  isSuperAdmin: boolean;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const scanCacheKey = ["device-storage-scan", deviceId] as const;
  const scanCache = useQuery<StorageOperationResponse | null>({
    queryKey: scanCacheKey,
    queryFn: async () => null,
    enabled: false,
    gcTime: Infinity,
  });
  const scanResult = scanCache.data ?? null;
  const [activeVolume, setActiveVolume] = useState<string | null>(
    () => scanCache.data?.volumes[0]?.root ?? null,
  );
  const [currentPath, setCurrentPath] = useState<string | null>(
    () => scanCache.data?.volumes[0]?.root ?? null,
  );
  const [elapsedMs, setElapsedMs] = useState(0);
  const [isLoadingSavedScan, setIsLoadingSavedScan] = useState(false);
  const [quarantineItems, setQuarantineItems] = useState<StorageOperationResponse["quarantine_items"]>([]);
  useEffect(() => {
    let active = true;
    const cached = queryClient.getQueryData<StorageOperationResponse>([
      "device-storage-scan", deviceId,
    ]) ?? null;
    setActiveVolume(cached?.volumes[0]?.root ?? null);
    setCurrentPath(cached?.volumes[0]?.root ?? null);
    setQuarantineItems([]);
    if (!isOnline || !isSuperAdmin) {
      setIsLoadingSavedScan(false);
      return () => { active = false; };
    }
    setIsLoadingSavedScan(true);
    void loadSavedStorageScan(deviceId).then((result) => {
      if (!active) return;
      if (result.status === "COMPLETE") {
        queryClient.setQueryData(scanCacheKey, result);
        const firstVolume = result.volumes[0]?.root ?? null;
        setActiveVolume(firstVolume);
        setCurrentPath(firstVolume);
      } else if (result.result_code === "storage_cache_unavailable") {
        queryClient.setQueryData(scanCacheKey, null);
        setActiveVolume(null);
        setCurrentPath(null);
      } else {
        queryClient.setQueryData(scanCacheKey, null);
        setActiveVolume(null);
        setCurrentPath(null);
        toast(resultError(result), "error");
      }
    }).catch((error: Error) => {
      if (active) toast(`Could not load the saved storage scan. ${error.message}`, "error");
    }).finally(() => {
      if (active) setIsLoadingSavedScan(false);
    });
    return () => { active = false; };
  }, [deviceId, isOnline, isSuperAdmin, queryClient, toast]);
  const scan = useMutation({
    mutationFn: () => devicesApi.scanStorage(deviceId),
    onSuccess: (result) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      queryClient.setQueryData(scanCacheKey, result);
      const firstVolume = result.volumes[0]?.root ?? null;
      setActiveVolume(firstVolume);
      setCurrentPath(firstVolume);
    },
    onError: (error: Error) => toast(`Storage scan failed. ${error.message}`, "error"),
  });
  const folderScan = useMutation({
    mutationFn: ({ scanId, path }: {
      scanId: string;
      path: string;
    }) => devicesApi.scanStorageFolder(deviceId, scanId, path),
    onSuccess: (result, variables) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      const current = queryClient.getQueryData<StorageOperationResponse>(scanCacheKey);
      const updated = {
        ...result,
        action: "SCAN_FOLDER",
        scanned_paths: result.scanned_paths ?? current?.scanned_paths ?? [],
        volumes: current
          ? current.volumes.map((volume) => result.volumes.find(
            (refreshed) => normalizedPath(refreshed.root) === normalizedPath(volume.root),
          ) ?? volume)
          : result.volumes,
        entries: [
          ...(current?.entries ?? []).filter((entry) =>
            !isSameOrChildPath(entry.path, variables.path),
          ),
          ...result.entries,
        ],
      } satisfies StorageOperationResponse;
      queryClient.setQueryData(scanCacheKey, updated);
      setCurrentPath(variables.path);
      toast(`Refreshed ${variables.path}.`);
    },
    onError: (error: Error) => toast(`Folder refresh failed. ${error.message}`, "error"),
  });
  const quarantine = useMutation({
    mutationFn: ({ scanId, path }: { scanId: string; path: string }) =>
      devicesApi.quarantineStorageEntry(deviceId, scanId, path),
    onSuccess: (result) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      toast(`Moved ${result.kind === "FILE" ? "file" : "folder"} to recoverable quarantine: ${result.original_path ?? "item"}. Disk space is not reclaimed while quarantined.`);
      refreshAfterStorageChange();
    },
    onError: (error: Error) => toast(`Could not quarantine item. ${error.message}`, "error"),
  });
  const download = useMutation({
    mutationFn: ({ scanId, entry }: { scanId: string; entry: StorageEntry }) =>
      devicesApi.downloadStorageFile(deviceId, scanId, entry.path),
    onSuccess: (blob, { entry }) => {
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = entry.name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(`Downloaded ${entry.name}.`);
    },
    onError: (error: Error) => toast(`Could not download file. ${error.message}`, "error"),
  });
  const folderDownload = useMutation({
    mutationFn: ({ scanId, entry }: { scanId: string; entry: StorageEntry }) =>
      devicesApi.startStorageFolderDownload(deviceId, scanId, entry.path),
    onSuccess: (result, { entry }) => {
      const link = document.createElement("a");
      link.href = devicesApi.storageFolderDownloadUrl(result.download_url);
      link.rel = "noopener";
      document.body.appendChild(link);
      link.click();
      link.remove();
      toast(`Preparing ${entry.name}.zip. The browser download will start when the ZIP is ready.`);
    },
    onError: (error: Error) => toast(`Could not download folder. ${error.message}`, "error"),
  });
  const quarantineList = useMutation({
    mutationFn: () => devicesApi.listStorageQuarantine(deviceId),
    onSuccess: (result) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      setQuarantineItems(result.quarantine_items);
    },
    onError: (error: Error) => toast(`Could not load quarantine. ${error.message}`, "error"),
  });
  const restore = useMutation({
    mutationFn: (quarantineId: string) =>
      devicesApi.restoreStorageQuarantine(deviceId, quarantineId),
    onSuccess: (result) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      toast(`Restored ${result.original_path ?? "folder"}.`);
      refreshAfterStorageChange();
    },
    onError: (error: Error) => toast(`Could not restore file or folder. ${error.message}`, "error"),
  });
  const purge = useMutation({
    mutationFn: (quarantineIds: string[]) =>
      devicesApi.purgeStorageQuarantine(deviceId, quarantineIds),
    onSuccess: (result) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      const purged = result.purge_results.filter((item) => item.status === "PURGED").length;
      const failed = result.purge_results.filter((item) => item.status === "FAILED");
      if (failed.length) {
        toast(`Permanently deleted ${purged}; ${failed.length} could not be deleted (${failed[0].result_code}).`, "error");
      } else {
        toast(`Permanently deleted ${purged} quarantined item${purged === 1 ? "" : "s"}.`);
      }
      refreshAfterStorageChange();
    },
    onError: (error: Error) => toast(`Could not clear quarantine. ${error.message}`, "error"),
  });
  const volumes = scanResult?.volumes ?? [];
  const volume = volumes.find((item) => item.root === activeVolume) ?? null;
  const currentEntry = scanResult?.entries.find((item) =>
    item.volume_root === activeVolume && normalizedPath(item.path) === normalizedPath(currentPath ?? ""),
  );
  const children = useMemo(() => (scanResult?.entries ?? [])
    .filter((item) => item.volume_root === activeVolume
      && normalizedPath(item.parent_path) === normalizedPath(currentPath ?? ""))
    .sort((a, b) => b.size_bytes - a.size_bytes), [scanResult, activeVolume, currentPath]);
  const isScanning = scan.isPending || folderScan.isPending;
  const busy = isLoadingSavedScan || scan.isPending || folderScan.isPending || quarantine.isPending
    || quarantineList.isPending || restore.isPending || purge.isPending
    || download.isPending || folderDownload.isPending;
  const canBrowse = isSuperAdmin;
  useEffect(() => {
    if (!isScanning) {
      setElapsedMs(0);
      return;
    }
    const startedAt = performance.now();
    const timer = window.setInterval(
      () => setElapsedMs(performance.now() - startedAt),
      100,
    );
    return () => window.clearInterval(timer);
  }, [isScanning]);

  const refreshAfterStorageChange = () => {
    void scan.mutateAsync().then(
      () => quarantineList.mutate(),
      (error: Error) => toast(`The storage action completed, but the folder map could not refresh. ${error.message}`, "error"),
    );
  };

  const quarantineEntry = (entry: StorageEntry) => {
    if (!scanResult?.scan_id) return;
    const confirmed = window.confirm(
      `Move this ${entry.kind === "FILE" ? "file" : "folder"} to recoverable quarantine?\n\n${entry.path}\nReported size: ${formatBytes(entry.size_bytes)}\n\nIt can be restored later. Disk space will not be freed while it remains quarantined.`,
    );
    if (confirmed) quarantine.mutate({ scanId: scanResult.scan_id, path: entry.path });
  };

  const purgeQuarantineItems = (items: StorageQuarantineItem[]) => {
    if (!items.length) return;
    const confirmed = window.confirm(items.length === 1
      ? `Permanently delete this quarantined ${items[0].kind === "FILE" ? "file" : "folder"}?\n\n${items[0].original_path}\n\nThis cannot be restored.`
      : `Permanently delete all ${items.length} quarantined files and folders?\n\nThis cannot be restored.`);
    if (confirmed) purge.mutate(items.map((item) => item.quarantine_id));
  };

  if (!canBrowse) {
    return <Panel><p className="p-4 text-[12px] text-[var(--color-muted)]">Storage exploration and quarantine require Super Admin access.</p></Panel>;
  }

  return (
    <div className="grid gap-4">
      <Panel>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <PanelTitle>Storage explorer</PanelTitle>
            <p className="mt-1 max-w-3xl text-[12px] leading-relaxed text-[var(--color-muted)]">
              Browse and quarantine files or folders anywhere on mounted volumes that the agent account can access. Download scanned files up to 25 GiB, or folders up to 5 GiB as ZIP files. Quarantine is recoverable until you permanently delete an item. Volume roots and linked paths cannot be quarantined; the volume overview is bounded, so open a folder to inspect its contents.
            </p>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <Button disabled={!isOnline || busy} onClick={() => scan.mutate()}>
              <span className="inline-flex items-center gap-1.5">
                {scan.isPending ? <RefreshCw size={14} className="animate-spin" /> : <HardDrive size={14} />}
                {scan.isPending ? "Scanning…" : "Scan mounted volumes"}
              </span>
            </Button>
            <Button disabled={!isOnline || busy} onClick={() => quarantineList.mutate()}>
              {quarantineList.isPending ? "Loading…" : `Quarantine (${quarantineItems.length})`}
            </Button>
          </div>
        </div>
        {!isOnline && <p className="mt-3 text-[12px] text-amber-700">The device must be online to scan or manage quarantine.</p>}
        {isLoadingSavedScan && (
          <p role="status" className="mt-3 text-[12px] text-[var(--color-muted)]">
            Loading the saved storage scan from the agent…
          </p>
        )}
        {isScanning && (
          <p role="status" className="mt-3 text-[12px] text-[var(--color-muted)]">
            Scanning with the optimized scanner · {(elapsedMs / 1000).toFixed(1)} s elapsed…
          </p>
        )}
        {(scan.data?.status === "FAILED" || scan.error) && (
          <p role="alert" className="mt-3 text-[12px] text-red-600">
            {scan.error?.message ?? resultError(scan.data!)}
          </p>
        )}
        {scanResult?.partial && (
          <p role="status" className="mt-3 rounded border border-amber-500/40 bg-amber-500/5 p-2 text-[12px] text-amber-700">
            {scanResult.action === "SCAN"
              ? "The volume overview hit scan limits or skipped inaccessible/linked paths. Displayed sizes may be incomplete."
              : "Some paths were inaccessible or linked and were skipped. Displayed sizes may be incomplete."}
          </p>
        )}
        {scanResult?.truncated && (
          <p role="status" className="mt-2 text-[12px] text-amber-700">
            Scan stopped at its item or time limit. Refresh a folder to inspect its contents separately.
          </p>
        )}
        {scanResult && (
          <p className="mt-2 text-[11px] text-[var(--color-muted)]">
            Scanned {new Date(scanResult.collected_at).toLocaleString()} · {scanResult.entries.length} items
            {" · "}{scanResult.scan_approach === "OPTIMIZED" ? "Optimized" : "Current"}
            {" · client scan "}{scanResult.duration_ms == null
              ? "duration unavailable"
              : formatDuration(scanResult.duration_ms)}.
          </p>
        )}
      </Panel>

      {scanResult && (
        <div className="grid gap-4 xl:grid-cols-[250px_minmax(0,1fr)]">
          <Panel>
            <PanelTitle>Volumes</PanelTitle>
            <div className="mt-3 grid gap-2">
              {volumes.map((item) => (
                <button
                  type="button"
                  key={item.root}
                  aria-pressed={activeVolume === item.root}
                  aria-label={`Select volume ${item.root}`}
                  disabled={!isOnline || busy}
                  onClick={() => {
                    setActiveVolume(item.root);
                    setCurrentPath(item.root);
                    if (scanResult.scan_id && !hasCachedFolder(scanResult, item.root)) {
                      folderScan.mutate({
                        scanId: scanResult.scan_id,
                        path: item.root,
                      });
                    }
                  }}
                  className={`rounded-lg border p-3 text-left ${activeVolume === item.root ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)]" : "border-[var(--color-border)] hover:bg-[var(--color-surface-subtle)]"}`}
                >
                  <strong className="block truncate text-[12px] text-[var(--color-foreground)]">{item.root}</strong>
                  <span className="mt-1 block text-[11px] text-[var(--color-muted)]">
                    {formatBytes(item.free_bytes)} free · {formatBytes(item.used_bytes)} used
                  </span>
                </button>
              ))}
            </div>
            {!volumes.length && <p className="mt-3 text-[12px] text-[var(--color-muted)]">No mounted volumes found.</p>}
          </Panel>

          <Panel className="min-w-0">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex min-w-0 items-center gap-2">
                <Button
                  aria-label="Go to parent folder"
                  disabled={!currentEntry || busy}
                  onClick={() => {
                    if (currentEntry) {
                      const parentPath = currentEntry.parent_path;
                      setCurrentPath(parentPath);
                    }
                  }}
                >
                  <ArrowLeft size={14} />
                </Button>
                <div className="min-w-0">
                  <PanelTitle>{volume?.root ?? "Folder sizes"}</PanelTitle>
                  <p className="max-w-[min(70vw,720px)] truncate font-mono text-[11px] text-[var(--color-muted)]" title={currentPath ?? ""}>
                    {currentPath ?? "Select a volume"}
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {volume && <span className="text-[11px] text-[var(--color-muted)]">{formatBytes(volume.free_bytes)} free of {formatBytes(volume.total_bytes)}</span>}
                <Button
                  aria-label="Refresh current folder"
                  disabled={!isOnline || busy || !scanResult.scan_id || !currentPath}
                  onClick={() => currentPath && scanResult.scan_id && folderScan.mutate({
                    scanId: scanResult.scan_id,
                    path: currentPath,
                  })}
                >
                  <span className="inline-flex items-center gap-1.5">
                    {folderScan.isPending ? <RefreshCw size={14} className="animate-spin" /> : <RefreshCw size={14} />}
                    {folderScan.isPending ? "Refreshing…" : "Refresh"}
                  </span>
                </Button>
              </div>
            </div>

            <div className="mt-4 grid gap-4 lg:grid-cols-[240px_minmax(0,1fr)]">
              <div className="rounded-lg border border-[var(--color-border)] p-3">
                <p className="mb-3 text-[11px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">Folder size map</p>
                {isScanning ? (
                  <div
                    role="status"
                    aria-label="Scanning folder sizes"
                    className="flex h-40 w-full flex-col items-center justify-center gap-2 text-[var(--color-muted)]"
                  >
                    <RefreshCw size={84} className="animate-spin text-[var(--color-primary)]" />
                    <span className="text-[11px]">Calculating folder sizes…</span>
                  </div>
                ) : (
                  <PieChart entries={children.filter((entry) => entry.kind === "DIRECTORY")} />
                )}
              </div>
              <div className="min-w-0 overflow-x-auto rounded-lg border border-[var(--color-border)]">
                <table className="w-full min-w-[600px] text-left text-[12px]">
                  <thead><tr className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] text-[var(--color-muted)]">
                    <th className="p-2.5">Path</th><th className="p-2.5">Size</th><th className="p-2.5">Actions</th>
                  </tr></thead>
                  <tbody>
                    {children.map((entry) => (
                      <tr className="border-b border-[var(--color-border)] last:border-0" key={entry.path}>
                        <td className="max-w-[520px] p-2.5">
                          {entry.kind === "DIRECTORY" ? (
                            <button
                              type="button"
                              onClick={() => {
                                setCurrentPath(entry.path);
                                if (scanResult.scan_id && !hasCachedFolder(scanResult, entry.path)) {
                                  folderScan.mutate({
                                    scanId: scanResult.scan_id,
                                    path: entry.path,
                                  });
                                }
                              }}
                              className="inline-flex max-w-full items-center gap-1.5 text-left font-mono text-[var(--color-primary)] hover:underline"
                              title={entry.path}
                            >
                              <span className="truncate">{entry.name}</span><ChevronRight size={13} className="shrink-0" />
                            </button>
                          ) : <span className="block truncate font-mono">{entry.name}</span>}
                          <span className="block truncate font-mono text-[10px] text-[var(--color-muted)]" title={entry.path}>{entry.path}</span>
                        </td>
                        <td className="whitespace-nowrap p-2.5 font-semibold">{formatBytes(entry.size_bytes)}</td>
                        <td className="whitespace-nowrap p-2.5">
                          <div className="flex flex-wrap gap-1.5">
                            {entry.kind === "FILE" && entry.quarantinable && scanResult?.scan_id && (
                              <Button
                                aria-label={`Download file ${entry.name}`}
                                disabled={busy || !isOnline || entry.size_bytes > maxDownloadBytes}
                                title={entry.size_bytes > maxDownloadBytes
                                  ? "The download limit is 25 GiB"
                                  : "Download this file"}
                                onClick={() => download.mutate({
                                  scanId: scanResult.scan_id!,
                                  entry,
                                })}
                              >
                                <span className="inline-flex items-center gap-1.5">
                                  {download.isPending
                                    ? <RefreshCw size={13} className="animate-spin" />
                                    : <Download size={13} />}
                                  {download.isPending ? "Downloading…" : "Download"}
                                </span>
                              </Button>
                            )}
                            {entry.kind === "DIRECTORY" && entry.quarantinable && scanResult?.scan_id && (
                              <Button
                                aria-label={`Download folder ${entry.name} as ZIP`}
                                disabled={busy || !isOnline || entry.size_bytes > maxFolderDownloadBytes}
                                title={entry.size_bytes > maxFolderDownloadBytes
                                  ? "The ZIP download limit is 5 GiB of uncompressed folder contents"
                                  : "Download this folder as a ZIP"}
                                onClick={() => folderDownload.mutate({
                                  scanId: scanResult.scan_id!,
                                  entry,
                                })}
                              >
                                <span className="inline-flex items-center gap-1.5">
                                  {folderDownload.isPending
                                    ? <RefreshCw size={13} className="animate-spin" />
                                    : <Download size={13} />}
                                  {folderDownload.isPending ? "Preparing…" : "Download as .zip"}
                                </span>
                              </Button>
                            )}
                            {entry.quarantinable ? (
                              <Button
                                aria-label={`Quarantine ${entry.kind === "FILE" ? "file" : "folder"} ${entry.name}`}
                                disabled={busy || !isOnline}
                                onClick={() => quarantineEntry(entry)}
                              >
                                Quarantine {entry.kind === "FILE" ? "file" : "folder"}
                              </Button>
                            ) : <span className="text-[11px] text-[var(--color-muted)]">Read only</span>}
                          </div>
                        </td>
                      </tr>
                    ))}
                    {!children.length && (
                      <tr><td colSpan={3} className="p-6 text-center text-[12px] text-[var(--color-muted)]">No immediate child folders or files reported here. Refresh this path to scan it again.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
            {scanResult.partial && <p className="mt-3 text-[11px] text-[var(--color-muted)]">Displayed sizes include only accessible content and may be partial.</p>}
          </Panel>
        </div>
      )}

      <Panel>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <PanelTitle>Recoverable quarantine</PanelTitle>
            <p className="mt-1 text-[12px] text-[var(--color-muted)]">Quarantined files and folders continue using disk space until permanently deleted. Purging cannot be undone.</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button disabled={!isOnline || busy} onClick={() => quarantineList.mutate()}>
              {quarantineList.isPending ? "Refreshing…" : "Refresh"}
            </Button>
            <Button
              disabled={!isOnline || busy || !quarantineList.data || !quarantineItems.length}
              onClick={() => purgeQuarantineItems(quarantineItems)}
            >
              <span className="inline-flex items-center gap-1.5"><Trash2 size={13} /> Clear all</span>
            </Button>
          </div>
        </div>
        {quarantineList.isError && <p role="alert" className="mt-3 text-[12px] text-red-600">{quarantineList.error.message}</p>}
        {quarantineItems.length ? (
          <div className="mt-3 grid gap-2">
            {quarantineItems.map((item) => (
              <div key={item.quarantine_id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[var(--color-border)] p-3">
                <div className="min-w-0">
                  <strong className="block truncate font-mono text-[11px]" title={item.original_path}>{item.kind === "FILE" ? "File" : "Folder"} · {item.original_path}</strong>
                  <span className="text-[11px] text-[var(--color-muted)]">{formatBytes(item.size_bytes)} · quarantined {new Date(item.quarantined_at).toLocaleString()}</span>
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button disabled={busy || !isOnline} onClick={() => {
                    if (window.confirm(`Restore this ${item.kind === "FILE" ? "file" : "folder"} to its original path?\n\n${item.original_path}`)) {
                      restore.mutate(item.quarantine_id);
                    }
                  }}>
                    <span className="inline-flex items-center gap-1.5"><RotateCcw size={13} /> Restore</span>
                  </Button>
                  <Button
                    disabled={busy || !isOnline}
                    aria-label={`Permanently delete ${item.kind === "FILE" ? "file" : "folder"} ${item.original_path}`}
                    onClick={() => purgeQuarantineItems([item])}
                  >
                    <span className="inline-flex items-center gap-1.5"><Trash2 size={13} /> Permanently delete</span>
                  </Button>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <p className="mt-3 text-[12px] text-[var(--color-muted)]">
            {quarantineList.data ? "No quarantined files or folders are currently listed." : "Load the quarantine list to review, restore, or permanently delete items."}
          </p>
        )}
        {quarantineItems.length > 0 && <p className="mt-3 flex items-center gap-1.5 text-[11px] text-[var(--color-muted)]"><ShieldCheck size={13} /> Only Super Admins can restore or permanently delete quarantined items.</p>}
      </Panel>
    </div>
  );
}
