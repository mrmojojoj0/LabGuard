import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowUpRight,
  ChevronRight,
  Clock3,
  KeyRound,
  Monitor,
  Pencil,
  Plus,
  Trash2,
  TriangleAlert,
  UserRoundCheck,
} from "lucide-react";
import { Link } from "react-router-dom";
import { devicesApi } from "../devices/api";
import { enrollmentApi } from "../enrollment/api";
import { auditApi } from "../audit/api";
import {
  PageHeader,
  Panel,
  PanelTitle,
  QueryError,
  Skeleton,
} from "../../components/ui";
import type { AuditEvent } from "../../lib/types";

function relativeTime(value: string | null | undefined): string {
  if (!value) return "Never connected";
  const time = new Date(value).getTime();
  if (!Number.isFinite(time)) return "Never connected";
  const seconds = Math.max(0, Math.floor((Date.now() - time) / 1000));
  if (seconds < 60) return "Just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} day${days === 1 ? "" : "s"} ago`;
  return new Date(value).toLocaleDateString();
}

function statusDot(agentState: string | null | undefined) {
  switch (agentState) {
    case "ONLINE":
      return { className: "bg-emerald-500", label: "Online" };
    case "DELAYED":
      return { className: "bg-amber-400", label: "Delayed" };
    case "OFFLINE":
      return { className: "bg-slate-400", label: "Offline" };
    case "NEVER_CONNECTED":
      return {
        className: "border-2 border-slate-400 bg-transparent",
        label: "Never connected",
      };
    case "QUARANTINED":
      return { className: "bg-red-900", label: "Quarantined" };
    default:
      return {
        className: "border-2 border-slate-300 bg-transparent dark:border-slate-600",
        label: "Unknown",
      };
  }
}

function auditIcon(action: string) {
  const value = action.toLowerCase();
  if (/(delete|remove|purge|revoke)/.test(value))
    return { Icon: Trash2, className: "bg-[var(--color-danger-soft)] text-[var(--color-danger)]" };
  if (/(create|add|enroll|register|approve)/.test(value))
    return { Icon: Plus, className: "bg-[var(--color-success-soft)] text-[var(--color-success)]" };
  if (/(login|logout|auth|password|token)/.test(value))
    return { Icon: KeyRound, className: "bg-[var(--color-warning-soft)] text-[var(--color-warning)]" };
  if (/(update|edit|change|rename|assign)/.test(value))
    return { Icon: Pencil, className: "bg-[var(--color-primary-soft)] text-[var(--color-primary)]" };
  return { Icon: Activity, className: "bg-[var(--color-primary-soft)] text-[var(--color-primary)]" };
}

function humanizeAction(action: string) {
  const text = action.replaceAll(".", " ").replaceAll("_", " ").trim();
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : "Activity";
}

function barColor(percent: number) {
  if (percent >= 90) return "bg-red-500";
  if (percent >= 80) return "bg-amber-400";
  return "bg-[var(--color-primary)]";
}

export function DashboardPage() {
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list });
  const pending = useQuery({
    queryKey: ["enrollment"],
    queryFn: enrollmentApi.pending,
  });
  const audit = useQuery({ queryKey: ["audit"], queryFn: auditApi.list });
  const statuses = useQuery({
    queryKey: ["statuses", devices.data?.map((d) => d.id)],
    queryFn: () => devicesApi.statuses(devices.data ?? []),
    enabled: !!devices.data,
    refetchInterval: false,
  });
  const telemetry = useQuery({
    queryKey: ["telemetry-summary"],
    queryFn: devicesApi.telemetrySummary,
    refetchInterval: 60_000,
  });

  const registered =
    devices.data?.filter((device) => device.enrollment_state === "APPROVED") ??
    [];
  const registeredStatuses =
    statuses.data?.filter(
      (s) => s && registered.some((device) => device.id === s.device_id),
    ) ?? [];
  const states = registeredStatuses.map((s) => s!.agent_state);
  const counts = {
    ONLINE: states.filter((s) => s === "ONLINE").length,
    DELAYED: states.filter((s) => s === "DELAYED").length,
    OFFLINE: states.filter((s) => s === "OFFLINE").length,
    QUARANTINED: states.filter((s) => s === "QUARANTINED").length,
  };
  // Approved devices with no ONLINE/DELAYED/OFFLINE status:
  // never connected, unknown, or status record missing.
  const otherCount = Math.max(
    0,
    registered.length - counts.ONLINE - counts.DELAYED - counts.OFFLINE - counts.QUARANTINED,
  );
  const offlineShown = counts.OFFLINE + otherCount;
  const pendingCount = pending.data?.length ?? 0;
  const fleetLoading = devices.isLoading || statuses.isLoading;
  const fleetReady = !fleetLoading && devices.isSuccess;

  const summary = !fleetReady
    ? "Here’s what’s happening across your managed labs."
    : registered.length === 0
      ? "No approved devices yet. Approved devices will appear here."
      : `${counts.ONLINE} of ${registered.length} device${registered.length === 1 ? "" : "s"} online` +
        (counts.DELAYED + offlineShown > 0
          ? ` · ${counts.DELAYED + offlineShown} delayed or offline`
          : counts.QUARANTINED > 0
            ? ""
            : " · everything looks healthy") +
        (counts.QUARANTINED > 0
          ? ` · ${counts.QUARANTINED} quarantined`
          : "") +
        (pendingCount > 0
          ? ` · ${pendingCount} waiting for approval`
          : "");

  const segments = [
    { label: "Online", value: counts.ONLINE, className: "bg-emerald-500", dot: "bg-emerald-500" },
    { label: "Delayed", value: counts.DELAYED, className: "bg-amber-400", dot: "bg-amber-400" },
    { label: "Offline", value: offlineShown, className: "bg-slate-300 dark:bg-slate-600", dot: "bg-slate-400" },
    ...(counts.QUARANTINED > 0
      ? [{ label: "Quarantined", value: counts.QUARANTINED, className: "bg-red-900", dot: "bg-red-900" }]
      : []),
  ];

  const telemetryItems: Array<{
    label: string;
    value: string;
    percent: number | null;
  }> = [
    {
      label: "Reporting devices",
      value: telemetry.data ? String(telemetry.data.reporting_devices ?? "—") : "—",
      percent: null,
    },
    {
      label: "Outdated reports",
      value: telemetry.data ? String(telemetry.data.stale_devices ?? "—") : "—",
      percent: null,
    },
    {
      label: "Average CPU",
      value:
        telemetry.data?.average_cpu_percent == null
          ? "—"
          : `${telemetry.data.average_cpu_percent.toFixed(1)}%`,
      percent: telemetry.data?.average_cpu_percent ?? null,
    },
    {
      label: "Average memory",
      value:
        telemetry.data?.average_memory_percent == null
          ? "—"
          : `${telemetry.data.average_memory_percent.toFixed(1)}%`,
      percent: telemetry.data?.average_memory_percent ?? null,
    },
    {
      label: "Average disk",
      value:
        telemetry.data?.average_disk_percent == null
          ? "—"
          : `${telemetry.data.average_disk_percent.toFixed(1)}%`,
      percent: telemetry.data?.average_disk_percent ?? null,
    },
  ];

  const recentDevices = [...registered]
    .sort(
      (a, b) =>
        (new Date(
          statuses.data?.find((s) => s?.device_id === b.id)?.last_seen_at ?? 0,
        ).getTime() || 0) -
        (new Date(
          statuses.data?.find((s) => s?.device_id === a.id)?.last_seen_at ?? 0,
        ).getTime() || 0),
    )
    .slice(0, 6);

  return (
    <>
      <PageHeader
        eyebrow="FLEET OVERVIEW"
        title="Hello"
        description={summary}
        action={
          fleetReady ? (
            <span className="inline-flex items-center gap-2 rounded-full border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-1.5 text-[12px] text-[var(--color-muted)]">
              <span className="relative flex h-2 w-2">
                <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-60 motion-safe:animate-ping" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
              </span>
              Live
            </span>
          ) : undefined
        }
      />

      {(devices.isError || pending.isError || audit.isError) && (
        <QueryError error={devices.error ?? pending.error ?? audit.error} />
      )}

      {pendingCount > 0 && (
        <div
          role="status"
          className="mb-4 flex items-center gap-2.5 rounded-2xl border border-amber-200 bg-amber-50 px-4 py-3 text-[12px] text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200"
        >
          <TriangleAlert size={16} className="shrink-0" aria-hidden="true" />
          <span>
            <strong>
              {pendingCount} device{pendingCount === 1 ? "" : "s"} waiting for
              approval.
            </strong>{" "}
            Review the enrollment requests so they can join your labs.
          </span>
        </div>
      )}

      <div className="mb-4 grid gap-3 lg:grid-cols-[1fr_280px]">
        <Panel className="rounded-2xl shadow-sm">
          <PanelTitle>Fleet health</PanelTitle>
          {fleetLoading ? (
            <Skeleton rows={3} />
          ) : registered.length === 0 ? (
            <div className="flex flex-col items-center gap-2 p-6 text-center">
              <span className="grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                <Monitor size={20} aria-hidden="true" />
              </span>
              <p className="text-[12px] text-[var(--color-muted)]">
                No approved devices yet.
              </p>
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-end gap-x-3 gap-y-1">
                <strong className="text-4xl font-bold tracking-tight text-[var(--color-foreground)]">
                  {counts.ONLINE}
                  <span className="text-xl font-semibold text-[var(--color-muted)]">
                    {" "}
                    / {registered.length}
                  </span>
                </strong>
                <span className="pb-1.5 text-[12px] text-[var(--color-muted)]">
                  devices online
                </span>
              </div>

              <div
                className="mt-4 flex h-3 w-full overflow-hidden rounded-full bg-[var(--color-surface-subtle)]"
                role="img"
                aria-label={`${counts.ONLINE} online, ${counts.DELAYED} delayed, ${offlineShown} offline${counts.QUARANTINED > 0 ? `, ${counts.QUARANTINED} quarantined` : ""} out of ${registered.length} approved devices`}
              >
                {segments
                  .filter((segment) => segment.value > 0)
                  .map((segment) => (
                    <span
                      key={segment.label}
                      className={`${segment.className} h-full motion-safe:transition-all`}
                      style={{
                        width: `${(segment.value / registered.length) * 100}%`,
                      }}
                    />
                  ))}
              </div>

              <ul className="mt-3 flex flex-wrap gap-x-5 gap-y-1.5 text-[12px]">
                {segments.map((segment) => (
                  <li
                    key={segment.label}
                    className="flex items-center gap-1.5 text-[var(--color-muted)]"
                    title={
                      segment.label === "Offline" && otherCount > 0
                        ? "Includes devices that never connected or have no status yet"
                        : undefined
                    }
                  >
                    <span className={`h-2.5 w-2.5 rounded-full ${segment.dot}`} />
                    {segment.label}
                    <strong className="text-[var(--color-foreground)]">
                      {segment.value}
                    </strong>
                  </li>
                ))}
              </ul>
            </>
          )}
        </Panel>

        <Link
          to="/enrollment"
          className="group block rounded-2xl outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
          aria-label={
            pendingCount > 0
              ? `Review ${pendingCount} pending enrollment request${pendingCount === 1 ? "" : "s"}`
              : "Open enrollment requests"
          }
        >
        <Panel
          className={`h-full rounded-2xl shadow-sm transition motion-safe:duration-150 group-hover:shadow-md ${
            pendingCount > 0
              ? "border-amber-200 group-hover:border-amber-300 dark:border-amber-900 dark:group-hover:border-amber-800"
              : "group-hover:border-[var(--color-border-strong)]"
          }`}
        >
          <div className="flex items-center gap-2.5">
            <span
              className={`grid h-9 w-9 place-items-center rounded-xl ${
                pendingCount > 0
                  ? "bg-amber-100 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300"
                  : "bg-purple-50 text-purple-600 dark:bg-purple-950/30 dark:text-purple-300"
              }`}
            >
              <UserRoundCheck size={18} aria-hidden="true" />
            </span>
            <PanelTitle>Pending approval</PanelTitle>
          </div>
          {pending.isLoading ? (
            <div className="mt-4">
              <Skeleton rows={2} />
            </div>
          ) : (
            <>
              <strong className="mt-3 block text-4xl font-bold tracking-tight text-[var(--color-foreground)]">
                {pendingCount}
              </strong>
              <p className="mt-1 text-[12px] leading-relaxed text-[var(--color-muted)]">
                {pendingCount > 0
                  ? `${pendingCount === 1 ? "Device" : "Devices"} waiting for review before ${pendingCount === 1 ? "it" : "they"} can join.`
                  : "Nothing waiting. New enrollment requests will show up here."}
              </p>
              <span
                className={`mt-3 inline-flex items-center gap-1 text-[12px] font-semibold ${
                  pendingCount > 0
                    ? "text-amber-700 dark:text-amber-300"
                    : "text-[var(--color-primary)]"
                }`}
              >
                {pendingCount > 0 ? "Review requests" : "Open enrollment"}
                <ArrowUpRight
                  size={14}
                  aria-hidden="true"
                  className="transition motion-safe:duration-150 group-hover:translate-x-0.5 group-hover:-translate-y-0.5"
                />
              </span>
            </>
          )}
        </Panel>
        </Link>
      </div>

      <Panel className="mb-4 rounded-2xl shadow-sm">
        <PanelTitle>Live system telemetry</PanelTitle>
        {telemetry.isLoading ? (
          <Skeleton rows={2} />
        ) : telemetry.isError ? (
          <p className="flex items-center gap-2 text-[12px] text-[var(--color-muted)]">
            <TriangleAlert size={14} aria-hidden="true" />
            Aggregate telemetry is unavailable right now.
          </p>
        ) : (
          <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-5">
            {telemetryItems.map((item) => (
              <div key={item.label} className="min-w-0">
                <span className="block truncate text-[12px] text-[var(--color-muted)]">
                  {item.label}
                </span>
                <strong className="mt-0.5 block text-lg font-bold text-[var(--color-foreground)]">
                  {item.value}
                </strong>
                {item.percent != null && (
                  <span className="mt-1.5 block h-1.5 overflow-hidden rounded-full bg-[var(--color-surface-subtle)]">
                    <span
                      className={`block h-full rounded-full motion-safe:transition-all ${barColor(item.percent)}`}
                      style={{
                        width: `${Math.min(100, Math.max(0, item.percent))}%`,
                      }}
                    />
                  </span>
                )}
              </div>
            ))}
          </div>
        )}
      </Panel>

      <div className="grid gap-4 min-[981px]:grid-cols-2">
        <Panel className="rounded-2xl shadow-sm">
          <PanelTitle
            aside={
              <Link
                className="inline-flex items-center gap-1 text-[12px] font-semibold text-[var(--color-primary)] hover:underline"
                to="/devices"
              >
                View all <ArrowUpRight size={14} aria-hidden="true" />
              </Link>
            }
          >
            Recently active devices
          </PanelTitle>
          {devices.isLoading ? (
            <Skeleton rows={4} />
          ) : recentDevices.length ? (
            <div className="pt-1">
              {recentDevices.map((device) => {
                const status = statuses.data?.find(
                  (s) => s?.device_id === device.id,
                );
                const dot = statusDot(status?.agent_state);
                return (
                  <Link
                    to={`/devices/${device.id}`}
                    className="group flex items-center gap-3 rounded-xl px-2 py-2.5 motion-safe:transition hover:bg-[var(--color-surface-subtle)]"
                    key={device.id}
                  >
                    <span className="relative grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-[var(--color-border)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                      <Monitor size={17} aria-hidden="true" />
                      <span
                        className={`absolute -right-0.5 -top-0.5 h-3 w-3 rounded-full ring-2 ring-[var(--color-surface)] ${dot.className}`}
                        title={dot.label}
                      />
                      <span className="sr-only">{dot.label}</span>
                    </span>
                    <span className="min-w-0 flex-1">
                      <strong className="block truncate text-[12px] font-semibold text-[var(--color-foreground)]">
                        {device.assigned_name || device.hostname}
                      </strong>
                      <span
                        className="mt-0.5 block truncate text-[12px] text-[var(--color-muted)]"
                        title={
                          status?.last_seen_at
                            ? new Date(status.last_seen_at).toLocaleString()
                            : undefined
                        }
                      >
                        {status?.last_seen_at
                          ? `Last seen ${relativeTime(status.last_seen_at)}`
                          : "Never connected"}
                        {device.agent_version
                          ? ` · Version ${device.agent_version}`
                          : ""}
                      </span>
                    </span>
                    <ChevronRight
                      size={16}
                      aria-hidden="true"
                      className="shrink-0 text-[var(--color-muted)] motion-safe:transition group-hover:translate-x-0.5 group-hover:text-[var(--color-primary)]"
                    />
                  </Link>
                );
              })}
            </div>
          ) : (
            <div className="flex flex-col items-center gap-2 p-6 text-center">
              <span className="grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                <Monitor size={20} aria-hidden="true" />
              </span>
              <p className="text-[12px] text-[var(--color-muted)]">
                No approved devices yet.
              </p>
            </div>
          )}
        </Panel>

        <Panel className="rounded-2xl shadow-sm">
          <PanelTitle
            aside={
              <Link
                className="inline-flex items-center gap-1 text-[12px] font-semibold text-[var(--color-primary)] hover:underline"
                to="/audit"
              >
                View all <ArrowUpRight size={14} aria-hidden="true" />
              </Link>
            }
          >
            Recent activity
          </PanelTitle>
          {audit.isLoading ? (
            <Skeleton rows={4} />
          ) : audit.data?.length ? (
            <div className="pt-1">
              {audit.data.slice(0, 6).map((item: AuditEvent) => {
                const { Icon, className } = auditIcon(item.action);
                return (
                  <div
                    className="flex items-center gap-3 rounded-xl px-2 py-2.5 hover:bg-[var(--color-surface-subtle)]"
                    key={item.id}
                  >
                    <span
                      className={`grid h-8 w-8 shrink-0 place-items-center rounded-lg ${className}`}
                    >
                      <Icon size={15} aria-hidden="true" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <strong className="block truncate text-[12px] font-semibold text-[var(--color-foreground)]">
                        {humanizeAction(item.action)}
                      </strong>
                      <span className="mt-0.5 block truncate text-[12px] capitalize text-[var(--color-muted)]">
                        {item.target_type.replaceAll("_", " ")}
                        {item.target_id
                          ? ` · ${item.target_id.slice(0, 8)}`
                          : ""}
                      </span>
                    </div>
                    <time
                      className="flex shrink-0 items-center gap-1 text-[12px] text-[var(--color-muted)]"
                      title={new Date(item.occurred_at).toLocaleString()}
                      dateTime={item.occurred_at}
                    >
                      <Clock3 size={12} aria-hidden="true" />
                      {relativeTime(item.occurred_at)}
                    </time>
                  </div>
                );
              })}
            </div>
          ) : (
            <div className="flex flex-col items-center gap-2 p-6 text-center">
              <span className="grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                <Activity size={20} aria-hidden="true" />
              </span>
              <p className="text-[12px] text-[var(--color-muted)]">
                No recent activity yet.
              </p>
            </div>
          )}
        </Panel>
      </div>

      {statuses.isError && (
        <p className="mt-3 flex items-center gap-1.5 text-[12px] leading-relaxed text-[var(--color-muted)]">
          <TriangleAlert size={13} aria-hidden="true" />
          Some device statuses couldn’t be loaded, so the counts above include
          only the devices we could check.
        </p>
      )}
    </>
  );
}
