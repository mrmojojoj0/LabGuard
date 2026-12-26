import { useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  ChevronRight,
  Copy,
  Gauge,
  HardDrive,
  LayoutDashboard,
  ListTree,
  Loader2,
  Lock,
  Monitor,
  Network,
  Package,
  Power,
  Radio,
  RotateCcw,
  ShieldCheck,
  Trash2,
  Unlock,
  Usb,
} from "lucide-react";
import {
  Link,
  useNavigate,
  useParams,
  useSearchParams,
} from "react-router-dom";
import { devicesApi } from "./api";
import {
  NetworkActivity,
  NetworkInterfaces,
  OperatingSystemUptime,
  SystemTelemetry,
  SystemTelemetrySummary,
} from "./SystemTelemetry";
import {
  Button,
  ComingSoon,
  PageHeader,
  Panel,
  PanelTitle,
  QueryError,
  Skeleton,
  StatusBadge,
} from "../../components/ui";
import { useAuth } from "../auth/AuthProvider";
import { canManageLabs } from "../auth/api";
import { useToast } from "../../components/Toast";
import { DeviceSoftware } from "../software/DeviceSoftware";
import { DeviceRemoteAccess } from "./DeviceRemoteAccess";
import { DeviceProcesses } from "./DeviceProcesses";
import { DeviceStorage } from "./DeviceStorage";
import { shortWindowsUsername } from "./username";
import { PeripheralActivity } from "./PeripheralActivity";
import { DeviceNetworkEvents } from "../network/DeviceNetworkEvents";
import { DeviceResourceWarnings } from "./DeviceResourceWarnings";

const tabs = [
  { label: "Overview", icon: LayoutDashboard },
  { label: "Performance", icon: Gauge },
  { label: "Storage", icon: HardDrive },
  { label: "Software", icon: Package },
  { label: "Processes", icon: ListTree },
  { label: "Network", icon: Network },
  { label: "Remote Access", icon: Monitor },
  { label: "Peripheral activity", icon: Usb },
];
const tabLabels = tabs.map((item) => item.label);

function formatRelativeTime(value: string | null | undefined): string {
  if (!value) return "Never";
  const then = new Date(value).getTime();
  if (Number.isNaN(then)) return "Unavailable";
  const seconds = Math.round((Date.now() - then) / 1000);
  if (seconds < 5) return "Just now";
  if (seconds < 60) return `${seconds} sec ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} hr ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days} day${days === 1 ? "" : "s"} ago`;
  return new Date(value).toLocaleDateString();
}

function TimeValue({
  value,
  fallback,
}: {
  value?: string | null;
  fallback: string;
}) {
  if (!value) return <>{fallback}</>;
  return (
    <span title={new Date(value).toLocaleString()}>
      {formatRelativeTime(value)}
    </span>
  );
}

export function DeviceDetailPage() {
  const { id = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedTab = searchParams.get("tab");
  const isViewOnlyRemoteAccess =
    requestedTab === "Screenshots" ||
    requestedTab === "Monitor screen" ||
    requestedTab === "Remote Screen";
  const isRemoteAccessTab =
    isViewOnlyRemoteAccess ||
    requestedTab === "Remote Desktop" ||
    requestedTab === "Remote Access";
  const initialRemoteAccessMode = isViewOnlyRemoteAccess ? "screen" : "browser";
  const initialTab =
    requestedTab === "Hardware"
      ? "Performance"
      : isRemoteAccessTab
        ? "Remote Access"
        : requestedTab;
  const [tab, setTab] = useState(
    tabLabels.includes(initialTab ?? "") ? initialTab! : "Overview",
  );
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const activeTabIndex = tabLabels.indexOf(tab);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [powerOptionsOpen, setPowerOptionsOpen] = useState(false);
  const [copiedId, setCopiedId] = useState(false);
  const { admin } = useAuth();
  const toast = useToast();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list });
  const statuses = useQuery({
    queryKey: ["device-status", id],
    queryFn: () => devicesApi.status(id),
    refetchInterval: 20_000,
  });
  const telemetry = useQuery({
    queryKey: ["telemetry", id],
    queryFn: () => devicesApi.telemetry(id),
    enabled: statuses.data?.connected === true,
    refetchInterval: statuses.data?.connected ? 10_000 : false,
  });
  const liveSnapshot = statuses.data?.connected
    ? telemetry.data?.snapshot
    : null;
  const device = devices.data?.find((d) => d.id === id);
  const connected = statuses.data?.connected === true;
  const canManage = canManageLabs(admin?.role);

  const selectTab = (nextTab: string) => {
    setTab(nextTab);
    setSearchParams(
      (current) => {
        const next = new URLSearchParams(current);
        next.set("tab", nextTab);
        return next;
      },
      { replace: true },
    );
  };

  useEffect(() => {
    const reduceMotion = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches;
    tabRefs.current[activeTabIndex]?.scrollIntoView({
      block: "nearest",
      inline: "center",
      behavior: reduceMotion ? "auto" : "smooth",
    });
  }, [activeTabIndex]);

  const deleteDevice = useMutation({
    mutationFn: () => devicesApi.remove(id),
    onSuccess: async () => {
      qc.setQueryData(["devices"], (current: typeof devices.data) =>
        current?.filter((item) => item.id !== id),
      );
      qc.removeQueries({ queryKey: ["device-status", id] });
      qc.removeQueries({ queryKey: ["telemetry", id] });
      qc.removeQueries({ queryKey: ["telemetry-history", id] });
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["devices"] }),
        qc.invalidateQueries({ queryKey: ["rooms"] }),
        qc.invalidateQueries({ queryKey: ["room-layout"] }),
        qc.invalidateQueries({ queryKey: ["statuses"] }),
        qc.invalidateQueries({ queryKey: ["telemetry-summary"] }),
        qc.invalidateQueries({ queryKey: ["audit"] }),
      ]);
      setConfirmDelete(false);
      toast(
        "Device permanently deleted. Enroll it again before it can reconnect.",
      );
      navigate("/devices", { replace: true });
    },
    onError: (error: Error) =>
      toast(`Device was not deleted. ${error.message}`, "error"),
  });
  const shutdownDevice = useMutation({
    mutationFn: () => devicesApi.shutdown(id),
    onSuccess: (result) => {
      setPowerOptionsOpen(false);
      if (result.status === "ACCEPTED") {
        toast(
          "Shutdown scheduled. Windows will begin shutting down in 60 seconds.",
        );
      } else {
        toast(
          "Shutdown was not scheduled. The device agent could not start it.",
          "error",
        );
      }
    },
    onError: (error: Error) =>
      toast(`Shutdown was not scheduled. ${error.message}`, "error"),
  });
  const restartDevice = useMutation({
    mutationFn: () => devicesApi.restart(id),
    onSuccess: (result) => {
      setPowerOptionsOpen(false);
      if (result.status === "ACCEPTED") {
        toast("Restart scheduled. Windows will restart in 60 seconds.");
      } else {
        toast(
          "Restart was not scheduled. The device agent could not start it.",
          "error",
        );
      }
    },
    onError: (error: Error) =>
      toast(`Restart was not scheduled. ${error.message}`, "error"),
  });
  const lockDevice = useMutation({
    mutationFn: () => devicesApi.lock(id),
    onSuccess: (result) => {
      if (result.status === "ACCEPTED") {
        setPowerOptionsOpen(false);
        toast("Windows workstation locked. The user must sign in to unlock it.");
      } else {
        toast("Windows workstation could not be locked.", "error");
      }
    },
    onError: (error: Error) =>
      toast(`Windows workstation could not be locked. ${error.message}`, "error"),
  });
  const unlockDevice = useMutation({
    mutationFn: () => devicesApi.unlock(id),
    onSuccess: (result) => {
      if (result.status === "ACCEPTED") {
        setPowerOptionsOpen(false);
        toast("Windows workstation unlocked.");
      } else if (result.error_code === "unlock_requires_user_authentication") {
        toast("Windows requires the user's credentials to unlock this workstation.", "error");
      } else {
        toast("Windows workstation could not be unlocked.", "error");
      }
    },
    onError: (error: Error) =>
      toast(`Windows workstation could not be unlocked. ${error.message}`, "error"),
  });

  useEffect(() => {
    const onDeleted = (event: Event) => {
      if ((event as CustomEvent<{ deviceId: string }>).detail?.deviceId !== id)
        return;
      navigate("/devices", { replace: true });
    };
    window.addEventListener("labguard:device-deleted", onDeleted);
    return () =>
      window.removeEventListener("labguard:device-deleted", onDeleted);
  }, [id, navigate]);

  useEffect(() => {
    if (!confirmDelete && !powerOptionsOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (confirmDelete && !deleteDevice.isPending) setConfirmDelete(false);
      if (
        powerOptionsOpen &&
        !shutdownDevice.isPending &&
        !restartDevice.isPending &&
        !lockDevice.isPending &&
        !unlockDevice.isPending
      )
        setPowerOptionsOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    confirmDelete,
    powerOptionsOpen,
    deleteDevice.isPending,
    shutdownDevice.isPending,
    restartDevice.isPending,
    lockDevice.isPending,
    unlockDevice.isPending,
  ]);

  const copyDeviceId = async () => {
    try {
      await navigator.clipboard.writeText(id);
      setCopiedId(true);
      toast("Device ID copied.");
      window.setTimeout(() => setCopiedId(false), 2000);
    } catch {
      toast("Device ID could not be copied.", "error");
    }
  };

  const detailRows = (rows: Array<[string, ReactNode]>) => (
    <div className="grid">
      {rows.map(([label, value], index) => {
        const unavailable =
          value === undefined ||
          value === null ||
          value === "" ||
          value === "Unavailable";
        return (
          <div
            className={`flex items-baseline justify-between gap-4 py-2.5 text-xs ${index < rows.length - 1 ? "border-b border-[var(--color-border)]" : ""}`}
            key={label}
          >
            <span className="shrink-0 text-[var(--color-muted)]">{label}</span>
            <strong
              className={`max-w-[65%] break-words text-right font-medium ${
                unavailable
                  ? "font-normal italic text-[var(--color-muted)]"
                  : "text-[var(--color-foreground)]"
              } ${label === "Device UUID" ? "font-mono text-[11px]" : ""}`}
            >
              {unavailable ? "Unavailable" : value}
            </strong>
          </div>
        );
      })}
    </div>
  );

  const permissionPanel = (message: string) => (
    <Panel>
      <div className="flex items-start gap-3 p-4">
        <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-surface-subtle)] text-[var(--color-muted)]">
          <Lock size={18} aria-hidden="true" />
        </span>
        <div>
          <p className="m-0 text-[13px] font-semibold text-[var(--color-foreground)]">
            Lab-admin access required
          </p>
          <p className="mb-0 mt-1 text-[12px] leading-relaxed text-[var(--color-muted)]">
            {message}
          </p>
        </div>
      </div>
    </Panel>
  );

  const summaryCard = (label: string, value: ReactNode, icon: ReactNode) => (
    <div className="flex items-center gap-3 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3 shadow-sm">
      <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
        {icon}
      </span>
      <div className="min-w-0">
        <p className="m-0 text-[11px] font-medium uppercase tracking-wide text-[var(--color-muted)]">
          {label}
        </p>
        <div className="mt-0.5 truncate text-[13px] font-semibold text-[var(--color-foreground)]">
          {value}
        </div>
      </div>
    </div>
  );

  return (
    <>
      <nav
        aria-label="Breadcrumb"
        className="mb-4 flex min-w-0 items-center gap-1.5 text-[12px] text-[var(--color-muted)]"
      >
        <Link
          className="shrink-0 rounded text-[var(--color-primary)] underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
          to="/devices"
        >
          Devices
        </Link>
        <ChevronRight size={14} className="shrink-0" aria-hidden="true" />
        <span
          aria-current="page"
          className="max-w-[60vw] truncate font-medium text-[var(--color-foreground)]"
          title={device?.assigned_name || device?.hostname || "Device details"}
        >
          {device?.assigned_name || device?.hostname || "Device details"}
        </span>
      </nav>
      {devices.isError && <QueryError error={devices.error} />}{" "}
      {statuses.isError && <QueryError error={statuses.error} />}
      {devices.isLoading ? (
        <div aria-label="Loading device" aria-busy="true">
          <div className="mb-5 grid gap-3">
            <div className="h-3 w-28 rounded bg-[var(--color-surface-subtle)] motion-safe:animate-pulse" />
            <div className="h-8 w-64 max-w-full rounded-lg bg-[var(--color-surface-subtle)] motion-safe:animate-pulse" />
            <div className="h-4 w-96 max-w-full rounded bg-[var(--color-surface-subtle)] motion-safe:animate-pulse" />
          </div>
          <div className="mb-5 flex gap-2 overflow-hidden rounded-2xl bg-[var(--color-surface-subtle)] p-1.5">
            {tabs.slice(0, 6).map((item) => (
              <div
                key={item.label}
                className="h-9 w-24 shrink-0 rounded-xl bg-[var(--color-surface)] motion-safe:animate-pulse"
              />
            ))}
          </div>
          <Skeleton rows={4} />
        </div>
      ) : device ? (
        <>
          <PageHeader
            eyebrow="DEVICE PROFILE"
            title={device.assigned_name || device.hostname}
            description={
              <span className="inline-flex max-w-full items-center gap-1.5">
                <span className="truncate font-mono text-[12px] text-[var(--color-muted)]">
                  {device.id}
                </span>
                <button
                  type="button"
                  onClick={() => void copyDeviceId()}
                  title="Copy device ID"
                  aria-label="Copy device ID"
                  className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-[var(--color-muted)] outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                >
                  <Copy size={13} aria-hidden="true" />
                </button>
                {copiedId && (
                  <span
                    className="text-[11px] font-medium text-[var(--color-primary)]"
                    role="status"
                  >
                    Copied
                  </span>
                )}
              </span>
            }
            action={
              <div className="flex flex-wrap items-center justify-end gap-2 max-[680px]:w-full max-[680px]:justify-start">
                <span className="inline-flex items-center gap-2">
                  {connected && (
                    <span
                      className="relative flex h-2.5 w-2.5"
                      aria-hidden="true"
                    >
                      <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-60 motion-safe:animate-ping" />
                      <span className="relative inline-flex h-2.5 w-2.5 rounded-full bg-emerald-500" />
                    </span>
                  )}
                  <StatusBadge
                    value={statuses.data?.agent_state ?? "UNKNOWN"}
                  />
                </span>
                {/* {canManage && (
                  <Button
                    className="gap-1.5 bg-[var(--color-primary)] px-3 text-xs font-semibold text-white shadow-sm motion-safe:transition hover:opacity-90"
                    onClick={() => selectTab("Remote Access")}
                  >
                    <Monitor size={14} aria-hidden="true" /> Remote Access
                  </Button>
                )} */}
                {canManage && (
                  <Button
                    className="gap-1.5 px-2 text-xs text-[var(--color-muted)] hover:text-[var(--color-foreground)] disabled:cursor-not-allowed disabled:opacity-45"
                    disabled={!connected}
                    title={
                      connected
                        ? "Power options"
                        : "Device is offline — power options are unavailable"
                    }
                    aria-label="Power options"
                    onClick={() => {
                      shutdownDevice.reset();
                      restartDevice.reset();
                      setPowerOptionsOpen(true);
                    }}
                  >
                    <Power size={14} aria-hidden="true" /> Power
                  </Button>
                )}
                {canManage && (
                  <>
                    <span
                      aria-hidden="true"
                      className="mx-1 hidden h-6 w-px bg-[var(--color-border)] sm:block"
                    />
                    <Button
                      className="gap-1.5 border-red-200 px-2 text-xs text-red-700 dark:border-red-900 dark:text-red-300"
                      onClick={() => setConfirmDelete(true)}
                    >
                      <Trash2 size={14} aria-hidden="true" /> Remove device
                    </Button>
                  </>
                )}
              </div>
            }
          />
          <div className="sticky top-0 z-20 mb-5 rounded-2xl bg-[var(--color-surface-subtle)]/90 p-0.5 shadow-sm ring-1 ring-[var(--color-border)] backdrop-blur">
            <div
              className="flex snap-x gap-1 overflow-x-auto p-1 scroll-px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
              role="tablist"
              aria-label="Device information sections"
            >
              {tabs.map((item, index) => {
                const Icon = item.icon;
                const selected = tab === item.label;
                return (
                  <button
                    type="button"
                    id={`device-tab-${index}`}
                    aria-controls="device-tabpanel"
                    role="tab"
                    aria-selected={selected}
                    tabIndex={selected ? 0 : -1}
                    className={`flex min-h-10 shrink-0 snap-start items-center gap-1.5 whitespace-nowrap rounded-xl px-3 text-xs outline-none motion-safe:transition focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)] ${
                      selected
                        ? "bg-[var(--color-primary-soft)] font-semibold text-[var(--color-primary)] shadow-sm ring-1 ring-[var(--color-primary)]"
                        : "text-[var(--color-muted)] hover:bg-[var(--color-surface)] hover:text-[var(--color-foreground)]"
                    }`}
                    onClick={() => selectTab(item.label)}
                    onKeyDown={(event) => {
                      let nextIndex: number | undefined;
                      if (event.key === "ArrowRight")
                        nextIndex = (index + 1) % tabs.length;
                      else if (event.key === "ArrowLeft")
                        nextIndex = (index - 1 + tabs.length) % tabs.length;
                      else if (event.key === "Home") nextIndex = 0;
                      else if (event.key === "End") nextIndex = tabs.length - 1;
                      if (nextIndex !== undefined) {
                        event.preventDefault();
                        selectTab(tabs[nextIndex].label);
                        tabRefs.current[nextIndex]?.focus();
                      }
                    }}
                    ref={(element) => {
                      tabRefs.current[index] = element;
                    }}
                    key={item.label}
                  >
                    <Icon size={15} aria-hidden="true" />
                    {item.label}
                  </button>
                );
              })}
            </div>
          </div>
          <section
            key={tab}
            id="device-tabpanel"
            role="tabpanel"
            aria-labelledby={`device-tab-${activeTabIndex}`}
            tabIndex={0}
            className="rounded-2xl outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
          >
            {tab === "Overview" ? (
              <div className="grid gap-4">
                <div className="grid gap-3 sm:grid-cols-2 min-[981px]:grid-cols-4">
                  {summaryCard(
                    "Connection",
                    <StatusBadge
                      value={statuses.data?.agent_state ?? "UNKNOWN"}
                    />,
                    <Radio size={19} aria-hidden="true" />,
                  )}
                  {summaryCard(
                    "Last heartbeat",
                    <TimeValue
                      value={statuses.data?.last_heartbeat_at}
                      fallback="No heartbeat recorded"
                    />,
                    <Gauge size={19} aria-hidden="true" />,
                  )}
                  {summaryCard(
                    "Agent version",
                    device.agent_version ?? "Unavailable",
                    <Package size={19} aria-hidden="true" />,
                  )}
                  {summaryCard(
                    "Enrollment",
                    device.enrollment_state,
                    <ShieldCheck size={19} aria-hidden="true" />,
                  )}
                </div>
                <div className="grid gap-4 min-[981px]:grid-cols-2">
                  <Panel>
                    <PanelTitle>Device information</PanelTitle>
                    {detailRows([
                      ["Hostname", device.hostname],
                      [
                        "Username",
                        shortWindowsUsername(
                          liveSnapshot?.operating_system.username,
                        ) ?? undefined,
                      ],
                      ["Assigned name", device.assigned_name ?? "Not assigned"],
                      ["Device UUID", device.id],
                      ["Enrollment", device.enrollment_state],
                      ["Agent version", device.agent_version ?? "Unavailable"],
                      ["Enabled", device.enabled ? "Yes" : "No"],
                    ])}
                  </Panel>
                  <Panel>
                    <PanelTitle>Connection</PanelTitle>
                    <div className="my-3 flex items-center gap-3 border-b border-[var(--color-border)] pb-3">
                      <span className="relative grid h-11 w-11 shrink-0 place-items-center rounded-2xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                        <Radio size={21} aria-hidden="true" />
                        {connected && (
                          <span
                            className="absolute -right-0.5 -top-0.5 flex h-3 w-3"
                            aria-hidden="true"
                          >
                            <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-60 motion-safe:animate-ping" />
                            <span className="relative inline-flex h-3 w-3 rounded-full border-2 border-[var(--color-surface)] bg-emerald-500" />
                          </span>
                        )}
                      </span>
                      <div className="min-w-0">
                        <StatusBadge
                          value={statuses.data?.agent_state ?? "UNKNOWN"}
                        />
                        <p className="mb-0 mt-1.5 text-[12px] text-[var(--color-muted)]">
                          {statuses.data?.network_state
                            ? `Network reachability: ${statuses.data.network_state}`
                            : "Network status unavailable"}
                        </p>
                      </div>
                    </div>
                    {detailRows([
                      [
                        "Last heartbeat",
                        <TimeValue
                          key="heartbeat"
                          value={statuses.data?.last_heartbeat_at}
                          fallback="No heartbeat recorded"
                        />,
                      ],
                      [
                        "Last seen",
                        <TimeValue
                          key="seen"
                          value={statuses.data?.last_seen_at}
                          fallback="Never connected"
                        />,
                      ],
                      [
                        "Status changed",
                        <TimeValue
                          key="changed"
                          value={statuses.data?.changed_at}
                          fallback="—"
                        />,
                      ],
                    ])}
                    <div className="mt-3 flex items-center gap-1.5 rounded-xl bg-[var(--color-primary-soft)] p-2.5 text-[12px] text-[var(--color-primary)]">
                      <ShieldCheck
                        size={15}
                        className="shrink-0"
                        aria-hidden="true"
                      />
                      Status is based on authenticated server heartbeat receipt.
                    </div>
                  </Panel>
                  <OperatingSystemUptime data={liveSnapshot} />
                  <div className="min-[981px]:col-span-2">
                    <SystemTelemetrySummary
                      data={liveSnapshot}
                      stale={telemetry.data?.stale ?? false}
                    />
                    <div className="mt-3 flex flex-wrap justify-end gap-2">
                      <Button
                        className="gap-1.5 motion-safe:transition hover:border-[var(--color-primary)] hover:text-[var(--color-primary)]"
                        onClick={() => selectTab("Performance")}
                      >
                        <Gauge size={14} aria-hidden="true" /> View performance
                      </Button>
                      <Button
                        className="gap-1.5 motion-safe:transition hover:border-[var(--color-primary)] hover:text-[var(--color-primary)]"
                        onClick={() => selectTab("Storage")}
                      >
                        <HardDrive size={14} aria-hidden="true" /> Explore
                        storage
                      </Button>
                    </div>
                  </div>
                  <div className="min-[981px]:col-span-2">
                    <DeviceResourceWarnings
                      deviceId={id}
                      snapshot={liveSnapshot}
                      showProcessMemory={
                        canManageLabs(admin?.role) &&
                        statuses.data?.connected === true
                      }
                    />
                  </div>
                </div>
              </div>
            ) : tab === "Software" ? (
              <DeviceSoftware
                id={id}
                isOnline={statuses.data?.connected === true}
              />
            ) : tab === "Performance" ? (
              <SystemTelemetry
                id={id}
                isOnline={statuses.data?.connected === true}
              />
            ) : tab === "Storage" ? (
              <DeviceStorage
                key={id}
                deviceId={id}
                isOnline={statuses.data?.connected === true}
                isSuperAdmin={admin?.role === "SUPER_ADMIN"}
              />
            ) : tab === "Network" ? (
              <div className="grid gap-4">
                <NetworkInterfaces
                  deviceId={id}
                  canRefresh={canManageLabs(admin?.role)}
                />
                <DeviceNetworkEvents deviceId={id} />
                <NetworkActivity data={liveSnapshot} deviceId={id} />
              </div>
            ) : tab === "Remote Access" ? (
              canManageLabs(admin?.role) ? (
                <DeviceRemoteAccess
                  key={id}
                  deviceId={id}
                  deviceLabel={device?.assigned_name || device?.hostname || id}
                  isOnline={statuses.data?.connected === true}
                  isSuperAdmin={admin?.role === "SUPER_ADMIN"}
                  initialMode={initialRemoteAccessMode}
                />
              ) : (
                permissionPanel("Remote access requires lab-admin access.")
              )
            ) : tab === "Processes" ? (
              canManageLabs(admin?.role) ? (
                <DeviceProcesses
                  deviceId={id}
                  totalMemoryBytes={liveSnapshot?.memory.total_bytes}
                />
              ) : (
                permissionPanel(
                  "Process inspection and termination require lab-admin access.",
                )
              )
            ) : tab === "Peripheral activity" ? (
              <PeripheralActivity
                deviceId={id}
                isOnline={statuses.data?.connected === true}
              />
            ) : (
              <ComingSoon
                title={`${tab} data isn’t available yet`}
                description="The current server API does not provide this device data. This section will become active when the corresponding backend endpoint is implemented."
              />
            )}
          </section>
        </>
      ) : (
        !devices.isLoading && (
          <Panel>
            <div className="grid place-items-center px-6 py-10 text-center">
              <span className="mb-3 grid h-12 w-12 place-items-center rounded-2xl bg-[var(--color-surface-subtle)] text-[var(--color-muted)]">
                <Monitor size={24} aria-hidden="true" />
              </span>
              <h2 className="m-0 text-[15px] font-semibold text-[var(--color-foreground)]">
                Device not found
              </h2>
              <p className="mb-5 mt-1.5 max-w-sm text-[12px] leading-relaxed text-[var(--color-muted)]">
                This device is not in the current server registry. It may have
                been removed, or the link may be out of date.
              </p>
              <Link
                to="/devices"
                className="inline-flex min-h-10 items-center gap-1.5 rounded-xl bg-[var(--color-primary)] px-4 text-xs font-semibold text-white no-underline shadow-sm motion-safe:transition hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-2"
              >
                <ArrowLeft size={14} aria-hidden="true" /> Back to devices
              </Link>
            </div>
          </Panel>
        )
      )}
      {confirmDelete && device && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/50 p-4 backdrop-blur-sm"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !deleteDevice.isPending)
              setConfirmDelete(false);
          }}
        >
          <section
            className="w-full max-w-[500px] rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl ring-1 ring-black/5"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="delete-device-title"
            aria-describedby="delete-device-description"
          >
            <span className="mb-3 grid h-11 w-11 place-items-center rounded-2xl bg-[var(--color-danger-soft)] text-[var(--color-danger)]">
              <Trash2 size={19} aria-hidden="true" />
            </span>
            <h2
              id="delete-device-title"
              className="m-0 text-lg font-bold tracking-tight text-[var(--color-foreground)]"
            >
              Delete this device permanently?
            </h2>
            <p
              id="delete-device-description"
              className="my-3 text-sm leading-relaxed text-[var(--color-muted)]"
            >
              This permanently removes{" "}
              <strong className="text-[var(--color-foreground)]">
                {device.assigned_name || device.hostname}
              </strong>{" "}
              and its device record ({device.id}). Its active connection will be
              closed and credentials revoked. To reconnect, it must be enrolled
              and approved again. This action cannot be undone.
            </p>
            {deleteDevice.isError && (
              <div
                className="mb-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
                role="alert"
              >
                Device was not deleted. {deleteDevice.error.message}
              </div>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              <Button
                autoFocus
                disabled={deleteDevice.isPending}
                onClick={() => setConfirmDelete(false)}
              >
                Cancel
              </Button>
              <Button
                className="gap-1.5 bg-[var(--color-danger)] text-white disabled:cursor-not-allowed disabled:opacity-60"
                disabled={deleteDevice.isPending}
                onClick={() => deleteDevice.mutate()}
              >
                {deleteDevice.isPending && (
                  <Loader2
                    size={14}
                    className="animate-spin"
                    aria-hidden="true"
                  />
                )}
                {deleteDevice.isPending ? "Deleting…" : "Permanently delete"}
              </Button>
            </div>
          </section>
        </div>
      )}
      {powerOptionsOpen && device && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/45 p-4 backdrop-blur-sm"
          role="presentation"
          onMouseDown={(event) => {
            if (
              event.target === event.currentTarget &&
              !shutdownDevice.isPending &&
              !restartDevice.isPending &&
              !lockDevice.isPending &&
              !unlockDevice.isPending
            )
              setPowerOptionsOpen(false);
          }}
        >
          <section
            className="w-full max-w-md rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl ring-1 ring-black/5"
            role="dialog"
            aria-modal="true"
            aria-labelledby="device-power-title"
            aria-describedby="device-power-description"
          >
            <h2
              id="device-power-title"
              className="m-0 text-base font-semibold text-[var(--color-foreground)]"
            >
              Power options
            </h2>
            <p
              id="device-power-description"
              className="mb-4 mt-1.5 text-[12px] leading-relaxed text-[var(--color-muted)]"
            >
              Choose an action for{" "}
              <strong className="text-[var(--color-foreground)]">
                {device.assigned_name || device.hostname}
              </strong>. Shutdown and restart use a 60 second delay. Lock takes effect immediately.
            </p>
            {(shutdownDevice.isError || restartDevice.isError || lockDevice.isError || unlockDevice.isError) && (
              <div
                className="mb-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
                role="alert"
              >
                {shutdownDevice.isError
                  ? `Shutdown was not scheduled. ${shutdownDevice.error.message}`
                  : restartDevice.isError
                    ? `Restart was not scheduled. ${restartDevice.error.message}`
                    : lockDevice.isError
                      ? `Windows workstation could not be locked. ${lockDevice.error.message}`
                      : `Windows workstation could not be unlocked. ${unlockDevice.error?.message}`}
              </div>
            )}
            <div className="grid gap-2">
              <button
                type="button"
                className="flex min-h-14 items-center gap-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-left outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-55"
                disabled={shutdownDevice.isPending || restartDevice.isPending || lockDevice.isPending || unlockDevice.isPending}
                onClick={() => lockDevice.mutate()}
              >
                <Lock size={17} className="text-[var(--color-muted)]" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                  <span className="block text-[12px] font-medium text-[var(--color-foreground)]">
                    Lock Windows
                  </span>
                  <span className="block text-[11px] text-[var(--color-muted)]">
                    Lock the active desktop immediately. Windows sign-in is required to unlock it.
                  </span>
                </span>
                {lockDevice.isPending ? (
                  <Loader2 size={15} className="animate-spin" aria-hidden="true" />
                ) : (
                  <ChevronRight size={15} className="text-[var(--color-muted)]" aria-hidden="true" />
                )}
              </button>
              <button
                type="button"
                className="flex min-h-14 items-center gap-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-left outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-55"
                disabled={shutdownDevice.isPending || restartDevice.isPending || lockDevice.isPending || unlockDevice.isPending}
                onClick={() => unlockDevice.mutate()}
              >
                <Unlock size={17} className="text-[var(--color-muted)]" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                  <span className="block text-[12px] font-medium text-[var(--color-foreground)]">
                    Unlock
                  </span>
                </span>
                {unlockDevice.isPending ? (
                  <Loader2 size={15} className="animate-spin" aria-hidden="true" />
                ) : (
                  <ChevronRight size={15} className="text-[var(--color-muted)]" aria-hidden="true" />
                )}
              </button>
              <button
                type="button"
                className="flex min-h-14 items-center gap-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-left outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-55"
                disabled={shutdownDevice.isPending || restartDevice.isPending || lockDevice.isPending || unlockDevice.isPending}
                onClick={() => shutdownDevice.mutate()}
              >
                <Power size={17} className="text-[var(--color-muted)]" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                  <span className="block text-[12px] font-medium text-[var(--color-foreground)]">
                    Shut down
                  </span>
                  <span className="block text-[11px] text-[var(--color-muted)]">
                    The PC will turn off after 60 seconds.
                  </span>
                </span>
                {shutdownDevice.isPending ? (
                  <Loader2 size={15} className="animate-spin" aria-hidden="true" />
                ) : (
                  <ChevronRight size={15} className="text-[var(--color-muted)]" aria-hidden="true" />
                )}
              </button>
              <button
                type="button"
                className="flex min-h-14 items-center gap-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] px-3 text-left outline-none motion-safe:transition hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] disabled:cursor-not-allowed disabled:opacity-55"
                disabled={shutdownDevice.isPending || restartDevice.isPending || lockDevice.isPending || unlockDevice.isPending}
                onClick={() => restartDevice.mutate()}
              >
                <RotateCcw size={17} className="text-[var(--color-muted)]" aria-hidden="true" />
                <span className="min-w-0 flex-1">
                  <span className="block text-[12px] font-medium text-[var(--color-foreground)]">
                    Restart
                  </span>
                  <span className="block text-[11px] text-[var(--color-muted)]">
                    The PC will restart after 60 seconds.
                  </span>
                </span>
                {restartDevice.isPending ? (
                  <Loader2 size={15} className="animate-spin" aria-hidden="true" />
                ) : (
                  <ChevronRight size={15} className="text-[var(--color-muted)]" aria-hidden="true" />
                )}
              </button>
            </div>
            <div className="mt-4 flex justify-end">
              <Button
                autoFocus
                disabled={shutdownDevice.isPending || restartDevice.isPending || lockDevice.isPending || unlockDevice.isPending}
                onClick={() => setPowerOptionsOpen(false)}
              >
                Cancel
              </Button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
