import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
} from "react";
import { DragDropProvider, useDraggable, useDroppable } from "@dnd-kit/react";
import {
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ArrowDown,
  Check,
  Computer,
  Copy,
  GripVertical,
  LayoutGrid,
  Loader2,
  Monitor,
  Pencil,
  Plus,
  Presentation,
  Save,
  Search,
  X,
} from "lucide-react";
import { roomsApi } from "./api";
import { RoomScreenMonitor } from "./RoomScreenMonitor";
import { devicesApi } from "../devices/api";
import {
  Button,
  Empty,
  PageHeader,
  Panel,
  PanelTitle,
  QueryError,
  Skeleton,
} from "../../components/ui";
import { canManageLabs } from "../auth/api";
import { useAuth } from "../auth/AuthProvider";
import type { Device, DeviceStatus, Layout, Room } from "../../lib/types";
import { useToast } from "../../components/Toast";

const EMPTY_ASSIGNMENTS: Layout["assignments"] = [];

type DeviceWithStatus = { device: Device; status: DeviceStatus | null };
type DeviceCardProps = DeviceWithStatus & {
  editable: boolean;
  compact?: boolean;
  unassigned?: boolean;
  coordinate?: string;
  onInspect: (device: Device) => void;
};

function statusMeta(value: string) {
  switch (value) {
    case "ONLINE":
      return { label: "Online", dot: "bg-emerald-500" };
    case "DELAYED":
      return { label: "Delayed", dot: "bg-amber-500" };
    case "OFFLINE":
      return { label: "Offline", dot: "bg-slate-400" };
    case "QUARANTINED":
      return { label: "Quarantined", dot: "bg-red-900" };
    case "PENDING":
      return { label: "Pending approval", dot: "bg-slate-400" };
    case "NEVER_CONNECTED":
      return {
        label: "Never connected",
        dot: "border-2 border-slate-400 bg-transparent",
      };
    default:
      return {
        label: "Unknown",
        dot: "border-2 border-slate-300 bg-transparent dark:border-slate-600",
      };
  }
}

function deviceState(device: Device, status: DeviceStatus | null) {
  return device.enrollment_state === "PENDING"
    ? "PENDING"
    : (status?.agent_state ?? "NEVER_CONNECTED");
}

function relativeTime(value: string | null | undefined) {
  if (!value) return "Never";
  const time = new Date(value).getTime();
  if (!Number.isFinite(time)) return "Unknown";
  const seconds = Math.max(0, Math.floor((Date.now() - time) / 1000));
  if (seconds < 60) return "Just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.floor(hours / 24);
  return days === 1 ? "Yesterday" : `${days} days ago`;
}

function StatusDot({ value, className = "h-2.5 w-2.5" }: { value: string; className?: string }) {
  const meta = statusMeta(value);
  return (
    <>
      <span
        aria-hidden="true"
        title={meta.label}
        className={`block shrink-0 rounded-full ring-2 ring-[var(--color-surface)] ${meta.dot} ${className}`}
      />
      <span className="sr-only">{meta.label}</span>
    </>
  );
}

function DeviceCard({
  device,
  status,
  editable,
  compact = false,
  unassigned = false,
  coordinate,
  onInspect,
}: DeviceCardProps) {
  const canDrag =
    editable && device.enabled && device.enrollment_state === "APPROVED";
  const drag = useDraggable({ id: `device:${device.id}`, disabled: !canDrag });
  const state = deviceState(device, status);
  const displayName = device.assigned_name || device.hostname;
  const showHostname = Boolean(device.assigned_name) && device.assigned_name !== device.hostname;
  const disabledReason = !editable
    ? undefined
    : !device.enabled
      ? "This device is disabled"
      : device.enrollment_state !== "APPROVED"
        ? "Waiting for approval"
        : undefined;
  return (
    <article
      ref={drag.ref}
      title={disabledReason}
      className={
        unassigned
          ? // Unassigned rows get a real card with room for the full name.
            // The compact seat card is only 44px tall, so a two-line name
            // plus the hostname line was clipped inside the rail/tray.
            `group relative flex h-full min-h-[54px] w-full min-w-0 items-center rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-2 py-2 shadow-sm transition hover:border-[var(--color-border-strong)] hover:shadow-md motion-safe:hover:-translate-y-px ${drag.isDragging ? "opacity-40 motion-safe:scale-[0.98]" : ""} ${canDrag ? "" : "bg-[var(--color-surface-subtle)]"}`
          : compact
            ? `group relative flex w-full min-w-0 items-center rounded-md bg-transparent p-0 transition motion-safe:duration-150 ${drag.isDragging ? "opacity-40 motion-safe:scale-[0.98]" : ""}`
            : `group relative flex w-full min-w-0 items-center rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-1.5 py-1.5 shadow-sm transition hover:border-[var(--color-border-strong)] hover:shadow-md motion-safe:hover:-translate-y-px ${drag.isDragging ? "opacity-40 motion-safe:scale-[0.98]" : ""} ${canDrag ? "" : "bg-[var(--color-surface-subtle)]"}`
      }
    >
      <button
        type="button"
        className="flex min-h-11 w-full min-w-0 flex-1 items-center gap-2 rounded-md border-0 bg-transparent p-0.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
        onClick={() => onInspect(device)}
        aria-label={`View ${displayName} details, ${statusMeta(state).label}`}
      >
        <span className="relative grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)] sm:h-9 sm:w-9">
          <Monitor size={18} aria-hidden="true" />
          <span className="absolute -right-0.5 -top-0.5">
            <StatusDot value={state} />
          </span>
        </span>
        <span className="flex min-w-0 flex-1 flex-col gap-0.5">
          <strong
            className={
              unassigned
                ? "block w-full whitespace-normal break-words text-[12px] font-bold leading-snug text-[var(--color-foreground)] [overflow-wrap:anywhere]"
                : "line-clamp-2 text-[12px] font-bold leading-tight text-[var(--color-foreground)] [overflow-wrap:anywhere]"
            }
            title={displayName}
          >
            {displayName}
          </strong>
          {coordinate ? (
            <span className="block font-mono text-[9px] font-medium uppercase tracking-wide leading-tight text-[var(--color-muted)]/80">
              {coordinate}
            </span>
          ) : (
            showHostname && (
              <span
                className={
                  unassigned
                    ? "block whitespace-normal break-all font-mono text-[9px] leading-tight text-[var(--color-muted)]"
                    : "block truncate font-mono text-[9px] leading-tight text-[var(--color-muted)]"
                }
                title={device.hostname}
              >
                {device.hostname}
              </span>
            )
          )}
        </span>
      </button>
      {canDrag && (
        <button
          ref={drag.handleRef}
          type="button"
          className="grid h-11 w-7 shrink-0 cursor-grab touch-none place-items-center rounded-md border-0 bg-transparent text-[var(--color-muted)] opacity-40 outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-primary)] focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] active:cursor-grabbing [@media(hover:hover)]:opacity-0 group-hover:opacity-100"
          aria-label={`Drag ${displayName}`}
          title="Drag to move"
        >
          <GripVertical size={17} aria-hidden="true" />
        </button>
      )}
    </article>
  );
}

function FloorCell({
  row,
  column,
  device,
  status,
  editable,
  onInspect,
}: {
  row: number;
  column: number;
  device?: Device;
  status: DeviceStatus | null;
  editable: boolean;
  onInspect: (device: Device) => void;
}) {
  const droppable = useDroppable({
    id: `cell:${row}:${column}`,
    disabled: !editable,
  });
  const coordinate = `R${row + 1} · C${column + 1}`;
  return (
    <div
      ref={droppable.ref}
      className={`group relative flex min-h-[68px] min-w-0 snap-start flex-col justify-center rounded-xl border p-1.5 transition motion-safe:duration-150 ${droppable.isDropTarget ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] shadow-[0_0_0_3px_color-mix(in_srgb,var(--color-primary)_18%,transparent)] motion-safe:scale-[1.02]" : device ? "border-[var(--color-border)] bg-[var(--color-surface)] shadow-sm hover:border-[var(--color-border-strong)] hover:shadow-md motion-safe:hover:-translate-y-px" : "border-dashed border-[var(--color-border)] bg-[var(--color-surface-subtle)]/60"}`}
    >
      {device ? (
        <DeviceCard
          device={device}
          status={status}
          editable={editable}
          compact
          coordinate={coordinate}
          onInspect={onInspect}
        />
      ) : (
        <div className="flex min-h-11 items-center gap-2 px-1 text-[var(--color-muted)]">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-dashed border-[var(--color-border)] sm:h-9 sm:w-9">
            {editable ? (
              <Plus
                size={14}
                aria-hidden="true"
                className={`transition ${droppable.isDropTarget ? "opacity-100 text-[var(--color-primary)]" : "opacity-40 group-hover:opacity-70"}`}
              />
            ) : (
              <Monitor size={16} aria-hidden="true" className="opacity-40" />
            )}
          </span>
          <span className="flex min-w-0 flex-col gap-0.5">
            <span className="text-[11px] font-medium">
              {editable && droppable.isDropTarget ? "Drop here" : "Empty seat"}
            </span>
            <span className="font-mono text-[9px] font-medium uppercase tracking-wide text-[var(--color-muted)]/80">
              {coordinate}
            </span>
          </span>
        </div>
      )}
    </div>
  );
}

function UnassignedRail({
  devices,
  editable,
  loadingAssignments,
  assignmentsAvailable,
  onInspect,
}: {
  devices: DeviceWithStatus[];
  editable: boolean;
  loadingAssignments: boolean;
  assignmentsAvailable: boolean;
  onInspect: (device: Device) => void;
}) {
  const drop = useDroppable({ id: "unassigned", disabled: !editable });
  const [search, setSearch] = useState("");
  const filtered = devices.filter(({ device }) => {
    const text = `${device.assigned_name ?? ""} ${device.hostname}`.toLowerCase();
    return text.includes(search.trim().toLowerCase());
  });
  const stateClass =
    "flex w-full shrink-0 flex-col items-center gap-2 p-6 text-center sm:col-span-full min-[1121px]:col-auto";
  return (
    <aside
      ref={drop.ref}
      className={`flex min-h-0 max-w-[200px] min-w-0 flex-col overflow-hidden rounded-xl border bg-[var(--color-surface)] transition min-[1121px]:sticky min-[1121px]:top-[82px] min-[1121px]:max-h-[calc(100dvh-105px)] min-[1121px]:min-h-[280px] ${drop.isDropTarget ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] shadow-[0_0_0_3px_color-mix(in_srgb,var(--color-primary)_18%,transparent)]" : "border-[var(--color-border)]"}`}
    >
      <div className="border-b border-[var(--color-border)] p-3.5 sm:p-4">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <h3 className="mb-1 text-xs font-bold text-[var(--color-foreground)]">
              Unassigned
            </h3>
            <p className="m-0 text-[12px] leading-relaxed text-[var(--color-muted)]">
              {editable ? "Drag a computer into an open seat." : "Computers not placed in a room yet."}
            </p>
          </div>
          <span className="grid h-6 min-w-6 shrink-0 place-items-center rounded-full bg-[var(--color-primary-soft)] px-1.5 text-[12px] font-bold text-[var(--color-primary)]">
            {devices.length}
          </span>
        </div>
        {devices.length > 6 && (
          <label className="mt-3 flex h-11 items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-2.5 text-[var(--color-muted)] focus-within:ring-2 focus-within:ring-[var(--color-primary)] sm:h-9">
            <Search size={15} aria-hidden="true" />
            <input
              className="w-full min-w-0 border-0 bg-transparent text-base text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)] sm:text-[12px]"
              placeholder="Search unassigned…"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              aria-label="Search unassigned computers"
            />
            {search && (
              <button
                type="button"
                className="grid h-8 w-8 shrink-0 place-items-center border-0 bg-transparent text-inherit"
                onClick={() => setSearch("")}
                aria-label="Clear search"
              >
                <X size={14} />
              </button>
            )}
          </label>
        )}
      </div>
      {/* Phone: sideways card tray. Tablet: 2–3 column grid. Desktop: side rail list. */}
      <div className="flex max-w-[200px] min-w-0 snap-x snap-proximity flex-col items-stretch gap-2 overflow-x-auto overflow-y-hidden overscroll-x-contain p-2.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden sm:grid sm:max-h-[380px] sm:snap-none sm:overflow-x-hidden sm:overflow-y-auto min-[1121px]:flex min-[1121px]:max-h-none min-[1121px]:flex-1 min-[1121px]:flex-col min-[1121px]:overflow-y-auto">
        {loadingAssignments ? (
          <div className={`${stateClass} text-[12px] text-[var(--color-muted)]`}>
            <Loader2 size={18} className="animate-spin text-[var(--color-primary)]" aria-hidden="true" />
            Checking assignments in other labs…
          </div>
        ) : !assignmentsAvailable ? (
          <div className={`${stateClass} text-[12px] text-amber-700 dark:text-amber-300`}>
            <Monitor size={18} aria-hidden="true" />
            Could not confirm other lab assignments. Refresh the page before
            assigning devices.
          </div>
        ) : filtered.length ? (
          filtered.map(({ device, status }) => (
            <div
              className="h-full w-[260px] min-w-0 shrink-0 snap-start sm:w-full"
              key={device.id}
            >
              <DeviceCard
                device={device}
                status={status}
                editable={editable}
                unassigned
                onInspect={onInspect}
              />
            </div>
          ))
        ) : devices.length ? (
          <div className={`${stateClass} text-[var(--color-muted)]`}>
            <Search size={18} aria-hidden="true" />
            <span className="text-[12px]">No computers match “{search}”.</span>
            <button
              type="button"
              className="min-h-9 border-0 bg-transparent px-2 text-[12px] font-semibold text-[var(--color-primary)]"
              onClick={() => setSearch("")}
            >
              Clear search
            </button>
          </div>
        ) : (
          <div className={`${stateClass} text-[var(--color-muted)]`}>
            <Check size={19} className="text-[var(--color-success)]" aria-hidden="true" />
            <strong className="text-[12px] text-[var(--color-foreground)]">
              All approved devices are placed
            </strong>
            <span className="text-[12px] leading-relaxed">
              Drag a device here to remove it from the floor plan.
            </span>
          </div>
        )}
      </div>
      {editable && (
        <div className="mt-auto flex items-center justify-center gap-1.5 border-t border-[var(--color-border)] px-3 py-3 text-center text-[12px] text-[var(--color-muted)]">
          <ArrowDown size={14} className="shrink-0" aria-hidden="true" />
          Drop an assigned computer here to unassign it
        </div>
      )}
    </aside>
  );
}

function DeviceInspector({
  item,
  status,
  coordinate,
  onClose,
}: {
  item: Device;
  status: DeviceStatus | null;
  coordinate?: string;
  onClose: () => void;
}) {
  const state = deviceState(item, status);
  const meta = statusMeta(state);
  const closeRef = useRef<HTMLButtonElement>(null);
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const rows: Array<[string, React.ReactNode]> = [
    ["Assigned name", item.assigned_name || "Not assigned"],
    [
      "Approval",
      item.enrollment_state === "APPROVED"
        ? "Approved"
        : item.enrollment_state === "PENDING"
          ? "Pending approval"
          : item.enrollment_state.replaceAll("_", " ").toLowerCase(),
    ],
    ["Version", item.agent_version || "Unavailable"],
    [
      "Last seen",
      status?.last_seen_at ? (
        <span title={new Date(status.last_seen_at).toLocaleString()}>
          {relativeTime(status.last_seen_at)}
        </span>
      ) : (
        "Never"
      ),
    ],
    ["Seat", coordinate || "Unassigned"],
  ];
  return (
    <div
      className="fixed inset-0 z-[100] flex items-end justify-end bg-slate-950/25 backdrop-blur-[2px] sm:items-stretch"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <aside
        className="max-h-[92dvh] w-full overflow-auto rounded-t-2xl bg-[var(--color-surface)] p-5 pb-[max(1.25rem,env(safe-area-inset-bottom))] shadow-[-12px_0_35px_rgb(13_32_53/.16)] sm:h-full sm:max-h-none sm:max-w-[390px] sm:rounded-none sm:p-6"
        role="dialog"
        aria-modal="true"
        aria-label={`${item.assigned_name || item.hostname} details`}
      >
        <div
          aria-hidden="true"
          className="mx-auto mb-4 h-1 w-10 rounded-full bg-[var(--color-border-strong)] sm:hidden"
        />
        <div className="mb-5 flex items-center justify-between">
          <span className="relative grid h-10 w-10 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
            <Computer size={21} aria-hidden="true" />
            <span className="absolute -right-0.5 -top-0.5">
              <StatusDot value={state} />
            </span>
          </span>
          <button
            ref={closeRef}
            className="grid h-10 w-10 place-items-center rounded-md border-0 bg-transparent text-[var(--color-muted)] outline-none hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
            onClick={onClose}
            aria-label="Close device details"
          >
            <X size={18} />
          </button>
        </div>
        <p className="eyebrow mb-1.5">DEVICE DETAILS</p>
        <h2 className="mb-1 break-words text-xl font-bold text-[var(--color-foreground)]">
          {item.assigned_name || item.hostname}
        </h2>
        <p className="mb-3 break-all font-mono text-[12px] text-[var(--color-muted)]">
          {item.hostname}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-[var(--color-surface-subtle)] px-2.5 py-1 text-[11px] font-semibold text-[var(--color-foreground)]">
            <StatusDot value={state} className="h-2 w-2" />
            {meta.label}
          </span>
          {coordinate && (
            <span className="inline-flex items-center rounded-full bg-[var(--color-primary-soft)] px-2.5 py-1 text-[11px] font-semibold text-[var(--color-primary)]">
              {coordinate}
            </span>
          )}
        </div>
        <dl className="mt-5 grid">
          {rows.map(([label, value]) => (
            <div
              className="flex justify-between gap-3 border-b border-[var(--color-border)] py-2.5"
              key={label}
            >
              <dt className="shrink-0 text-[12px] text-[var(--color-muted)]">{label}</dt>
              <dd className="max-w-[65%] break-words text-right text-[12px] capitalize text-[var(--color-foreground)]">
                {value}
              </dd>
            </div>
          ))}
          <div className="flex items-center justify-between gap-3 border-b border-[var(--color-border)] py-2.5">
            <dt className="shrink-0 text-[12px] text-[var(--color-muted)]">Device ID</dt>
            <dd className="flex max-w-[65%] items-center gap-1.5">
              <span className="truncate font-mono text-[11px] text-[var(--color-foreground)]" title={item.id}>
                {item.id}
              </span>
              <button
                type="button"
                className="grid h-9 w-9 shrink-0 place-items-center rounded-md border-0 bg-transparent text-[var(--color-muted)] outline-none hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-primary)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                aria-label="Copy device ID"
                title="Copy device ID"
                onClick={() => {
                  void navigator.clipboard
                    ?.writeText(item.id)
                    .then(() => {
                      setCopied(true);
                      window.setTimeout(() => setCopied(false), 1500);
                    })
                    .catch(() => undefined);
                }}
              >
                {copied ? <Check size={14} className="text-[var(--color-success)]" /> : <Copy size={14} />}
              </button>
            </dd>
          </div>
        </dl>
        <a
          href={`/devices/${item.id}`}
          target="_blank"
          rel="noopener noreferrer"
          className="mt-5 inline-flex min-h-11 w-full items-center justify-center rounded-lg bg-[var(--color-primary)] px-4 py-2.5 text-[12px] font-semibold text-white outline-none transition hover:brightness-110 focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
        >
          View full device details
        </a>
      </aside>
    </div>
  );
}

function assignmentsEqual(a: Layout["assignments"], b: Layout["assignments"]) {
  const normalize = (items: Layout["assignments"]) =>
    [...items].sort((x, y) => x.device_id.localeCompare(y.device_id));
  return JSON.stringify(normalize(a)) === JSON.stringify(normalize(b));
}

function isValidLayout(layout: Layout) {
  const { grid_rows: rows, grid_columns: columns } = layout.room;
  if (
    !Number.isInteger(rows) ||
    !Number.isInteger(columns) ||
    rows < 1 ||
    rows > 100 ||
    columns < 1 ||
    columns > 100
  )
    return false;
  if (layout.assignments.length > 1000) return false;
  const devices = new Set<string>();
  const cells = new Set<string>();
  for (const assignment of layout.assignments) {
    const cell = `${assignment.row}:${assignment.column}`;
    if (
      !Number.isInteger(assignment.row) ||
      !Number.isInteger(assignment.column) ||
      assignment.row < 0 ||
      assignment.column < 0 ||
      assignment.row >= rows ||
      assignment.column >= columns
    )
      return false;
    if (devices.has(assignment.device_id) || cells.has(cell)) return false;
    devices.add(assignment.device_id);
    cells.add(cell);
  }
  return true;
}

type DiscardIntent =
  | { kind: "switch-room"; roomId: string }
  | { kind: "exit-edit" };

export function RoomsPage() {
  const { admin } = useAuth();
  const toast = useToast();
  const canManage = canManageLabs(admin?.role);
  const qc = useQueryClient();
  const rooms = useQuery({ queryKey: ["rooms"], queryFn: roomsApi.list });
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list });
  const roomLayouts = useQueries({
    queries: (rooms.data ?? []).map((room) => ({
      queryKey: ["room-layout", room.id],
      queryFn: () => roomsApi.layout(room.id),
    })),
  });
  const roomAssignmentsLoading =
    rooms.isLoading || roomLayouts.some((query) => query.isLoading);
  const roomAssignmentsAvailable =
    rooms.isSuccess && roomLayouts.every((query) => Boolean(query.data));
  const statusIds = devices.data?.map((device) => device.id) ?? [];
  const statuses = useQuery({
    queryKey: ["statuses", statusIds],
    queryFn: () => devicesApi.statuses(devices.data ?? []),
    enabled: !!devices.data?.length,
    refetchInterval: false,
  });
  const [selectedRoomId, setSelectedRoomId] = useState("");
  const [loadedRoomId, setLoadedRoomId] = useState("");
  const [draft, setDraft] = useState<Layout | null>(null);
  const [selectedDevice, setSelectedDevice] = useState<Device | null>(null);
  const [editingRoom, setEditingRoom] = useState<Room | null>(null);
  const [creatingRoom, setCreatingRoom] = useState(false);
  const [notice, setNotice] = useState("");
  const [layoutEditing, setLayoutEditing] = useState(false);
  const [monitoring, setMonitoring] = useState(false);
  const [pendingDiscard, setPendingDiscard] = useState<DiscardIntent | null>(
    null,
  );
  const editable = canManage && layoutEditing;
  const layout = useQuery({
    queryKey: ["room-layout", selectedRoomId],
    queryFn: () => roomsApi.layout(selectedRoomId),
    enabled: !!selectedRoomId,
  });
  const selectedRoom =
    rooms.data?.find((room) => room.id === selectedRoomId) ?? null;
  const statusById = useMemo(
    () =>
      new Map(
        (statuses.data ?? [])
          .filter((item): item is DeviceStatus => item !== null)
          .map((item) => [item.device_id, item]),
      ),
    [statuses.data],
  );
  const deviceById = useMemo(
    () => new Map((devices.data ?? []).map((device) => [device.id, device])),
    [devices.data],
  );
  const assignmentByCell = useMemo(
    () =>
      new Map(
        (draft?.assignments ?? EMPTY_ASSIGNMENTS).map((item) => [
          `${item.row}:${item.column}`,
          item,
        ]),
      ),
    [draft?.assignments],
  );

  useEffect(() => {
    const onDeviceDeleted = (event: Event) => {
      const id = (event as CustomEvent<{ deviceId: string }>).detail?.deviceId;
      if (!id) return;
      setSelectedDevice((current) => (current?.id === id ? null : current));
      setDraft((current) =>
        current
          ? {
              ...current,
              assignments: current.assignments.filter(
                (item) => item.device_id !== id,
              ),
            }
          : current,
      );
      void qc.invalidateQueries({ queryKey: ["room-layout"] });
    };
    window.addEventListener("labguard:device-deleted", onDeviceDeleted);
    return () =>
      window.removeEventListener("labguard:device-deleted", onDeviceDeleted);
  }, [qc]);

  useEffect(() => {
    if (!pendingDiscard) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPendingDiscard(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pendingDiscard]);

  useEffect(() => {
    if (!selectedRoomId && rooms.data?.length)
      setSelectedRoomId(rooms.data[0].id);
  }, [rooms.data, selectedRoomId]);
  useEffect(() => {
    if (
      layout.data &&
      layout.data.room.id === selectedRoomId &&
      loadedRoomId !== selectedRoomId
    ) {
      setDraft(structuredClone(layout.data));
      setLoadedRoomId(selectedRoomId);
    }
  }, [layout.data, selectedRoomId, loadedRoomId]);

  const saveRoom = useMutation({
    mutationFn: (room: Room) =>
      room.id
        ? roomsApi.update(room)
        : roomsApi.create({
            name: room.name,
            description: room.description,
            grid_rows: room.grid_rows,
            grid_columns: room.grid_columns,
          }),
    onSuccess: async (saved) => {
      await qc.invalidateQueries({ queryKey: ["rooms"] });
      setEditingRoom(null);
      setCreatingRoom(false);
      if (creatingRoom || !selectedRoomId) {
        setSelectedRoomId(saved.id);
        setLoadedRoomId("");
        setDraft(null);
      }
      toast("Room saved.");
    },
    onError: (error: Error) => toast(error.message, "error"),
  });
  const saveLayout = useMutation({
    mutationFn: (value: Layout) => roomsApi.saveLayout(value.room.id, value),
    onSuccess: (result) => {
      setDraft(structuredClone(result));
      setLoadedRoomId(result.room.id);
      qc.setQueryData(["room-layout", result.room.id], result);
      void qc.invalidateQueries({ queryKey: ["room-layout"] });
      void qc.invalidateQueries({ queryKey: ["rooms"] });
      setLayoutEditing(false);
      setNotice("Floor plan saved.");
      toast("Floor plan saved.");
    },
    onError: (error: Error) => {
      setNotice(error.message);
      toast(
        `Layout was not saved. Your changes are still here. ${error.message}`,
        "error",
      );
    },
  });

  const savedLayout = layout.data;
  const layoutIsValid = !!draft && isValidLayout(draft);
  const isDirty =
    !!draft &&
    !!savedLayout &&
    (draft.room.grid_rows !== savedLayout.room.grid_rows ||
      draft.room.grid_columns !== savedLayout.room.grid_columns ||
      !assignmentsEqual(draft.assignments, savedLayout.assignments));
  const changedCount = useMemo(() => {
    if (!draft || !savedLayout) return 0;
    const before = new Map(savedLayout.assignments.map((item) => [item.device_id, item]));
    const after = new Map(draft.assignments.map((item) => [item.device_id, item]));
    let count = 0;
    for (const [id, item] of after) {
      const old = before.get(id);
      if (!old || old.row !== item.row || old.column !== item.column) count += 1;
    }
    for (const id of before.keys()) if (!after.has(id)) count += 1;
    if (
      draft.room.grid_rows !== savedLayout.room.grid_rows ||
      draft.room.grid_columns !== savedLayout.room.grid_columns
    )
      count += 1;
    return count;
  }, [draft, savedLayout]);
  const assignedIds = new Set(
    draft?.assignments.map((item) => item.device_id) ??
      EMPTY_ASSIGNMENTS.map((item) => item.device_id),
  );
  const assignedElsewhereIds = new Set(
    roomLayouts.flatMap((query) =>
      query.data?.room.id !== selectedRoomId
        ? (query.data?.assignments.map((item) => item.device_id) ?? [])
        : [],
    ),
  );
  const eligibleDevices = (devices.data ?? []).filter(
    (device) => device.enabled && device.enrollment_state === "APPROVED",
  );
  const unassigned = eligibleDevices
    .filter(
      (device) =>
        roomAssignmentsAvailable &&
        !assignedIds.has(device.id) &&
        !assignedElsewhereIds.has(device.id),
    )
    .map((device) => ({ device, status: statusById.get(device.id) ?? null }));
  const pending = (devices.data ?? []).filter(
    (device) => device.enrollment_state === "PENDING",
  );
  const assignedDevices = (draft?.assignments ?? EMPTY_ASSIGNMENTS)
    .map((assignment) => ({
      assignment,
      device: deviceById.get(assignment.device_id),
    }))
    .filter(
      (
        item,
      ): item is {
        assignment: Layout["assignments"][number];
        device: Device;
      } => !!item.device,
    );
  const stats = {
    assigned: draft?.assignments.length ?? 0,
    online: assignedDevices.filter(
      (item) => statusById.get(item.device.id)?.agent_state === "ONLINE",
    ).length,
    delayed: assignedDevices.filter(
      (item) => statusById.get(item.device.id)?.agent_state === "DELAYED",
    ).length,
    offline: assignedDevices.filter((item) =>
      ["OFFLINE", "NEVER_CONNECTED"].includes(
        statusById.get(item.device.id)?.agent_state ?? "NEVER_CONNECTED",
      ),
    ).length,
  };
  const hasQuarantined = assignedDevices.some(
    (item) => statusById.get(item.device.id)?.agent_state === "QUARANTINED",
  );
  const totalSeats = draft ? draft.room.grid_rows * draft.room.grid_columns : 0;
  const monitoredDevices = [...assignedDevices]
    .sort(
      (a, b) =>
        a.assignment.row - b.assignment.row ||
        a.assignment.column - b.assignment.column,
    )
    .map(({ assignment, device }) => ({
      device,
      status: statusById.get(device.id) ?? null,
      coordinate: `R${assignment.row + 1} · C${assignment.column + 1}`,
      row: assignment.row,
      column: assignment.column,
    }));
  const inspectorStatus = selectedDevice
    ? (statusById.get(selectedDevice.id) ?? null)
    : null;
  const inspectorAssignment = selectedDevice
    ? draft?.assignments.find((item) => item.device_id === selectedDevice.id)
    : undefined;
  // Seat width shrinks on smaller screens so more of the room is visible
  // before sideways scrolling starts: ~128px phone, ~154px tablet, 160px desktop.
  const gridStyle: CSSProperties | undefined = draft
    ? {
        gridTemplateColumns: `repeat(${draft.room.grid_columns}, minmax(clamp(128px, 20vw, 160px), 1fr))`,
        minWidth: `max(100%, calc(${draft.room.grid_columns} * clamp(128px, 20vw, 160px) + ${Math.max(0, draft.room.grid_columns - 1) * 8}px))`,
      }
    : undefined;

  const switchRoom = (roomId: string) => {
    setSelectedRoomId(roomId);
    setLoadedRoomId("");
    setDraft(null);
    setSelectedDevice(null);
    setNotice("");
    setLayoutEditing(false);
    setMonitoring(false);
    setPendingDiscard(null);
  };
  const setRoom = (roomId: string) => {
    if (roomId === selectedRoomId) return;
    if (editable && isDirty) {
      setPendingDiscard({ kind: "switch-room", roomId });
      return;
    }
    switchRoom(roomId);
  };
  const stopLayoutEditing = () => {
    setDraft(savedLayout ? structuredClone(savedLayout) : null);
    setLayoutEditing(false);
  };
  const requestStopLayoutEditing = () => {
    if (isDirty) {
      setPendingDiscard({ kind: "exit-edit" });
      return;
    }
    stopLayoutEditing();
  };
  const startMonitoring = () => {
    setLayoutEditing(false);
    setEditingRoom(null);
    setCreatingRoom(false);
    setMonitoring(true);
  };
  const handleDrop = (
    event: Parameters<
      NonNullable<React.ComponentProps<typeof DragDropProvider>["onDragEnd"]>
    >[0],
  ) => {
    if (!draft || !editable || event.canceled || !event.operation.target)
      return;
    // Layout dragging is only enabled while the explicit edit mode is active.
    const sourceId = event.operation.source?.id;
    if (sourceId === undefined || sourceId === null) return;
    const source = String(sourceId);
    if (!source.startsWith("device:")) return;
    const deviceId = source.slice("device:".length);
    const targetId = String(event.operation.target.id);
    if (targetId === "unassigned") {
      setDraft({
        ...draft,
        assignments: draft.assignments.filter(
          (item) => item.device_id !== deviceId,
        ),
      });
      return;
    }
    const match = /^cell:(\d+):(\d+)$/.exec(targetId);
    if (!match) return;
    const row = Number(match[1]);
    const column = Number(match[2]);
    if (
      !Number.isInteger(row) ||
      !Number.isInteger(column) ||
      row < 0 ||
      column < 0 ||
      row >= draft.room.grid_rows ||
      column >= draft.room.grid_columns
    )
      return;
    const sourceAssignment = draft.assignments.find(
      (item) => item.device_id === deviceId,
    );
    const targetAssignment = draft.assignments.find(
      (item) => item.row === row && item.column === column,
    );
    if (
      sourceAssignment &&
      sourceAssignment.row === row &&
      sourceAssignment.column === column
    )
      return;
    let assignments = draft.assignments.filter(
      (item) => item.device_id !== deviceId,
    );
    if (sourceAssignment && targetAssignment) {
      assignments = assignments.map((item) =>
        item.device_id === targetAssignment.device_id
          ? {
              ...item,
              row: sourceAssignment.row,
              column: sourceAssignment.column,
            }
          : item,
      );
    } else if (targetAssignment) {
      assignments = assignments.filter(
        (item) => item.device_id !== targetAssignment.device_id,
      );
    }
    assignments.push({ device_id: deviceId, row, column });
    setDraft({
      ...draft,
      assignments: assignments.sort(
        (a, b) => a.row - b.row || a.column - b.column,
      ),
    });
  };

  const blankRoom = (): Room => ({
    id: "",
    name: "",
    description: "",
    grid_rows: 5,
    grid_columns: 8,
  });
  const closeRoomForm = () => {
    setEditingRoom(null);
    setCreatingRoom(false);
  };
  const roomInputClass =
    "h-11 rounded-md border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-2.5 text-base text-[var(--color-foreground)] outline-none focus:ring-2 focus:ring-[var(--color-primary)] sm:h-[34px] sm:px-2 sm:text-[12px]";

  return (
    <>
      <PageHeader
        eyebrow="LAB ORGANIZATION"
        title="Rooms & labs"
        description="View room layouts, edit floor plans, and monitor lab screens."
        action={
          canManage ? (
            <Button
              className="min-h-11 w-full bg-[var(--color-primary)] text-white hover:brightness-110 sm:min-h-0 sm:w-auto"
              onClick={() => {
                setEditingRoom(blankRoom());
                setCreatingRoom(true);
              }}
            >
              <Plus size={16} /> Add room
            </Button>
          ) : undefined
        }
      />

      {rooms.data?.length ? (
        <div className="mb-4 rounded-2xl bg-[var(--color-surface-subtle)]/90 p-1 ring-1 ring-[var(--color-border)]">
          <div
            className="flex snap-x snap-proximity gap-1 overflow-x-auto overscroll-x-contain p-1 scroll-px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
            role="tablist"
            aria-label="Rooms"
          >
            {rooms.data.map((room) => {
              const active = room.id === selectedRoomId;
              return (
                <button
                  key={room.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setRoom(room.id)}
                  className={`flex min-h-11 shrink-0 snap-start items-center gap-2 whitespace-nowrap rounded-xl px-3 text-[12px] outline-none transition motion-safe:duration-150 focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)] sm:min-h-10 sm:px-3.5 ${active ? "bg-[var(--color-surface)] font-semibold text-[var(--color-foreground)] shadow-sm ring-1 ring-[var(--color-border)]" : "text-[var(--color-muted)] hover:bg-[var(--color-surface)] hover:text-[var(--color-foreground)]"}`}
                >
                  {room.name}
                  {active && editable && isDirty && (
                    <span
                      className="h-2 w-2 rounded-full bg-amber-500"
                      title="Unsaved changes"
                      aria-label="Unsaved changes"
                    />
                  )}
                </button>
              );
            })}
          </div>
        </div>
      ) : null}

      {rooms.isError && <QueryError error={rooms.error} />}
      {notice && (
        <div
          className="my-2 flex items-start justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2.5 text-[12px] text-emerald-700 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-300"
          role="status"
        >
          <span className="min-w-0 break-words">{notice}</span>
          <button
            className="grid h-8 w-8 shrink-0 place-items-center border-0 bg-transparent text-inherit"
            onClick={() => setNotice("")}
            aria-label="Dismiss notice"
          >
            <X size={14} />
          </button>
        </div>
      )}

      {(editingRoom || creatingRoom) && (
        <Panel className="mb-3.5 p-3.5 sm:p-4">
          <PanelTitle>
            {creatingRoom ? "Create room" : "Edit room details"}
          </PanelTitle>
          <form
            className={`grid grid-cols-1 items-end gap-2.5 pt-3 sm:grid-cols-2 ${creatingRoom ? "lg:grid-cols-4" : "lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto]"}`}
            onSubmit={(event: FormEvent) => {
              event.preventDefault();
              if (editingRoom) saveRoom.mutate(editingRoom);
            }}
          >
            <label className="flex min-w-0 flex-col gap-1.5 text-[12px] font-semibold text-[var(--color-muted)]">
              Room name
              <input
                className={roomInputClass}
                required
                maxLength={100}
                placeholder="e.g. Computer Lab 1"
                value={editingRoom?.name ?? ""}
                onChange={(event) =>
                  editingRoom &&
                  setEditingRoom({ ...editingRoom, name: event.target.value })
                }
              />
            </label>
            <label className="flex min-w-0 flex-col gap-1.5 text-[12px] font-semibold text-[var(--color-muted)]">
              Description
              <input
                className={roomInputClass}
                maxLength={500}
                placeholder="Optional"
                value={editingRoom?.description ?? ""}
                onChange={(event) =>
                  editingRoom &&
                  setEditingRoom({
                    ...editingRoom,
                    description: event.target.value,
                  })
                }
              />
            </label>
            {creatingRoom && (
              <>
                <label className="flex min-w-0 flex-col gap-1.5 text-[12px] font-semibold text-[var(--color-muted)]">
                  Rows
                  <input
                    className={roomInputClass}
                    type="number"
                    inputMode="numeric"
                    min={1}
                    max={100}
                    value={editingRoom?.grid_rows ?? 5}
                    onChange={(event) =>
                      editingRoom &&
                      setEditingRoom({
                        ...editingRoom,
                        grid_rows: Number(event.target.value),
                      })
                    }
                  />
                </label>
                <label className="flex min-w-0 flex-col gap-1.5 text-[12px] font-semibold text-[var(--color-muted)]">
                  Columns
                  <input
                    className={roomInputClass}
                    type="number"
                    inputMode="numeric"
                    min={1}
                    max={100}
                    value={editingRoom?.grid_columns ?? 8}
                    onChange={(event) =>
                      editingRoom &&
                      setEditingRoom({
                        ...editingRoom,
                        grid_columns: Number(event.target.value),
                      })
                    }
                  />
                </label>
                <p className="m-0 self-center text-[12px] text-[var(--color-muted)] sm:col-span-2">
                  {(editingRoom?.grid_rows ?? 5)} × {(editingRoom?.grid_columns ?? 8)} ={" "}
                  {(editingRoom?.grid_rows ?? 5) * (editingRoom?.grid_columns ?? 8)} seats
                </p>
              </>
            )}
            <div
              className={`flex gap-1.5 sm:col-span-2 lg:justify-end ${creatingRoom ? "lg:col-span-2" : "lg:col-span-1"}`}
            >
              <Button
                type="button"
                className="min-h-11 flex-1 sm:min-h-0 sm:flex-none"
                onClick={closeRoomForm}
              >
                Cancel
              </Button>
              <Button
                className="min-h-11 flex-1 bg-[var(--color-primary)] text-white hover:brightness-110 sm:min-h-0 sm:flex-none"
                type="submit"
                disabled={saveRoom.isPending || !editingRoom?.name.trim()}
              >
                {saveRoom.isPending ? (
                  <Loader2 size={15} className="animate-spin" />
                ) : (
                  <Save size={15} />
                )}
                {saveRoom.isPending
                  ? "Saving…"
                  : creatingRoom
                    ? "Create room"
                    : "Save details"}
              </Button>
            </div>
          </form>
        </Panel>
      )}

      {rooms.isLoading ? (
        <Panel>
          <Skeleton rows={4} />
        </Panel>
      ) : !rooms.data?.length ? (
        <Panel>
          <Empty
            title="No rooms configured"
            detail="Create a room to start building your laboratory floor plan."
          />
        </Panel>
      ) : (
        selectedRoom && (
          <>
            {monitoring ? (
              <RoomScreenMonitor
                roomName={selectedRoom.name}
                gridRows={selectedRoom.grid_rows}
                gridColumns={selectedRoom.grid_columns}
                items={monitoredDevices}
                statusesLoading={statuses.isLoading}
                onExit={() => setMonitoring(false)}
              />
            ) : (
              <>
                {editingRoom === null && (
                  <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between sm:gap-4">
                    <div className="min-w-0">
                      <span className="text-[12px] font-bold tracking-[1.3px] text-[var(--color-muted)]">
                        FLOOR PLAN
                      </span>
                      <h2 className="my-1 break-words text-[19px] font-bold tracking-tight text-[var(--color-foreground)]">
                        {selectedRoom.name}
                      </h2>
                      <p className="m-0 break-words text-[12px] text-[var(--color-muted)]">
                        {selectedRoom.description ||
                          "Computer workstations and room status"}
                      </p>
                    </div>
                    {canManage && (
                      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-end">
                        {!layoutEditing && (
                          <Button
                            className="min-h-11 w-full shrink-0 bg-[var(--color-primary)] text-white hover:brightness-110 sm:min-h-0 sm:w-auto"
                            disabled={!draft || assignedDevices.length === 0}
                            title={
                              draft && assignedDevices.length > 0
                                ? "Start live screen monitoring for this room"
                                : "Assign at least one computer to this room first"
                            }
                            onClick={startMonitoring}
                          >
                            <Monitor size={15} /> Screen monitor
                          </Button>
                        )}
                        <Button
                          className="min-h-11 w-full shrink-0 sm:min-h-0 sm:w-auto"
                          onClick={() => {
                            if (layoutEditing) {
                              requestStopLayoutEditing();
                            } else {
                              setEditingRoom(null);
                              setCreatingRoom(false);
                              setLayoutEditing(true);
                            }
                          }}
                        >
                          {layoutEditing ? (
                            <Check size={15} />
                          ) : (
                            <LayoutGrid size={15} />
                          )}
                          {layoutEditing ? "Done editing" : "Edit layout"}
                        </Button>
                        {!layoutEditing && (
                          <Button
                            className="min-h-11 w-full shrink-0 sm:min-h-0 sm:w-auto"
                            onClick={() => {
                              setEditingRoom({ ...selectedRoom });
                              setCreatingRoom(false);
                            }}
                          >
                            <Pencil size={15} /> Edit room
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                )}
                {layout.isLoading && (
              <Panel className="p-3.5">
                <Skeleton rows={7} />
              </Panel>
            )}
            {layout.isError && (
              <Panel>
                <QueryError error={layout.error} />
                <Button
                  className="min-h-11 sm:min-h-0"
                  onClick={() => void layout.refetch()}
                >
                  Retry floor plan
                </Button>
              </Panel>
            )}
            {draft && savedLayout && (
              <DragDropProvider onDragEnd={handleDrop}>
                <div
                  className={
                    editable
                      ? "grid items-start gap-3.5 min-[1121px]:grid-cols-[minmax(0,1fr)_285px]"
                      : "grid items-start gap-3.5"
                  }
                >
                  <div className="min-w-0">
                    <Panel className="overflow-hidden p-0">
                      <div className="flex flex-col gap-3 border-b border-[var(--color-border)] p-3.5 sm:flex-row sm:items-center sm:justify-between sm:gap-4 sm:p-4">
                        <div className="flex min-w-0 items-center gap-2.5">
                          <span className="grid h-[34px] w-[34px] shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                            <LayoutGrid size={18} aria-hidden="true" />
                          </span>
                          <div className="flex min-w-0 flex-col gap-1">
                            <span className="flex min-w-0 items-center gap-2">
                              <strong className="truncate text-[12px] text-[var(--color-foreground)]">
                                {selectedRoom.name} floor plan
                              </strong>
                              {editable && (
                                <span className="shrink-0 rounded-full bg-amber-100 px-2 py-0.5 text-[9px] font-bold uppercase tracking-wide text-amber-700 ring-1 ring-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:ring-amber-900">
                                  Editing
                                </span>
                              )}
                            </span>
                            <span className="text-[12px] text-[var(--color-muted)]">
                              {draft.room.grid_rows} rows ×{" "}
                              {draft.room.grid_columns} columns
                            </span>
                          </div>
                        </div>
                        {editable && (
                          <div className="grid grid-cols-2 gap-2 sm:flex sm:shrink-0">
                            <label className="flex items-center justify-between gap-1.5 rounded-lg bg-[var(--color-surface-subtle)] px-2.5 py-1.5 text-[12px] text-[var(--color-muted)] sm:justify-start sm:bg-transparent sm:p-0">
                              Rows
                              <input
                                className="h-9 w-16 rounded-md border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-1 text-center text-base text-[var(--color-foreground)] outline-none focus:ring-2 focus:ring-[var(--color-primary)] sm:h-7 sm:w-12 sm:text-[12px]"
                                aria-label="Grid rows"
                                type="number"
                                inputMode="numeric"
                                min={1}
                                max={100}
                                value={draft.room.grid_rows}
                                onChange={(event) =>
                                  setDraft({
                                    ...draft,
                                    room: {
                                      ...draft.room,
                                      grid_rows: Number(event.target.value),
                                    },
                                  })
                                }
                              />
                            </label>
                            <label className="flex items-center justify-between gap-1.5 rounded-lg bg-[var(--color-surface-subtle)] px-2.5 py-1.5 text-[12px] text-[var(--color-muted)] sm:justify-start sm:bg-transparent sm:p-0">
                              Columns
                              <input
                                className="h-9 w-16 rounded-md border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-1 text-center text-base text-[var(--color-foreground)] outline-none focus:ring-2 focus:ring-[var(--color-primary)] sm:h-7 sm:w-12 sm:text-[12px]"
                                aria-label="Grid columns"
                                type="number"
                                inputMode="numeric"
                                min={1}
                                max={100}
                                value={draft.room.grid_columns}
                                onChange={(event) =>
                                  setDraft({
                                    ...draft,
                                    room: {
                                      ...draft.room,
                                      grid_columns: Number(event.target.value),
                                    },
                                  })
                                }
                              />
                            </label>
                          </div>
                        )}
                      </div>
                      <div className="border-b border-[var(--color-border)] px-3.5 py-3 sm:px-4">
                        <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between sm:gap-x-4">
                          <p className="m-0 text-[12px] text-[var(--color-muted)]">
                            <strong className="text-base font-bold text-[var(--color-foreground)]">
                              {stats.assigned}
                            </strong>{" "}
                            of {totalSeats} seats filled
                            {unassigned.length > 0 && (
                              <> · {unassigned.length} unassigned</>
                            )}
                          </p>
                          <ul className="m-0 flex list-none flex-wrap gap-x-3 gap-y-1.5 p-0 text-[12px] text-[var(--color-muted)] sm:gap-x-4">
                            <li className="flex items-center gap-1.5">
                              <StatusDot value="ONLINE" className="h-2 w-2" /> Online{" "}
                              <strong className="text-[var(--color-foreground)]">{stats.online}</strong>
                            </li>
                            <li className="flex items-center gap-1.5">
                              <StatusDot value="DELAYED" className="h-2 w-2" /> Delayed{" "}
                              <strong className="text-[var(--color-foreground)]">{stats.delayed}</strong>
                            </li>
                            <li className="flex items-center gap-1.5">
                              <StatusDot value="OFFLINE" className="h-2 w-2" /> Offline{" "}
                              <strong className="text-[var(--color-foreground)]">{stats.offline}</strong>
                            </li>
                            {pending.length > 0 && (
                              <li className="flex items-center gap-1.5">
                                <StatusDot value="PENDING" className="h-2 w-2" /> Pending approval{" "}
                                <strong className="text-[var(--color-foreground)]">{pending.length}</strong>
                              </li>
                            )}
                            {hasQuarantined && (
                              <li className="flex items-center gap-1.5">
                                <StatusDot value="QUARANTINED" className="h-2 w-2" /> Quarantined
                              </li>
                            )}
                          </ul>
                        </div>
                        <div
                          className="mt-2.5 flex h-2 w-full overflow-hidden rounded-full bg-[var(--color-surface-subtle)]"
                          role="img"
                          aria-label={`${stats.assigned} of ${totalSeats} seats filled: ${stats.online} online, ${stats.delayed} delayed, ${stats.offline} offline`}
                        >
                          {totalSeats > 0 && (
                            <>
                              <span
                                className="h-full bg-emerald-500 motion-safe:transition-all"
                                style={{ width: `${(stats.online / totalSeats) * 100}%` }}
                              />
                              <span
                                className="h-full bg-amber-500 motion-safe:transition-all"
                                style={{ width: `${(stats.delayed / totalSeats) * 100}%` }}
                              />
                              <span
                                className="h-full bg-slate-400 motion-safe:transition-all"
                                style={{ width: `${(stats.offline / totalSeats) * 100}%` }}
                              />
                            </>
                          )}
                        </div>
                        {draft.room.grid_columns > 3 && (
                          <p className="mb-0 mt-2 text-[11px] text-[var(--color-muted)] sm:hidden">
                            Swipe sideways to see all seats.
                          </p>
                        )}
                      </div>
                      <div
                        className="max-w-full snap-x snap-proximity overflow-auto overscroll-x-contain bg-[var(--color-surface-subtle)] p-2.5 scroll-px-2.5 sm:p-3 sm:scroll-px-3 lg:p-4 lg:scroll-px-4"
                        aria-label="Scrollable laboratory floor plan"
                      >
                        <div
                          className="grid items-stretch gap-2"
                          style={gridStyle}
                        >
                          <div className="col-span-full mb-1 flex flex-col items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-primary-soft)]/60 px-2 py-2.5 text-[var(--color-muted)] sm:px-3">
                            <span className="flex items-center gap-1.5 text-[10px] font-bold tracking-[1.35px]">
                              <ArrowDown size={13} aria-hidden="true" />
                              FRONT OF ROOM
                            </span>
                            <div className="flex w-full min-w-0 max-w-[220px] items-center justify-center gap-2 rounded-md border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-3 py-2 text-[var(--color-primary)] shadow-sm sm:px-4">
                              <Presentation size={17} className="shrink-0" aria-hidden="true" />
                              <strong className="truncate text-[12px]">
                                Instructor desk
                              </strong>
                            </div>
                          </div>
                          {Array.from(
                            {
                              length:
                                draft.room.grid_rows * draft.room.grid_columns,
                            },
                            (_, index) => {
                              const row = Math.floor(
                                index / draft.room.grid_columns,
                              );
                              const column = index % draft.room.grid_columns;
                              const assignment = assignmentByCell.get(
                                `${row}:${column}`,
                              );
                              const device = assignment
                                ? deviceById.get(assignment.device_id)
                                : undefined;
                              return (
                                <FloorCell
                                  key={`${row}:${column}`}
                                  row={row}
                                  column={column}
                                  device={device}
                                  status={
                                    device
                                      ? (statusById.get(device.id) ?? null)
                                      : null
                                  }
                                  editable={editable}
                                  onInspect={setSelectedDevice}
                                />
                              );
                            },
                          )}
                        </div>
                      </div>
                    </Panel>
                    {editable && isDirty && (
                      <div className="sticky bottom-2 z-[5] mt-3 flex flex-col gap-3 rounded-xl border border-blue-200 bg-blue-50 p-3 shadow-lg dark:border-blue-900 dark:bg-blue-950/60 sm:bottom-3 sm:flex-row sm:items-center sm:justify-between">
                        <span className="flex flex-col gap-1">
                          <strong className="text-[12px] text-blue-900 dark:text-blue-200">
                            {changedCount} unsaved change{changedCount === 1 ? "" : "s"}
                          </strong>
                          <small className="text-[12px] text-blue-700 dark:text-blue-300">
                            Changes stay local until you save.
                          </small>
                        </span>
                        <div className="grid grid-cols-2 gap-2 sm:flex">
                          <Button
                            className="min-h-11 sm:min-h-0"
                            disabled={saveLayout.isPending}
                            onClick={() => {
                              setDraft(structuredClone(savedLayout));
                              setNotice("Unsaved changes discarded.");
                            }}
                          >
                            Discard
                          </Button>
                          <Button
                            className="min-h-11 bg-[var(--color-primary)] text-white hover:brightness-110 sm:min-h-0"
                            disabled={saveLayout.isPending || !layoutIsValid}
                            onClick={() => saveLayout.mutate(draft)}
                          >
                            {saveLayout.isPending ? (
                              <Loader2 size={15} className="animate-spin" />
                            ) : (
                              <Save size={15} />
                            )}
                            {saveLayout.isPending
                              ? "Saving…"
                              : "Save floor plan"}
                          </Button>
                        </div>
                      </div>
                    )}
                    {editable && draft && !layoutIsValid && (
                      <div
                        className="my-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[12px] leading-relaxed text-amber-700 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-300"
                        role="alert"
                      >
                        Rows and columns must be whole numbers from 1 to 100,
                        and every computer must fit inside the grid. Move or
                        remove computers that fall outside before saving.
                      </div>
                    )}
                    {saveLayout.isError && (
                      <div
                        className="my-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-[12px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
                        role="alert"
                      >
                        {saveLayout.error.message} Your edits are preserved.
                        Adjust the layout and try again.
                      </div>
                    )}
                  </div>
                  {editable && (
                    <UnassignedRail
                      devices={unassigned}
                      editable={editable}
                      loadingAssignments={roomAssignmentsLoading}
                      assignmentsAvailable={roomAssignmentsAvailable}
                      onInspect={setSelectedDevice}
                    />
                  )}
                </div>
                {pending.length > 0 && (
                  <div className="mt-2.5 flex items-start gap-2 text-[12px] text-[var(--color-muted)]">
                    <span className="mt-1 shrink-0">
                      <StatusDot value="PENDING" className="h-2 w-2" />
                    </span>
                    <span>
                      {pending.length} device{pending.length === 1 ? "" : "s"}{" "}
                      waiting for approval cannot be placed yet.
                    </span>
                  </div>
                )}
                {selectedDevice && (
                  <DeviceInspector
                    item={selectedDevice}
                    status={inspectorStatus}
                    coordinate={
                      inspectorAssignment
                        ? `Row ${inspectorAssignment.row + 1}, column ${inspectorAssignment.column + 1}`
                        : undefined
                    }
                    onClose={() => setSelectedDevice(null)}
                  />
                )}
              </DragDropProvider>
            )}
              </>
            )}
          </>
        )
      )}

      {pendingDiscard && (
        <div
          className="fixed inset-0 z-[110] grid place-items-end bg-slate-950/40 p-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] backdrop-blur-[2px] sm:place-items-center sm:p-4"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) setPendingDiscard(null);
          }}
        >
          <section
            className="w-full max-w-[440px] rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl ring-1 ring-[var(--color-border)] sm:p-6"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="discard-room-title"
            aria-describedby="discard-room-description"
          >
            <h2
              id="discard-room-title"
              className="text-base font-bold text-[var(--color-foreground)]"
            >
              Discard unsaved changes?
            </h2>
            <p
              id="discard-room-description"
              className="my-3 text-[13px] leading-relaxed text-[var(--color-muted)]"
            >
              You have {changedCount} unsaved floor plan change
              {changedCount === 1 ? "" : "s"}.{" "}
              {pendingDiscard.kind === "switch-room"
                ? "Switching rooms will discard them."
                : "Leaving edit mode will discard them."}
            </p>
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button
                className="min-h-11 w-full sm:min-h-0 sm:w-auto"
                onClick={() => setPendingDiscard(null)}
              >
                Keep editing
              </Button>
              <Button
                className="min-h-11 w-full bg-[var(--color-danger)] text-white hover:brightness-110 sm:min-h-0 sm:w-auto"
                onClick={() => {
                  if (pendingDiscard.kind === "switch-room") {
                    switchRoom(pendingDiscard.roomId);
                    return;
                  }
                  stopLayoutEditing();
                  setNotice("Unsaved changes discarded.");
                  setPendingDiscard(null);
                }}
              >
                {pendingDiscard.kind === "switch-room"
                  ? "Discard and switch"
                  : "Discard and exit"}
              </Button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
