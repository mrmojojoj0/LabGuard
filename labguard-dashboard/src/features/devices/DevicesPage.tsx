import { useMemo, useState } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import {
  MapPin,
  MapPinOff,
  Monitor,
  Search,
  Signal,
  SignalLow,
  SignalZero,
  SlidersHorizontal,
} from "lucide-react";
import { devicesApi } from "./api";
import { roomsApi } from "../rooms/api";
import {
  PageHeader,
  Panel,
  QueryError,
  Skeleton,
  StatusBadge,
  Empty,
} from "../../components/ui";
import { Link } from "react-router-dom";
import type { DeviceStatus } from "../../lib/types";

export function DevicesPage() {
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list });
  const rooms = useQuery({ queryKey: ["rooms"], queryFn: roomsApi.list });
  const roomLayouts = useQueries({
    queries: (rooms.data ?? []).map((room) => ({
      queryKey: ["room-layout", room.id],
      queryFn: () => roomsApi.layout(room.id),
    })),
  });
  const statuses = useQuery({
    queryKey: ["statuses", devices.data?.map((d) => d.id)],
    queryFn: () => devicesApi.statuses(devices.data ?? []),
    enabled: !!devices.data,
    refetchInterval: false,
  });
  const statusById = useMemo(
    () => new Map(
      (statuses.data ?? [])
        .filter((status): status is DeviceStatus => status !== null)
        .map((status) => [status.device_id, status]),
    ),
    [statuses.data],
  );
  const approvedDevices = (devices.data ?? []).filter(
    (device) => device.enrollment_state === "APPROVED",
  );
  const eligibleDevices = approvedDevices.filter((device) => device.enabled);
  const counts = {
    online: approvedDevices.filter(
      (device) => statusById.get(device.id)?.agent_state === "ONLINE",
    ).length,
    delayed: approvedDevices.filter(
      (device) => statusById.get(device.id)?.agent_state === "DELAYED",
    ).length,
    offline: approvedDevices.filter((device) =>
      ["OFFLINE", "NEVER_CONNECTED"].includes(
        statusById.get(device.id)?.agent_state ?? "",
      ),
    ).length,
  };
  const roomAssignmentsLoading =
    rooms.isLoading || roomLayouts.some((query) => query.isLoading);
  const roomAssignmentsAvailable =
    rooms.isSuccess && roomLayouts.every((query) => query.data !== undefined && !query.isError);
  const assignedRoomDeviceIds = new Set(
    roomLayouts.flatMap((query) => query.data?.assignments.map((item) => item.device_id) ?? []),
  );
  const assignedCount = roomAssignmentsAvailable
    ? eligibleDevices.filter((device) => assignedRoomDeviceIds.has(device.id)).length
    : null;
  const orphanCount = roomAssignmentsAvailable
    ? eligibleDevices.length - (assignedCount ?? 0)
    : null;
  const missingStatusCount = approvedDevices.filter(
    (device) => !statusById.has(device.id),
  ).length;
  const overviewToneClasses: Record<string, string> = {
    green: "bg-[var(--color-success-soft)] text-[var(--color-success)]",
    slate: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
    amber: "bg-[var(--color-warning-soft)] text-[var(--color-warning)]",
    blue: "bg-[var(--color-primary-soft)] text-[var(--color-primary)]",
    violet: "bg-purple-50 text-purple-600 dark:bg-purple-950/30 dark:text-purple-300",
  };
  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(params.get("search") ?? "");
  const [filter, setFilter] = useState("ALL");
  const [page, setPage] = useState(1);
  const pageSize = 10;
  const filtered = useMemo(
    () =>
      (devices.data ?? []).filter((d) => {
        const status =
          statuses.data?.find((s) => s?.device_id === d.id)?.agent_state ??
          "UNKNOWN";
        const text =
          `${d.assigned_name ?? ""} ${d.hostname} ${d.id}`.toLowerCase();
        return (
          text.includes(search.toLowerCase()) &&
          (filter === "ALL" || status === filter)
        );
      }),
    [devices.data, statuses.data, search, filter],
  );
  const rows = filtered.slice((page - 1) * pageSize, page * pageSize);
  return (
    <>
      <PageHeader
        eyebrow="FLEET MANAGEMENT"
        title="Devices"
        description="Browse registered endpoints and their latest server-reported status."
        action={
          <span className="inline-flex items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-[12px] text-[var(--color-muted)]">
            <Monitor size={15} />
            {devices.data?.length ?? 0} devices
          </span>
        }
      />
      {devices.isError && <QueryError error={devices.error} />}
      {statuses.isError && (
        <div className="mb-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-[11px] text-amber-700 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300">
          Some status requests failed. Affected devices show UNKNOWN.
        </div>
      )}
      {missingStatusCount > 0 && !statuses.isLoading && (
        <div className="mb-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-[11px] text-amber-700 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300">
          Status is unavailable for {missingStatusCount} approved device{missingStatusCount === 1 ? "" : "s"}; status totals include only server-reported states.
        </div>
      )}
      {(rooms.isError || roomLayouts.some((query) => query.isError)) && (
        <div className="mb-4 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-[11px] text-amber-700 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300">
          Room assignments could not be loaded. Assigned and orphan totals are unavailable.
        </div>
      )}
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
        {[
          {
            label: "Online",
            value: counts.online,
            icon: Signal,
            tone: "green",
            detail: "Approved devices reporting normally",
            loading: devices.isLoading || statuses.isLoading,
          },
          {
            label: "Offline",
            value: counts.offline,
            icon: SignalZero,
            tone: "slate",
            detail: "Offline or never connected",
            loading: devices.isLoading || statuses.isLoading,
          },
          {
            label: "Delayed",
            value: counts.delayed,
            icon: SignalLow,
            tone: "amber",
            detail: "Heartbeat is overdue",
            loading: devices.isLoading || statuses.isLoading,
          },
          {
            label: "Assigned",
            value: assignedCount,
            icon: MapPin,
            tone: "blue",
            detail: "Enabled approved devices in a room",
            loading: roomAssignmentsLoading || devices.isLoading,
          },
          {
            label: "Orphaned",
            value: orphanCount,
            icon: MapPinOff,
            tone: "violet",
            detail: "Enabled approved devices without a room",
            loading: roomAssignmentsLoading || devices.isLoading,
          },
        ].map((card) => {
          const Icon = card.icon;
          return (
            <Panel className="flex min-h-[126px] flex-col justify-between" key={card.label}>
              <div className="flex items-center gap-2">
                <span className={`grid h-8 w-8 place-items-center rounded-lg ${overviewToneClasses[card.tone]}`}>
                  <Icon size={17} />
                </span>
                <span className="text-[12px] font-semibold text-[var(--color-muted)]">
                  {card.label}
                </span>
              </div>
              <strong className="mt-3 text-2xl font-bold tracking-tight text-[var(--color-foreground)]">
                {card.loading ? "—" : (card.value ?? "—")}
              </strong>
              <span className="mt-1 text-[12px] text-[var(--color-muted)]">
                {card.detail}
              </span>
            </Panel>
          );
        })}
      </div>
      <Panel>
        <div className="flex items-center justify-between gap-3 border-b border-[var(--color-border)] p-4 max-[680px]:flex-col max-[680px]:items-stretch">
          <label className="flex h-9 w-[min(365px,65%)] items-center gap-2 rounded-lg border border-[var(--color-border-strong)] bg-[var(--color-surface-subtle)] px-2.5 text-[var(--color-muted)] max-[680px]:w-full">
            <Search size={17} />
            <input
              className="w-full border-0 bg-transparent text-[12px] text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)]"
              placeholder="Search name, hostname, or UUID…"
              value={search}
              onChange={(e) => {
                setSearch(e.target.value);
                setParams(e.target.value ? { search: e.target.value } : {});
                setPage(1);
              }}
            />
          </label>
          <label className="flex h-9 w-fit items-center gap-2 rounded-lg border border-[var(--color-border-strong)] bg-[var(--color-surface-subtle)] px-2.5 text-[var(--color-muted)]">
            <SlidersHorizontal size={16} />
            <select
              className="border-0 bg-transparent text-[12px] text-[var(--color-foreground)] outline-none"
              value={filter}
              onChange={(e) => {
                setFilter(e.target.value);
                setPage(1);
              }}
            >
              <option value="ALL">All statuses</option>
              <option>ONLINE</option>
              <option>DELAYED</option>
              <option>OFFLINE</option>
              <option>NEVER_CONNECTED</option>
              <option>UNKNOWN</option>
            </select>
          </label>
        </div>
        {devices.isLoading ? (
          <Skeleton rows={7} />
        ) : rows.length ? (
          <div className="overflow-auto">
            <table className="w-full min-w-[880px] border-collapse whitespace-nowrap">
              <thead>
                <tr>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]">
                    Device
                  </th>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]">
                    Hostname
                  </th>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]">
                    Device UUID
                  </th>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]">
                    Status
                  </th>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]">
                    Connection
                  </th>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]">
                    Last seen
                  </th>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]">
                    Agent
                  </th>
                  <th className="border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3" />
                </tr>
              </thead>
              <tbody>
                {rows.map((device) => {
                  const status = statuses.data?.find(
                    (s) => s?.device_id === device.id,
                  );
                  return (
                    <tr
                      className="group hover:bg-[var(--color-surface-subtle)]"
                      key={device.id}
                    >
                      <td className="border-b border-[var(--color-border)] px-3 py-3 text-[12px] text-[var(--color-muted)]">
                        <Link
                          className="flex items-center gap-2"
                          to={`/devices/${device.id}`}
                        >
                          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-[var(--color-border)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                            <Monitor size={16} />
                          </span>
                          <span>
                            <strong className="block text-[12px] text-[var(--color-foreground)]">
                              {device.assigned_name || device.hostname}
                            </strong>
                            <small className="mt-0.5 block text-[12px] text-[var(--color-muted)]">
                              {device.enrollment_state}
                            </small>
                          </span>
                        </Link>
                      </td>
                      <td className="border-b border-[var(--color-border)] px-3 py-3 text-[12px] text-[var(--color-muted)]">
                        {device.hostname}
                      </td>
                      <td className="border-b border-[var(--color-border)] px-3 py-3 font-mono text-[12px] text-[var(--color-muted)]">
                        {device.id}
                      </td>
                      <td className="border-b border-[var(--color-border)] px-3 py-3 text-[12px] text-[var(--color-muted)]">
                        <StatusBadge value={status?.agent_state ?? "UNKNOWN"} />
                      </td>
                      <td className="border-b border-[var(--color-border)] px-3 py-3 text-[12px] text-[var(--color-muted)]">
                        {status
                          ? status.connected
                            ? "Connected"
                            : "Disconnected"
                          : "—"}
                      </td>
                      <td className="border-b border-[var(--color-border)] px-3 py-3 text-[12px] text-[var(--color-muted)]">
                        {status?.last_seen_at
                          ? new Date(status.last_seen_at).toLocaleString()
                          : "—"}
                      </td>
                      <td className="border-b border-[var(--color-border)] px-3 py-3 text-[12px] text-[var(--color-muted)]">
                        {device.agent_version ?? "—"}
                      </td>
                      <td className="border-b border-[var(--color-border)] px-3 py-3 text-right">
                        <Link
                          className="text-lg text-[var(--color-primary)] opacity-70 hover:opacity-100"
                          to={`/devices/${device.id}`}
                          aria-label="View details"
                        >
                          →
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title={
              search || filter !== "ALL"
                ? "No matching devices"
                : "No devices registered"
            }
            detail={
              search || filter !== "ALL"
                ? "Try changing your search or status filter."
                : "Approved devices will appear here when the server has registered them."
            }
          />
        )}
        {!!filtered.length && (
          <div className="flex items-center justify-between gap-3 border-t border-[var(--color-border)] px-4 py-3 text-[12px] text-[var(--color-muted)] max-[680px]:flex-col max-[680px]:items-start">
            <span>
              Showing {Math.min((page - 1) * pageSize + 1, filtered.length)}–
              {Math.min(page * pageSize, filtered.length)} of {filtered.length}
            </span>
            <div className="flex gap-1.5">
              <button
                className="rounded-md border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-2 py-1 text-[12px] text-[var(--color-muted)] disabled:cursor-not-allowed disabled:opacity-45"
                disabled={page <= 1}
                onClick={() => setPage(page - 1)}
              >
                Previous
              </button>
              <button
                className="rounded-md border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-2 py-1 text-[12px] text-[var(--color-muted)] disabled:cursor-not-allowed disabled:opacity-45"
                disabled={page * pageSize >= filtered.length}
                onClick={() => setPage(page + 1)}
              >
                Next
              </button>
            </div>
          </div>
        )}
      </Panel>
    </>
  );
}
