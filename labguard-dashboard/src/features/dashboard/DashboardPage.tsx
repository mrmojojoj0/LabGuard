import { useQuery } from "@tanstack/react-query";
import {
  ArrowUpRight,
  Monitor,
  Signal,
  SignalLow,
  SignalZero,
  UserRoundCheck,
  Activity,
  Clock3,
  Check,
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
  StatusBadge,
} from "../../components/ui";
import type { AuditEvent } from "../../lib/types";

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
  };
  const cards = [
    {
      label: "Registered devices",
      value: registered.length,
      icon: Monitor,
      tone: "blue",
      description: "Devices enrolled in the system",
      note: "Approved devices",
    },
    {
      label: "Online",
      value: counts.ONLINE,
      icon: Signal,
      tone: "green",
      description: "Responding normally to the server",
      note: "Active heartbeat",
    },
    {
      label: "Delayed",
      value: counts.DELAYED,
      icon: SignalLow,
      tone: "amber",
      description: "Heartbeat received later than expected",
      note: "Heartbeat overdue",
    },
    {
      label: "Offline",
      value: counts.OFFLINE,
      icon: SignalZero,
      tone: "slate",
      description: "No recent contact from device",
      note: "No recent heartbeat",
    },
    {
      label: "Pending enrollment",
      value: pending.data?.length,
      icon: UserRoundCheck,
      tone: "violet",
      description: "Enrollment requests awaiting review",
      note: "Awaiting review",
    },
  ];
  return (
    <>
      <PageHeader
        eyebrow="FLEET OVERVIEW"
        title="Hello"
        description="Here’s what’s happening across your managed labs. "
        action={
          <span className="inline-flex items-center gap-2 text-[12px] text-[var(--color-muted)]">
            <span className="h-2 w-2 rounded-full bg-emerald-500 shadow-[0_0_0_3px_rgb(16_185_129/.12)]" />{" "}
            Live status events Get-CimInstance Win32_Process -Filter "ProcessId=3688 OR ProcessId=5472" | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath | Format-Table -AutoSize.
          </span>
        }
      />
      {(devices.isError || pending.isError || audit.isError) && (
        <QueryError error={devices.error ?? pending.error ?? audit.error} />
      )}
      <div className="mb-4 grid grid-cols-5 gap-3 max-[1300px]:grid-cols-3 max-[570px]:grid-cols-2">
        {cards.map((card) => {
          const Icon = card.icon;
          const loading =
            card.label === "Registered devices"
              ? devices.isLoading
              : card.label === "Pending enrollment"
                ? pending.isLoading
                : statuses.isLoading;
          const tone =
            card.tone === "green"
              ? "bg-[var(--color-success-soft)] text-[var(--color-success)]"
              : card.tone === "amber"
                ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"
                : card.tone === "violet"
                  ? "bg-purple-50 text-purple-600 dark:bg-purple-950/30 dark:text-purple-300"
                  : card.tone === "slate"
                    ? "bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-300"
                    : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]";
          const badgeTone =
            card.tone === "blue"
              ? "bg-[var(--color-success-soft)] text-[var(--color-success)]"
              : tone;
          return (
            <Panel
              className="flex flex-col justify-between rounded-2xl border border-[var(--color-border)] shadow-sm"
              key={card.label}
            >
              <div className="flex flex-col gap-1.5">
                <div className="flex items-center gap-3">
                  <div
                    className={`grid p-1 shrink-0 place-items-center rounded-lg ${tone}`}
                  >
                    <Icon size={20} />
                  </div>
                  <div>
                    <p className="text-base font-semibold text-[var(--color-foreground)]">
                      {card.label}
                    </p>
                  </div>
                </div>
                <div>
                  <p className="text-[12px] leading-relaxed text-[var(--color-muted)]">
                    {card.description}
                  </p>
                </div>
              </div>
              <div className="mt-2 flex items-center justify-between">
                <strong className="text-xl font-bold tracking-tight text-[var(--color-foreground)]">
                  {loading ? "—" : (card.value ?? 0)}
                </strong>
                <span className="h-10 w-px shrink-0 bg-[var(--color-border)]" />
                <span
                  className={`inline-flex  min-w-0 items-center gap-1 border rounded-[8px] px-1.5 py-1.5 text-xs font-semibold ${badgeTone}`}
                >
                  {card.tone === "blue" ? (
                    <Check size={16} />
                  ) : (
                    <span className="h-2 w-2 shrink-0 rounded-full bg-current" />
                  )}
                  <span>{card.note}</span>
                </span>
              </div>
            </Panel>
          );
        })}
      </div>
      <Panel className="mb-3.5">
        <PanelTitle>Live system telemetry</PanelTitle>
        {telemetry.isError ? (
          <p className="text-[12px] text-[var(--color-muted)]">
            Aggregate telemetry is unavailable.
          </p>
        ) : (
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
            {[
              ["Reporting devices", telemetry.data?.reporting_devices ?? "—"],
              ["Stale reports", telemetry.data?.stale_devices ?? "—"],
              [
                "Average CPU",
                telemetry.data?.average_cpu_percent == null
                  ? "—"
                  : `${telemetry.data.average_cpu_percent.toFixed(1)}%`,
              ],
              [
                "Average memory",
                telemetry.data?.average_memory_percent == null
                  ? "—"
                  : `${telemetry.data.average_memory_percent.toFixed(1)}%`,
              ],
              [
                "Average disk",
                telemetry.data?.average_disk_percent == null
                  ? "—"
                  : `${telemetry.data.average_disk_percent.toFixed(1)}%`,
              ],
            ].map(([label, value]) => (
              <div
                className="flex flex-col gap-1.5 border-b border-[var(--color-border)] p-2 last:border-0 sm:border-b-0 sm:border-r sm:last:border-0"
                key={label}
              >
                <span className="text-sm text-[var(--color-muted)]">
                  {label}
                </span>
                <strong className="text-base font-bold text-[var(--color-foreground)]">
                  {value}
                </strong>
              </div>
            ))}
          </div>
        )}
      </Panel>
      <div className="grid gap-4 min-[981px]:grid-cols-[1.05fr_.95fr]">
        <Panel>
          <PanelTitle
            aside={
              <Link
                className="inline-flex items-center gap-1 text-[12px] font-semibold text-[var(--color-primary)]"
                to="/devices"
              >
                View all <ArrowUpRight size={14} />
              </Link>
            }
          >
            Device activity
          </PanelTitle>
          {devices.isLoading ? (
            <Skeleton />
          ) : registered.length ? (
            <div className="pt-1">
              {[...registered]
                .sort(
                  (a, b) =>
                    (new Date(
                      statuses.data?.find((s) => s?.device_id === b.id)
                        ?.last_seen_at ?? 0,
                    ).getTime() || 0) -
                    (new Date(
                      statuses.data?.find((s) => s?.device_id === a.id)
                        ?.last_seen_at ?? 0,
                    ).getTime() || 0),
                )
                .slice(0, 6)
                .map((device) => {
                  const status = statuses.data?.find(
                    (s) => s?.device_id === device.id,
                  );
                  return (
                    <Link
                      to={`/devices/${device.id}`}
                      className="flex items-center gap-2.5 border-b border-[var(--color-border)] py-2.5 last:border-0"
                      key={device.id}
                    >
                      <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-[var(--color-border)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                        <Monitor size={17} />
                      </span>
                      <div className="min-w-0 flex-1">
                        <strong className="block truncate text-[12px] font-semibold text-[var(--color-foreground)]">
                          {device.assigned_name || device.hostname}
                        </strong>
                        <span className="mt-0.5 block truncate text-[12px] text-[var(--color-muted)]">
                          {status?.last_seen_at
                            ? `Last seen ${new Date(status.last_seen_at).toLocaleString()}`
                            : "Never connected"}{" "}
                          ·{" "}
                          {device.agent_version
                            ? `Agent ${device.agent_version}`
                            : "Version unavailable"}
                        </span>
                      </div>
                      <StatusBadge value={status?.agent_state ?? "UNKNOWN"} />
                    </Link>
                  );
                })}
            </div>
          ) : (
            <div className="p-6 text-center text-[11px] text-[var(--color-muted)]">
              No approved devices yet.
            </div>
          )}
        </Panel>
        <Panel>
          <PanelTitle
            aside={
              <Link
                className="inline-flex items-center gap-1 text-[12px] font-semibold text-[var(--color-primary)]"
                to="/audit"
              >
                View all <ArrowUpRight size={14} />
              </Link>
            }
          >
            Recent audit activity
          </PanelTitle>
          {audit.isLoading ? (
            <Skeleton rows={4} />
          ) : audit.data?.length ? (
            <div className="pt-1">
              {audit.data.slice(0, 6).map((item: AuditEvent) => (
                <div
                  className="flex items-center gap-2 border-b border-[var(--color-border)] py-2.5 last:border-0"
                  key={item.id}
                >
                  <span className="grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                    <Activity size={15} />
                  </span>
                  <div className="min-w-0 flex-1">
                    <strong className="block truncate text-[12px] capitalize text-[var(--color-foreground)]">
                      {item.action.replaceAll(".", " ")}
                    </strong>
                    <span className="mt-0.5 block truncate text-[12px] text-[var(--color-muted)]">
                      {item.target_type}
                      {item.target_id ? ` · ${item.target_id.slice(0, 8)}` : ""}
                    </span>
                  </div>
                  <time className="flex shrink-0 items-center gap-1 text-[12px] text-[var(--color-muted)]">
                    <Clock3 size={12} />
                    {new Date(item.occurred_at).toLocaleString()}
                  </time>
                </div>
              ))}
            </div>
          ) : (
            <div className="p-6 text-center text-[11px] text-[var(--color-muted)]">
              No audit activity available.
            </div>
          )}
        </Panel>
      </div>
      {statuses.isError && (
        <p className="mt-2 block text-[12px] leading-relaxed text-[var(--color-muted)]">
          Some device status records could not be loaded. Counts include only
          available server status responses.
        </p>
      )}
    </>
  );
}
