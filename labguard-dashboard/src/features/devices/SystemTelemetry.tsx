import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Cpu, MemoryStick, HardDrive, Activity, Monitor, Network } from "lucide-react";
import { devicesApi } from "./api";
import { networkApi } from "../network/api";
import { Panel, PanelTitle, QueryError, Skeleton } from "../../components/ui";
import type { LiveNetworkInterfacesResponse, TelemetrySample, TelemetrySnapshot } from "../../lib/types";

function formatBytes(value: number) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let amount = value;
  let unit = 0;
  while (amount >= 1024 && unit < units.length - 1) {
    amount /= 1024;
    unit++;
  }
  return `${amount.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

function formatUptime(value: number) {
  if (!Number.isFinite(value) || value < 0) return "Unavailable";
  const days = Math.floor(value / 86400);
  const hours = Math.floor((value % 86400) / 3600);
  const minutes = Math.floor((value % 3600) / 60);
  return `${days}d ${hours}h ${minutes}m`;
}

function isPublicRemoteIp(value: string | null) {
  if (!value) return false;
  const ip = value.split("%", 1)[0].toLowerCase();
  const octets = ip.split(".").map(Number);
  if (octets.length === 4 && octets.every((part) => Number.isInteger(part) && part >= 0 && part <= 255)) {
    const [a, b] = octets;
    return !(a === 0 || a === 10 || a === 127 || a >= 224 ||
      (a === 100 && b >= 64 && b <= 127) ||
      (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) ||
      (a === 192 && (b === 0 || b === 2 || b === 168)) ||
      (a === 198 && (b === 18 || b === 19 || b === 51)) ||
      (a === 203 && b === 0 && Number(octets[2]) === 113));
  }

  if (ip.includes(".")) return isPublicRemoteIp(ip.slice(ip.lastIndexOf(":") + 1));
  const first = ip.split(":", 1)[0];
  const firstGroup = Number.parseInt(first || "0", 16);
  return !(
    ip === "::" || ip === "::1" ||
    firstGroup < 0x2000 || firstGroup > 0x3fff ||
    ip.startsWith("2001:db8:") ||
    (firstGroup >= 0xfc00 && firstGroup <= 0xfdff) ||
    (firstGroup >= 0xfe80 && firstGroup <= 0xfebf) ||
    firstGroup >= 0xff00
  );
}

export function OperatingSystemUptime({ data }: { data: TelemetrySnapshot | null | undefined }) {
  if (!data) {
    return (
      <Panel>
        <PanelTitle>Operating system &amp; uptime</PanelTitle>
        <p className="py-3 text-[12px] text-[var(--color-muted)]">Waiting for the first telemetry report.</p>
      </Panel>
    );
  }
  const os = data.operating_system;
  const rows: Array<[string, string]> = [
    ["Windows edition", os.edition || "Unavailable"],
    ["Version", os.version || "Unavailable"],
    ["Build", os.build_number || "Unavailable"],
    ["Architecture", os.architecture || "Unavailable"],
    ["Hostname", os.hostname || "Unavailable"],
    ["Uptime", formatUptime(data.uptime_seconds)],
    ["Boot time", new Date(data.boot_time).toLocaleString()],
  ];
  return (
    <div style={{ display: "none" }}>
      <Panel>
        <PanelTitle>Operating system &amp; uptime</PanelTitle>
        <div className="grid">
          {rows.map(([label, value], index) => (
            <div
              className={`flex justify-between gap-3 py-2.5 text-[12px] ${index < rows.length - 1 ? "border-b border-[var(--color-border)]" : ""}`}
              key={label}
            >
              <span className="text-[var(--color-muted)]">{label}</span>
              <strong className="text-right text-[var(--color-foreground)]">{value}</strong>
            </div>
          ))}
        </div>
      </Panel>
    </div>
  );
}

export function SystemTelemetrySummary({
  data,
  stale,
}: {
  data: TelemetrySnapshot | null | undefined;
  stale: boolean;
}) {
  const totalBytes =
    data?.storage_partitions.reduce((sum, item) => sum + item.total_bytes, 0) ??
    0;
  const usedBytes =
    data?.storage_partitions.reduce((sum, item) => sum + item.used_bytes, 0) ??
    0;
  const diskPercent = totalBytes ? (usedBytes / totalBytes) * 100 : null;

  return (
    <Panel>
      <PanelTitle
        aside={
          data ? (
            <span
              className={`rounded-full px-2 py-1 text-[12px] font-bold tracking-[.5px] ${stale ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]" : "bg-[var(--color-success-soft)] text-[var(--color-success)]"}`}
            >
              {stale ? "STALE" : "CURRENT"}
            </span>
          ) : undefined
        }
      >
        Hardware &amp; resources
      </PanelTitle>
      {data ? (
        <>
          <div className="grid gap-2 sm:grid-cols-3">
            <div className="grid grid-cols-[20px_1fr] items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <Cpu size={16} className="row-span-2 text-[var(--color-primary)]" />
              <span className="text-[12px] text-[var(--color-muted)]">
                CPU utilization
              </span>
              <strong className="col-start-2 text-xl font-bold text-[var(--color-foreground)]">
                {data.cpu.utilization_percent.toFixed(1)}%
              </strong>
              <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
                {data.cpu.processor_name || "Processor name unavailable"} ·{" "}
                {data.cpu.logical_processors} logical
                {data.cpu.physical_cores
                  ? ` · ${data.cpu.physical_cores} cores`
                  : ""}
              </small>
            </div>
            <div className="grid grid-cols-[20px_1fr] items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <MemoryStick
                size={16}
                className="row-span-2 text-[var(--color-success)]"
              />
              <span className="text-[12px] text-[var(--color-muted)]">
                Memory utilization
              </span>
              <strong className="col-start-2 text-xl font-bold text-[var(--color-foreground)]">
                {data.memory.utilization_percent.toFixed(1)}%
              </strong>
              <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
                {formatBytes(data.memory.used_bytes)} used of{" "}
                {formatBytes(data.memory.total_bytes)}
              </small>
            </div>
            <div className="grid grid-cols-[20px_1fr] items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
              <HardDrive
                size={16}
                className="row-span-2 text-[var(--color-warning)]"
              />
              <span className="text-[12px] text-[var(--color-muted)]">
                Disk utilization
              </span>
              <strong className="col-start-2 text-xl font-bold text-[var(--color-foreground)]">
                {diskPercent === null
                  ? "Unavailable"
                  : `${diskPercent.toFixed(1)}%`}
              </strong>
              <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
                {data.storage_partitions.length} mounted volume
                {data.storage_partitions.length === 1 ? "" : "s"}
              </small>
            </div>
          </div>
          <p className="mt-2 text-[12px] text-[var(--color-muted)]">
            Last update received {new Date(data.received_at).toLocaleString()}
          </p>
        </>
      ) : (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">
          Resource metrics are available when the device is online.
        </p>
      )}
    </Panel>
  );
}

export function NetworkInterfaces({ deviceId, canRefresh }: { deviceId: string; canRefresh: boolean }) {
  const [result, setResult] = useState<LiveNetworkInterfacesResponse | null>(null);
  const initialRequestDeviceId = useRef<string | null>(null);
  const refresh = useMutation({
    mutationFn: () => networkApi.liveInterfaces(deviceId),
    onMutate: () => setResult(null),
    onSuccess: setResult,
  });
  const requestLiveStatus = refresh.mutate;
  useEffect(() => {
    if (canRefresh && initialRequestDeviceId.current !== deviceId) {
      initialRequestDeviceId.current = deviceId;
      requestLiveStatus();
    }
  }, [canRefresh, deviceId, requestLiveStatus]);
  return (
    <Panel>
      <PanelTitle aside={<div className="flex items-center gap-2">
        {result && <span className="text-[12px] font-normal text-[var(--color-muted)]" title={new Date(result.collected_at).toLocaleString()}>Checked {new Date(result.collected_at).toLocaleTimeString()}</span>}
        {canRefresh && <button type="button" disabled={refresh.isPending} className="rounded border border-[var(--color-border)] px-2 py-1 text-[12px] font-medium text-[var(--color-primary)] disabled:opacity-50" onClick={() => refresh.mutate()}>{refresh.isPending ? "Checking…" : "Refresh"}</button>}
      </div>}>
        <span className="inline-flex items-center gap-2">
          <Network size={15} className="text-[var(--color-primary)]" aria-hidden="true" />
          Network interfaces
        </span>
      </PanelTitle>
      {!canRefresh && <p className="py-2 text-[12px] text-[var(--color-muted)]">A lab-admin role is required to request live interface status.</p>}
      {refresh.isError && <QueryError error={refresh.error} />}
      {refresh.isPending ? (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">Waiting for the device to return live interface status…</p>
      ) : result?.error_code ? (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">The device could not collect live interface status. Refresh to try again.</p>
      ) : result?.interfaces.length ? (
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {result.interfaces.map((item, index) => (
            <div
              className="flex flex-col gap-1.5 rounded-lg border border-[var(--color-border)] p-2.5"
              key={`${item.name}-${index}`}
            >
              <div className="flex items-center justify-between gap-2">
                <strong className="text-[12px] text-[var(--color-foreground)]">
                  {item.name}
                </strong>
                <span
                  className={`rounded-full px-1.5 py-0.5 text-[7px] font-bold ${item.status.toLowerCase() === "up" ? "bg-[var(--color-success-soft)] text-[var(--color-success)]" : item.status.toLowerCase() === "down" ? "bg-[var(--color-danger-soft)] text-[var(--color-danger)]" : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"}`}
                >
                  {item.status}
                </span>
              </div>
              <small className="text-[12px] text-[var(--color-muted)]">
                MAC {item.mac_address || "Unavailable"}
                {item.speed_mbps
                  ? ` · ${item.speed_mbps.toLocaleString()} Mbps`
                  : ""}
              </small>
              <small className="text-[12px] text-[var(--color-muted)]">
                IPv4 {item.ipv4_addresses.join(", ") || "Unavailable"}
              </small>
              <small className="text-[12px] text-[var(--color-muted)]">
                IPv6 {item.ipv6_addresses.join(", ") || "Unavailable"}
              </small>
            </div>
          ))}
        </div>
      ) : result ? (
        <div className="text-[12px] text-[var(--color-muted)]">
          No network interfaces were returned by the live check.
        </div>
      ) : (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">
          Live status will be requested when the page opens.
        </p>
      )}
    </Panel>
  );
}

export function NetworkActivity({ data, deviceId }: { data: TelemetrySnapshot | null | undefined; deviceId: string }) {
  const [showFullInfo, setShowFullInfo] = useState(false);
  const organizationQuery = useQuery({
    queryKey: ["network-connections"],
    queryFn: networkApi.connections,
    refetchInterval: 30_000,
  });
  const connections = data?.network_connections;
  const organizations = new Map(
    (organizationQuery.data?.connections ?? [])
      .filter((connection) => connection.device_id === deviceId)
      .map((connection) => [connection.remote_ip, connection.organization]),
  );
  const visibleConnections = showFullInfo
    ? connections
    : connections?.filter((connection) => isPublicRemoteIp(connection.remote_ip));
  return (
    <Panel>
      <PanelTitle aside={<button className="text-[12px] font-medium text-[var(--color-primary)]" onClick={() => setShowFullInfo((visible) => !visible)}>{showFullInfo ? "Hide full info" : "Show full info"}</button>}>Network activity</PanelTitle>
      {!data ? (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">Waiting for the first telemetry report.</p>
      ) : connections == null ? (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">No network connection snapshot is available from this endpoint.</p>
      ) : visibleConnections?.length ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[900px] text-left text-[12px]">
            <thead>
              <tr className="border-b border-[var(--color-border)] text-[var(--color-muted)]">
                <th className="p-2">Time</th><th className="p-2">Direction</th><th className="p-2">Domain / IP</th>
                <th className="p-2">Type</th>{showFullInfo && <><th className="p-2">Interface</th><th className="p-2">Local endpoint</th>
                  <th className="p-2">Remote endpoint</th></>}<th className="p-2">Organization</th><th className="p-2">State</th>
              </tr>
            </thead>
            <tbody>
              {visibleConnections.map((connection, index) => (
                <tr className="border-b border-[var(--color-border)] last:border-0" key={`${connection.protocol}:${connection.local_ip}:${connection.local_port}:${connection.remote_ip}:${connection.remote_port}:${index}`}>
                  <td className="whitespace-nowrap p-2">{new Date(connection.observed_at).toLocaleString()}</td>
                  <td className="p-2">{connection.direction.toLowerCase()}</td>
                  <td className="p-2 font-mono">{connection.remote_ip ?? connection.local_ip}</td>
                  <td className="p-2">{connection.protocol}</td>
                  {showFullInfo && <td className="p-2">{connection.interface}</td>}
                  {showFullInfo && <td className="p-2 font-mono">{connection.local_ip}:{connection.local_port}</td>}
                  {showFullInfo && <td className="p-2 font-mono">{connection.remote_ip ? `${connection.remote_ip}:${connection.remote_port ?? ""}` : "—"}</td>}
                  <td className="p-2">
                    {connection.remote_ip && organizations.get(connection.remote_ip)
                      ? <>{organizations.get(connection.remote_ip)?.as_name ?? "Unknown"}<span className="block text-[12px] text-[var(--color-muted)]">{organizations.get(connection.remote_ip)?.asn ?? ""}{organizations.get(connection.remote_ip)?.as_domain ? ` · ${organizations.get(connection.remote_ip)?.as_domain}` : ""}</span></>
                      : connection.remote_ip && organizationQuery.data?.lookups_enabled
                        ? "Lookup unavailable"
                        : connection.remote_ip
                          ? "Not configured"
                          : "—"}
                  </td>
                  <td className="p-2">{connection.state}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-3 text-[12px] text-[var(--color-muted)]">Windows connection events and active socket snapshots are reported with telemetry. Private, local, loopback, and link-local remote addresses are hidden by default. Organization lookups use only public remote IPs. The organization is the ASN network operator and may differ from the service owner. Packet contents and URLs are not collected.</p>
        </div>
      ) : (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">{connections.length ? "No public remote-IP connections. Click Show full info to include private and local connections." : "No active network connections were reported."}</p>
      )}
    </Panel>
  );
}
function MetricChart({
  title,
  values,
  color,
}: {
  title: string;
  values: number[];
  color: string;
}) {
  if (values.length < 2)
    return (
      <div className="min-w-0 rounded-lg border border-[var(--color-border)] p-2.5">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-[12px] text-[var(--color-foreground)]">
            {title}
          </strong>
          <span className="text-[12px] text-[var(--color-muted)]">
            History appears after two reports
          </span>
        </div>
        <div className="mt-2 grid h-[92px] place-items-center rounded-md bg-[var(--color-surface-subtle)] text-[12px] text-[var(--color-muted)]">
          Collecting history
        </div>
      </div>
    );
  const width = 320;
  const height = 92;
  const pad = 8;
  const points = values
    .map((value, index) => {
      const x = pad + (index * (width - pad * 2)) / (values.length - 1);
      const y =
        height -
        pad -
        (Math.min(100, Math.max(0, value)) * (height - pad * 2)) / 100;
      return `${x},${y}`;
    })
    .join(" ");
  return (
    <div className="min-w-0 rounded-lg border border-[var(--color-border)] p-2.5">
      <div className="flex items-center justify-between gap-2">
        <strong className="text-[12px] text-[var(--color-foreground)]">
          {title}
        </strong>
        <span className="text-[12px] text-[var(--color-muted)]">
          {values.at(-1)?.toFixed(1)}%
        </span>
      </div>
      <svg
        className="mt-2 block h-[92px] w-full overflow-visible"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`${title} historical utilization`}
      >
        <line
          className="stroke-[var(--color-border)] [stroke-dasharray:3_4]"
          x1={pad}
          x2={width - pad}
          y1={height / 2}
          y2={height / 2}
        />
        <polyline
          points={points}
          style={{ stroke: color }}
          className="fill-none stroke-[2.5] [stroke-linecap:round] [stroke-linejoin:round]"
        />
      </svg>
      <small className="mt-1 block text-[12px] text-[var(--color-muted)]">
        Last {values.length} reports (max 120)
      </small>
    </div>
  );
}

export function SystemTelemetry({ id, isOnline }: { id: string; isOnline: boolean }) {
  const latest = useQuery({
    queryKey: ["telemetry", id],
    queryFn: () => devicesApi.telemetry(id),
    enabled: isOnline,
    refetchInterval: isOnline ? 10_000 : false,
  });
  const history = useQuery({
    queryKey: ["telemetry-history", id],
    queryFn: () => devicesApi.telemetryHistory(id),
    enabled: isOnline,
    refetchInterval: isOnline ? 10_000 : false,
  });
  const data = isOnline ? latest.data?.snapshot : null;
  const samples: TelemetrySample[] = isOnline ? history.data?.samples ?? [] : [];
  const totalBytes =
    data?.storage_partitions.reduce((sum, item) => sum + item.total_bytes, 0) ??
    0;
  const usedBytes =
    data?.storage_partitions.reduce((sum, item) => sum + item.used_bytes, 0) ??
    0;
  const diskPercent = totalBytes ? (usedBytes / totalBytes) * 100 : null;
  const gpu = data?.gpu;
  const gpuNames = gpu?.adapters.map((adapter) => adapter.name).join(" · ") ?? "";
  const gpuDrivers = [...new Set(
    gpu?.adapters.map((adapter) => adapter.driver_version).filter(
      (version): version is string => Boolean(version),
    ) ?? [],
  )].join(" · ");
  if (isOnline && latest.isError)
    return (
      <Panel>
        <PanelTitle>Performance (resource usage)</PanelTitle>
        <QueryError error={latest.error} />
      </Panel>
    );
  if (isOnline && latest.isLoading)
    return (
      <Panel>
        <PanelTitle>Performance (resource usage)</PanelTitle>
        <Skeleton rows={4} />
      </Panel>
    );
  if (!data)
    return (
      <Panel>
        <PanelTitle>Performance (resource usage)</PanelTitle>
        <div className="flex flex-col items-center gap-2 p-6 text-center text-[var(--color-muted)]">
          <Activity size={18} className="text-[var(--color-primary)]" />
          <strong className="text-[12px] text-[var(--color-foreground)]">
            {isOnline ? "Waiting for telemetry data" : "System resource data is available when the device is online"}
          </strong>
          <span className="text-[12px]">
            {isOnline
              ? "Metrics appear after the agent sends its next system report."
              : "Telemetry is kept in memory only for the active agent session."}
          </span>
        </div>
      </Panel>
    );
  return (
    <div className="mt-3.5 grid gap-3.5">
      <Panel>
        <PanelTitle
          aside={
            <span
              className={`rounded-full px-2 py-1 text-[12px] font-bold tracking-[.5px] ${latest.data?.stale ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]" : "bg-[var(--color-success-soft)] text-[var(--color-success)]"}`}
            >
              {latest.data?.stale ? "STALE" : "CURRENT"}
            </span>
          }
        >
          Performance (resource usage)
        </PanelTitle>
        <div className="mb-3.5 mt-[-5px] text-[12px] text-[var(--color-muted)]">
          Last update received {new Date(data.received_at).toLocaleString()}
          {latest.data?.stale
            ? ` · older than ${latest.data.stale_after_seconds}s`
            : ""}
        </div>
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <div className="grid grid-cols-[20px_1fr] items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
            <Cpu size={16} className="row-span-2 text-[var(--color-primary)]" />
            <span className="text-[12px] text-[var(--color-muted)]">
              CPU utilization
            </span>
            <strong className="col-start-2 text-xl font-bold text-[var(--color-foreground)]">
              {data.cpu.utilization_percent.toFixed(1)}%
            </strong>
            <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
              {data.cpu.processor_name || "Processor name unavailable"} ·{" "}
              {data.cpu.logical_processors} logical
              {data.cpu.physical_cores
                ? ` · ${data.cpu.physical_cores} cores`
                : ""}
            </small>
          </div>
          <div className="grid grid-cols-[20px_1fr] items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
            <MemoryStick
              size={16}
              className="row-span-2 text-[var(--color-success)]"
            />
            <span className="text-[12px] text-[var(--color-muted)]">
              Memory utilization
            </span>
            <strong className="col-start-2 text-xl font-bold text-[var(--color-foreground)]">
              {data.memory.utilization_percent.toFixed(1)}%
            </strong>
            <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
              {formatBytes(data.memory.used_bytes)} used of{" "}
              {formatBytes(data.memory.total_bytes)}
            </small>
          </div>
          <div className="grid grid-cols-[20px_1fr] items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
            <HardDrive
              size={16}
              className="row-span-2 text-[var(--color-warning)]"
            />
            <span className="text-[12px] text-[var(--color-muted)]">
              Disk utilization
            </span>
            <strong className="col-start-2 text-xl font-bold text-[var(--color-foreground)]">
              {diskPercent === null
                ? "Unavailable"
                : `${diskPercent.toFixed(1)}%`}
            </strong>
            <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
              {data.storage_partitions.length} mounted volume
              {data.storage_partitions.length === 1 ? "" : "s"}
            </small>
          </div>
          <div className="grid grid-cols-[20px_1fr] items-center gap-x-2 gap-y-1 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
            <Monitor size={16} className="row-span-2 text-[var(--color-primary)]" />
            <span className="text-[12px] text-[var(--color-muted)]">
              GPU utilization
            </span>
            <strong className="col-start-2 text-xl font-bold text-[var(--color-foreground)]">
              {gpu?.utilization_percent == null
                ? "Unavailable"
                : `${gpu.utilization_percent.toFixed(1)}%`}
            </strong>
            <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]" title={gpuNames}>
              {gpuNames || "GPU adapter unavailable"}
            </small>
            <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
              Dedicated memory in use: {gpu?.dedicated_memory_used_bytes == null
                ? "Unavailable"
                : formatBytes(gpu.dedicated_memory_used_bytes)}
            </small>
            <small className="col-span-2 truncate text-[12px] text-[var(--color-muted)]">
              Driver {gpuDrivers || "unavailable"} · peak engine
            </small>
          </div>
        </div>
        {isOnline && history.isError && <QueryError error={history.error} />}
        <div className="mt-3 grid gap-2.5 sm:grid-cols-3">
          <MetricChart
            title="CPU"
            color="#4a83d4"
            values={samples.map((item) => item.cpu_percent)}
          />
          <MetricChart
            title="Memory"
            color="#20a078"
            values={samples.map((item) => item.memory_percent)}
          />
          <MetricChart
            title="Disk"
            color="#c28b26"
            values={samples.flatMap((item) =>
              item.disk_percent === null ? [] : [item.disk_percent],
            )}
          />
        </div>
      </Panel>
      <div className="grid gap-4">
        <Panel>
          <PanelTitle>Storage volumes</PanelTitle>
          {data.storage_partitions.length ? (
            <div className="mt-2.5 grid gap-2">
              {data.storage_partitions.map((part, index) => (
                <div
                  className="grid grid-cols-[1fr_auto] gap-x-2 gap-y-1.5 rounded-lg border border-[var(--color-border)] p-2.5"
                  key={`${part.mountpoint}-${index}`}
                >
                  <div className="flex min-w-0 flex-col gap-0.5">
                    <strong className="truncate text-[12px] text-[var(--color-foreground)]">
                      {part.mountpoint || part.device || "Volume"}
                    </strong>
                    <span className="text-[12px] text-[var(--color-muted)]">
                      {part.filesystem || "Filesystem unavailable"}
                    </span>
                  </div>
                  <strong className="text-[12px] text-[var(--color-primary)]">
                    {part.utilization_percent.toFixed(1)}%
                  </strong>
                  <div className="col-span-2 h-1.5 overflow-hidden rounded-full bg-[var(--color-border)]">
                    <i
                      className="block h-full rounded-full bg-[var(--color-primary)]"
                      style={{
                        width: `${Math.min(100, part.utilization_percent)}%`,
                      }}
                    />
                  </div>
                  <small className="col-span-2 text-[12px] text-[var(--color-muted)]">
                    {formatBytes(part.used_bytes)} used ·{" "}
                    {formatBytes(part.free_bytes)} free of{" "}
                    {formatBytes(part.total_bytes)}
                  </small>
                </div>
              ))}
            </div>
          ) : (
            <div className="text-[12px] text-[var(--color-muted)]">
              Storage details unavailable.
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}
