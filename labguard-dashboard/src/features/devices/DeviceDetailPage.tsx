import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronRight,
  Power,
  Radio,
  RotateCcw,
  ShieldCheck,
  Trash2,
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
import { DeviceDiagnostics } from "./DeviceDiagnostics";
import { DeviceStorage } from "./DeviceStorage";
import { shortWindowsUsername } from "./username";
import { PeripheralActivity } from "./PeripheralActivity";
import { DeviceNetworkEvents } from "../network/DeviceNetworkEvents";
import { DeviceResourceWarnings } from "./DeviceResourceWarnings";

const tabs = [
  "Overview",
  "Performance",
  "Storage",
  "Software",
  "Processes",
  "Network",
  "Remote Access",
  "Peripheral activity",
  "Diagnostics",
];
export function DeviceDetailPage() {
  const { id = "" } = useParams();
  const [searchParams] = useSearchParams();
  const requestedTab = searchParams.get("tab");
  const isViewOnlyRemoteAccess = requestedTab === "Screenshots"
    || requestedTab === "Monitor screen"
    || requestedTab === "Remote Screen";
  const isRemoteAccessTab = isViewOnlyRemoteAccess
    || requestedTab === "Remote Desktop"
    || requestedTab === "Remote Access";
  const initialRemoteAccessMode = isViewOnlyRemoteAccess ? "screen" : "browser";
  const initialTab = requestedTab === "Hardware"
    ? "Performance"
    : isRemoteAccessTab ? "Remote Access" : requestedTab;
  const [tab, setTab] = useState(
    tabs.includes(initialTab ?? "")
      ? initialTab!
      : "Overview",
  );
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const activeTabIndex = tabs.indexOf(tab);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmShutdown, setConfirmShutdown] = useState(false);
  const [confirmRestart, setConfirmRestart] = useState(false);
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
  const liveSnapshot = statuses.data?.connected ? telemetry.data?.snapshot : null;
  const device = devices.data?.find((d) => d.id === id);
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
      setConfirmShutdown(false);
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
      setConfirmRestart(false);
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
  const detailRows = (rows: Array<[string, string | undefined]>) => (
    <div className="grid">
      {rows.map(([label, value], index) => (
        <div
          className={`flex justify-between gap-3 py-2.5 text-xs ${index < rows.length - 1 ? "border-b border-[var(--color-border)]" : ""}`}
          key={label}
        >
          <span className="text-[var(--color-muted)]">{label}</span>
          <strong className="max-w-[65%] break-words text-right text-[var(--color-foreground)]">
            {value || "Unavailable"}
          </strong>
        </div>
      ))}
    </div>
  );
  return (
    <>
      <div className="mb-4 flex items-center gap-2 text-[12px] text-[var(--color-muted)]">
        <Link className="text-[var(--color-primary)]" to="/devices">
          Devices
        </Link>
        <ChevronRight size={14} />
        <span>
          {device?.assigned_name || device?.hostname || "Device details"}
        </span>
      </div>
      {devices.isError && <QueryError error={devices.error} />}{" "}
      {statuses.isError && <QueryError error={statuses.error} />}
      {devices.isLoading ? (
        <Skeleton rows={2} />
      ) : device ? (
        <>
          <PageHeader
            eyebrow="DEVICE PROFILE"
            title={device.assigned_name || device.hostname}
            description={
              <span className="font-mono text-[12px] text-[var(--color-muted)]">
                {device.id}
              </span>
            }
            action={
              <div className="flex flex-wrap items-center justify-end gap-2 max-[680px]:w-full max-[680px]:justify-start">
                <StatusBadge value={statuses.data?.agent_state ?? "UNKNOWN"} />
                {canManageLabs(admin?.role) && (
                  <Button
                    className="gap-1.5 border-red-200 px-2 text-xs text-red-700 dark:border-red-900 dark:text-red-300"
                    onClick={() => setConfirmShutdown(true)}
                  >
                    <Power size={14} /> Shut down
                  </Button>
                )}
                {canManageLabs(admin?.role) && (
                  <Button
                    className="gap-1.5 border-amber-200 px-2 text-xs text-amber-700 dark:border-amber-900 dark:text-amber-300"
                    onClick={() => setConfirmRestart(true)}
                  >
                    <RotateCcw size={14} /> Restart
                  </Button>
                )}
                {canManageLabs(admin?.role) && (
                  <Button
                    className="gap-1.5 border-red-200 px-2 text-xs text-red-700 dark:border-red-900 dark:text-red-300"
                    onClick={() => setConfirmDelete(true)}
                  >
                    <Trash2 size={14} /> Remove device
                  </Button>
                )}
              </div>
            }
          />
          <div
            className="mb-5 flex gap-1 overflow-x-auto border-b border-[var(--color-border)]"
            role="tablist"
            aria-label="Device information sections"
          >
            {tabs.map((item, index) => (
              <button
                type="button"
                id={`device-tab-${index}`}
                aria-controls="device-tabpanel"
                role="tab"
                aria-selected={tab === item}
                tabIndex={tab === item ? 0 : -1}
                className={`min-h-11 whitespace-nowrap border-0 border-b-2 bg-transparent px-3 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-primary)] ${tab === item ? "border-[var(--color-primary)] font-semibold text-[var(--color-primary)]" : "border-transparent text-[var(--color-muted)] hover:text-[var(--color-foreground)]"}`}
                onClick={() => setTab(item)}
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
                    setTab(tabs[nextIndex]);
                    tabRefs.current[nextIndex]?.focus();
                  }
                }}
                ref={(element) => {
                  tabRefs.current[index] = element;
                }}
                key={item}
              >
                {item}
              </button>
            ))}
          </div>
          <section
            id="device-tabpanel"
            role="tabpanel"
            aria-labelledby={`device-tab-${activeTabIndex}`}
            tabIndex={0}
            className="outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
          >
            {tab === "Overview" ? (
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
                    <span className="grid h-10 w-10 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                      <Radio size={20} />
                    </span>
                    <div>
                      <StatusBadge
                        value={statuses.data?.agent_state ?? "UNKNOWN"}
                      />
                      <p className="mt-1.5 text-[12px] text-[var(--color-muted)]">
                        {statuses.data?.network_state
                          ? `Network reachability: ${statuses.data.network_state}`
                          : "Network status unavailable"}
                      </p>
                    </div>
                  </div>
                  {detailRows([
                    [
                      "Last heartbeat",
                      statuses.data?.last_heartbeat_at
                        ? new Date(
                            statuses.data.last_heartbeat_at,
                          ).toLocaleString()
                        : "No heartbeat recorded",
                    ],
                    [
                      "Last seen",
                      statuses.data?.last_seen_at
                        ? new Date(statuses.data.last_seen_at).toLocaleString()
                        : "Never connected",
                    ],
                    [
                      "Status changed",
                      statuses.data?.changed_at
                        ? new Date(statuses.data.changed_at).toLocaleString()
                        : "—",
                    ],
                  ])}
                  <div className="mt-3 flex items-center gap-1.5 rounded-lg bg-[var(--color-primary-soft)] p-2.5 text-[12px] text-[var(--color-primary)]">
                    <ShieldCheck size={15} /> Status is based on authenticated
                    server heartbeat receipt.
                  </div>
                </Panel>
                <OperatingSystemUptime data={liveSnapshot} />
                <div className="min-[981px]:col-span-2">
                  <SystemTelemetrySummary
                    data={liveSnapshot}
                    stale={telemetry.data?.stale ?? false}
                  />
                  <div className="mt-2 flex flex-wrap justify-end gap-2">
                    <Button onClick={() => setTab("Performance")}>
                      View performance
                    </Button>
                    <Button onClick={() => setTab("Storage")}>
                      Explore storage
                    </Button>
                  </div>
                </div>
                <div className="min-[981px]:col-span-2">
                  <DeviceResourceWarnings
                    deviceId={id}
                    snapshot={liveSnapshot}
                    showProcessMemory={canManageLabs(admin?.role) && statuses.data?.connected === true}
                  />
                </div>
              </div>
            ) : tab === "Software" ? (
              <DeviceSoftware id={id} isOnline={statuses.data?.connected === true} />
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
                <NetworkActivity
                  data={liveSnapshot}
                  deviceId={id}
                />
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
                <Panel>
                  <p className="p-4 text-[12px] text-[var(--color-muted)]">
                    Remote access requires lab-admin access.
                  </p>
                </Panel>
              )
            ) : tab === "Processes" ? (
              canManageLabs(admin?.role) ? (
                <DeviceProcesses
                  deviceId={id}
                  totalMemoryBytes={
                    liveSnapshot?.memory.total_bytes
                  }
                />
              ) : (
                <Panel>
                  <p className="p-4 text-[12px] text-[var(--color-muted)]">
                    Process inspection and termination require lab-admin access.
                  </p>
                </Panel>
              )
            ) : tab === "Peripheral activity" ? (
              <PeripheralActivity deviceId={id} isOnline={statuses.data?.connected === true} />
            ) : tab === "Diagnostics" ? (
              canManageLabs(admin?.role) ? (
                <DeviceDiagnostics
                  key={id}
                  deviceId={id}
                  isOnline={statuses.data?.connected === true}
                  snapshot={liveSnapshot}
                  snapshotStale={telemetry.data?.stale ?? true}
                  refreshSnapshot={async () => {
                    const result = await telemetry.refetch();
                    if (result.isError) throw result.error;
                  }}
                  canRunSession0TabProbe={admin?.role === "SUPER_ADMIN"}
                />
              ) : (
                <Panel>
                  <p className="p-4 text-[12px] text-[var(--color-muted)]">
                    Device diagnostics require lab-admin access.
                  </p>
                </Panel>
              )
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
            <div className="p-6 text-center text-[11px] text-[var(--color-muted)]">
              Device not found in the current server registry.
            </div>
          </Panel>
        )
      )}
      {confirmDelete && device && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/40 p-4"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && !deleteDevice.isPending)
              setConfirmDelete(false);
          }}
        >
          <section
            className="w-full max-w-[500px] rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="delete-device-title"
            aria-describedby="delete-device-description"
          >
            <span className="mb-3 grid h-10 w-10 place-items-center rounded-xl bg-[var(--color-danger-soft)] text-[var(--color-danger)]">
              <Trash2 size={18} />
            </span>
            <h2
              id="delete-device-title"
              className="text-lg font-bold text-[var(--color-foreground)]"
            >
              Delete this device permanently?
            </h2>
            <p
              id="delete-device-description"
              className="my-3 text-sm leading-relaxed text-[var(--color-muted)]"
            >
              This permanently removes{" "}
              <strong>{device.assigned_name || device.hostname}</strong> and its
              device record ({device.id}). Its active connection will be closed
              and credentials revoked. To reconnect, it must be enrolled and
              approved again. This action cannot be undone.
            </p>
            {deleteDevice.isError && (
              <div
                className="mb-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
                role="alert"
              >
                Device was not deleted. {deleteDevice.error.message}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button
                disabled={deleteDevice.isPending}
                onClick={() => setConfirmDelete(false)}
              >
                Cancel
              </Button>
              <Button
                className="bg-[var(--color-danger)] text-white"
                disabled={deleteDevice.isPending}
                onClick={() => deleteDevice.mutate()}
              >
                {deleteDevice.isPending ? "Deleting…" : "Permanently delete"}
              </Button>
            </div>
          </section>
        </div>
      )}
      {confirmShutdown && device && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/40 p-4"
          role="presentation"
          onMouseDown={(event) => {
            if (
              event.target === event.currentTarget &&
              !shutdownDevice.isPending
            )
              setConfirmShutdown(false);
          }}
        >
          <section
            className="w-full max-w-[500px] rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="shutdown-device-title"
            aria-describedby="shutdown-device-description"
          >
            <span className="mb-3 grid h-10 w-10 place-items-center rounded-xl bg-[var(--color-danger-soft)] text-[var(--color-danger)]">
              <Power size={18} />
            </span>
            <h2
              id="shutdown-device-title"
              className="text-lg font-bold text-[var(--color-foreground)]"
            >
              Shut down this PC?
            </h2>
            <p
              id="shutdown-device-description"
              className="my-3 text-sm leading-relaxed text-[var(--color-muted)]"
            >
              This will schedule{" "}
              <strong>{device.assigned_name || device.hostname}</strong> to shut
              down in 60 seconds. Save any open work. Windows will not
              force-close applications.
            </p>
            {shutdownDevice.isError && (
              <div
                className="mb-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
                role="alert"
              >
                Shutdown was not scheduled. {shutdownDevice.error.message}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button
                disabled={shutdownDevice.isPending}
                onClick={() => setConfirmShutdown(false)}
              >
                Cancel
              </Button>
              <Button
                className="bg-[var(--color-danger)] text-white"
                disabled={shutdownDevice.isPending}
                onClick={() => shutdownDevice.mutate()}
              >
                {shutdownDevice.isPending ? "Requesting…" : "Shut down PC"}
              </Button>
            </div>
          </section>
        </div>
      )}
      {confirmRestart && device && (
        <div
          className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/40 p-4"
          role="presentation"
          onMouseDown={(event) => {
            if (
              event.target === event.currentTarget &&
              !restartDevice.isPending
            )
              setConfirmRestart(false);
          }}
        >
          <section
            className="w-full max-w-[500px] rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-6 shadow-2xl"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="restart-device-title"
            aria-describedby="restart-device-description"
          >
            <span className="mb-3 grid h-10 w-10 place-items-center rounded-xl bg-amber-100 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300">
              <RotateCcw size={18} />
            </span>
            <h2
              id="restart-device-title"
              className="text-lg font-bold text-[var(--color-foreground)]"
            >
              Restart this PC?
            </h2>
            <p
              id="restart-device-description"
              className="my-3 text-sm leading-relaxed text-[var(--color-muted)]"
            >
              This will restart{" "}
              <strong>{device.assigned_name || device.hostname}</strong> in 60
              seconds. Save any open work. Windows will not force-close
              applications.
            </p>
            {restartDevice.isError && (
              <div
                className="mb-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-[11px] text-red-700 dark:border-red-900 dark:bg-red-950/30 dark:text-red-300"
                role="alert"
              >
                Restart was not scheduled. {restartDevice.error.message}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button
                disabled={restartDevice.isPending}
                onClick={() => setConfirmRestart(false)}
              >
                Cancel
              </Button>
              <Button
                className="bg-amber-600 text-white hover:bg-amber-700"
                disabled={restartDevice.isPending}
                onClick={() => restartDevice.mutate()}
              >
                {restartDevice.isPending ? "Requesting…" : "Restart PC"}
              </Button>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
