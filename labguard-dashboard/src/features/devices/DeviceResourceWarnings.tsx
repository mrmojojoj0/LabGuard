import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { Panel, PanelTitle } from "../../components/ui";
import { devicesApi } from "./api";
import type { DeviceProcessEntry, TelemetrySnapshot } from "../../lib/types";

function formatBytes(bytes: number) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let amount = bytes;
  let unit = 0;
  while (amount >= 1024 && unit < units.length - 1) {
    amount /= 1024;
    unit++;
  }
  return `${amount.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

export function DeviceResourceWarnings({
  deviceId,
  snapshot,
  showProcessMemory,
}: {
  deviceId: string;
  snapshot: TelemetrySnapshot | null | undefined;
  showProcessMemory: boolean;
}) {
  const [requestId, setRequestId] = useState<string | null>(null);
  const requestedFor = useRef<string | null>(null);
  const request = useMutation({
    mutationFn: () => devicesApi.requestProcessOperation(deviceId, "LIST"),
    onSuccess: (result) => setRequestId(result.id),
  });

  useEffect(() => {
    if (!showProcessMemory || requestedFor.current === deviceId) return;
    requestedFor.current = deviceId;
    request.mutate();
  }, [deviceId, request.mutate, showProcessMemory]);

  const processList = useQuery({
    queryKey: ["device-resource-process-request", deviceId, requestId],
    queryFn: () => devicesApi.processRequest(deviceId, requestId!),
    enabled: Boolean(requestId && showProcessMemory),
    refetchInterval: (query) => query.state.data?.status === "PENDING" ? 750 : false,
    retry: false,
  });

  const partitions = snapshot?.storage_partitions ?? [];
  const lowStorage = partitions.filter((partition) =>
    partition.total_bytes > 0 &&
    (partition.free_bytes / partition.total_bytes <= 0.1 || partition.free_bytes <= 5 * 1024 ** 3),
  );
  const totalMemory = snapshot?.memory.total_bytes ?? 0;
  const highMemoryProcesses = showProcessMemory && processList.data?.status === "COMPLETE"
    ? (processList.data.processes ?? [])
      .filter((process): process is DeviceProcessEntry & { memory_bytes: number } =>
        process.memory_bytes !== null && totalMemory > 0 &&
        (process.memory_bytes / totalMemory >= 0.2 || process.memory_bytes >= 2 * 1024 ** 3),
      )
      .sort((a, b) => b.memory_bytes - a.memory_bytes)
      .slice(0, 5)
    : [];

  if (!snapshot && !showProcessMemory) return null;

  return (
    <Panel>
      <PanelTitle>Resource warnings</PanelTitle>
      <div className="grid gap-2">
        {snapshot && lowStorage.length === 0 && (
          <p className="text-[12px] text-[var(--color-muted)]">No low storage volumes detected.</p>
        )}
        {lowStorage.map((partition) => (
          <div key={`${partition.device}:${partition.mountpoint}`} className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-2.5 text-[12px] text-[var(--color-foreground)]">
            <AlertTriangle size={14} className="mt-0.5 shrink-0 text-amber-600" />
            <span><strong>Low storage on {partition.mountpoint || partition.device}.</strong> {formatBytes(partition.free_bytes)} free of {formatBytes(partition.total_bytes)} ({partition.utilization_percent.toFixed(1)}% used).</span>
          </div>
        ))}
        {highMemoryProcesses.map((process) => (
          <div key={`${process.pid}:${process.created_at_us ?? "unknown"}`} className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-2.5 text-[12px] text-[var(--color-foreground)]">
            <AlertTriangle size={14} className="mt-0.5 shrink-0 text-amber-600" />
            <span><strong>High memory use: {process.name} (PID {process.pid}).</strong> Using {formatBytes(process.memory_bytes)} of {formatBytes(totalMemory)} RAM. Flagged at 20% of RAM or 2 GB.</span>
          </div>
        ))}
        {showProcessMemory && processList.isError && (
          <p className="text-[12px] text-[var(--color-muted)]">Could not check process memory. Open the Processes tab to refresh the process list.</p>
        )}
        {showProcessMemory && request.isError && (
          <p className="text-[12px] text-[var(--color-muted)]">Could not request a process memory check.</p>
        )}
        {showProcessMemory && !requestId && !request.isError && (
          <p className="text-[12px] text-[var(--color-muted)]">Checking process memory…</p>
        )}
        {showProcessMemory && processList.data?.status === "PENDING" && (
          <p className="text-[12px] text-[var(--color-muted)]">Waiting for process memory data…</p>
        )}
        {showProcessMemory && processList.data?.status === "COMPLETE" && highMemoryProcesses.length === 0 && (
          <p className="text-[12px] text-[var(--color-muted)]">No unusually high process memory use detected.</p>
        )}
        {showProcessMemory && processList.data?.status === "FAILED" && (
          <p className="text-[12px] text-[var(--color-muted)]">Process memory data is unavailable. Open the Processes tab for details.</p>
        )}
      </div>
    </Panel>
  );
}
