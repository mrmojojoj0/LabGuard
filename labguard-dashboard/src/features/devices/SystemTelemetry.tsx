import { useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowDownLeft,
  ArrowUpRight,
  Check,
  Copy,
  Cpu,
  HardDrive,
  Info,
  Lock,
  MemoryStick,
  Monitor,
  Network,
  RefreshCw,
  Search,
  ShieldCheck,
  WifiOff,
  X,
} from "lucide-react";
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

function formatRelativeTime(value: string | number) {
  const time = new Date(value).getTime();
  if (!Number.isFinite(time)) return "Unavailable";
  const seconds = Math.floor((Date.now() - time) / 1000);
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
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

function thresholdColor(percent: number, accent: string) {
  if (percent >= 90) return "var(--color-danger)";
  if (percent >= 80) return "var(--color-warning)";
  return accent;
}

function StaleBadge({ stale }: { stale: boolean }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2 py-1 text-[11px] font-bold tracking-[.5px] ${
        stale
          ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"
          : "bg-[var(--color-success-soft)] text-[var(--color-success)]"
      }`}
    >
      {stale ? (
        <AlertTriangle size={12} aria-hidden="true" />
      ) : (
        <span className="relative flex h-2 w-2" aria-hidden="true">
          <span className="absolute inline-flex h-full w-full rounded-full bg-[var(--color-success)] opacity-60 motion-safe:animate-ping" />
          <span className="relative inline-flex h-2 w-2 rounded-full bg-[var(--color-success)]" />
        </span>
      )}
      {stale ? "STALE" : "CURRENT"}
    </span>
  );
}

function MetricCard({
  icon,
  label,
  value,
  percent,
  accent,
  details,
}: {
  icon: ReactNode;
  label: string;
  value: string;
  percent: number | null;
  accent: string;
  details: Array<{ text: string; title?: string }>;
}) {
  const clamped = percent == null ? null : Math.min(100, Math.max(0, percent));
  return (
    <div className="rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3 shadow-sm motion-safe:transition motion-safe:hover:-translate-y-0.5 motion-safe:hover:shadow">
      <div className="flex items-center gap-2">
        <span
          className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-[var(--color-surface)] ring-1 ring-[var(--color-border)]"
          style={{ color: accent }}
        >
          {icon}
        </span>
        <span className="min-w-0 truncate text-[12px] font-medium text-[var(--color-muted)]">{label}</span>
      </div>
      <strong className="mt-2 block text-2xl font-bold leading-none text-[var(--color-foreground)]">
        {value}
      </strong>
      {clamped != null && (
        <div
          className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-[var(--color-border)]"
          role="progressbar"
          aria-label={label}
          aria-valuenow={Math.round(clamped)}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <i
            className="block h-full rounded-full motion-safe:transition-[width] motion-safe:duration-500"
            style={{ width: `${clamped}%`, backgroundColor: thresholdColor(clamped, accent) }}
          />
        </div>
      )}
      <div className="mt-2 grid gap-0.5">
        {details.map((detail, index) => (
          <small
            key={index}
            className="truncate text-[12px] text-[var(--color-muted)]"
            title={detail.title ?? detail.text}
          >
            {detail.text}
          </small>
        ))}
      </div>
    </div>
  );
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      aria-label={`Copy ${label}`}
      title={copied ? "Copied" : `Copy ${label}`}
      className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-[var(--color-muted)] outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
      onClick={() => {
        void navigator.clipboard
          ?.writeText(value)
          .then(() => {
            setCopied(true);
            window.setTimeout(() => setCopied(false), 1500);
          })
          .catch(() => undefined);
      }}
    >
      {copied ? (
        <Check size={13} className="text-[var(--color-success)]" aria-hidden="true" />
      ) : (
        <Copy size={13} aria-hidden="true" />
      )}
    </button>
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
              className={`flex items-baseline justify-between gap-3 py-2.5 text-[12px] ${index < rows.length - 1 ? "border-b border-[var(--color-border)]" : ""}`}
              key={label}
            >
              <span className="shrink-0 text-[var(--color-muted)]">{label}</span>
              <strong
                className={`max-w-[65%] break-words text-right ${value === "Unavailable" ? "font-normal italic text-[var(--color-muted)]" : "text-[var(--color-foreground)]"}`}
              >
                {value}
              </strong>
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
      <PanelTitle aside={data ? <StaleBadge stale={stale} /> : undefined}>
        Hardware &amp; resources
      </PanelTitle>
      {data ? (
        <>
          <div className="grid gap-2 sm:grid-cols-3">
            <MetricCard
              icon={<Cpu size={16} aria-hidden="true" />}
              label="CPU utilization"
              value={`${data.cpu.utilization_percent.toFixed(1)}%`}
              percent={data.cpu.utilization_percent}
              accent="var(--color-primary)"
              details={[
                {
                  text: `${data.cpu.processor_name || "Processor name unavailable"} · ${data.cpu.logical_processors} logical${data.cpu.physical_cores ? ` · ${data.cpu.physical_cores} cores` : ""}`,
                },
              ]}
            />
            <MetricCard
              icon={<MemoryStick size={16} aria-hidden="true" />}
              label="Memory utilization"
              value={`${data.memory.utilization_percent.toFixed(1)}%`}
              percent={data.memory.utilization_percent}
              accent="var(--color-success)"
              details={[
                {
                  text: `${formatBytes(data.memory.used_bytes)} used of ${formatBytes(data.memory.total_bytes)}`,
                },
                {
                  text: `${formatBytes(Math.max(0, data.memory.total_bytes - data.memory.used_bytes))} free`,
                },
              ]}
            />
            <MetricCard
              icon={<HardDrive size={16} aria-hidden="true" />}
              label="Disk utilization"
              value={diskPercent === null ? "Unavailable" : `${diskPercent.toFixed(1)}%`}
              percent={diskPercent}
              accent="var(--color-warning)"
              details={[
                {
                  text: `${data.storage_partitions.length} mounted volume${data.storage_partitions.length === 1 ? "" : "s"}`,
                },
                {
                  text: `${formatBytes(usedBytes)} used · ${formatBytes(Math.max(0, totalBytes - usedBytes))} free`,
                },
              ]}
            />
          </div>
          <p
            className="mt-2.5 text-[12px] text-[var(--color-muted)]"
            title={new Date(data.received_at).toLocaleString()}
          >
            Last update received {formatRelativeTime(data.received_at)} ·{" "}
            {new Date(data.received_at).toLocaleString()}
          </p>
        </>
      ) : (
        <div className="flex flex-col items-center gap-2 p-6 text-center text-[var(--color-muted)]">
          <WifiOff size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
          <p className="text-[12px]">Resource metrics are available when the device is online.</p>
        </div>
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

  const statusRank = (status: string) => {
    const normalized = status.toLowerCase();
    return normalized === "up" ? 0 : normalized === "down" ? 2 : 1;
  };
  const interfaces = [...(result?.interfaces ?? [])].sort(
    (a, b) => statusRank(a.status) - statusRank(b.status),
  );
  const upCount = interfaces.filter((item) => item.status.toLowerCase() === "up").length;

  return (
    <Panel>
      <PanelTitle
        aside={
          <div className="flex items-center gap-2">
            {result && (
              <span
                className="text-[12px] font-normal text-[var(--color-muted)]"
                title={new Date(result.collected_at).toLocaleString()}
              >
                Checked {formatRelativeTime(result.collected_at)}
              </span>
            )}
            {canRefresh && (
              <button
                type="button"
                disabled={refresh.isPending}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-border)] px-2 py-1 text-[12px] font-medium text-[var(--color-primary)] outline-none motion-safe:transition hover:bg-[var(--color-primary-soft)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:opacity-50"
                onClick={() => refresh.mutate()}
              >
                <RefreshCw
                  size={13}
                  className={refresh.isPending ? "animate-spin" : undefined}
                  aria-hidden="true"
                />
                {refresh.isPending ? "Checking…" : "Refresh"}
              </button>
            )}
          </div>
        }
      >
        <span className="inline-flex items-center gap-2">
          <Network size={15} className="text-[var(--color-primary)]" aria-hidden="true" />
          Network interfaces
          {interfaces.length > 0 && (
            <span className="rounded-full bg-[var(--color-success-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-success)]">
              {upCount} up
            </span>
          )}
        </span>
      </PanelTitle>
      {!canRefresh && (
        <div className="flex items-center gap-2.5 rounded-xl bg-[var(--color-surface-subtle)] p-3 text-[12px] text-[var(--color-muted)]">
          <Lock size={15} className="shrink-0 text-[var(--color-primary)]" aria-hidden="true" />
          A lab-admin role is required to request live interface status.
        </div>
      )}
      {refresh.isError && <QueryError error={refresh.error} />}
      {refresh.isPending ? (
        <div role="status" aria-label="Waiting for live interface status">
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3" aria-hidden="true">
            {[0, 1, 2].map((index) => (
              <div
                key={index}
                className="grid gap-2 rounded-2xl border border-[var(--color-border)] p-3"
              >
                <div className="h-3.5 w-2/3 rounded bg-[var(--color-surface-subtle)] motion-safe:animate-pulse" />
                <div className="h-3 w-full rounded bg-[var(--color-surface-subtle)] motion-safe:animate-pulse" />
                <div className="h-3 w-4/5 rounded bg-[var(--color-surface-subtle)] motion-safe:animate-pulse" />
                <div className="h-3 w-3/5 rounded bg-[var(--color-surface-subtle)] motion-safe:animate-pulse" />
              </div>
            ))}
          </div>
          <p className="mt-2.5 text-[12px] text-[var(--color-muted)]">
            Waiting for the device to return live interface status…
          </p>
        </div>
      ) : result?.error_code ? (
        <div className="flex items-center gap-2.5 rounded-xl border border-[var(--color-warning)]/40 bg-[var(--color-warning-soft)] p-3 text-[12px] text-[var(--color-warning)]">
          <AlertTriangle size={15} className="shrink-0" aria-hidden="true" />
          The device could not collect live interface status. Refresh to try again.
        </div>
      ) : interfaces.length ? (
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {interfaces.map((item, index) => {
            const normalized = item.status.toLowerCase();
            const isUp = normalized === "up";
            const isDown = normalized === "down";
            const rows: Array<{ label: string; value: string; copyValue?: string }> = [
              { label: "MAC", value: item.mac_address || "Unavailable", copyValue: item.mac_address || undefined },
              {
                label: "IPv4",
                value: item.ipv4_addresses.join(", ") || "Unavailable",
                copyValue: item.ipv4_addresses[0],
              },
              {
                label: "IPv6",
                value: item.ipv6_addresses.join(", ") || "Unavailable",
                copyValue: item.ipv6_addresses[0],
              },
            ];
            return (
              <div
                className={`flex flex-col gap-2 rounded-2xl border p-3 shadow-sm motion-safe:transition motion-safe:hover:-translate-y-0.5 motion-safe:hover:shadow ${
                  isUp
                    ? "border-[var(--color-border)]"
                    : "border-[var(--color-border)] opacity-75"
                }`}
                key={`${item.name}-${index}`}
              >
                <div className="flex items-center justify-between gap-2">
                  <strong
                    className="min-w-0 truncate text-[12px] text-[var(--color-foreground)]"
                    title={item.name}
                  >
                    {item.name}
                  </strong>
                  <span
                    className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide ${
                      isUp
                        ? "bg-[var(--color-success-soft)] text-[var(--color-success)]"
                        : isDown
                          ? "bg-[var(--color-danger-soft)] text-[var(--color-danger)]"
                          : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"
                    }`}
                  >
                    <span
                      className={`h-1.5 w-1.5 rounded-full ${
                        isUp
                          ? "bg-[var(--color-success)]"
                          : isDown
                            ? "bg-[var(--color-danger)]"
                            : "bg-[var(--color-muted)]"
                      }`}
                      aria-hidden="true"
                    />
                    {item.status}
                  </span>
                </div>
                {item.speed_mbps ? (
                  <span className="w-fit rounded-full bg-[var(--color-primary-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-primary)]">
                    {item.speed_mbps.toLocaleString()} Mbps
                  </span>
                ) : null}
                <div className="grid gap-1">
                  {rows.map((row) => (
                    <div key={row.label} className="flex items-center gap-2 text-[12px]">
                      <span className="w-9 shrink-0 font-semibold text-[var(--color-muted)]">
                        {row.label}
                      </span>
                      <span
                        className={`min-w-0 flex-1 truncate font-mono text-[11px] ${
                          row.value === "Unavailable"
                            ? "italic text-[var(--color-muted)]"
                            : "text-[var(--color-foreground)]"
                        }`}
                        title={row.value}
                      >
                        {row.value}
                      </span>
                      {row.copyValue && <CopyButton value={row.copyValue} label={row.label} />}
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      ) : result ? (
        <div className="flex flex-col items-center gap-2 p-6 text-center text-[var(--color-muted)]">
          <Network size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
          <p className="text-[12px]">No network interfaces were returned by the live check.</p>
        </div>
      ) : (
        <p className="py-3 text-[12px] text-[var(--color-muted)]">
          Live status will be requested when the page opens.
        </p>
      )}
    </Panel>
  );
}

function connectionStateBadge(state: string) {
  const normalized = state.toUpperCase();
  if (normalized.includes("ESTABLISHED"))
    return "bg-[var(--color-success-soft)] text-[var(--color-success)]";
  if (normalized.includes("LISTEN"))
    return "bg-[var(--color-primary-soft)] text-[var(--color-primary)]";
  if (normalized.includes("TIME_WAIT") || normalized.includes("CLOSE_WAIT"))
    return "bg-[var(--color-warning-soft)] text-[var(--color-warning)]";
  return "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]";
}

export function NetworkActivity({ data, deviceId }: { data: TelemetrySnapshot | null | undefined; deviceId: string }) {
  const [showFullInfo, setShowFullInfo] = useState(false);
  const [search, setSearch] = useState("");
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
  const publicConnections = connections?.filter((connection) => isPublicRemoteIp(connection.remote_ip));
  const baseConnections = showFullInfo ? connections : publicConnections;
  const query = search.trim().toLowerCase();
  const visibleConnections = query
    ? baseConnections?.filter((connection) => {
        const organization = connection.remote_ip
          ? organizations.get(connection.remote_ip)
          : undefined;
        return [
          connection.remote_ip ?? "",
          connection.local_ip,
          connection.state,
          connection.protocol,
          connection.direction,
          connection.interface,
          organization?.as_name ?? "",
          organization?.asn ?? "",
          organization?.as_domain ?? "",
        ]
          .join(" ")
          .toLowerCase()
          .includes(query);
      })
    : baseConnections;

  return (
    <Panel>
      <PanelTitle
        aside={
          <div className="flex rounded-xl bg-[var(--color-surface-subtle)] p-1 ring-1 ring-[var(--color-border)]" role="group" aria-label="Connection detail level">
            {(
              [
                { label: "Public only", value: false },
                { label: "Full info", value: true },
              ] as const
            ).map((option) => (
              <button
                key={option.label}
                type="button"
                aria-pressed={showFullInfo === option.value}
                onClick={() => setShowFullInfo(option.value)}
                className={`min-h-8 rounded-lg px-2.5 text-[12px] outline-none motion-safe:transition focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)] ${
                  showFullInfo === option.value
                    ? "bg-[var(--color-primary-soft)] font-semibold text-[var(--color-primary)] shadow-sm ring-1 ring-[var(--color-primary)]"
                    : "text-[var(--color-muted)] hover:text-[var(--color-foreground)]"
                }`}
              >
                {option.label}
              </button>
            ))}
          </div>
        }
      >
        <span className="inline-flex flex-wrap items-center gap-2">
          Network activity
          {connections && (
            <>
              <span className="rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                {visibleConnections?.length ?? 0} shown · {connections.length} total
              </span>
              <span className="rounded-full bg-[var(--color-primary-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-primary)]">
                {publicConnections?.length ?? 0} public
              </span>
            </>
          )}
        </span>
      </PanelTitle>
      {!data ? (
        <div className="flex flex-col items-center gap-2 p-6 text-center text-[var(--color-muted)]">
          <Activity size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
          <p className="text-[12px]">Waiting for the first telemetry report.</p>
        </div>
      ) : connections == null ? (
        <div className="flex flex-col items-center gap-2 p-6 text-center text-[var(--color-muted)]">
          <Network size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
          <p className="text-[12px]">No network connection snapshot is available from this endpoint.</p>
        </div>
      ) : (
        <>
          <div className="mb-3 flex items-center gap-2">
            <label className="relative min-w-0 flex-1 sm:max-w-sm">
              <span className="sr-only">Search connections</span>
              <Search
                size={14}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]"
                aria-hidden="true"
              />
              <input
                type="search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="Search IP, organization, state, protocol…"
                className="min-h-9 w-full rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] py-1.5 pl-8 pr-8 text-[12px] text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
              />
              {search && (
                <button
                  type="button"
                  aria-label="Clear search"
                  onClick={() => setSearch("")}
                  className="absolute right-1.5 top-1/2 grid h-6 w-6 -translate-y-1/2 place-items-center rounded-md text-[var(--color-muted)] outline-none hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                >
                  <X size={13} aria-hidden="true" />
                </button>
              )}
            </label>
            {query && (
              <span className="shrink-0 text-[12px] text-[var(--color-muted)]">
                {visibleConnections?.length ?? 0} match{(visibleConnections?.length ?? 0) === 1 ? "" : "es"}
              </span>
            )}
          </div>
          {visibleConnections?.length ? (
            <>
              <div className="rounded-2xl border border-[var(--color-border)] p-1">
                <div className="max-h-[480px] overflow-auto scroll-px-1 [scrollbar-width:thin]">
                  <table className="w-full min-w-[900px] text-left text-[12px]">
                    <thead>
                      <tr className="text-[var(--color-muted)]">
                        <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Time</th>
                        <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Direction</th>
                        <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Domain / IP</th>
                        <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Type</th>
                        {showFullInfo && (
                          <>
                            <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Interface</th>
                            <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Local endpoint</th>
                            <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Remote endpoint</th>
                          </>
                        )}
                        <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">Organization</th>
                        <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-2">State</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleConnections.map((connection, index) => {
                        const direction = connection.direction.toLowerCase();
                        const isOutbound = direction.includes("out");
                        const isInbound = direction.includes("in");
                        const organization = connection.remote_ip
                          ? organizations.get(connection.remote_ip)
                          : undefined;
                        return (
                          <tr
                            className="border-b border-[var(--color-border)] motion-safe:transition hover:bg-[var(--color-surface-subtle)] last:border-0"
                            key={`${connection.protocol}:${connection.local_ip}:${connection.local_port}:${connection.remote_ip}:${connection.remote_port}:${index}`}
                          >
                            <td
                              className="whitespace-nowrap p-2 text-[var(--color-muted)]"
                              title={new Date(connection.observed_at).toLocaleString()}
                            >
                              {formatRelativeTime(connection.observed_at)}
                            </td>
                            <td className="p-2">
                              <span
                                className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-semibold ${
                                  isOutbound
                                    ? "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                                    : isInbound
                                      ? "bg-[var(--color-success-soft)] text-[var(--color-success)]"
                                      : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"
                                }`}
                              >
                                {isOutbound ? (
                                  <ArrowUpRight size={12} aria-hidden="true" />
                                ) : isInbound ? (
                                  <ArrowDownLeft size={12} aria-hidden="true" />
                                ) : null}
                                {direction}
                              </span>
                            </td>
                            <td className="p-2">
                              <span className="inline-flex items-center gap-1 font-mono">
                                {connection.remote_ip ?? connection.local_ip}
                                {connection.remote_ip && (
                                  <CopyButton value={connection.remote_ip} label="remote IP" />
                                )}
                              </span>
                            </td>
                            <td className="p-2">
                              <span className="rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5 font-mono text-[11px] font-semibold text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                                {connection.protocol}
                              </span>
                            </td>
                            {showFullInfo && <td className="p-2">{connection.interface}</td>}
                            {showFullInfo && (
                              <td className="p-2 font-mono">
                                {connection.local_ip}:{connection.local_port}
                              </td>
                            )}
                            {showFullInfo && (
                              <td className="p-2 font-mono">
                                {connection.remote_ip
                                  ? `${connection.remote_ip}:${connection.remote_port ?? ""}`
                                  : "—"}
                              </td>
                            )}
                            <td className="p-2">
                              {connection.remote_ip && organization ? (
                                <>
                                  {organization.as_name ?? "Unknown"}
                                  <span className="block text-[12px] text-[var(--color-muted)]">
                                    {organization.asn ?? ""}
                                    {organization.as_domain ? ` · ${organization.as_domain}` : ""}
                                  </span>
                                </>
                              ) : connection.remote_ip && organizationQuery.data?.lookups_enabled ? (
                                "Lookup unavailable"
                              ) : connection.remote_ip ? (
                                "Not configured"
                              ) : (
                                "—"
                              )}
                            </td>
                            <td className="p-2">
                              <span
                                className={`inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${connectionStateBadge(connection.state)}`}
                              >
                                {connection.state}
                              </span>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
              <div className="mt-3 flex gap-2.5 rounded-xl bg-[var(--color-primary-soft)] p-3 text-[12px] leading-relaxed text-[var(--color-primary)]">
                <ShieldCheck size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
                <p>
                  Windows connection events and active socket snapshots are reported with
                  telemetry. Private, local, loopback, and link-local remote addresses are
                  hidden by default. Organization lookups use only public remote IPs. The
                  organization is the ASN network operator and may differ from the service
                  owner. Packet contents and URLs are not collected.
                </p>
              </div>
            </>
          ) : query ? (
            <div className="flex flex-col items-center gap-2 p-6 text-center text-[var(--color-muted)]">
              <Search size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
              <p className="text-[12px]">No connections match “{search.trim()}”.</p>
              <button
                type="button"
                onClick={() => setSearch("")}
                className="rounded-lg border border-[var(--color-border)] px-2.5 py-1 text-[12px] font-medium text-[var(--color-primary)] outline-none hover:bg-[var(--color-primary-soft)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
              >
                Clear search
              </button>
            </div>
          ) : (
            <p className="py-3 text-[12px] text-[var(--color-muted)]">
              {connections.length
                ? "No public remote-IP connections. Switch to Full info to include private and local connections."
                : "No active network connections were reported."}
            </p>
          )}
        </>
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
      <div className="min-w-0 rounded-2xl border border-[var(--color-border)] p-3 shadow-sm">
        <div className="flex items-center justify-between gap-2">
          <strong className="text-[12px] text-[var(--color-foreground)]">{title}</strong>
          <span className="text-[12px] text-[var(--color-muted)]">
            History appears after two reports
          </span>
        </div>
        <div className="mt-2 grid h-[92px] place-items-center rounded-xl bg-[var(--color-surface-subtle)] text-[12px] text-[var(--color-muted)]">
          <span className="inline-flex items-center gap-2">
            <Activity size={15} className="text-[var(--color-primary)] motion-safe:animate-pulse" aria-hidden="true" />
            Collecting history
          </span>
        </div>
      </div>
    );
  const width = 320;
  const height = 92;
  const pad = 8;
  const clampedValues = values.map((value) => Math.min(100, Math.max(0, value)));
  const current = clampedValues.at(-1) ?? 0;
  const average = clampedValues.reduce((sum, value) => sum + value, 0) / clampedValues.length;
  const peak = Math.max(...clampedValues);
  const pointCoords = clampedValues.map((value, index) => {
    const x = pad + (index * (width - pad * 2)) / (clampedValues.length - 1);
    const y = height - pad - (value * (height - pad * 2)) / 100;
    return { x, y };
  });
  const points = pointCoords.map((point) => `${point.x},${point.y}`).join(" ");
  const areaPoints = `${pad},${height - pad} ${points} ${width - pad},${height - pad}`;
  const lastPoint = pointCoords.at(-1);
  return (
    <div className="min-w-0 rounded-2xl border border-[var(--color-border)] p-3 shadow-sm motion-safe:transition motion-safe:hover:shadow">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <strong className="text-[12px] text-[var(--color-foreground)]">{title}</strong>
        <span className="text-[12px] text-[var(--color-muted)]">
          <strong className="text-sm text-[var(--color-foreground)]">{current.toFixed(1)}%</strong>
          {" · avg "}
          {average.toFixed(1)}%{" · peak "}
          {peak.toFixed(1)}%
        </span>
      </div>
      <svg
        className="mt-2 block h-[92px] w-full overflow-visible"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`${title} historical utilization: current ${current.toFixed(1)}%, average ${average.toFixed(1)}%, peak ${peak.toFixed(1)}%`}
      >
        {[25, 50, 75].map((level) => {
          const y = height - pad - (level * (height - pad * 2)) / 100;
          return (
            <line
              key={level}
              className="stroke-[var(--color-border)] [stroke-dasharray:3_4]"
              x1={pad}
              x2={width - pad}
              y1={y}
              y2={y}
            />
          );
        })}
        <polygon points={areaPoints} style={{ fill: color }} opacity={0.14} />
        <polyline
          points={points}
          style={{ stroke: color }}
          className="fill-none stroke-[2.5] [stroke-linecap:round] [stroke-linejoin:round]"
        />
        {lastPoint && (
          <circle
            cx={lastPoint.x}
            cy={lastPoint.y}
            r={3.5}
            style={{ fill: color }}
            className="stroke-[var(--color-surface)] stroke-2"
          />
        )}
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
          <span className="grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-primary-soft)]">
            {isOnline ? (
              <Activity size={18} className="text-[var(--color-primary)] motion-safe:animate-pulse" aria-hidden="true" />
            ) : (
              <WifiOff size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
            )}
          </span>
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
        <PanelTitle aside={<StaleBadge stale={latest.data?.stale ?? false} />}>
          Performance (resource usage)
        </PanelTitle>
        <div
          className="mb-3.5 mt-[-5px] flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-[var(--color-muted)]"
          title={new Date(data.received_at).toLocaleString()}
        >
          <Info size={13} aria-hidden="true" />
          <span>
            Last update received {formatRelativeTime(data.received_at)} ·{" "}
            {new Date(data.received_at).toLocaleString()}
            {latest.data?.stale
              ? ` · older than ${latest.data.stale_after_seconds}s`
              : ""}
          </span>
        </div>
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          <MetricCard
            icon={<Cpu size={16} aria-hidden="true" />}
            label="CPU utilization"
            value={`${data.cpu.utilization_percent.toFixed(1)}%`}
            percent={data.cpu.utilization_percent}
            accent="var(--color-primary)"
            details={[
              {
                text: `${data.cpu.processor_name || "Processor name unavailable"} · ${data.cpu.logical_processors} logical${data.cpu.physical_cores ? ` · ${data.cpu.physical_cores} cores` : ""}`,
              },
            ]}
          />
          <MetricCard
            icon={<MemoryStick size={16} aria-hidden="true" />}
            label="Memory utilization"
            value={`${data.memory.utilization_percent.toFixed(1)}%`}
            percent={data.memory.utilization_percent}
            accent="var(--color-success)"
            details={[
              {
                text: `${formatBytes(data.memory.used_bytes)} used of ${formatBytes(data.memory.total_bytes)}`,
              },
              {
                text: `${formatBytes(Math.max(0, data.memory.total_bytes - data.memory.used_bytes))} free`,
              },
            ]}
          />
          <MetricCard
            icon={<HardDrive size={16} aria-hidden="true" />}
            label="Disk utilization"
            value={diskPercent === null ? "Unavailable" : `${diskPercent.toFixed(1)}%`}
            percent={diskPercent}
            accent="var(--color-warning)"
            details={[
              {
                text: `${data.storage_partitions.length} mounted volume${data.storage_partitions.length === 1 ? "" : "s"}`,
              },
              {
                text: `${formatBytes(usedBytes)} used · ${formatBytes(Math.max(0, totalBytes - usedBytes))} free`,
              },
            ]}
          />
          <MetricCard
            icon={<Monitor size={16} aria-hidden="true" />}
            label="GPU utilization"
            value={
              gpu?.utilization_percent == null
                ? "Unavailable"
                : `${gpu.utilization_percent.toFixed(1)}%`
            }
            percent={gpu?.utilization_percent ?? null}
            accent="var(--color-primary)"
            details={[
              { text: gpuNames || "GPU adapter unavailable", title: gpuNames || undefined },
              {
                text: `Dedicated memory in use: ${gpu?.dedicated_memory_used_bytes == null ? "Unavailable" : formatBytes(gpu.dedicated_memory_used_bytes)}`,
              },
              { text: `Driver ${gpuDrivers || "unavailable"} · peak engine` },
            ]}
          />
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
              {data.storage_partitions.map((part, index) => {
                const percent = Math.min(100, Math.max(0, part.utilization_percent));
                const nearlyFull = percent >= 90;
                return (
                  <div
                    className="grid grid-cols-[1fr_auto] gap-x-2 gap-y-1.5 rounded-2xl border border-[var(--color-border)] p-3 shadow-sm motion-safe:transition motion-safe:hover:shadow"
                    key={`${part.mountpoint}-${index}`}
                  >
                    <div className="flex min-w-0 flex-col gap-1">
                      <strong
                        className="truncate text-[12px] text-[var(--color-foreground)]"
                        title={part.mountpoint || part.device || "Volume"}
                      >
                        {part.mountpoint || part.device || "Volume"}
                      </strong>
                      <span className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-muted)] ring-1 ring-[var(--color-border)]">
                          {part.filesystem || "Filesystem unavailable"}
                        </span>
                        {nearlyFull && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-danger-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-danger)]">
                            <AlertTriangle size={11} aria-hidden="true" />
                            Low free space
                          </span>
                        )}
                      </span>
                    </div>
                    <span
                      className={`h-fit rounded-full px-2 py-0.5 text-[12px] font-bold ${
                        nearlyFull
                          ? "bg-[var(--color-danger-soft)] text-[var(--color-danger)]"
                          : percent >= 80
                            ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"
                            : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                      }`}
                    >
                      {part.utilization_percent.toFixed(1)}%
                    </span>
                    <div
                      className="col-span-2 h-1.5 overflow-hidden rounded-full bg-[var(--color-border)]"
                      role="progressbar"
                      aria-label={`${part.mountpoint || part.device || "Volume"} utilization`}
                      aria-valuenow={Math.round(percent)}
                      aria-valuemin={0}
                      aria-valuemax={100}
                    >
                      <i
                        className="block h-full rounded-full motion-safe:transition-[width] motion-safe:duration-500"
                        style={{
                          width: `${percent}%`,
                          backgroundColor: thresholdColor(percent, "var(--color-primary)"),
                        }}
                      />
                    </div>
                    <small className="col-span-2 text-[12px] text-[var(--color-muted)]">
                      {formatBytes(part.used_bytes)} used · {formatBytes(part.free_bytes)} free
                      of {formatBytes(part.total_bytes)}
                    </small>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="flex flex-col items-center gap-2 p-6 text-center text-[var(--color-muted)]">
              <HardDrive size={18} className="text-[var(--color-primary)]" aria-hidden="true" />
              <p className="text-[12px]">Storage details unavailable.</p>
            </div>
          )}
        </Panel>
      </div>
    </div>
  );
}
