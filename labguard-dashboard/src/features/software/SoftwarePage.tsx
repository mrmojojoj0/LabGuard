import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  HelpCircle,
  Loader2,
  Monitor,
  Package,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { softwareApi } from "./api";
import { devicesApi } from "../devices/api";
import type { SoftwareAggregate, SoftwareItem, SoftwareJob } from "../../lib/types";
import { Empty, Loading, PageHeader, Panel, PanelTitle, QueryError, Button } from "../../components/ui";
import { canBulkSafelyUninstall } from "./InventoryUninstallAction";
import { useAuth } from "../auth/AuthProvider";
import { canManageLabs } from "../auth/api";
import { useToast } from "../../components/Toast";
import { InventoryUninstallAction } from "./InventoryUninstallAction";
import { SoftwareJobCancelButton } from "./SoftwareJobCancelButton";

const TERMINAL_JOB_STATES = new Set(["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"]);
const ACTIVE_JOB_STATES = new Set(["PENDING", "DISPATCHED", "RUNNING"]);
const delay = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));

const selectClass =
  "h-9 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 text-[12px] text-[var(--color-foreground)] shadow-sm outline-none motion-safe:transition-colors hover:border-[var(--color-primary)] focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary)]";
const badgeClass =
  "inline-flex items-center rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 text-[11px] font-medium text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]";
const focusRingClass =
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1";

export function SoftwarePage() {
  const qc = useQueryClient();
  const { admin } = useAuth();
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [publisher, setPublisher] = useState("");
  const [source, setSource] = useState("");
  const [scope, setScope] = useState("");
  const [version, setVersion] = useState("");
  const [deviceId, setDeviceId] = useState("");
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Pick<SoftwareAggregate, "software_key" | "name" | "publisher"> | null>(null);
  const [selectedInstallations, setSelectedInstallations] = useState<Set<string>>(new Set());
  const [confirmBulkUninstall, setConfirmBulkUninstall] = useState(false);
  const [bulkRunning, setBulkRunning] = useState(false);
  const [bulkProgress, setBulkProgress] = useState<{ index: number; total: number; name: string } | null>(null);
  const [activeBulkJob, setActiveBulkJob] = useState<SoftwareJob | null>(null);
  const cancelButtonRef = useRef<HTMLSpanElement>(null);
  const summary = useQuery({ queryKey: ["software-summary"], queryFn: softwareApi.summary });
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list });
  const result = useQuery({
    queryKey: ["software", search, publisher, source, scope, version, deviceId, page],
    queryFn: () => softwareApi.list({ search, publisher, source, installation_scope: scope, version, device_id: deviceId, offset: page * 50, limit: 50 }),
  });
  const installations = useQuery({
    queryKey: ["software-installations", selected?.software_key],
    queryFn: () => softwareApi.installations(selected!.software_key),
    enabled: Boolean(selected),
  });
  const resetPage = (setter: (value: string) => void) => (value: string) => { setter(value); setPage(0); };
  const activeFilterCount = [search, publisher, source, scope, version, deviceId].filter(Boolean).length;
  const clearFilters = () => {
    setSearch("");
    setPublisher("");
    setSource("");
    setScope("");
    setVersion("");
    setDeviceId("");
    setPage(0);
  };
  const installationItems = installations.data?.items ?? [];
  const isSupportedUninstall = (item: SoftwareItem) => canBulkSafelyUninstall(item);
  const supportedInstallations = installationItems.filter(isSupportedUninstall);
  const chosenInstallations = installationItems.filter((item) => selectedInstallations.has(item.id) && isSupportedUninstall(item));
  const allInstallationsSelected = supportedInstallations.length > 0 && supportedInstallations.every((item) => selectedInstallations.has(item.id));
  const toggleInstallations = () => setSelectedInstallations(allInstallationsSelected
    ? new Set()
    : new Set(supportedInstallations.map((item) => item.id)));
  const toggleInstallation = (item: SoftwareItem) => setSelectedInstallations((current) => {
    const next = new Set(current);
    if (next.has(item.id)) next.delete(item.id);
    else if (isSupportedUninstall(item)) next.add(item.id);
    return next;
  });
  const runBulkUninstall = async () => {
    if (!chosenInstallations.length || bulkRunning) return;
    setBulkRunning(true);
    setConfirmBulkUninstall(false);
    const failures: string[] = [];
    let completed = 0;
    let stoppedEarly = false;
    try {
      for (const [index, item] of chosenInstallations.entries()) {
        const deviceName = item.device_name || item.hostname || item.device_id;
        setBulkProgress({ index: index + 1, total: chosenInstallations.length, name: `${item.name} · ${deviceName}` });
        try {
          const queueDeadline = Date.now() + 30 * 60 * 1000;
          while (true) {
            const page = await softwareApi.jobs(item.device_id);
            if (!page.items.some((job) => ACTIVE_JOB_STATES.has(job.status))) break;
            if (Date.now() >= queueDeadline) throw new Error(`A software job is still active on ${deviceName}; bulk uninstall stopped.`);
            await delay(2000);
          }
          const created = await softwareApi.createJob(item.device_id, {
            action: "UNINSTALL",
            inventory_item_id: item.id,
          });
          setActiveBulkJob(created);
          const deadline = Math.min(new Date(created.expires_at).getTime() + 60_000, Date.now() + 31 * 60 * 1000);
          let finishedJob: Awaited<ReturnType<typeof softwareApi.jobs>>["items"][number] | undefined;
          while (Date.now() < deadline) {
            const page = await softwareApi.jobs(item.device_id);
            finishedJob = page.items.find((job) => job.id === created.id);
            if (finishedJob && TERMINAL_JOB_STATES.has(finishedJob.status)) break;
            await delay(2000);
          }
          if (!finishedJob || !TERMINAL_JOB_STATES.has(finishedJob.status)) {
            failures.push(`${item.name} (${deviceName}): timed out waiting for agent`);
            stoppedEarly = true;
            break;
          }
          if (finishedJob.status === "SUCCEEDED") completed += 1;
          else {
            failures.push(`${item.name} (${deviceName}): ${finishedJob.error_message || finishedJob.result_code || finishedJob.status}${finishedJob.result_summary && finishedJob.result_summary !== finishedJob.error_message ? ` · ${finishedJob.result_summary}` : ""}`);
            if (finishedJob.status === "CANCELLED") { stoppedEarly = true; break; }
          }
          setActiveBulkJob(null);
        } catch (error) {
          const message = error instanceof Error ? error.message : "request failed";
          failures.push(`${item.name} (${deviceName}): ${message}`);
          if (message.includes("still active")) { stoppedEarly = true; break; }
        }
      }
    } finally {
      setBulkRunning(false);
      setBulkProgress(null);
      setActiveBulkJob(null);
      setSelectedInstallations(new Set());
      void qc.invalidateQueries({ queryKey: ["software-installations", selected?.software_key] });
      void qc.invalidateQueries({ queryKey: ["software"] });
      void qc.invalidateQueries({ queryKey: ["software-jobs"] });
      for (const item of chosenInstallations) void qc.invalidateQueries({ queryKey: ["software-jobs", item.device_id] });
      if (failures.length) toast(`Bulk uninstall finished: ${completed}/${chosenInstallations.length} removed. ${stoppedEarly ? "Stopped because a job did not finish." : `${failures.length} failed.`} ${failures.slice(0, 3).join("; ")}`, "error");
      else toast(`Bulk uninstall finished: ${completed}/${chosenInstallations.length} removed.`);
    }
  };

  // Escape closes the confirmation dialog first, then the installations drawer.
  useEffect(() => {
    if (!selected && !confirmBulkUninstall) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (confirmBulkUninstall) setConfirmBulkUninstall(false);
      else {
        setSelected(null);
        setSelectedInstallations(new Set());
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [confirmBulkUninstall, selected]);

  // Default focus to the safe action when the confirmation dialog opens.
  useEffect(() => {
    if (confirmBulkUninstall) cancelButtonRef.current?.querySelector("button")?.focus();
  }, [confirmBulkUninstall]);

  const stats = [
    { label: "Unique applications", value: summary.data?.unique_applications, Icon: Package, warn: false },
    { label: "Installations", value: summary.data?.total_installations, Icon: Monitor, warn: false },
    { label: "Devices reporting", value: summary.data?.devices_with_successful_inventory, Icon: CheckCircle2, warn: false },
    { label: "Stale inventories", value: summary.data?.stale_devices, Icon: AlertTriangle, warn: (summary.data?.stale_devices ?? 0) > 0 },
    { label: "Never reported", value: summary.data?.never_reported_devices, Icon: HelpCircle, warn: (summary.data?.never_reported_devices ?? 0) > 0 },
  ];
  const bulkPercent = bulkProgress ? Math.round((bulkProgress.index / bulkProgress.total) * 100) : 0;

  return <>
    <PageHeader eyebrow="MONITORING" title="Software Inventory" description="Read-only inventory reported by enrolled Windows devices." />
    {summary.isError && <QueryError error={summary.error} />}
    <div className="mb-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
      {stats.map(({ label, value, Icon, warn }) => (
        <Panel key={label} className={warn ? "border-[var(--color-warning)] bg-[var(--color-warning-soft)]" : undefined}>
          <div className="flex items-start justify-between gap-2">
            <p className="m-0 text-[12px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">{label}</p>
            <span
              className={`grid h-8 w-8 shrink-0 place-items-center rounded-lg ${warn ? "bg-[var(--color-surface)] text-[var(--color-warning)] ring-1 ring-[var(--color-warning)]" : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"}`}
              aria-hidden="true"
            >
              <Icon size={16} />
            </span>
          </div>
          <strong className={`mt-2 block text-2xl ${warn ? "text-[var(--color-warning)]" : "text-[var(--color-foreground)]"}`}>{value ?? "—"}</strong>
        </Panel>
      ))}
    </div>
    <Panel className="mb-4">
      <PanelTitle>Most commonly installed <span className="text-[12px] font-normal text-[var(--color-muted)]">· {summary.data?.collecting_devices ?? 0} collecting · {summary.data?.partial_devices ?? 0} partial</span></PanelTitle>
      <div className="mt-3 flex flex-wrap gap-2 p-1">
        {summary.data?.most_common.map((item) => {
          const isSelected = selected?.software_key === item.software_key;
          return (
            <button
              key={item.software_key}
              aria-pressed={isSelected}
              className={`rounded-xl border px-3 py-2 text-left shadow-sm motion-safe:transition hover:shadow focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${isSelected ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] ring-1 ring-[var(--color-primary)]" : "border-[var(--color-border)] bg-[var(--color-surface-subtle)] hover:border-[var(--color-primary)] hover:bg-[var(--color-surface)]"}`}
              onClick={() => { setSelectedInstallations(new Set()); setSelected(item); }}
            >
              <strong className="block text-[12px] text-[var(--color-foreground)]">{item.name}</strong>
              <span className="text-[12px] text-[var(--color-muted)]">{item.installation_count} installations on {item.device_count} devices</span>
            </button>
          );
        })}
      </div>
    </Panel>
    <Panel>
      <PanelTitle>Installed applications <span className="text-[12px] font-normal text-[var(--color-muted)]">{result.data?.total ?? 0} matching applications</span></PanelTitle>
      <div className="my-4 flex flex-wrap items-end gap-3">
        <label className="grid min-w-52 flex-1 gap-1.5 text-[11px] font-semibold text-[var(--color-foreground)]">
          Search
          <span className="flex h-9 items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 shadow-sm motion-safe:transition-colors hover:border-[var(--color-primary)] focus-within:border-[var(--color-primary)] focus-within:ring-2 focus-within:ring-[var(--color-primary)]">
            <Search size={14} className="shrink-0 text-[var(--color-muted)]" aria-hidden="true" />
            <input className="w-full bg-transparent text-[12px] font-normal text-[var(--color-foreground)] outline-none" placeholder="Search app or publisher" value={search} onChange={(e) => resetPage(setSearch)(e.target.value)} />
          </span>
        </label>
        <label className="grid gap-1.5 text-[11px] font-semibold text-[var(--color-foreground)]">
          Publisher
          <input className={selectClass} placeholder="Publisher" aria-label="Filter publisher" value={publisher} onChange={(e) => resetPage(setPublisher)(e.target.value)} />
        </label>
        <label className="grid gap-1.5 text-[11px] font-semibold text-[var(--color-foreground)]">
          Version
          <input className={selectClass} placeholder="Version" aria-label="Filter version" value={version} onChange={(e) => resetPage(setVersion)(e.target.value)} />
        </label>
        <label className="grid gap-1.5 text-[11px] font-semibold text-[var(--color-foreground)]">
          Source
          <select className={selectClass} aria-label="Filter source" value={source} onChange={(e) => resetPage(setSource)(e.target.value)}><option value="">All sources</option><option value="WINDOWS_REGISTRY">Windows registry</option><option value="WINGET">winget</option></select>
        </label>
        <label className="grid gap-1.5 text-[11px] font-semibold text-[var(--color-foreground)]">
          Scope
          <select className={selectClass} aria-label="Filter scope" value={scope} onChange={(e) => resetPage(setScope)(e.target.value)}><option value="">All scopes</option><option value="MACHINE">Machine</option><option value="USER">User</option><option value="UNKNOWN">Unknown</option></select>
        </label>
        <label className="grid gap-1.5 text-[11px] font-semibold text-[var(--color-foreground)]">
          Device
          <select className={selectClass} aria-label="Filter device" value={deviceId} onChange={(e) => resetPage(setDeviceId)(e.target.value)}><option value="">All devices</option>{devices.data?.map((device) => <option value={device.id} key={device.id}>{device.assigned_name || device.hostname}</option>)}</select>
        </label>
        {activeFilterCount > 0 && (
          <button
            type="button"
            className={`inline-flex h-9 items-center gap-1.5 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 text-[12px] font-semibold text-[var(--color-foreground)] shadow-sm motion-safe:transition-colors hover:border-[var(--color-primary)] hover:text-[var(--color-primary)] ${focusRingClass}`}
            onClick={clearFilters}
          >
            <X size={13} aria-hidden="true" />
            Clear filters
            <span className="grid h-5 min-w-5 place-items-center rounded-full bg-[var(--color-primary)] px-1 text-[11px] font-bold text-white">{activeFilterCount}</span>
          </button>
        )}
      </div>
      {result.isError && <QueryError error={result.error} />}
      {result.isLoading ? <Loading label="Loading software inventory…" /> : !result.data?.items.length ? <Empty title="No software inventory found" detail="Try changing the filters or wait for an enrolled device to report inventory." /> : <>
        <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-1">
          <div className="max-h-[70vh] overflow-auto scroll-px-1 scroll-py-1 rounded-lg">
            <table className="w-full min-w-[680px] text-left text-[12px]">
              <thead>
                <tr className="text-[var(--color-muted)]">
                  {["Application", "Publisher", "Installations", "Source"].map((label) => (
                    <th className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-3 py-2.5 font-semibold" key={label}>{label}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.data.items.map((item) => (
                  <tr className="border-b border-[var(--color-border)] motion-safe:transition-colors last:border-0 hover:bg-[var(--color-surface-subtle)]" key={item.software_key}>
                    <td className="px-3 py-3">
                      <span className="flex items-center gap-2.5">
                        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true"><Package size={14} /></span>
                        <button className={`rounded text-left font-semibold text-[var(--color-primary)] hover:underline ${focusRingClass}`} onClick={() => { setSelectedInstallations(new Set()); setSelected(item); }}>{item.name}</button>
                      </span>
                    </td>
                    <td className="px-3 py-3 text-[var(--color-muted)]">{item.publisher ?? "—"}</td>
                    <td className="px-3 py-3 text-[var(--color-foreground)]">
                      <span className="inline-flex items-center gap-2">
                        <span className="inline-flex min-w-7 items-center justify-center rounded-full bg-[var(--color-primary-soft)] px-2 py-0.5 text-[11px] font-bold text-[var(--color-primary)] ring-1 ring-inset ring-[var(--color-border)]">{item.installation_count}</span>
                        <span className="text-[var(--color-muted)]">on {item.device_count} devices</span>
                      </span>
                    </td>
                    <td className="px-3 py-3"><span className={badgeClass}>{item.source}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-[12px] text-[var(--color-muted)]">
          <span>Showing {result.data.total === 0 ? 0 : page * 50 + 1}–{Math.min(result.data.total, (page + 1) * 50)} of {result.data.total} · Page {page + 1} of {Math.max(1, Math.ceil(result.data.total / 50))}</span>
          <div className="flex gap-2">
            <button className={`${selectClass} inline-flex items-center gap-1 font-semibold disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:border-[var(--color-border)]`} disabled={!page} onClick={() => setPage(page - 1)}><ChevronLeft size={14} aria-hidden="true" />Previous</button>
            <button className={`${selectClass} inline-flex items-center gap-1 font-semibold disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:border-[var(--color-border)]`} disabled={(page + 1) * 50 >= result.data.total} onClick={() => setPage(page + 1)}>Next<ChevronRight size={14} aria-hidden="true" /></button>
          </div>
        </div>
      </>}
    </Panel>
    {selected && (
      <div className="fixed inset-0 z-50 flex justify-end bg-slate-950/40 backdrop-blur-sm" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) setSelected(null); }}>
        <aside className="h-full w-full max-w-xl overflow-y-auto scroll-py-1 border-l border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" aria-label={`${selected.name} installations`}>
          <div className="flex items-start justify-between gap-3">
            <div className="flex min-w-0 items-start gap-3">
              <span className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true"><Package size={20} /></span>
              <div className="min-w-0">
                <p className="m-0 text-[12px] font-bold uppercase tracking-wider text-[var(--color-muted)]">APPLICATION</p>
                <h2 className="my-1 break-words text-xl font-bold text-[var(--color-foreground)]">{selected.name}</h2>
                <p className="m-0 text-[12px] text-[var(--color-muted)]">{selected.publisher ?? "Publisher unavailable"}</p>
              </div>
            </div>
            <button className={`shrink-0 rounded-lg p-2 text-[var(--color-muted)] motion-safe:transition-colors hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] ${focusRingClass}`} aria-label="Close installations" onClick={() => { setSelected(null); setSelectedInstallations(new Set()); }}><X size={18} /></button>
          </div>
          <div className="mt-6 flex flex-wrap items-center justify-between gap-2 border-b border-[var(--color-border)] pb-3">
            <h3 className="m-0 text-xs font-bold text-[var(--color-foreground)]">Installed on</h3>
            {canManageLabs(admin?.role) && (
              <div className="flex flex-wrap gap-2">
                <Button className={focusRingClass} disabled={!supportedInstallations.length || bulkRunning} onClick={toggleInstallations}>{allInstallationsSelected ? "Clear selection" : "Select supported"}</Button>
                <Button className={`border-[var(--color-danger)] bg-[var(--color-danger-soft)] font-semibold text-[var(--color-danger)] motion-safe:transition hover:opacity-90 ${focusRingClass}`} disabled={!chosenInstallations.length || bulkRunning} onClick={() => setConfirmBulkUninstall(true)}>
                  <Trash2 size={13} aria-hidden="true" />
                  Uninstall selected
                  <span className="grid h-5 min-w-5 place-items-center rounded-full bg-[var(--color-danger)] px-1 text-[11px] font-bold text-white">{chosenInstallations.length}</span>
                </Button>
              </div>
            )}
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg bg-[var(--color-surface-subtle)] px-3 py-2 text-[12px] text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]" role="status">
            <span><strong className="text-[var(--color-foreground)]">{installationItems.length}</strong> installations</span>
            <span><strong className="text-[var(--color-foreground)]">{supportedInstallations.length}</strong> supported for bulk uninstall</span>
            {canManageLabs(admin?.role) && <span><strong className="text-[var(--color-primary)]">{chosenInstallations.length}</strong> selected</span>}
          </div>
          {bulkProgress && (
            <div className="my-3 rounded-xl border border-[var(--color-warning)] bg-[var(--color-warning-soft)] p-3 text-[12px] text-[var(--color-foreground)]" role="status">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-2">
                  <Loader2 size={14} className="shrink-0 text-[var(--color-warning)] motion-safe:animate-spin" aria-hidden="true" />
                  <span>Uninstalling {bulkProgress.index} of {bulkProgress.total}: <strong>{bulkProgress.name}</strong>. Please keep this panel open.</span>
                </span>
                {activeBulkJob && <SoftwareJobCancelButton job={activeBulkJob} />}
              </div>
              <div className="mt-2.5 flex items-center gap-2">
                <div className="h-2 flex-1 overflow-hidden rounded-full bg-[var(--color-surface)] ring-1 ring-inset ring-[var(--color-border)]" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={bulkPercent} aria-label="Bulk uninstall progress">
                  <div className="h-full rounded-full bg-[var(--color-warning)] motion-safe:transition-all motion-safe:duration-500" style={{ width: `${bulkPercent}%` }} />
                </div>
                <span className="shrink-0 font-bold text-[var(--color-warning)]">{bulkPercent}%</span>
              </div>
            </div>
          )}
          {installations.isError && <QueryError error={installations.error} />}
          {installations.isLoading ? <Loading label="Loading device installations…" /> : !installationItems.length ? (
            !installations.isError && <Empty title="No installations reported" detail="No devices currently report this application as installed." />
          ) : (
            <div className="mt-3 space-y-2 p-1">
              {installationItems.map((item) => {
                const supported = isSupportedUninstall(item);
                const isChecked = selectedInstallations.has(item.id);
                return (
                  <div
                    className={`flex items-center gap-3 rounded-xl border p-3 shadow-sm motion-safe:transition-colors ${isChecked ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)] ring-1 ring-[var(--color-primary)]" : "border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"}`}
                    key={item.id}
                  >
                    {canManageLabs(admin?.role) && (
                      <input
                        aria-label={`Select ${item.name} on ${item.device_name || item.hostname || item.device_id}`}
                        type="checkbox"
                        className={`h-4 w-4 shrink-0 cursor-pointer accent-[var(--color-primary)] disabled:cursor-not-allowed ${focusRingClass}`}
                        disabled={!supported || bulkRunning}
                        checked={isChecked}
                        onChange={() => toggleInstallation(item)}
                      />
                    )}
                    <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[var(--color-surface-subtle)] text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]" aria-hidden="true"><Monitor size={16} /></span>
                    <div className="min-w-0 flex-1">
                      <strong className="block break-words text-[12px] text-[var(--color-foreground)]">{item.device_name || item.hostname || item.device_id}</strong>
                      <span className="mt-1.5 flex flex-wrap items-center gap-1.5">
                        <span className={badgeClass}>{item.version || "Version unavailable"}</span>
                        <span className={badgeClass}>{item.source}</span>
                        <span className={badgeClass}>{item.installation_scope.toLowerCase()}</span>
                        {!supported && (
                          <span className="inline-flex items-center gap-1 rounded-full bg-[var(--color-warning-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-warning)] ring-1 ring-inset ring-[var(--color-warning)]">
                            <AlertTriangle size={11} aria-hidden="true" />
                            Uninstall unavailable
                          </span>
                        )}
                      </span>
                    </div>
                    {canManageLabs(admin?.role) && <InventoryUninstallAction deviceId={item.device_id} item={item} disabled={bulkRunning} />}
                  </div>
                );
              })}
            </div>
          )}
        </aside>
      </div>
    )}
    {confirmBulkUninstall && (
      <div className="fixed inset-0 z-[120] grid place-items-center bg-slate-950/45 p-4 backdrop-blur-sm" role="presentation">
        <section className="max-h-[85vh] w-full max-w-xl overflow-y-auto scroll-py-1 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" role="alertdialog" aria-modal="true" aria-labelledby="aggregate-bulk-uninstall-title">
          <div className="flex items-start gap-3">
            <span className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-[var(--color-danger-soft)] text-[var(--color-danger)] ring-1 ring-inset ring-[var(--color-danger)]" aria-hidden="true"><Trash2 size={20} /></span>
            <div className="min-w-0">
              <h2 id="aggregate-bulk-uninstall-title" className="m-0 text-lg font-bold text-[var(--color-foreground)]">Confirm bulk uninstall</h2>
              <p className="mb-0 mt-1 text-[12px] leading-relaxed text-[var(--color-muted)]">The selected installations of {selected?.name} will be uninstalled from their listed devices, one job at a time.</p>
            </div>
          </div>
          <div className="mt-4 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-1">
            <ul className="m-0 max-h-56 list-none divide-y divide-[var(--color-border)] overflow-y-auto scroll-px-1 scroll-py-1 rounded-lg px-2 py-0 text-[12px]">
              {chosenInstallations.map((item) => (
                <li key={item.id} className="flex items-center gap-2.5 py-2">
                  <span className="grid h-7 w-7 shrink-0 place-items-center rounded-md bg-[var(--color-surface-subtle)] text-[var(--color-muted)] ring-1 ring-inset ring-[var(--color-border)]" aria-hidden="true"><Monitor size={13} /></span>
                  <span className="min-w-0">
                    <span className="font-semibold text-[var(--color-foreground)]">{item.device_name || item.hostname || item.device_id}</span>{" "}
                    <span className="text-[var(--color-muted)]">· {item.version || "Version unavailable"} · {item.installation_scope}</span>
                  </span>
                </li>
              ))}
            </ul>
          </div>
          <p className="my-4 flex items-start gap-2 rounded-xl border border-[var(--color-warning)] bg-[var(--color-warning-soft)] p-3 text-[12px] leading-relaxed text-[var(--color-foreground)]">
            <AlertTriangle size={15} className="mt-0.5 shrink-0 text-[var(--color-warning)]" aria-hidden="true" />
            <span>Uninstalling software may remove data or disrupt a device. Review the selected devices before continuing.</span>
          </p>
          <div className="flex flex-wrap justify-end gap-2">
            <span ref={cancelButtonRef} className="inline-flex">
              <Button className={focusRingClass} onClick={() => setConfirmBulkUninstall(false)}>Cancel</Button>
            </span>
            <Button className={`border-[var(--color-danger)] bg-[var(--color-danger-soft)] font-semibold text-[var(--color-danger)] motion-safe:transition hover:opacity-90 ${focusRingClass}`} onClick={() => void runBulkUninstall()}>
              <Trash2 size={13} aria-hidden="true" />
              Confirm and uninstall
            </Button>
          </div>
        </section>
      </div>
    )}
  </>;
}
