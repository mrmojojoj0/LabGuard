import { useEffect, useMemo, useRef, useState } from "react";
import { useQueries, useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Check,
  ChevronLeft,
  ChevronRight,
  Copy,
  MapPin,
  MapPinOff,
  Monitor,
  Search,
  Signal,
  SignalLow,
  SignalZero,
  X,
} from "lucide-react";
import { devicesApi } from "./api";
import { roomsApi } from "../rooms/api";
import {
  PageHeader,
  Panel,
  QueryError,
  Skeleton,
  Empty,
} from "../../components/ui";
import type { DeviceStatus } from "../../lib/types";

type RoomFilter = "ALL" | "ASSIGNED" | "ORPHANED";
type SortKey = "device" | "lastSeen" | "agent";

type PresenceKey = "ONLINE" | "DELAYED" | "OFFLINE" | "NEVER_CONNECTED" | "UNKNOWN";
type PresenceFilter = "ALL" | "ONLINE" | "DELAYED" | "OFFLINE" | "UNKNOWN";

interface Presence {
  key: PresenceKey;
  label: string;
  description: string;
  dotClass: string;
}

// The dot is the whole status display: green online, amber delayed,
// gray offline, hollow never connected / unknown.
function devicePresence(status: DeviceStatus | undefined): Presence {
  switch (status?.agent_state) {
    case "ONLINE":
      return { key: "ONLINE", label: "Online", description: "Online — checking in normally.", dotClass: "bg-emerald-500" };
    case "DELAYED":
      return { key: "DELAYED", label: "Delayed", description: "Delayed — last check-in is overdue.", dotClass: "bg-amber-400" };
    case "OFFLINE":
      return { key: "OFFLINE", label: "Offline", description: "Offline — not checking in.", dotClass: "bg-slate-400" };
    case "NEVER_CONNECTED":
      return { key: "NEVER_CONNECTED", label: "Never connected", description: "Never connected — hasn't checked in yet.", dotClass: "border-2 border-slate-400 bg-[var(--color-surface)]" };
    default:
      return { key: "UNKNOWN", label: "Unknown", description: "Status unknown.", dotClass: "border-2 border-slate-300 bg-[var(--color-surface)] dark:border-slate-600" };
  }
}

const presenceFilters: Array<{ value: PresenceFilter; label: string }> = [
  { value: "ALL", label: "All" },
  { value: "ONLINE", label: "Online" },
  { value: "DELAYED", label: "Delayed" },
  { value: "OFFLINE", label: "Offline" },
];

function enrollmentLabel(state: string): string {
  if (state === "PENDING") return "Pending approval";
  if (state === "REJECTED") return "Rejected";
  return state
    .toLowerCase()
    .split("_")
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

function relativeTime(value: string | null | undefined): string {
  if (!value) return "—";
  const then = new Date(value).getTime();
  if (!Number.isFinite(then)) return "—";
  const seconds = Math.max(0, Math.floor((Date.now() - then) / 1000));
  if (seconds < 45) return "Just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(value).toLocaleDateString();
}

function pageNumbers(page: number, totalPages: number): Array<number | "…"> {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, index) => index + 1);
  }
  const pages = new Set<number>([1, 2, page - 1, page, page + 1, totalPages - 1, totalPages]);
  const sorted = [...pages]
    .filter((item) => item >= 1 && item <= totalPages)
    .sort((a, b) => a - b);
  const result: Array<number | "…"> = [];
  for (const item of sorted) {
    const previous = result[result.length - 1];
    if (typeof previous === "number" && item - previous > 1) result.push("…");
    result.push(item);
  }
  return result;
}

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
    () =>
      new Map(
        (statuses.data ?? [])
          .filter((status): status is DeviceStatus => status !== null)
          .map((status) => [status.device_id, status]),
      ),
    [statuses.data],
  );
  const approvedDevices = (devices.data ?? []).filter(
    (device) => device.enrollment_state === "APPROVED",
  );
  const presenceCount = (key: PresenceKey) =>
    approvedDevices.filter(
      (device) => devicePresence(statusById.get(device.id)).key === key,
    ).length;
  const counts = {
    online: presenceCount("ONLINE"),
    delayed: presenceCount("DELAYED"),
    // Offline includes never-connected devices, matching the Offline filter.
    offline: presenceCount("OFFLINE") + presenceCount("NEVER_CONNECTED"),
  };
  const anyUnknown = (devices.data ?? []).some(
    (device) => devicePresence(statusById.get(device.id)).key === "UNKNOWN",
  );
  const roomAssignmentsAvailable =
    rooms.isSuccess &&
    roomLayouts.every((query) => query.data !== undefined && !query.isError);
  const assignedRoomDeviceIds = new Set(
    roomLayouts.flatMap(
      (query) => query.data?.assignments.map((item) => item.device_id) ?? [],
    ),
  );
  const missingStatusCount = approvedDevices.filter(
    (device) => !statusById.has(device.id),
  ).length;

  const overviewToneClasses: Record<string, string> = {
    green: "bg-[var(--color-success-soft)] text-[var(--color-success)]",
    slate: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
    amber: "bg-[var(--color-warning-soft)] text-[var(--color-warning)]",
  };

  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(params.get("search") ?? "");
  const [filter, setFilter] = useState<PresenceFilter>("ALL");
  const [roomFilter, setRoomFilter] = useState<RoomFilter>("ALL");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const [sortKey, setSortKey] = useState<SortKey | null>(null);
  const [sortDescending, setSortDescending] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || target?.isContentEditable) {
        return;
      }
      event.preventDefault();
      searchInputRef.current?.focus();
      searchInputRef.current?.select();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const updateSearch = (value: string) => {
    setSearch(value);
    setParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        if (value) next.set("search", value);
        else next.delete("search");
        return next;
      },
      { replace: true },
    );
    setPage(1);
  };

  const clearFilters = () => {
    updateSearch("");
    setFilter("ALL");
    setRoomFilter("ALL");
    setPage(1);
  };
  const filtersActive = Boolean(search) || filter !== "ALL" || roomFilter !== "ALL";

  const filtered = useMemo(
    () =>
      (devices.data ?? []).filter((d) => {
        const presence = devicePresence(statusById.get(d.id)).key;
        const text = `${d.assigned_name ?? ""} ${d.hostname} ${d.id}`.toLowerCase();
        if (!text.includes(search.toLowerCase())) return false;
        if (filter === "OFFLINE") {
          if (presence !== "OFFLINE" && presence !== "NEVER_CONNECTED") return false;
        } else if (filter !== "ALL" && presence !== filter) return false;
        if (roomFilter !== "ALL" && roomAssignmentsAvailable) {
          // Room filter uses the enabled-approved eligible set.
          const eligible = d.enrollment_state === "APPROVED" && d.enabled;
          if (!eligible) return false;
          const assigned = assignedRoomDeviceIds.has(d.id);
          if (roomFilter === "ASSIGNED" && !assigned) return false;
          if (roomFilter === "ORPHANED" && assigned) return false;
        }
        return true;
      }),
    [
      devices.data,
      statusById,
      search,
      filter,
      roomFilter,
      roomAssignmentsAvailable,
      assignedRoomDeviceIds,
    ],
  );

  const sorted = useMemo(() => {
    if (!sortKey) return filtered;
    const valueFor = (device: (typeof filtered)[number]): string | number => {
      const status = statusById.get(device.id);
      switch (sortKey) {
        case "device":
          return (device.assigned_name || device.hostname).toLowerCase();
        case "lastSeen":
          return status?.last_seen_at ? new Date(status.last_seen_at).getTime() : 0;
        case "agent":
          return device.agent_version ?? "";
      }
    };
    return [...filtered].sort((a, b) => {
      const left = valueFor(a);
      const right = valueFor(b);
      const result =
        typeof left === "number" && typeof right === "number"
          ? left - right
          : String(left).localeCompare(String(right));
      return sortDescending ? -result : result;
    });
  }, [filtered, sortKey, sortDescending, statusById]);

  const totalPages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const safePage = Math.min(page, totalPages);
  useEffect(() => {
    if (page > totalPages) setPage(totalPages);
  }, [page, totalPages]);
  const rows = sorted.slice((safePage - 1) * pageSize, safePage * pageSize);

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDescending((value) => !value);
    } else {
      setSortKey(key);
      setSortDescending(false);
    }
  };

  const sortHeading = (key: SortKey, label: string) => {
    const active = sortKey === key;
    return (
      <button
        type="button"
        onClick={() => toggleSort(key)}
        aria-label={`Sort by ${label}`}
        className={`inline-flex items-center gap-1 font-semibold outline-none transition-colors hover:text-[var(--color-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
          active ? "text-[var(--color-primary)]" : ""
        }`}
      >
        {label}
        {active ? (
          sortDescending ? (
            <ArrowDown size={12} aria-hidden="true" />
          ) : (
            <ArrowUp size={12} aria-hidden="true" />
          )
        ) : (
          <ArrowUpDown size={12} className="opacity-50" aria-hidden="true" />
        )}
      </button>
    );
  };
  const ariaSort = (key: SortKey): "ascending" | "descending" | undefined =>
    sortKey === key ? (sortDescending ? "descending" : "ascending") : undefined;

  const copyId = async (id: string) => {
    try {
      await navigator.clipboard.writeText(id);
      setCopiedId(id);
      window.setTimeout(() => setCopiedId((current) => (current === id ? null : current)), 1500);
    } catch {
      // Clipboard can be unavailable in insecure contexts; UUID stays visible.
    }
  };

  const percentOf = (value: number | null, total: number): string | null =>
    value === null || total === 0 ? null : `${Math.round((value / total) * 100)}%`;

  const statCards = [
    {
      label: "Online",
      value: counts.online,
      icon: Signal,
      tone: "green",
      loading: devices.isLoading || statuses.isLoading,
      percent: percentOf(counts.online, approvedDevices.length),
      detail: undefined as string | undefined,
    },
    {
      label: "Delayed",
      value: counts.delayed,
      icon: SignalLow,
      tone: "amber",
      loading: devices.isLoading || statuses.isLoading,
      percent: percentOf(counts.delayed, approvedDevices.length),
      detail: undefined as string | undefined,
    },
    {
      label: "Offline",
      value: counts.offline,
      icon: SignalZero,
      tone: "slate",
      loading: devices.isLoading || statuses.isLoading,
      percent: percentOf(counts.offline, approvedDevices.length),
      detail: "Includes never connected",
    },
  ];

  const alertCard = (message: string) => (
    <div
      role="alert"
      className="mb-4 flex items-start gap-2.5 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-3 text-[12px] leading-relaxed text-amber-800 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200"
    >
      <AlertTriangle size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
      <span>{message}</span>
    </div>
  );

  const chipClass = (active: boolean, disabled = false) =>
    `shrink-0 snap-start whitespace-nowrap rounded-full px-3 py-1.5 text-[12px] font-medium outline-none transition motion-safe:transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
      active
        ? "bg-[var(--color-primary-soft)] text-[var(--color-primary)] ring-1 ring-[var(--color-primary)]"
        : "text-[var(--color-muted)] ring-1 ring-[var(--color-border)] hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)]"
    } ${disabled ? "cursor-not-allowed opacity-45" : ""}`;

  const thClass =
    "sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-3 text-left text-[12px] font-semibold text-[var(--color-muted)]";
  const tdClass =
    "border-b border-[var(--color-border)] px-3 py-3 text-[12px] text-[var(--color-muted)]";

  return (
    <>
      <PageHeader
        eyebrow="FLEET MANAGEMENT"
        title="Devices"
        description="Browse registered computers and when they were last seen."
        action={
          <span className="inline-flex items-center gap-2 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-[12px] text-[var(--color-muted)] shadow-sm">
            <span className="relative flex h-2 w-2">
              <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-60 motion-safe:animate-ping" />
              <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
            </span>
            <Monitor size={15} aria-hidden="true" />
            <strong className="text-[var(--color-foreground)]">{counts.online}</strong>
            online · {devices.data?.length ?? 0} devices
          </span>
        }
      />
      {devices.isError && <QueryError error={devices.error} />}
      {statuses.isError &&
        alertCard("Some device statuses couldn't be loaded, so their dots show as unknown.")}
      {missingStatusCount > 0 &&
        !statuses.isLoading &&
        alertCard(
          `Status is unknown for ${missingStatusCount} device${
            missingStatusCount === 1 ? "" : "s"
          }.`,
        )}
      {(rooms.isError || roomLayouts.some((query) => query.isError)) &&
        alertCard(
          "Room information couldn't be loaded, so the room filter is unavailable.",
        )}

      <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
        {statCards.map((card) => {
          const Icon = card.icon;
          return (
            <div
              key={card.label}
              title={card.detail}
              className="flex min-h-[72px] items-center gap-3 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] px-4 py-3 shadow-sm"
            >
              <span
                className={`grid h-9 w-9 shrink-0 place-items-center rounded-xl ${overviewToneClasses[card.tone]}`}
              >
                <Icon size={17} aria-hidden="true" />
              </span>
              <span className="min-w-0">
                <span className="block text-[12px] font-semibold text-[var(--color-muted)]">
                  {card.label}
                </span>
                {card.loading ? (
                  <span
                    className="mt-1 block h-6 w-12 rounded-md bg-[var(--color-surface-subtle)] motion-safe:animate-pulse"
                    aria-label={`Loading ${card.label.toLowerCase()} count`}
                  />
                ) : (
                  <strong className="block text-xl font-bold leading-tight tracking-tight text-[var(--color-foreground)]">
                    {card.value}
                  </strong>
                )}
                {card.detail && (
                  <span className="block text-[10px] text-[var(--color-muted)]">{card.detail}</span>
                )}
              </span>
              {card.percent && !card.loading && (
                <span className="ml-auto rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-muted)]">
                  {card.percent}
                </span>
              )}
            </div>
          );
        })}
      </div>

    <Panel>
      <div className="flex flex-wrap items-center gap-3 border-b border-[var(--color-border)] p-4">
          <label className="flex h-10 w-[min(420px,100%)] items-center gap-2 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 text-[var(--color-muted)] transition focus-within:border-[var(--color-primary)] focus-within:ring-2 focus-within:ring-[var(--color-primary-soft)]">
            <Search size={16} aria-hidden="true" />
            <input
              ref={searchInputRef}
              className="w-full border-0 bg-transparent text-[12px] text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)]"
              placeholder="Search devices…"
              aria-label="Search devices"
              value={search}
              onChange={(e) => updateSearch(e.target.value)}
            />
            {search ? (
              <button
                type="button"
                aria-label="Clear search"
                onClick={() => updateSearch("")}
                className="grid h-6 w-6 shrink-0 place-items-center rounded-md outline-none hover:bg-[var(--color-surface)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
              >
                <X size={13} aria-hidden="true" />
              </button>
            ) : (
              <kbd className="shrink-0 rounded border border-[var(--color-border)] bg-[var(--color-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--color-muted)]">
                /
              </kbd>
            )}
          </label>
        <div className="min-w-[min(100%,320px)] flex-1 rounded-xl bg-[var(--color-surface-subtle)]/70 p-1">
            <div className="flex snap-x gap-1.5 overflow-x-auto p-1 scroll-px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
              {[...presenceFilters, ...(anyUnknown ? [{ value: "UNKNOWN" as PresenceFilter, label: "Unknown" }] : [])].map((item) => (
                <button
                  type="button"
                  key={item.value}
                  aria-pressed={filter === item.value}
                  onClick={() => {
                    setFilter(item.value);
                    setPage(1);
                  }}
                  className={chipClass(filter === item.value)}
                >
                  {item.label}
                </button>
              ))}
              <span className="mx-1 w-px shrink-0 self-stretch bg-[var(--color-border)]" aria-hidden="true" />
              {(
                [
                  { value: "ALL", label: "All rooms" },
                  { value: "ASSIGNED", label: "In a room" },
                  { value: "ORPHANED", label: "No room" },
                ] as Array<{ value: RoomFilter; label: string }>
              ).map((item) => (
                <button
                  type="button"
                  key={item.value}
                  aria-pressed={roomFilter === item.value}
                  disabled={!roomAssignmentsAvailable && item.value !== "ALL"}
                  title={
                    !roomAssignmentsAvailable && item.value !== "ALL"
                      ? "Room information unavailable"
                      : undefined
                  }
                  onClick={() => {
                    setRoomFilter(item.value);
                    setPage(1);
                  }}
                  className={chipClass(
                    roomFilter === item.value,
                    !roomAssignmentsAvailable && item.value !== "ALL",
                  )}
                >
                  {item.label}
                </button>
              ))}
          </div>
        </div>
          <span className="text-[12px] text-[var(--color-muted)]" role="status">
            {filtered.length} of {devices.data?.length ?? 0} devices
          </span>
          {filtersActive && (
            <button
              type="button"
              onClick={clearFilters}
              className="ml-auto inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-[12px] font-medium text-[var(--color-primary)] outline-none hover:bg-[var(--color-primary-soft)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            >
              <X size={13} aria-hidden="true" /> Clear filters
            </button>
            )}
        </div>

        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 pt-3 text-[11px] text-[var(--color-muted)]" aria-label="Status dot legend">
          <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-emerald-500" aria-hidden="true" /> Online</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-amber-400" aria-hidden="true" /> Delayed</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full bg-slate-400" aria-hidden="true" /> Offline</span>
          <span className="inline-flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-full border-2 border-slate-400 bg-[var(--color-surface)]" aria-hidden="true" /> Never connected</span>
        </div>

        {devices.isLoading ? (
          <Skeleton rows={7} />
        ) : rows.length ? (
          <div className="p-1">
            <div className="max-h-[640px] overflow-auto p-1 scroll-px-1">
              <table className="w-full min-w-[680px] border-collapse whitespace-nowrap">
                <thead>
                  <tr>
                    <th className={thClass} aria-sort={ariaSort("device")}>
                      {sortHeading("device", "Device")}
                    </th>
                    <th className={thClass}>Room</th>
                    <th className={thClass} aria-sort={ariaSort("lastSeen")}>
                      {sortHeading("lastSeen", "Last seen")}
                    </th>
                    <th className={thClass} aria-sort={ariaSort("agent")}>
                      {sortHeading("agent", "Version")}
                    </th>
                    <th className={thClass} aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {rows.map((device) => {
                    const status = statusById.get(device.id);
                    const presence = devicePresence(status);
                    const assigned = assignedRoomDeviceIds.has(device.id);
                    const eligible =
                      device.enrollment_state === "APPROVED" && device.enabled;
                    return (
                      <tr
                        className="group transition-colors hover:bg-[var(--color-surface-subtle)]"
                        key={device.id}
                      >
                        <td className={tdClass}>
                          <span className="flex items-center gap-1">
                          <Link
                            className="flex min-w-0 items-center gap-2.5 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                            to={`/devices/${device.id}`}
                          >
                            <span
                              className="relative grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-[var(--color-border)] bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
                              title={`${presence.description}${
                                status?.last_seen_at
                                  ? ` Last seen ${new Date(status.last_seen_at).toLocaleString()}.`
                                  : ""
                              }`}
                            >
                              <Monitor size={16} aria-hidden="true" />
                              <span
                                className={`absolute -right-1 -top-1 h-3 w-3 rounded-full ring-2 ring-[var(--color-surface)] ${presence.dotClass}`}
                                aria-hidden="true"
                              />
                              <span className="sr-only">{presence.label}</span>
                            </span>
                            <span className="min-w-0">
                              <strong className="block max-w-[220px] truncate text-[12px] text-[var(--color-foreground)] group-hover:text-[var(--color-primary)]">
                                {device.assigned_name || device.hostname}
                              </strong>
                              {device.assigned_name && (
                                <span className="block max-w-[220px] truncate font-mono text-[11px] text-[var(--color-muted)]">
                                  {device.hostname}
                                </span>
                              )}
                              <span className="mt-1 flex flex-wrap items-center gap-1">
                                {device.enrollment_state !== "APPROVED" && (
                                  <span className="rounded-full bg-[var(--color-warning-soft)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--color-warning)]">
                                    {enrollmentLabel(device.enrollment_state)}
                                  </span>
                                )}
                                {!device.enabled && (
                                  <span className="rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                                    Disabled
                                  </span>
                                )}
                              </span>
                            </span>
                          </Link>
                          <button
                            type="button"
                            aria-label={`Copy device ID for ${device.assigned_name || device.hostname}`}
                            title={`Copy device ID ${device.id}`}
                            onClick={() => void copyId(device.id)}
                            className="grid h-7 w-7 shrink-0 place-items-center rounded-md outline-none hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                          >
                            {copiedId === device.id ? (
                              <Check size={13} className="text-[var(--color-success)]" aria-hidden="true" />
                            ) : (
                              <Copy size={13} aria-hidden="true" />
                            )}
                          </button>
                          </span>
                        </td>
                        <td className={tdClass}>
                          {!roomAssignmentsAvailable ? (
                            "—"
                          ) : assigned ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-primary-soft)] px-2 py-0.5 text-[10px] font-semibold text-[var(--color-primary)]">
                              <MapPin size={11} aria-hidden="true" /> In a room
                            </span>
                          ) : eligible ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-purple-50 px-2 py-0.5 text-[10px] font-semibold text-purple-600 dark:bg-purple-950/30 dark:text-purple-300">
                              <MapPinOff size={11} aria-hidden="true" /> No room
                            </span>
                          ) : (
                            <span className="text-[var(--color-muted)]">—</span>
                          )}
                        </td>
                        <td
                          className={tdClass}
                          title={
                            status?.last_seen_at
                              ? new Date(status.last_seen_at).toLocaleString()
                              : undefined
                          }
                        >
                          {relativeTime(status?.last_seen_at)}
                        </td>
                        <td className={tdClass}>
                          {device.agent_version ? (
                            <span className="rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 font-mono text-[11px] ring-1 ring-[var(--color-border)]">
                              {device.agent_version}
                            </span>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td className={`${tdClass} text-right`}>
                          <Link
                            className="inline-grid h-8 w-8 place-items-center rounded-lg text-[var(--color-primary)] outline-none transition hover:bg-[var(--color-primary-soft)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                            to={`/devices/${device.id}`}
                            aria-label={`View ${device.assigned_name || device.hostname} details`}
                          >
                            <ChevronRight size={16} aria-hidden="true" />
                          </Link>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        ) : (
          <div>
            <Empty
              title={filtersActive ? "No matching devices" : "No devices registered"}
              detail={
                filtersActive
                  ? "Try changing your search or filters."
                  : "Devices will appear here once they have been added."
              }
            />
            {filtersActive && (
              <div className="flex justify-center pb-5">
                <button
                  type="button"
                  onClick={clearFilters}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-[var(--color-primary-soft)] px-3 py-2 text-[12px] font-medium text-[var(--color-primary)] outline-none hover:ring-1 hover:ring-[var(--color-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                >
                  <X size={13} aria-hidden="true" /> Clear filters
                </button>
              </div>
            )}
          </div>
        )}

        {!!filtered.length && (
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--color-border)] px-4 py-3 text-[12px] text-[var(--color-muted)]">
            <span role="status">
              Showing {Math.min((safePage - 1) * pageSize + 1, filtered.length)}–
              {Math.min(safePage * pageSize, filtered.length)} of {filtered.length}
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex items-center gap-1.5">
                Rows
                <select
                  value={pageSize}
                  aria-label="Rows per page"
                  onChange={(event) => {
                    setPageSize(Number(event.target.value));
                    setPage(1);
                  }}
                  className="h-8 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-1.5 text-[12px] text-[var(--color-foreground)] outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                >
                  <option value={10}>10</option>
                  <option value={25}>25</option>
                  <option value={50}>50</option>
                </select>
              </label>
              <nav className="flex items-center gap-1" aria-label="Device pages">
                <button
                  type="button"
                  aria-label="Previous page"
                  className="grid h-8 w-8 place-items-center rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] outline-none transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-45"
                  disabled={safePage <= 1}
                  onClick={() => setPage(safePage - 1)}
                >
                  <ChevronLeft size={14} aria-hidden="true" />
                </button>
                {pageNumbers(safePage, totalPages).map((item, index) =>
                  item === "…" ? (
                    <span key={`ellipsis-${index}`} className="px-1" aria-hidden="true">
                      …
                    </span>
                  ) : (
                    <button
                      type="button"
                      key={item}
                      aria-label={`Page ${item}`}
                      aria-current={item === safePage ? "page" : undefined}
                      onClick={() => setPage(item)}
                      className={`h-8 min-w-8 rounded-lg px-2 text-[12px] font-medium outline-none transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${
                        item === safePage
                          ? "bg-[var(--color-primary-soft)] text-[var(--color-primary)] ring-1 ring-[var(--color-primary)]"
                          : "border border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"
                      }`}
                    >
                      {item}
                    </button>
                  ),
                )}
                <button
                  type="button"
                  aria-label="Next page"
                  className="grid h-8 w-8 place-items-center rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] outline-none transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-45"
                  disabled={safePage >= totalPages}
                  onClick={() => setPage(safePage + 1)}
                >
                  <ChevronRight size={14} aria-hidden="true" />
                </button>
              </nav>
            </div>
          </div>
        )}
      </Panel>
    </>
  );
}
