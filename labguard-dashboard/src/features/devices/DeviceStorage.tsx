import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Archive,
  ArrowLeft,
  ChevronRight,
  Copy,
  Download,
  File,
  Folder,
  HardDrive,
  Info,
  Loader2,
  Lock,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  Trash2,
  WifiOff,
  X,
} from "lucide-react";
import { Button, Panel, PanelTitle } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { devicesApi } from "./api";
import type {
  StorageEntry,
  StorageOperationResponse,
  StorageQuarantineItem,
} from "../../lib/types";

const chartColors = [
  "#4a83d4",
  "#20a078",
  "#c28b26",
  "#9b6bd3",
  "#d05b65",
  "#318ca5",
  "#d57939",
  "#66865b",
];
const maxDownloadBytes = 25 * 1024 * 1024 * 1024;
const maxFolderDownloadBytes = 5 * 1024 * 1024 * 1024;
const pendingStorageCacheLoads = new Map<
  string,
  Promise<StorageOperationResponse>
>();

function loadSavedStorageScan(deviceId: string) {
  const pending = pendingStorageCacheLoads.get(deviceId);
  if (pending) return pending;
  const request = devicesApi.loadStorageScanCache(deviceId);
  pendingStorageCacheLoads.set(deviceId, request);
  request.then(
    () => {
      if (pendingStorageCacheLoads.get(deviceId) === request)
        pendingStorageCacheLoads.delete(deviceId);
    },
    () => {
      if (pendingStorageCacheLoads.get(deviceId) === request)
        pendingStorageCacheLoads.delete(deviceId);
    },
  );
  return request;
}

function normalizedPath(value: string) {
  return value.replace(/[\\/]+$/, "").toLocaleLowerCase();
}

function isSameOrChildPath(path: string, root: string) {
  const normalizedPathValue = normalizedPath(path);
  const normalizedRoot = normalizedPath(root);
  return (
    normalizedPathValue === normalizedRoot ||
    normalizedPathValue.startsWith(`${normalizedRoot}\\`)
  );
}

function hasCachedFolder(scan: StorageOperationResponse, path: string) {
  return (scan.scanned_paths ?? []).some(
    (item) => normalizedPath(item) === normalizedPath(path),
  );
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

function relativeTime(value: string): string {
  const then = new Date(value).getTime();
  if (!Number.isFinite(then)) return value;
  const seconds = Math.max(0, Math.floor((Date.now() - then) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} day${days === 1 ? "" : "s"} ago`;
  return new Date(value).toLocaleDateString();
}

function resultError(result: StorageOperationResponse) {
  const messages: Record<string, string> = {
    no_fixed_volumes: "No fixed storage volumes were found.",
    no_mounted_volumes: "No mounted storage volumes were found.",
    path_not_allowed:
      "That path is outside a mounted volume, is a volume root, or contains a link.",
    path_not_found: "That path no longer exists. Run a new scan.",
    not_a_regular_file_or_directory:
      "Only regular files and folders can be quarantined.",
    folder_too_large:
      "Folders larger than 5 GiB cannot be downloaded as a ZIP.",
    folder_too_many_files:
      "This folder contains too many entries to package safely.",
    path_type_changed:
      "The item's type changed since it was scanned. Scan it again before quarantining.",
    quarantine_index_unavailable:
      "The endpoint quarantine index could not be read.",
    quarantine_index_invalid:
      "The endpoint quarantine index is invalid; no files were moved.",
    storage_state_unavailable:
      "Persistent agent storage is unavailable on the endpoint.",
    storage_cache_unavailable:
      "No saved storage scan exists on the endpoint yet.",
    storage_cache_invalid:
      "The saved storage scan is invalid; scan mounted volumes again.",
    storage_cache_write_failed:
      "The latest storage scan could not be saved on the endpoint.",
    quarantine_index_write_failed:
      "The quarantine index could not be updated; a purge may already have completed. Refresh the list.",
    quarantine_destination_exists:
      "A quarantine destination already exists. Run a new scan.",
    quarantine_path_invalid: "The quarantine item failed path-safety checks.",
    quarantine_failed: "Windows could not move the item into quarantine.",
    quarantine_not_found: "The quarantined item is unavailable.",
    quarantine_purge_failed: "The item could not be permanently deleted.",
    quarantine_index_temp_cleanup_failed:
      "The quarantine index could not be safely updated.",
    restore_target_exists:
      "An item already exists at the original location. Nothing was restored.",
    restore_failed: "Windows could not restore the quarantined file or folder.",
    request_expired: "The request expired before the endpoint completed it.",
    storage_operation_failed:
      "The endpoint could not complete the storage operation.",
    storage_result_too_large:
      "The endpoint result exceeded the supported response size.",
    file_too_large:
      "Files larger than 25 GiB cannot be downloaded from Storage Explorer.",
    file_changed:
      "The file changed after it was scanned. Refresh the folder and try again.",
  };
  return (
    messages[result.result_code ?? ""] ??
    `Storage operation failed (${result.result_code ?? "unknown error"}).`
  );
}

function PieChart({ entries }: { entries: StorageEntry[] }) {
  const ranked = entries
    .filter((entry) => entry.size_bytes > 0)
    .sort((a, b) => b.size_bytes - a.size_bytes);
  const visible = ranked.slice(0, 8);
  const otherBytes = ranked
    .slice(8)
    .reduce((sum, entry) => sum + entry.size_bytes, 0);
  const segments = [
    ...visible.map((entry, index) => ({
      label: entry.name,
      value: entry.size_bytes,
      color: chartColors[index],
    })),
    ...(otherBytes
      ? [{ label: "Other folders", value: otherBytes, color: "#64748b" }]
      : []),
  ];
  const total = segments.reduce((sum, item) => sum + item.value, 0);
  let cursor = 0;
  const gradient = total
    ? `conic-gradient(${segments
        .map((item) => {
          const start = cursor;
          cursor += (item.value / total) * 100;
          return `${item.color} ${start}% ${cursor}%`;
        })
        .join(", ")})`
    : "conic-gradient(var(--color-border) 0% 100%)";

  return (
    <div className="flex flex-wrap items-center gap-5">
      <div className="relative h-40 w-40 shrink-0">
        <div
          role="img"
          aria-label={`Folder size chart for ${entries.length} folders, total ${formatBytes(total)}`}
          className="h-full w-full rounded-full ring-1 ring-[var(--color-border)]"
          style={{ background: gradient }}
        />
        <div className="absolute inset-0 grid place-items-center">
          <div className="grid h-[58%] w-[58%] place-items-center rounded-full bg-[var(--color-surface)] text-center shadow-inner ring-1 ring-[var(--color-border)]">
            <div className="px-2">
              <strong className="block text-[13px] leading-tight text-[var(--color-foreground)]">
                {total ? formatBytes(total) : "—"}
              </strong>
              <span className="block text-[10px] text-[var(--color-muted)]">
                in folders
              </span>
            </div>
          </div>
        </div>
      </div>
      <ul className="grid min-w-[190px] flex-1 gap-1 text-[11px]">
        {segments.map((item) => (
          <li
            className="flex items-center justify-between gap-3 rounded-lg px-1.5 py-1 motion-safe:transition hover:bg-[var(--color-surface-subtle)]"
            key={item.label}
            title={item.label}
          >
            <span className="flex min-w-0 items-center gap-2 text-[var(--color-muted)]">
              <i
                className="h-2.5 w-2.5 shrink-0 rounded-sm"
                style={{ backgroundColor: item.color }}
              />
              <span className="truncate">
                {item.label.slice(0, 20)}
                {item.label.length > 20 ? "..." : ""}
              </span>
            </span>
            <span className="flex shrink-0 items-baseline gap-1.5">
              <span className="text-[10px] text-[var(--color-muted)]">
                {total ? `${((item.value / total) * 100).toFixed(1)}%` : ""}
              </span>
              <strong className="text-[var(--color-foreground)]">
                {formatBytes(item.value)}
              </strong>
            </span>
          </li>
        ))}
        {!segments.length && (
          <li className="text-[var(--color-muted)]">
            No folder sizes to chart.
          </li>
        )}
      </ul>
    </div>
  );
}

type ConfirmState =
  | { kind: "quarantine"; entry: StorageEntry }
  | { kind: "purge"; items: StorageQuarantineItem[] }
  | { kind: "restore"; item: StorageQuarantineItem };

type KindFilter = "ALL" | "DIRECTORY" | "FILE";

export function DeviceStorage({
  deviceId,
  isOnline,
  isSuperAdmin,
}: {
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
  const [quarantineItems, setQuarantineItems] = useState<
    StorageOperationResponse["quarantine_items"]
  >([]);
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState<KindFilter>("ALL");
  const [confirmState, setConfirmState] = useState<ConfirmState | null>(null);
  const cancelButtonRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    setSearch("");
    setKindFilter("ALL");
  }, [currentPath]);

  useEffect(() => {
    let active = true;
    const cached =
      queryClient.getQueryData<StorageOperationResponse>([
        "device-storage-scan",
        deviceId,
      ]) ?? null;
    setActiveVolume(cached?.volumes[0]?.root ?? null);
    setCurrentPath(cached?.volumes[0]?.root ?? null);
    setQuarantineItems([]);
    if (!isOnline || !isSuperAdmin) {
      setIsLoadingSavedScan(false);
      return () => {
        active = false;
      };
    }
    setIsLoadingSavedScan(true);
    void loadSavedStorageScan(deviceId)
      .then((result) => {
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
      })
      .catch((error: Error) => {
        if (active)
          toast(
            `Could not load the saved storage scan. ${error.message}`,
            "error",
          );
      })
      .finally(() => {
        if (active) setIsLoadingSavedScan(false);
      });
    return () => {
      active = false;
    };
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
    onError: (error: Error) =>
      toast(`Storage scan failed. ${error.message}`, "error"),
  });
  const folderScan = useMutation({
    mutationFn: ({ scanId, path }: { scanId: string; path: string }) =>
      devicesApi.scanStorageFolder(deviceId, scanId, path),
    onSuccess: (result, variables) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      const current =
        queryClient.getQueryData<StorageOperationResponse>(scanCacheKey);
      const updated = {
        ...result,
        action: "SCAN_FOLDER",
        scanned_paths: result.scanned_paths ?? current?.scanned_paths ?? [],
        volumes: current
          ? current.volumes.map(
              (volume) =>
                result.volumes.find(
                  (refreshed) =>
                    normalizedPath(refreshed.root) ===
                    normalizedPath(volume.root),
                ) ?? volume,
            )
          : result.volumes,
        entries: [
          ...(current?.entries ?? []).filter(
            (entry) => !isSameOrChildPath(entry.path, variables.path),
          ),
          ...result.entries,
        ],
      } satisfies StorageOperationResponse;
      queryClient.setQueryData(scanCacheKey, updated);
      setCurrentPath(variables.path);
      toast(`Refreshed ${variables.path}.`);
    },
    onError: (error: Error) =>
      toast(`Folder refresh failed. ${error.message}`, "error"),
  });
  const quarantine = useMutation({
    mutationFn: ({ scanId, path }: { scanId: string; path: string }) =>
      devicesApi.quarantineStorageEntry(deviceId, scanId, path),
    onSuccess: (result) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      toast(
        `Moved ${result.kind === "FILE" ? "file" : "folder"} to recoverable quarantine: ${result.original_path ?? "item"}. Disk space is not reclaimed while quarantined.`,
      );
      refreshAfterStorageChange();
    },
    onError: (error: Error) =>
      toast(`Could not quarantine item. ${error.message}`, "error"),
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
    onError: (error: Error) =>
      toast(`Could not download file. ${error.message}`, "error"),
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
      toast(
        `Preparing ${entry.name}.zip. The browser download will start when the ZIP is ready.`,
      );
    },
    onError: (error: Error) =>
      toast(`Could not download folder. ${error.message}`, "error"),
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
    onError: (error: Error) =>
      toast(`Could not load quarantine. ${error.message}`, "error"),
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
    onError: (error: Error) =>
      toast(`Could not restore file or folder. ${error.message}`, "error"),
  });
  const purge = useMutation({
    mutationFn: (quarantineIds: string[]) =>
      devicesApi.purgeStorageQuarantine(deviceId, quarantineIds),
    onSuccess: (result) => {
      if (result.status !== "COMPLETE") {
        toast(resultError(result), "error");
        return;
      }
      const purged = result.purge_results.filter(
        (item) => item.status === "PURGED",
      ).length;
      const failed = result.purge_results.filter(
        (item) => item.status === "FAILED",
      );
      if (failed.length) {
        toast(
          `Permanently deleted ${purged}; ${failed.length} could not be deleted (${failed[0].result_code}).`,
          "error",
        );
      } else {
        toast(
          `Permanently deleted ${purged} quarantined item${purged === 1 ? "" : "s"}.`,
        );
      }
      refreshAfterStorageChange();
    },
    onError: (error: Error) =>
      toast(`Could not clear quarantine. ${error.message}`, "error"),
  });

  const volumes = scanResult?.volumes ?? [];
  const volume = volumes.find((item) => item.root === activeVolume) ?? null;
  const currentEntry = scanResult?.entries.find(
    (item) =>
      item.volume_root === activeVolume &&
      normalizedPath(item.path) === normalizedPath(currentPath ?? ""),
  );
  const children = useMemo(
    () =>
      (scanResult?.entries ?? [])
        .filter(
          (item) =>
            item.volume_root === activeVolume &&
            normalizedPath(item.parent_path) ===
              normalizedPath(currentPath ?? ""),
        )
        .sort((a, b) => b.size_bytes - a.size_bytes),
    [scanResult, activeVolume, currentPath],
  );
  const filteredChildren = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return children.filter(
      (entry) =>
        (kindFilter === "ALL" || entry.kind === kindFilter) &&
        (!query ||
          entry.name.toLocaleLowerCase().includes(query) ||
          entry.path.toLocaleLowerCase().includes(query)),
    );
  }, [children, search, kindFilter]);
  const childrenTotalBytes = children.reduce(
    (sum, entry) => sum + entry.size_bytes,
    0,
  );
  const largestChildBytes = children[0]?.size_bytes ?? 0;
  const quarantineTotalBytes = quarantineItems.reduce(
    (sum, item) => sum + (item.size_bytes ?? 0),
    0,
  );
  const isScanning = scan.isPending || folderScan.isPending;
  const busy =
    isLoadingSavedScan ||
    scan.isPending ||
    folderScan.isPending ||
    quarantine.isPending ||
    quarantineList.isPending ||
    restore.isPending ||
    purge.isPending ||
    download.isPending ||
    folderDownload.isPending;
  const canBrowse = isSuperAdmin;
  const confirmPending =
    confirmState?.kind === "quarantine"
      ? quarantine.isPending
      : confirmState?.kind === "purge"
        ? purge.isPending
        : confirmState?.kind === "restore"
          ? restore.isPending
          : false;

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

  useEffect(() => {
    if (!confirmState) return;
    cancelButtonRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !confirmPending) setConfirmState(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirmState, confirmPending]);

  const refreshAfterStorageChange = () => {
    void scan.mutateAsync().then(
      () => quarantineList.mutate(),
      (error: Error) =>
        toast(
          `The storage action completed, but the folder map could not refresh. ${error.message}`,
          "error",
        ),
    );
  };

  const navigateToPath = (path: string) => {
    setCurrentPath(path);
    if (scanResult?.scan_id && !hasCachedFolder(scanResult, path)) {
      folderScan.mutate({ scanId: scanResult.scan_id, path });
    }
  };

  const breadcrumbSegments = useMemo(() => {
    if (!currentPath) return [];
    const parts = currentPath.split(/[\\/]+/).filter(Boolean);
    if (!parts.length) return [];
    const segments: Array<{ label: string; path: string }> = [];
    let accumulated = /^[a-zA-Z]:$/.test(parts[0]) ? `${parts[0]}\\` : parts[0];
    segments.push({ label: accumulated, path: accumulated });
    for (const part of parts.slice(1)) {
      accumulated = accumulated.endsWith("\\")
        ? `${accumulated}${part}`
        : `${accumulated}\\${part}`;
      segments.push({ label: part, path: accumulated });
    }
    return segments;
  }, [currentPath]);

  const copyCurrentPath = async () => {
    if (!currentPath) return;
    try {
      await navigator.clipboard.writeText(currentPath);
      toast("Path copied.");
    } catch {
      toast("Could not copy the path.", "error");
    }
  };

  const handleConfirm = () => {
    if (!confirmState) return;
    const closeIfComplete = (result: StorageOperationResponse) => {
      if (result.status === "COMPLETE") setConfirmState(null);
    };
    if (confirmState.kind === "quarantine") {
      if (!scanResult?.scan_id) return;
      quarantine.mutate(
        { scanId: scanResult.scan_id, path: confirmState.entry.path },
        { onSuccess: closeIfComplete },
      );
    } else if (confirmState.kind === "purge") {
      purge.mutate(
        confirmState.items.map((item) => item.quarantine_id),
        { onSuccess: closeIfComplete },
      );
    } else {
      restore.mutate(confirmState.item.quarantine_id, {
        onSuccess: closeIfComplete,
      });
    }
  };

  if (!canBrowse) {
    return (
      <Panel className="rounded-2xl">
        <div className="flex items-start gap-3 p-4">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
            <Lock size={18} aria-hidden="true" />
          </span>
          <div>
            <strong className="block text-[13px] text-[var(--color-foreground)]">
              Super Admin access required
            </strong>
            <p className="mt-1 text-[12px] leading-relaxed text-[var(--color-muted)]">
              Storage exploration and quarantine require Super Admin access.
            </p>
          </div>
        </div>
      </Panel>
    );
  }

  const alertCard = (
    tone: "amber" | "red" | "muted",
    icon: ReactNode,
    content: ReactNode,
    role: "status" | "alert" = "status",
  ) => (
    <div
      role={role}
      className={`mt-3 flex items-start gap-2.5 rounded-xl border p-3 text-[12px] leading-relaxed ${
        tone === "amber"
          ? "border-amber-500/40 bg-amber-500/5 text-amber-700 dark:text-amber-300"
          : tone === "red"
            ? "border-red-500/40 bg-red-500/5 text-red-700 dark:text-red-300"
            : "border-[var(--color-border)] bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"
      }`}
    >
      <span className="mt-0.5 shrink-0">{icon}</span>
      <span>{content}</span>
    </div>
  );

  return (
    <div className="grid gap-4">
      <Panel className="rounded-2xl">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex min-w-0 items-start gap-3">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
              <HardDrive size={19} aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <PanelTitle>Storage explorer</PanelTitle>
              <p className="mt-1 max-w-3xl text-[12px] leading-relaxed text-[var(--color-muted)]">
                Browse and quarantine files or folders anywhere on mounted
                volumes that the agent account can access. Quarantine is
                recoverable until you permanently delete an item. Volume roots
                and linked paths cannot be quarantined; the volume overview is
                bounded, so open a folder to inspect its contents.
              </p>
              <div className="mt-2.5 flex flex-wrap gap-1.5 text-[11px]">
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-surface-subtle)] px-2 py-1 text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                  <Download size={11} aria-hidden="true" /> Files up to 25 GiB
                </span>
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-surface-subtle)] px-2 py-1 text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                  <Archive size={11} aria-hidden="true" /> Folders up to 5 GiB
                  as ZIP
                </span>
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-primary-soft)] px-2 py-1 text-[var(--color-primary)]">
                  <ShieldCheck size={11} aria-hidden="true" /> Recoverable
                  quarantine
                </span>
              </div>
            </div>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <Button
              className="bg-[var(--color-primary)] text-white"
              disabled={!isOnline || busy}
              onClick={() => scan.mutate()}
            >
              <span className="inline-flex items-center gap-1.5">
                {scan.isPending ? (
                  <Loader2
                    size={14}
                    className="animate-spin"
                    aria-hidden="true"
                  />
                ) : (
                  <HardDrive size={14} aria-hidden="true" />
                )}
                {scan.isPending ? "Scanning…" : "Scan mounted volumes"}
              </span>
            </Button>
            <Button
              disabled={!isOnline || busy}
              onClick={() => quarantineList.mutate()}
            >
              <span className="inline-flex items-center gap-1.5">
                {quarantineList.isPending ? (
                  <Loader2
                    size={14}
                    className="animate-spin"
                    aria-hidden="true"
                  />
                ) : (
                  <Archive size={14} aria-hidden="true" />
                )}
                {quarantineList.isPending ? "Loading…" : "Quarantine"}
                {quarantineItems.length > 0 && (
                  <span className="rounded-full bg-[var(--color-primary-soft)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--color-primary)]">
                    {quarantineItems.length}
                  </span>
                )}
              </span>
            </Button>
          </div>
        </div>

        {!isOnline &&
          alertCard(
            "amber",
            <WifiOff size={15} aria-hidden="true" />,
            "The device must be online to scan or manage quarantine.",
          )}
        {isLoadingSavedScan &&
          alertCard(
            "muted",
            <Loader2 size={15} className="animate-spin" aria-hidden="true" />,
            "Loading the saved storage scan from the agent…",
          )}
        {isScanning &&
          alertCard(
            "muted",
            <Loader2 size={15} className="animate-spin" aria-hidden="true" />,
            <>
              Scanning with the optimized scanner ·{" "}
              {(elapsedMs / 1000).toFixed(1)} s elapsed…
            </>,
          )}
        {(scan.data?.status === "FAILED" || scan.error) &&
          alertCard(
            "red",
            <AlertTriangle size={15} aria-hidden="true" />,
            scan.error?.message ?? resultError(scan.data!),
            "alert",
          )}
        {scanResult?.partial &&
          alertCard(
            "amber",
            <AlertTriangle size={15} aria-hidden="true" />,
            scanResult.action === "SCAN"
              ? "The volume overview hit scan limits or skipped inaccessible/linked paths. Displayed sizes may be incomplete."
              : "Some paths were inaccessible or linked and were skipped. Displayed sizes may be incomplete.",
          )}
        {scanResult?.truncated &&
          alertCard(
            "amber",
            <Info size={15} aria-hidden="true" />,
            "Scan stopped at its item or time limit. Refresh a folder to inspect its contents separately.",
          )}
        {scanResult && (
          <p className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-[var(--color-muted)]">
            <span className="inline-flex items-center gap-1">
              <RefreshCw size={11} aria-hidden="true" />
              Scanned {new Date(scanResult.collected_at).toLocaleString()}
            </span>
            <span>{scanResult.entries.length} items</span>
            <span>
              {scanResult.scan_approach === "OPTIMIZED"
                ? "Optimized"
                : "Current"}{" "}
              scanner
            </span>
            <span>
              client scan{" "}
              {scanResult.duration_ms == null
                ? "duration unavailable"
                : formatDuration(scanResult.duration_ms)}
            </span>
          </p>
        )}
      </Panel>

      {scanResult && (
        <div className="grid gap-4 xl:grid-cols-[180px_minmax(0,1fr)]">
          <Panel className="rounded-2xl">
            <PanelTitle>Volumes</PanelTitle>
            <div className="mt-3 grid gap-2">
              {volumes.map((item) => {
                if (!item || !item.total_bytes || !item.used_bytes) return null;
                const usedPercent =
                  item.total_bytes > 0
                    ? Math.min(
                        100,
                        Math.max(0, (item.used_bytes / item.total_bytes) * 100),
                      )
                    : 0;
                const selected = activeVolume === item.root;
                return (
                  <button
                    type="button"
                    key={item.root}
                    aria-pressed={selected}
                    aria-label={`Select volume ${item.root}`}
                    disabled={!isOnline || busy}
                    onClick={() => {
                      setActiveVolume(item.root);
                      setCurrentPath(item.root);
                      if (
                        scanResult.scan_id &&
                        !hasCachedFolder(scanResult, item.root)
                      ) {
                        folderScan.mutate({
                          scanId: scanResult.scan_id,
                          path: item.root,
                        });
                      }
                    }}
                    className={`rounded-xl border p-3 text-left outline-none motion-safe:transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-60 ${
                      selected
                        ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] ring-1 ring-[var(--color-primary)]"
                        : "border-[var(--color-border)] hover:bg-[var(--color-surface-subtle)] motion-safe:hover:-translate-y-px"
                    }`}
                  >
                    <span className="flex items-center justify-between gap-2">
                      <strong className="truncate font-mono text-[12px] text-[var(--color-foreground)]">
                        {item.root}
                      </strong>
                      <span className="shrink-0 text-[11px] font-semibold text-[var(--color-muted)]">
                        {usedPercent.toFixed(0)}% used
                      </span>
                    </span>
                    <span
                      className="mt-2 block h-1.5 overflow-hidden rounded-full bg-[var(--color-border)]"
                      role="img"
                      aria-label={`${usedPercent.toFixed(0)} percent used`}
                    >
                      <span
                        className={`block h-full rounded-full motion-safe:transition-all ${
                          usedPercent > 90
                            ? "bg-red-500"
                            : usedPercent > 80
                              ? "bg-amber-500"
                              : "bg-[var(--color-primary)]"
                        }`}
                        style={{ width: `${usedPercent}%` }}
                      />
                    </span>
                    <span className="mt-1.5 block text-[11px] text-[var(--color-muted)]">
                      {formatBytes(item.free_bytes)} free
                    </span>
                    <span className="mt-0.5 block text-[11px] text-[var(--color-muted)]">
                      {formatBytes(item.used_bytes)} used of{" "}
                      {formatBytes(item.total_bytes)}
                    </span>
                  </button>
                );
              })}
            </div>
            {!volumes.length && (
              <p className="mt-3 text-[12px] text-[var(--color-muted)]">
                No mounted volumes found.
              </p>
            )}
          </Panel>

          <Panel className="min-w-0 rounded-2xl">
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
                  <ArrowLeft size={14} aria-hidden="true" />
                </Button>
                <div className="min-w-0">
                  <PanelTitle>{volume?.root ?? "Folder sizes"}</PanelTitle>
                  {breadcrumbSegments.length ? (
                    <nav
                      aria-label="Folder path"
                      title={currentPath ?? ""}
                      className="mt-0.5 flex max-w-[min(70vw,720px)] flex-wrap items-center gap-0.5 font-mono text-[11px]"
                    >
                      {breadcrumbSegments.map((segment, index) => {
                        const isLast = index === breadcrumbSegments.length - 1;
                        return (
                          <span
                            key={segment.path}
                            className="inline-flex items-center gap-0.5"
                          >
                            {index > 0 && (
                              <ChevronRight
                                size={11}
                                className="text-[var(--color-muted)]"
                                aria-hidden="true"
                              />
                            )}
                            <button
                              type="button"
                              disabled={busy || isLast}
                              aria-current={isLast ? "page" : undefined}
                              onClick={() => navigateToPath(segment.path)}
                              className={`rounded-md px-1 py-0.5 outline-none motion-safe:transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
                                isLast
                                  ? "font-semibold text-[var(--color-foreground)]"
                                  : "text-[var(--color-primary)] hover:bg-[var(--color-primary-soft)] hover:underline disabled:opacity-60"
                              }`}
                            >
                              {segment.label}
                            </button>
                          </span>
                        );
                      })}
                      <button
                        type="button"
                        aria-label="Copy current path"
                        title="Copy current path"
                        onClick={() => void copyCurrentPath()}
                        className="ml-1 rounded-md p-1 text-[var(--color-muted)] outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                      >
                        <Copy size={12} aria-hidden="true" />
                      </button>
                    </nav>
                  ) : (
                    <p className="mt-0.5 font-mono text-[11px] text-[var(--color-muted)]">
                      Select a volume
                    </p>
                  )}
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {volume && (
                  <span className="text-[11px] text-[var(--color-muted)]">
                    {formatBytes(volume.free_bytes)} free of{" "}
                    {formatBytes(volume.total_bytes)}
                  </span>
                )}
                <Button
                  aria-label="Refresh current folder"
                  disabled={
                    !isOnline || busy || !scanResult.scan_id || !currentPath
                  }
                  onClick={() =>
                    currentPath &&
                    scanResult.scan_id &&
                    folderScan.mutate({
                      scanId: scanResult.scan_id,
                      path: currentPath,
                    })
                  }
                >
                  <span className="inline-flex items-center gap-1.5">
                    {folderScan.isPending ? (
                      <Loader2
                        size={14}
                        className="animate-spin"
                        aria-hidden="true"
                      />
                    ) : (
                      <RefreshCw size={14} aria-hidden="true" />
                    )}
                    {folderScan.isPending ? "Refreshing…" : "Refresh"}
                  </span>
                </Button>
              </div>
            </div>

            <div className="mt-4 grid gap-4 lg:grid-cols-[280px_minmax(0,1fr)]">
              <div className="rounded-2xl border border-[var(--color-border)] p-3">
                <p className="mb-3 text-[11px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">
                  Folder size map
                </p>
                {isScanning ? (
                  <div
                    role="status"
                    aria-label="Scanning folder sizes"
                    className="flex h-40 w-full flex-col items-center justify-center gap-3 text-[var(--color-muted)]"
                  >
                    <span className="relative grid h-16 w-16 place-items-center">
                      <span className="absolute inset-0 rounded-full border-4 border-[var(--color-border)]" />
                      <span className="absolute inset-0 animate-spin rounded-full border-4 border-transparent border-t-[var(--color-primary)]" />
                      <Folder
                        size={20}
                        className="text-[var(--color-primary)]"
                        aria-hidden="true"
                      />
                    </span>
                    <span className="text-[11px]">
                      Calculating folder sizes…
                    </span>
                  </div>
                ) : (
                  <PieChart
                    entries={children.filter(
                      (entry) => entry.kind === "DIRECTORY",
                    )}
                  />
                )}
                <p className="mt-3 text-[10px] leading-relaxed text-[var(--color-muted)]">
                  Chart covers all folders in this directory, regardless of
                  search or filter.
                </p>
              </div>

              <div className="min-w-0">
                <div className="mb-3 flex flex-wrap items-center gap-2">
                  <label className="relative min-w-[180px] flex-1">
                    <span className="sr-only">Search files and folders</span>
                    <Search
                      size={14}
                      aria-hidden="true"
                      className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]"
                    />
                    <input
                      type="search"
                      value={search}
                      onChange={(event) => setSearch(event.target.value)}
                      placeholder="Search name or path…"
                      className="h-9 w-full rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] pl-8 pr-8 text-[12px] text-[var(--color-foreground)] outline-none motion-safe:transition placeholder:text-[var(--color-muted)] focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary-soft)]"
                    />
                    {search && (
                      <button
                        type="button"
                        aria-label="Clear search"
                        onClick={() => setSearch("")}
                        className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-md p-1 text-[var(--color-muted)] outline-none hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                      >
                        <X size={13} aria-hidden="true" />
                      </button>
                    )}
                  </label>
                  <div
                    role="group"
                    aria-label="Filter by type"
                    className="flex rounded-xl bg-[var(--color-surface-subtle)] p-1 ring-1 ring-[var(--color-border)]"
                  >
                    {(
                      [
                        ["ALL", "All"],
                        ["DIRECTORY", "Folders"],
                        ["FILE", "Files"],
                      ] as Array<[KindFilter, string]>
                    ).map(([value, label]) => (
                      <button
                        key={value}
                        type="button"
                        aria-pressed={kindFilter === value}
                        onClick={() => setKindFilter(value)}
                        className={`rounded-lg px-2.5 py-1.5 text-[11px] outline-none motion-safe:transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
                          kindFilter === value
                            ? "bg-[var(--color-primary-soft)] font-semibold text-[var(--color-primary)] ring-1 ring-[var(--color-primary)]"
                            : "text-[var(--color-muted)] hover:text-[var(--color-foreground)]"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                  <span
                    className="text-[11px] text-[var(--color-muted)]"
                    role="status"
                  >
                    {filteredChildren.length} of {children.length} items
                  </span>
                </div>

                <div className="rounded-2xl border border-[var(--color-border)] p-1">
                  <div className="max-h-[560px] overflow-auto scroll-px-1 [scrollbar-width:thin]">
                    <table className="w-full min-w-[620px] text-left text-[12px]">
                      <thead>
                        <tr className="text-[var(--color-muted)]">
                          <th className="rounded-tl-xl border-[var(--color-border)] sticky top-0 z-10 bg-[var(--color-surface-subtle)] p-2.5 font-semibold">
                            Path
                          </th>
                          <th className="sticky top-0 z-10 bg-[var(--color-surface-subtle)] p-2.5 font-semibold">
                            Size
                          </th>
                          <th className="rounded-tr-xl sticky top-0 z-10 bg-[var(--color-surface-subtle)] p-2.5 font-semibold">
                            Actions
                          </th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredChildren.map((entry) => {
                          const isDirectory = entry.kind === "DIRECTORY";
                          const sharePercent =
                            childrenTotalBytes > 0
                              ? (entry.size_bytes / childrenTotalBytes) * 100
                              : 0;
                          const barPercent =
                            largestChildBytes > 0
                              ? (entry.size_bytes / largestChildBytes) * 100
                              : 0;
                          const rowDownloadPending =
                            download.isPending &&
                            download.variables?.entry.path === entry.path;
                          const rowFolderDownloadPending =
                            folderDownload.isPending &&
                            folderDownload.variables?.entry.path === entry.path;
                          const rowQuarantinePending =
                            quarantine.isPending &&
                            quarantine.variables?.path === entry.path;
                          return (
                            <tr
                              className="border-t border-[var(--color-border)] motion-safe:transition hover:bg-[var(--color-surface-subtle)]"
                              key={entry.path}
                            >
                              <td className="max-w-[520px] p-2.5">
                                <span className="flex min-w-0 items-center gap-2">
                                  <span
                                    className={`grid h-7 w-7 shrink-0 place-items-center rounded-lg ${
                                      isDirectory
                                        ? "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                                        : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)] ring-1 ring-[var(--color-border)]"
                                    }`}
                                  >
                                    {isDirectory ? (
                                      <Folder size={14} aria-hidden="true" />
                                    ) : (
                                      <File size={14} aria-hidden="true" />
                                    )}
                                  </span>
                                  {isDirectory ? (
                                    <button
                                      type="button"
                                      onClick={() => navigateToPath(entry.path)}
                                      className="inline-flex min-w-0 items-center gap-1 rounded-md text-left font-mono text-[var(--color-primary)] outline-none hover:underline focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                                      title={entry.path}
                                    >
                                      <span className="truncate">
                                        {entry.name.length > 20
                                          ? `${entry.name.slice(0, 20)}…`
                                          : entry.name}
                                      </span>
                                      <ChevronRight
                                        size={13}
                                        className="shrink-0"
                                        aria-hidden="true"
                                      />
                                    </button>
                                  ) : (
                                    <span
                                      className="truncate font-mono"
                                      title={entry.name}
                                    >
                                      {entry.name.length > 20
                                        ? `${entry.name.slice(0, 20)}…`
                                        : entry.name}
                                    </span>
                                  )}
                                </span>
                                {/* <span
                                  className="mt-1 block truncate pl-9 font-mono text-[10px] text-[var(--color-muted)]"
                                  title={entry.path}
                                >
                                  {entry.path.length > 20
                                    ? `${entry.path.slice(0, 3)}...${entry.path.slice(-15)}`
                                    : entry.path}
                                </span> */}
                              </td>
                              <td className="whitespace-nowrap p-2.5">
                                <span className="font-semibold text-[var(--color-foreground)]">
                                  {formatBytes(entry.size_bytes)}
                                </span>
                                <span className="ml-1.5 text-[10px] text-[var(--color-muted)]">
                                  {sharePercent.toFixed(1)}%
                                </span>
                                <span className="mt-1 block h-1 w-24 overflow-hidden rounded-full bg-[var(--color-border)]">
                                  <span
                                    className="block h-full rounded-full bg-[var(--color-primary)]"
                                    style={{ width: `${barPercent}%` }}
                                  />
                                </span>
                              </td>
                              <td className="whitespace-nowrap p-2.5">
                                <div className="flex flex-wrap gap-1.5">
                                  {entry.kind === "FILE" &&
                                    entry.quarantinable &&
                                    scanResult?.scan_id && (
                                      <span
                                        title={
                                          entry.size_bytes > maxDownloadBytes
                                            ? "The download limit is 25 GiB"
                                            : "Download this file"
                                        }
                                      >
                                        <Button
                                          aria-label={`Download file ${entry.name}`}
                                          disabled={
                                            busy ||
                                            !isOnline ||
                                            entry.size_bytes > maxDownloadBytes
                                          }
                                          onClick={() =>
                                            download.mutate({
                                              scanId: scanResult.scan_id!,
                                              entry,
                                            })
                                          }
                                        >
                                          <span className="inline-flex items-center gap-1.5">
                                            {rowDownloadPending ? (
                                              <Loader2
                                                size={13}
                                                className="animate-spin"
                                                aria-hidden="true"
                                              />
                                            ) : (
                                              <Download
                                                size={13}
                                                aria-hidden="true"
                                              />
                                            )}
                                            {rowDownloadPending
                                              ? "Downloading…"
                                              : "Download"}
                                          </span>
                                        </Button>
                                      </span>
                                    )}
                                  {entry.kind === "DIRECTORY" &&
                                    entry.quarantinable &&
                                    scanResult?.scan_id && (
                                      <span
                                        title={
                                          entry.size_bytes >
                                          maxFolderDownloadBytes
                                            ? "The ZIP download limit is 5 GiB of uncompressed folder contents"
                                            : "Download this folder as a ZIP"
                                        }
                                      >
                                        <Button
                                          aria-label={`Download folder ${entry.name} as ZIP`}
                                          disabled={
                                            busy ||
                                            !isOnline ||
                                            entry.size_bytes >
                                              maxFolderDownloadBytes
                                          }
                                          onClick={() =>
                                            folderDownload.mutate({
                                              scanId: scanResult.scan_id!,
                                              entry,
                                            })
                                          }
                                        >
                                          <span className="inline-flex items-center gap-1.5">
                                            {rowFolderDownloadPending ? (
                                              <Loader2
                                                size={13}
                                                className="animate-spin"
                                                aria-hidden="true"
                                              />
                                            ) : (
                                              <Download
                                                size={13}
                                                aria-hidden="true"
                                              />
                                            )}
                                            {rowFolderDownloadPending
                                              ? "Preparing…"
                                              : "Download as .zip"}
                                          </span>
                                        </Button>
                                      </span>
                                    )}
                                  {entry.quarantinable ? (
                                    <Button
                                      className="border-amber-300 text-amber-700 dark:border-amber-900 dark:text-amber-300"
                                      aria-label={`Quarantine ${entry.kind === "FILE" ? "file" : "folder"} ${entry.name}`}
                                      disabled={busy || !isOnline}
                                      onClick={() =>
                                        setConfirmState({
                                          kind: "quarantine",
                                          entry,
                                        })
                                      }
                                    >
                                      <span className="inline-flex items-center gap-1.5">
                                        {rowQuarantinePending ? (
                                          <Loader2
                                            size={13}
                                            className="animate-spin"
                                            aria-hidden="true"
                                          />
                                        ) : (
                                          <Archive
                                            size={13}
                                            aria-hidden="true"
                                          />
                                        )}
                                        Quarantine{" "}
                                        {entry.kind === "FILE"
                                          ? "file"
                                          : "folder"}
                                      </span>
                                    </Button>
                                  ) : (
                                    <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-surface-subtle)] px-2 py-1 text-[11px] text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                                      <Lock size={11} aria-hidden="true" /> Read
                                      only
                                    </span>
                                  )}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                        {!children.length && (
                          <tr>
                            <td
                              colSpan={3}
                              className="p-8 text-center text-[12px] text-[var(--color-muted)]"
                            >
                              <Folder
                                size={22}
                                className="mx-auto mb-2 opacity-60"
                                aria-hidden="true"
                              />
                              No immediate child folders or files reported here.
                              Refresh this path to scan it again.
                            </td>
                          </tr>
                        )}
                        {children.length > 0 && !filteredChildren.length && (
                          <tr>
                            <td
                              colSpan={3}
                              className="p-8 text-center text-[12px] text-[var(--color-muted)]"
                            >
                              <Search
                                size={22}
                                className="mx-auto mb-2 opacity-60"
                                aria-hidden="true"
                              />
                              No items match your search or filter.
                              <span className="mt-2 block">
                                <Button
                                  onClick={() => {
                                    setSearch("");
                                    setKindFilter("ALL");
                                  }}
                                >
                                  Clear search and filter
                                </Button>
                              </span>
                            </td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </div>
            {scanResult.partial && (
              <p className="mt-3 text-[11px] text-[var(--color-muted)]">
                Displayed sizes include only accessible content and may be
                partial.
              </p>
            )}
          </Panel>
        </div>
      )}

      <Panel className="rounded-2xl">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-start gap-3">
            <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
              <Archive size={18} aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <PanelTitle>Recoverable quarantine</PanelTitle>
              <p className="mt-1 text-[12px] leading-relaxed text-[var(--color-muted)]">
                Quarantined files and folders continue using disk space until
                permanently deleted. Purging cannot be undone.
              </p>
              {quarantineItems.length > 0 && (
                <p className="mt-1.5 text-[11px] font-medium text-[var(--color-foreground)]">
                  {quarantineItems.length} item
                  {quarantineItems.length === 1 ? "" : "s"}
                  {" · "}
                  {formatBytes(quarantineTotalBytes)} held in quarantine
                </p>
              )}
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              disabled={!isOnline || busy}
              onClick={() => quarantineList.mutate()}
            >
              <span className="inline-flex items-center gap-1.5">
                {quarantineList.isPending ? (
                  <Loader2
                    size={13}
                    className="animate-spin"
                    aria-hidden="true"
                  />
                ) : (
                  <RefreshCw size={13} aria-hidden="true" />
                )}
                {quarantineList.isPending ? "Refreshing…" : "Refresh"}
              </span>
            </Button>
            <Button
              className="border-red-200 text-red-700 dark:border-red-900 dark:text-red-300"
              disabled={
                !isOnline ||
                busy ||
                !quarantineList.data ||
                !quarantineItems.length
              }
              onClick={() =>
                setConfirmState({ kind: "purge", items: quarantineItems })
              }
            >
              <span className="inline-flex items-center gap-1.5">
                <Trash2 size={13} aria-hidden="true" /> Clear all
              </span>
            </Button>
          </div>
        </div>

        {quarantineList.isError &&
          alertCard(
            "red",
            <AlertTriangle size={15} aria-hidden="true" />,
            quarantineList.error.message,
            "alert",
          )}

        {quarantineList.isPending && !quarantineItems.length ? (
          <div
            className="mt-3 grid gap-2"
            role="status"
            aria-label="Loading quarantine list"
          >
            {[0, 1, 2].map((row) => (
              <div
                key={row}
                className="h-16 animate-pulse rounded-2xl bg-[var(--color-surface-subtle)] ring-1 ring-[var(--color-border)]"
              />
            ))}
          </div>
        ) : quarantineItems.length ? (
          <div className="mt-3 grid gap-2">
            {quarantineItems.map((item) => {
              const rowRestorePending =
                restore.isPending && restore.variables === item.quarantine_id;
              const rowPurgePending =
                purge.isPending &&
                (purge.variables?.includes(item.quarantine_id) ?? false);
              return (
                <div
                  key={item.quarantine_id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--color-border)] p-3 motion-safe:transition hover:bg-[var(--color-surface-subtle)]"
                >
                  <div className="flex min-w-0 items-center gap-3">
                    <span
                      className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl ${
                        item.kind === "FILE"
                          ? "bg-[var(--color-surface-subtle)] text-[var(--color-muted)] ring-1 ring-[var(--color-border)]"
                          : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                      }`}
                    >
                      {item.kind === "FILE" ? (
                        <File size={16} aria-hidden="true" />
                      ) : (
                        <Folder size={16} aria-hidden="true" />
                      )}
                    </span>
                    <div className="min-w-0">
                      <strong
                        className="block truncate font-mono text-[11px] text-[var(--color-foreground)]"
                        title={item.original_path}
                      >
                        {item.kind === "FILE" ? "File" : "Folder"} ·{" "}
                        {item.original_path}
                      </strong>
                      <span
                        className="text-[11px] text-[var(--color-muted)]"
                        title={new Date(item.quarantined_at).toLocaleString()}
                      >
                        {formatBytes(item.size_bytes)} · quarantined{" "}
                        {relativeTime(item.quarantined_at)}
                      </span>
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      className="bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                      disabled={busy || !isOnline}
                      onClick={() => setConfirmState({ kind: "restore", item })}
                    >
                      <span className="inline-flex items-center gap-1.5">
                        {rowRestorePending ? (
                          <Loader2
                            size={13}
                            className="animate-spin"
                            aria-hidden="true"
                          />
                        ) : (
                          <RotateCcw size={13} aria-hidden="true" />
                        )}
                        Restore
                      </span>
                    </Button>
                    <Button
                      className="border-red-200 text-red-700 dark:border-red-900 dark:text-red-300"
                      disabled={busy || !isOnline}
                      aria-label={`Permanently delete ${item.kind === "FILE" ? "file" : "folder"} ${item.original_path}`}
                      onClick={() =>
                        setConfirmState({ kind: "purge", items: [item] })
                      }
                    >
                      <span className="inline-flex items-center gap-1.5">
                        {rowPurgePending ? (
                          <Loader2
                            size={13}
                            className="animate-spin"
                            aria-hidden="true"
                          />
                        ) : (
                          <Trash2 size={13} aria-hidden="true" />
                        )}
                        Permanently delete
                      </span>
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <div className="mt-3 rounded-2xl border border-dashed border-[var(--color-border)] p-6 text-center">
            <Archive
              size={24}
              className="mx-auto mb-2 text-[var(--color-muted)] opacity-70"
              aria-hidden="true"
            />
            <p className="text-[12px] text-[var(--color-muted)]">
              {quarantineList.data
                ? "No quarantined files or folders are currently listed."
                : "Load the quarantine list to review, restore, or permanently delete items."}
            </p>
          </div>
        )}
        {quarantineItems.length > 0 && (
          <p className="mt-3 flex items-center gap-1.5 text-[11px] text-[var(--color-muted)]">
            <ShieldCheck size={13} aria-hidden="true" />
            Only Super Admins can restore or permanently delete quarantined
            items.
          </p>
        )}
      </Panel>

      {confirmState && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/40 p-4 backdrop-blur-sm"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !confirmPending) {
              setConfirmState(null);
            }
          }}
        >
          <section
            className="w-full max-w-[500px] rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl ring-1 ring-[var(--color-border)]"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="storage-confirm-title"
            aria-describedby="storage-confirm-description"
          >
            <span
              className={`mb-3 grid h-10 w-10 place-items-center rounded-xl ${
                confirmState.kind === "purge"
                  ? "bg-red-500/10 text-red-600 dark:text-red-300"
                  : confirmState.kind === "quarantine"
                    ? "bg-amber-500/10 text-amber-700 dark:text-amber-300"
                    : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
              }`}
            >
              {confirmState.kind === "purge" ? (
                <Trash2 size={18} aria-hidden="true" />
              ) : confirmState.kind === "quarantine" ? (
                <Archive size={18} aria-hidden="true" />
              ) : (
                <RotateCcw size={18} aria-hidden="true" />
              )}
            </span>
            <h2
              id="storage-confirm-title"
              className="text-lg font-bold text-[var(--color-foreground)]"
            >
              {confirmState.kind === "quarantine"
                ? `Move this ${confirmState.entry.kind === "FILE" ? "file" : "folder"} to recoverable quarantine?`
                : confirmState.kind === "purge"
                  ? confirmState.items.length === 1
                    ? `Permanently delete this quarantined ${confirmState.items[0].kind === "FILE" ? "file" : "folder"}?`
                    : `Permanently delete all ${confirmState.items.length} quarantined files and folders?`
                  : `Restore this ${confirmState.item.kind === "FILE" ? "file" : "folder"}?`}
            </h2>
            <div
              id="storage-confirm-description"
              className="my-3 text-sm leading-relaxed text-[var(--color-muted)]"
            >
              {confirmState.kind === "quarantine" && (
                <>
                  <p className="break-all font-mono text-[12px] text-[var(--color-foreground)]">
                    {confirmState.entry.path}
                  </p>
                  <p className="mt-2">
                    Reported size: {formatBytes(confirmState.entry.size_bytes)}.
                    It can be restored later. Disk space will not be freed while
                    it remains quarantined.
                  </p>
                </>
              )}
              {confirmState.kind === "purge" && (
                <>
                  {confirmState.items.length === 1 ? (
                    <p className="break-all font-mono text-[12px] text-[var(--color-foreground)]">
                      {confirmState.items[0].original_path}
                    </p>
                  ) : (
                    <p>
                      {confirmState.items.length} items ·{" "}
                      {formatBytes(
                        confirmState.items.reduce(
                          (sum, item) => sum + (item.size_bytes ?? 0),
                          0,
                        ),
                      )}{" "}
                      will be freed.
                    </p>
                  )}
                  <p className="mt-2 font-medium text-red-700 dark:text-red-300">
                    This cannot be restored.
                  </p>
                </>
              )}
              {confirmState.kind === "restore" && (
                <>
                  <p>Restore to its original path:</p>
                  <p className="mt-1 break-all font-mono text-[12px] text-[var(--color-foreground)]">
                    {confirmState.item.original_path}
                  </p>
                </>
              )}
            </div>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                ref={cancelButtonRef}
                disabled={confirmPending}
                onClick={() => setConfirmState(null)}
                className="rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-[12px] font-medium text-[var(--color-foreground)] outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-60"
              >
                Cancel
              </button>
              <Button
                className={
                  confirmState.kind === "purge"
                    ? "bg-red-600 text-white hover:bg-red-700"
                    : confirmState.kind === "quarantine"
                      ? "bg-amber-600 text-white hover:bg-amber-700"
                      : "bg-[var(--color-primary)] text-white"
                }
                disabled={confirmPending}
                onClick={handleConfirm}
              >
                <span className="inline-flex items-center gap-1.5">
                  {confirmPending && (
                    <Loader2
                      size={14}
                      className="animate-spin"
                      aria-hidden="true"
                    />
                  )}
                  {confirmState.kind === "quarantine"
                    ? confirmPending
                      ? "Quarantining…"
                      : "Move to quarantine"
                    : confirmState.kind === "purge"
                      ? confirmPending
                        ? "Deleting…"
                        : "Permanently delete"
                      : confirmPending
                        ? "Restoring…"
                        : "Restore"}
                </span>
              </Button>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
