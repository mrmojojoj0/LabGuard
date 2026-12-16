import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Activity, Cpu, HardDrive, List, Network, Play, RefreshCw, ShieldCheck } from "lucide-react";
import { Button, Panel } from "../../components/ui";
import { devicesApi } from "./api";
import { networkApi } from "../network/api";
import type {
  DeviceProcessRequest,
  LiveNetworkInterfacesResponse,
  TelemetrySnapshot,
} from "../../lib/types";

const diagnosticTools = [
  { id: "system", label: "System summary", icon: Activity },
  { id: "storage", label: "Disk usage", icon: HardDrive },
  { id: "network", label: "Network interfaces", icon: Network },
  { id: "processes", label: "Process list", icon: List },
] as const;

type DiagnosticTool = (typeof diagnosticTools)[number]["id"];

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

function formatUptime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "Unavailable";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return `${days}d ${hours}h ${minutes}m`;
}

function OutputRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-wrap justify-between gap-3 border-b border-[var(--color-border)] py-2 last:border-0">
      <span className="text-[var(--color-muted)]">{label}</span>
      <span className="break-all text-right text-[var(--color-foreground)]">{value || "Unavailable"}</span>
    </div>
  );
}

export function DeviceDiagnostics({
  deviceId,
  isOnline,
  snapshot,
  snapshotStale,
  refreshSnapshot,
  canRunSession0TabProbe,
}: {
  deviceId: string;
  isOnline: boolean;
  snapshot: TelemetrySnapshot | null | undefined;
  snapshotStale: boolean;
  refreshSnapshot: () => Promise<void>;
  canRunSession0TabProbe: boolean;
}) {
  const [selectedTool, setSelectedTool] = useState<DiagnosticTool>("system");
  const [networkResult, setNetworkResult] = useState<LiveNetworkInterfacesResponse | null>(null);
  const [processRequestId, setProcessRequestId] = useState<string | null>(null);

  const snapshotCheck = useMutation({ mutationFn: refreshSnapshot });
  const networkCheck = useMutation({
    mutationFn: () => networkApi.liveInterfaces(deviceId),
    onMutate: () => setNetworkResult(null),
    onSuccess: setNetworkResult,
  });
  const processCheck = useMutation({
    mutationFn: () => devicesApi.requestProcessOperation(deviceId, "LIST"),
    onMutate: () => setProcessRequestId(null),
    onSuccess: (request) => setProcessRequestId(request.id),
  });
  const session0TabProbe = useMutation({
    mutationFn: () => devicesApi.session0TabProbe(deviceId),
  });
  const processResult = useQuery({
    queryKey: ["device-diagnostic-processes", deviceId, processRequestId],
    queryFn: () => devicesApi.processRequest(deviceId, processRequestId!),
    enabled: Boolean(processRequestId) && selectedTool === "processes",
    refetchInterval: (query) => query.state.data?.status === "PENDING" ? 750 : false,
    retry: false,
  });

  const selected = diagnosticTools.find((tool) => tool.id === selectedTool);
  const selectedLabel = selected?.label ?? "System summary";
  const pending =
    (selectedTool === "system" || selectedTool === "storage") && snapshotCheck.isPending ||
    selectedTool === "network" && networkCheck.isPending ||
    selectedTool === "processes" &&
      (processCheck.isPending || processResult.data?.status === "PENDING");
  const error =
    selectedTool === "system" || selectedTool === "storage" ? snapshotCheck.error
      : selectedTool === "network" ? networkCheck.error
        : selectedTool === "processes" ? processCheck.error ?? processResult.error
          : null;

  const runSelectedTool = () => {
    if (selectedTool === "system" || selectedTool === "storage") snapshotCheck.mutate();
    else if (selectedTool === "network") networkCheck.mutate();
    else processCheck.mutate();
  };

  return (
    <Panel className="overflow-hidden p-0">
      <div className="flex min-h-[410px] flex-col md:flex-row">
        <aside className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3 md:w-60 md:shrink-0 md:border-b-0 md:border-r">
          <div className="mb-3 flex items-center gap-2 px-2 text-[12px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">
            <Cpu size={14} /> Diagnostics
          </div>
          <nav aria-label="Diagnostic tools" className="grid gap-1">
            {diagnosticTools.map((tool) => {
              const Icon = tool.icon;
              return (
                <button
                  type="button"
                  key={tool.id}
                  aria-pressed={selectedTool === tool.id}
                  onClick={() => setSelectedTool(tool.id)}
                  className={`flex min-h-9 items-center gap-2 rounded px-2 text-left text-[12px] ${selectedTool === tool.id ? "bg-[var(--color-primary-soft)] font-semibold text-[var(--color-primary)]" : "text-[var(--color-muted)] hover:bg-[var(--color-surface)] hover:text-[var(--color-foreground)]"}`}
                >
                  <Icon size={14} /> {tool.label}
                </button>
              );
            })}
          </nav>
          {canRunSession0TabProbe && (
            <button
              type="button"
              disabled={!isOnline || session0TabProbe.isPending}
              onClick={() => session0TabProbe.mutate()}
              className="mt-3 flex min-h-9 w-full items-center gap-2 rounded border border-[var(--color-border)] px-2 text-left text-[12px] text-[var(--color-foreground)] hover:bg-[var(--color-surface)] disabled:cursor-not-allowed disabled:opacity-50"
            >
              {session0TabProbe.isPending
                ? <RefreshCw size={14} className="animate-spin" />
                : <ShieldCheck size={14} />}
              Send Tab in Session 0 (test)
            </button>
          )}
          {canRunSession0TabProbe && (
            <p className="mt-3 px-2 text-[11px] leading-relaxed text-[var(--color-muted)]">
              Sends one Tab key-down/up pair from the LocalSystem service. It does not target an RDP or UAC desktop.
            </p>
          )}
        </aside>

        <div className="min-w-0 flex-1 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--color-border)] pb-3">
            <div>
              {/* <PanelTitle>{selectedLabel}</PanelTitle> */}
              {/* <p className="mt-1 font-mono text-[11px] text-[var(--color-muted)]">
                devices/{deviceId}/diagnostics/{selectedTool}
              </p> */}
              {selectedLabel}
            </div>
            <Button
                className="gap-1.5"
                disabled={pending || (selectedTool === "network" || selectedTool === "processes") && !isOnline}
                onClick={runSelectedTool}
              >
                {pending ? <RefreshCw size={14} className="animate-spin" /> : <Play size={14} />}
                {pending ? "Checking…" : "Run check"}
            </Button>
          </div>

          <div className="mt-4 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3 font-mono text-[12px]">
            <div className="mb-2 flex items-center justify-between gap-3 border-b border-[var(--color-border)] pb-2 text-[11px] text-[var(--color-muted)]">
              <span>Diagnostic output</span>
              <span>{isOnline ? "Device online" : "Device offline"}</span>
            </div>

            {error && <p role="alert" className="py-3 text-red-600">{error.message}</p>}
            {session0TabProbe.isError && (
              <p role="alert" className="mb-3 rounded border border-red-300 p-3 text-red-700">
                Session 0 Tab probe request failed: {session0TabProbe.error.message}
              </p>
            )}
            {session0TabProbe.isPending && (
              <p role="status" className="mb-3 rounded border border-[var(--color-border)] p-3 text-[var(--color-muted)]">
                Waiting for the Session 0 service probe result…
              </p>
            )}
            {session0TabProbe.data && (
              <div
                role="status"
                className={`mb-3 rounded border p-3 ${session0TabProbe.data.status === "SUCCEEDED" ? "border-emerald-300 text-emerald-800" : "border-amber-300 text-amber-800"}`}
              >
                <strong>
                  {session0TabProbe.data.status === "SUCCEEDED"
                    ? "Windows accepted both Tab events in Session 0."
                    : `Probe failed: ${session0TabProbe.data.error_code ?? "unknown_error"}.`}
                </strong>
                <p className="mt-1">
                  Session {session0TabProbe.data.session_id}; SendInput accepted {session0TabProbe.data.send_input_count} of 2 events.
                  This does not confirm delivery to an application, RDP session, or UAC prompt.
                </p>
              </div>
            )}
            {(selectedTool === "system" || selectedTool === "storage") && !snapshot && (
              <p className="py-3 text-[var(--color-muted)]">No telemetry snapshot has been reported yet.</p>
            )}
            {selectedTool === "system" && snapshot && (
              <div>
                <OutputRow label="Operating system" value={`${snapshot.operating_system.edition ?? "Windows"} ${snapshot.operating_system.version ?? ""}`.trim()} />
                <OutputRow label="Build" value={snapshot.operating_system.build_number ?? "Unavailable"} />
                <OutputRow label="Hostname" value={snapshot.operating_system.hostname} />
                <OutputRow label="Processor" value={snapshot.cpu.processor_name ?? "Unavailable"} />
                <OutputRow label="CPU utilization" value={`${snapshot.cpu.utilization_percent.toFixed(1)}%`} />
                <OutputRow label="Memory" value={`${formatBytes(snapshot.memory.used_bytes)} / ${formatBytes(snapshot.memory.total_bytes)} (${snapshot.memory.utilization_percent.toFixed(1)}%)`} />
                <OutputRow label="Uptime" value={formatUptime(snapshot.uptime_seconds)} />
                <OutputRow label="Snapshot received" value={`${new Date(snapshot.received_at).toLocaleString()}${snapshotStale ? " (stale)" : ""}`} />
              </div>
            )}
            {selectedTool === "storage" && snapshot && (
              snapshot.storage_partitions.length ? (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[440px] text-left">
                    <thead><tr className="border-b border-[var(--color-border)] text-[var(--color-muted)]">
                      <th className="py-2 pr-3">Volume</th><th className="py-2 pr-3">Filesystem</th><th className="py-2 pr-3">Free</th><th className="py-2">Used</th>
                    </tr></thead>
                    <tbody>{snapshot.storage_partitions.map((partition) => (
                      <tr key={`${partition.device}:${partition.mountpoint}`} className="border-b border-[var(--color-border)] last:border-0">
                        <td className="py-2 pr-3">{partition.device} · {partition.mountpoint}</td>
                        <td className="py-2 pr-3">{partition.filesystem ?? "—"}</td>
                        <td className="py-2 pr-3">{formatBytes(partition.free_bytes)}</td>
                        <td className="py-2">{formatBytes(partition.used_bytes)} / {formatBytes(partition.total_bytes)} ({partition.utilization_percent.toFixed(1)}%)</td>
                      </tr>
                    ))}</tbody>
                  </table>
                  <p className="pt-3 text-[11px] text-[var(--color-muted)]">Snapshot received {new Date(snapshot.received_at).toLocaleString()}{snapshotStale ? " (stale)" : ""}.</p>
                </div>
              ) : <p className="py-3 text-[var(--color-muted)]">No storage volumes were reported.</p>
            )}
            {selectedTool === "network" && !isOnline && (
              <p className="py-3 text-[var(--color-muted)]">The device must be online to request live network interfaces.</p>
            )}
            {selectedTool === "network" && networkCheck.isPending && (
              <p className="py-3 text-[var(--color-muted)]">Waiting for the device to report its interfaces…</p>
            )}
            {selectedTool === "network" && networkResult && (
              networkResult.error_code ? (
                <p className="py-3 text-[var(--color-muted)]">The device could not collect network interface details.</p>
              ) : networkResult.interfaces.length ? (
                <div>
                  {networkResult.interfaces.map((item, index) => (
                    <div className="border-b border-[var(--color-border)] py-2 last:border-0" key={`${item.name}:${index}`}>
                      <div className="flex flex-wrap justify-between gap-2">
                        <strong>{item.name}</strong><span>{item.status}</span>
                      </div>
                      <p className="mt-1 break-all text-[11px] text-[var(--color-muted)]">
                        IPv4 {item.ipv4_addresses.join(", ") || "—"} · IPv6 {item.ipv6_addresses.join(", ") || "—"}
                      </p>
                    </div>
                  ))}
                  <p className="pt-3 text-[11px] text-[var(--color-muted)]">Collected {new Date(networkResult.collected_at).toLocaleString()}.</p>
                </div>
              ) : <p className="py-3 text-[var(--color-muted)]">No network interfaces were returned.</p>
            )}
            {selectedTool === "processes" && !isOnline && (
              <p className="py-3 text-[var(--color-muted)]">The device must be online to request a process list.</p>
            )}
            {selectedTool === "processes" && processResult.data?.status === "PENDING" && (
              <p className="py-3 text-[var(--color-muted)]">Waiting for the device to return its process list…</p>
            )}
            {selectedTool === "processes" && processResult.data?.status === "FAILED" && (
              <p className="py-3 text-[var(--color-muted)]">The device could not collect the process list ({processResult.data.result_code ?? "unknown error"}).</p>
            )}
            {selectedTool === "processes" && processResult.data?.status === "EXPIRED" && (
              <p className="py-3 text-[var(--color-muted)]">The request expired before the device returned a process list. Run the check again if the device is online.</p>
            )}
            {selectedTool === "processes" && processResult.data?.status === "COMPLETE" && (
              <ProcessList result={processResult.data} />
            )}
            {(selectedTool === "system" || selectedTool === "storage") && snapshotCheck.isPending && (
              <p className="pt-3 text-[11px] text-[var(--color-muted)]">Refreshing the reported telemetry snapshot…</p>
            )}
            {selectedTool === "processes" && processCheck.isPending && (
              <p className="py-3 text-[var(--color-muted)]">Requesting a read-only process list…</p>
            )}
          </div>
        </div>
      </div>
    </Panel>
  );
}

function ProcessList({ result }: { result: DeviceProcessRequest }) {
  const processes = result.processes ?? [];
  return (
    <div>
      {processes.length ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[440px] text-left">
            <thead><tr className="border-b border-[var(--color-border)] text-[var(--color-muted)]">
              <th className="py-2 pr-3">PID</th><th className="py-2 pr-3">Name</th><th className="py-2 pr-3">CPU</th><th className="py-2">Memory</th>
            </tr></thead>
            <tbody>{processes.slice(0, 50).map((process) => (
              <tr className="border-b border-[var(--color-border)] last:border-0" key={`${process.pid}:${process.created_at_us ?? "unknown"}`}>
                <td className="py-2 pr-3">{process.pid}</td>
                <td className="max-w-64 truncate py-2 pr-3" title={process.name}>{process.name}</td>
                <td className="py-2 pr-3">{process.cpu_percent == null ? "—" : `${process.cpu_percent.toFixed(1)}%`}</td>
                <td className="py-2">{formatBytes(process.memory_bytes)}</td>
              </tr>
            ))}</tbody>
          </table>
          {processes.length > 50 && <p className="pt-3 text-[11px] text-[var(--color-muted)]">Showing 50 of {processes.length} reported processes.</p>}
        </div>
      ) : <p className="py-3 text-[var(--color-muted)]">No processes were returned.</p>}
      {result.completed_at && <p className="pt-3 text-[11px] text-[var(--color-muted)]">Collected {new Date(result.completed_at).toLocaleString()}.</p>}
      {result.result_code === "process_list_truncated" && <p className="pt-2 text-[11px] text-[var(--color-muted)]">The device returned a truncated process list.</p>}
    </div>
  );
}
