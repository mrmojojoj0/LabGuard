import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Loading, PageHeader, Panel, PanelTitle, QueryError } from "../../components/ui";
import {
  AlertTriangle,
  CheckCircle2,
  Info,
  Loader2,
  Lock,
  Monitor,
  Package,
  PackageOpen,
  PackageSearch,
  Search,
  Trash2,
} from "lucide-react";
import { useToast } from "../../components/Toast";
import { useAuth } from "../auth/AuthProvider";
import { canManageLabs } from "../auth/api";
import { devicesApi } from "../devices/api";
import { roomsApi } from "../rooms/api";
import { softwareApi } from "./api";
import { displayJobProgressMessage } from "./jobProgress";
import { SoftwareCatalogAdmin } from "./SoftwareCatalogAdmin";
import { SoftwareJobCancelButton } from "./SoftwareJobCancelButton";
import type { WingetDiscoveryResult } from "../../lib/types";

const selectClass =
  "h-9 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 text-[12px] text-[var(--color-foreground)] shadow-sm outline-none transition focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary-soft)] disabled:cursor-not-allowed disabled:opacity-60 motion-safe:duration-150";
const inputClass = `${selectClass} w-full placeholder:text-[var(--color-muted)]`;
const labelClass = "grid content-start gap-1 text-[12px] font-medium text-[var(--color-foreground)]";
const dangerButtonClass =
  "border-[color-mix(in_srgb,var(--color-danger)_40%,transparent)] text-[var(--color-danger)] hover:bg-[var(--color-danger-soft)]";
type DeploymentSelection = { kind: "WINGET"; pkg: WingetDiscoveryResult };

function Spinner() {
  return <Loader2 size={13} aria-hidden="true" className="shrink-0 motion-safe:animate-spin" />;
}

function IconChip({ children }: { children: React.ReactNode }) {
  return (
    <span
      aria-hidden="true"
      className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
    >
      {children}
    </span>
  );
}

function MetaChip({ children }: { children: React.ReactNode }) {
  return (
    <span className="inline-flex items-center rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-muted)]">
      {children}
    </span>
  );
}

const ACTIVE_STATUSES = new Set(["PENDING", "DISPATCHED", "RUNNING"]);

function StatusBadge({ status }: { status: string }) {
  const normalized = status.toUpperCase();
  const tone =
    normalized === "SUCCEEDED"
      ? "bg-[var(--color-success-soft)] text-[var(--color-success)]"
      : normalized === "FAILED"
        ? "bg-[var(--color-danger-soft)] text-[var(--color-danger)]"
        : normalized === "PENDING"
          ? "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"
          : normalized === "DISPATCHED" || normalized === "RUNNING"
            ? "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"
            : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]";
  const dot =
    normalized === "SUCCEEDED"
      ? "bg-[var(--color-success)]"
      : normalized === "FAILED"
        ? "bg-[var(--color-danger)]"
        : normalized === "PENDING"
          ? "bg-[var(--color-warning)]"
          : normalized === "DISPATCHED" || normalized === "RUNNING"
            ? "bg-[var(--color-primary)]"
            : "bg-[var(--color-muted)]";
  return (
    <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${tone}`}>
      <span aria-hidden="true" className={`h-1.5 w-1.5 shrink-0 rounded-full ${dot} ${ACTIVE_STATUSES.has(normalized) ? "motion-safe:animate-pulse" : ""}`} />
      {status}
    </span>
  );
}

function ProgressCell({ status, percent, message }: { status: string; percent: number; message: string }) {
  const normalized = status.toUpperCase();
  const clamped = Math.min(100, Math.max(0, percent));
  const bar =
    normalized === "SUCCEEDED"
      ? "bg-[var(--color-success)]"
      : normalized === "FAILED"
        ? "bg-[var(--color-danger)]"
        : normalized === "CANCELLED" || normalized === "EXPIRED"
          ? "bg-[var(--color-muted)]"
          : "bg-[var(--color-primary)]";
  return (
    <div className="grid min-w-36 gap-1">
      <span className="flex items-baseline gap-1.5">
        <strong className="font-semibold tabular-nums text-[var(--color-foreground)]">{percent}%</strong>
        <span className="leading-snug">{message}</span>
      </span>
      <span
        role="progressbar"
        aria-label={`Job progress ${percent}%`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={clamped}
        className="block h-1.5 overflow-hidden rounded-full bg-[var(--color-surface-subtle)]"
      >
        <span
          aria-hidden="true"
          className={`block h-full rounded-full transition-[width] motion-safe:duration-500 ${bar} ${ACTIVE_STATUSES.has(normalized) ? "motion-safe:animate-pulse" : ""}`}
          style={{ width: `${clamped}%` }}
        />
      </span>
    </div>
  );
}

function relativeTime(value: string): string {
  const then = new Date(value).getTime();
  if (Number.isNaN(then)) return value;
  const diffMs = Date.now() - then;
  const absSeconds = Math.round(Math.abs(diffMs) / 1000);
  const suffix = diffMs >= 0 ? " ago" : " from now";
  if (absSeconds < 45) return diffMs >= 0 ? "just now" : "in a moment";
  const minutes = Math.round(absSeconds / 60);
  if (minutes < 60) return `${minutes}m${suffix}`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h${suffix}`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days}d${suffix}`;
  return new Date(value).toLocaleDateString();
}

function TimeCell({ value }: { value: string | null | undefined }) {
  if (!value) return <span aria-hidden="true">—</span>;
  return (
    <span className="whitespace-nowrap tabular-nums" title={new Date(value).toLocaleString()}>
      {relativeTime(value)}
    </span>
  );
}

export function SoftwareDeploymentPage() {
  const jobs = useQuery({ queryKey: ["software-jobs"], queryFn: () => softwareApi.jobs(), refetchInterval: 3000 });
  const devices = useQuery({ queryKey: ["devices"], queryFn: devicesApi.list });
  const names = new Map((devices.data ?? []).map((device) => [device.id, device.assigned_name || device.hostname]));
  const { admin } = useAuth();
  const canDeploy = canManageLabs(admin?.role);
  const toast = useToast();
  const qc = useQueryClient();
  const [query, setQuery] = useState("");
  const [targetMode, setTargetMode] = useState<"DEVICES" | "LAB">("DEVICES");
  const [selectedDeviceIds, setSelectedDeviceIds] = useState<string[]>([]);
  const [roomId, setRoomId] = useState("");
  const [scope, setScope] = useState<"MACHINE" | "USER">("MACHINE");
  const [selection, setSelection] = useState<DeploymentSelection | null>(null);
  const [submittedJobs, setSubmittedJobs] = useState<Array<{ id: string; deviceId: string }>>([]);
  const [batchSummary, setBatchSummary] = useState<string | null>(null);
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);
  const clearCancelRef = useRef<HTMLSpanElement>(null);
  const refreshHandled = useRef(new Set<string>());
  const eligibleDevices = (devices.data ?? []).filter((device) => device.enabled && device.enrollment_state === "APPROVED");
  const rooms = useQuery({ queryKey: ["rooms"], queryFn: roomsApi.list });
  const roomLayout = useQuery({ queryKey: ["room-layout", roomId], queryFn: () => roomsApi.layout(roomId), enabled: Boolean(roomId) });
  const labDeviceIds = (roomLayout.data?.assignments ?? []).map((assignment) => assignment.device_id);
  const targetDeviceIds = [...new Set(targetMode === "LAB" ? eligibleDevices.filter((device) => labDeviceIds.includes(device.id)).map((device) => device.id) : selectedDeviceIds.filter((id) => eligibleDevices.some((device) => device.id === id)))];
  const search = useMutation({
    mutationFn: (value: string) => softwareApi.searchWingetRepository(value, "winget"),
    onError: (error: Error) => toast("WinGet search failed. " + error.message, "error"),
  });
  const details = useQuery({
    queryKey: ["winget-package-details", selection?.kind === "WINGET" ? selection.pkg.package_id : null,
      selection?.kind === "WINGET" ? selection.pkg.search_device_id : null],
    queryFn: () => {
      const pkg = (selection as Extract<DeploymentSelection, { kind: "WINGET" }>).pkg;
      return softwareApi.wingetPackageDetails(pkg.package_id, pkg.discovery_id, pkg.search_device_id);
    },
    enabled: selection?.kind === "WINGET",
    retry: false,
  });
  const createJob = useMutation({
    mutationFn: async () => {
      if (!selection) throw new Error("Select a package before installing.");
      const queued: Array<{ id: string; deviceId: string }> = [];
      const failures: Array<{ deviceId: string; message: string }> = [];
      for (const targetId of targetDeviceIds) {
        try {
          const job = await softwareApi.createJob(targetId, {
            action: "INSTALL", package_manager: "WINGET", package_id: selection.pkg.package_id,
            source: "winget", installation_scope: scope,
            discovery_id: selection.pkg.discovery_id,
            ...(selection.pkg.version ? { version: selection.pkg.version } : {}),
          });
          queued.push({ id: job.id, deviceId: targetId });
        } catch (error) {
          failures.push({ deviceId: targetId, message: error instanceof Error ? error.message : "Request failed" });
        }
      }
      return { queued, failures };
    },
    onSuccess: ({ queued, failures }) => {
      setSubmittedJobs(queued);
      setSelection(null);
      setBatchSummary(`${queued.length} queued, ${failures.length} failed${failures.length ? ` (${failures.map((failure) => `${names.get(failure.deviceId) ?? failure.deviceId}: ${failure.message}`).join("; ")})` : ""}.`);
      toast(`${queued.length} installation job${queued.length === 1 ? "" : "s"} queued; ${failures.length} failed.`, failures.length ? "error" : "success");
      void qc.invalidateQueries({ queryKey: ["software-jobs"] });
    },
    onError: (error: Error) => toast("Installation was not queued. " + error.message, "error"),
  });
  const clearJobs = useMutation({
    mutationFn: () => softwareApi.clearJobs(),
    onSuccess: ({ deleted_count }) => {
      void qc.invalidateQueries({ queryKey: ["software-jobs"] });
      toast(`Cleared ${deleted_count} finished software job${deleted_count === 1 ? "" : "s"} across all devices.`);
    },
    onError: (error: Error) => toast(`Could not clear software job history. ${error.message}`, "error"),
  });
  const submittedJobsReady = submittedJobs.filter(({ id }) => jobs.data?.items.some((job) => job.id === id && job.status === "SUCCEEDED"));
  useEffect(() => {
    for (const job of submittedJobsReady) {
      if (refreshHandled.current.has(job.id)) continue;
      refreshHandled.current.add(job.id);
      void softwareApi.refresh(job.deviceId).then(() => {
        void qc.invalidateQueries({ queryKey: ["device-software", job.deviceId] });
      }).catch((error: Error) => toast(`Installed, but inventory refresh failed. ${error.message}`, "error"));
    }
  }, [submittedJobsReady.map((job) => job.id).join(","), qc, toast]);
  useEffect(() => {
    if (!confirmClearOpen) return;
    clearCancelRef.current?.querySelector<HTMLElement>("button")?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !clearJobs.isPending) setConfirmClearOpen(false);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [confirmClearOpen, clearJobs.isPending]);
  useEffect(() => {
    if (!selection) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !createJob.isPending) setSelection(null);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [selection, createJob.isPending]);
  const jobItems = jobs.data?.items ?? [];
  const activeCount = jobItems.filter((job) => ACTIVE_STATUSES.has(job.status.toUpperCase())).length;
  const succeededCount = jobItems.filter((job) => job.status.toUpperCase() === "SUCCEEDED").length;
  const failedCount = jobItems.filter((job) => job.status.toUpperCase() === "FAILED").length;
  return <>
    <PageHeader eyebrow="SOFTWARE OPERATIONS" title="Software Deployment" description="Search WinGet and queue package installations for selected PCs or an entire lab. Uploaded GUI installers are available from an individual device's Software page; GUI fleet deployment and LLM-assisted commands are unsupported." />
    <Panel className="mb-4">
      <PanelTitle>Search WinGet and install</PanelTitle>
      {!canDeploy ? (
        <p className="mt-3 flex items-start gap-2 rounded-lg bg-[var(--color-warning-soft)] px-3 py-2.5 text-[12px] font-medium text-[var(--color-warning)]">
          <Lock size={14} aria-hidden="true" className="mt-px shrink-0" />
          Software installation requires lab-admin access.
        </p>
      ) : <>
        <form className="my-3 flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); search.mutate(query.trim()); }}>
          <label className={`${labelClass} min-w-64 flex-1`}>
            WinGet search
            <span className="relative block">
              <Search size={14} aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]" />
              <input className={`${inputClass} pl-8`} aria-label="WinGet search" placeholder="Search package name" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={128} required />
            </span>
          </label>
          <Button className="bg-[var(--color-primary)] text-white hover:opacity-90" disabled={!query.trim() || search.isPending}>
            {search.isPending ? <><Spinner />Searching…</> : <><PackageSearch size={13} aria-hidden="true" />Search WinGet</>}
          </Button>
        </form>
        {search.isError && <QueryError error={search.error} />}
        {search.data && <div aria-live="polite">
          {search.data.results.length === 0 ? (
            <div className="grid place-items-center gap-1 rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-4 py-6 text-center">
              <PackageSearch size={20} aria-hidden="true" className="text-[var(--color-muted)]" />
              <p className="text-[12px] font-medium text-[var(--color-foreground)]">No packages matched.</p>
              <p className="text-[11px] text-[var(--color-muted)]">Try a shorter name or the exact package ID.</p>
            </div>
          ) : (
            <>
              <p className="text-[12px] text-[var(--color-muted)]"><strong className="font-semibold text-[var(--color-foreground)]">{search.data.results.length}</strong> package{search.data.results.length === 1 ? "" : "s"} found — select one to choose target PCs.</p>
              <div className="mt-1 divide-y divide-[var(--color-border)]">
                {search.data.results.map((result) => <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg px-2 py-2.5 transition hover:bg-[var(--color-surface-subtle)] motion-safe:duration-150" key={`${result.source}:${result.package_id}`}>
                  <div className="flex min-w-0 items-center gap-3">
                    <IconChip><Package size={16} /></IconChip>
                    <div className="min-w-0">
                      <strong className="block truncate text-[12px] text-[var(--color-foreground)]">{result.name}</strong>
                      <span className="block break-all text-[12px] text-[var(--color-muted)]">{result.package_id}</span>
                      <span className="mt-1 flex flex-wrap gap-1">
                        <MetaChip>{result.version || "Latest"}</MetaChip>
                        <MetaChip>{result.publisher || "Publisher details loaded on selection"}</MetaChip>
                        <MetaChip>{result.source}</MetaChip>
                      </span>
                    </div>
                  </div>
                  <Button onClick={() => { setScope("MACHINE"); setSelection({ kind: "WINGET", pkg: result }); }}>Select package</Button>
                </div>)}
              </div>
            </>
          )}
        </div>}
      </>}
    </Panel>
    <Panel>
      <PanelTitle aside={admin?.role === "SUPER_ADMIN" ? (
        <span title="Permanently removes finished job history on every device. Active jobs are kept.">
          <Button className={dangerButtonClass} disabled={clearJobs.isPending || !(jobs.data?.total ?? 0)} onClick={() => setConfirmClearOpen(true)}>
            {clearJobs.isPending ? <><Spinner />Clearing…</> : <><Trash2 size={13} aria-hidden="true" />Clear finished jobs</>}
          </Button>
        </span>
      ) : undefined}>
        Deployment jobs <span className="text-[12px] font-normal text-[var(--color-muted)]">{jobs.data?.total ?? 0} recent</span>
      </PanelTitle>
      {jobItems.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1.5" aria-label="Job status summary">
          <span className="inline-flex items-center gap-1.5 rounded-md bg-[var(--color-primary-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-primary)]">
            <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full bg-[var(--color-primary)] ${activeCount ? "motion-safe:animate-pulse" : ""}`} />
            {activeCount} active
          </span>
          <span className="inline-flex items-center gap-1 rounded-md bg-[var(--color-success-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-success)]">
            <CheckCircle2 size={11} aria-hidden="true" />{succeededCount} succeeded
          </span>
          <span className="inline-flex items-center gap-1 rounded-md bg-[var(--color-danger-soft)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-danger)]">
            <AlertTriangle size={11} aria-hidden="true" />{failedCount} failed
          </span>
        </div>
      )}
      {batchSummary && (
        <p role="status" className="mt-3 flex items-start gap-2 rounded-lg bg-[var(--color-primary-soft)] px-3 py-2.5 text-[12px] text-[var(--color-foreground)]">
          <Info size={14} aria-hidden="true" className="mt-px shrink-0 text-[var(--color-primary)]" />
          <span><strong className="font-semibold">Last batch:</strong> {batchSummary}</span>
        </p>
      )}
      {jobs.isError && <QueryError error={jobs.error} />}
      {jobs.isLoading ? <Loading label="Loading deployment jobs…" /> : !jobs.data?.items.length ? (
        <div className="mt-3 grid place-items-center gap-1 rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-4 py-8 text-center">
          <PackageOpen size={22} aria-hidden="true" className="text-[var(--color-muted)]" />
          <p className="text-[12px] font-medium text-[var(--color-foreground)]">No deployment jobs have been requested.</p>
          <p className="max-w-sm text-[11px] text-[var(--color-muted)]">Search WinGet above and select a package to queue your first installation.</p>
        </div>
      ) : (
        <div className="mt-3 overflow-auto rounded-xl border border-[var(--color-border)] p-1 scroll-px-1 [max-height:32rem]">
          <table className="w-full min-w-[850px] text-left text-[12px]">
            <thead>
              <tr className="text-[var(--color-muted)]">
                {["Application", "Device", "Operation", "Status", "Progress", "Started", "Completed", "Result", ""].map((label, index) => (
                  <th
                    scope="col"
                    className="sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface)] px-2 py-2 font-semibold"
                    key={label || index}
                  >
                    {label || <span className="sr-only">Actions</span>}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>{jobs.data.items.map((job) => {
              const result = job.error_message || job.result_summary || job.result_code || "—";
              return <tr className="border-b border-[var(--color-border)] align-top transition last:border-0 hover:bg-[var(--color-surface-subtle)] motion-safe:duration-150" key={job.id}>
                <td className="px-2 py-3">
                  <span className="flex items-center gap-2 font-semibold text-[var(--color-foreground)]">
                    <span aria-hidden="true" className="grid h-7 w-7 shrink-0 place-items-center rounded-md bg-[var(--color-primary-soft)] text-[var(--color-primary)]"><Package size={13} /></span>
                    <span className="break-all">{job.source === "UPLOADED_INSTALLER" ? "Uploaded installer" : job.package_id}{job.requested_version ? ` ${job.requested_version}` : ""}</span>
                  </span>
                </td>
                <td className="px-2 py-3 text-[var(--color-muted)]">
                  <span className="inline-flex items-center gap-1.5">
                    <Monitor size={12} aria-hidden="true" className="shrink-0" />
                    {names.get(job.device_id) ?? job.device_id}
                  </span>
                </td>
                <td className="px-2 py-3"><MetaChip>{job.action}</MetaChip></td>
                <td className="px-2 py-3"><StatusBadge status={job.status} /></td>
                <td className="px-2 py-3 text-[var(--color-muted)]">
                  <ProgressCell status={job.status} percent={job.progress_percent} message={displayJobProgressMessage(job.status, job.progress_message)} />
                </td>
                <td className="px-2 py-3 text-[var(--color-muted)]"><TimeCell value={job.started_at} /></td>
                <td className="px-2 py-3 text-[var(--color-muted)]"><TimeCell value={job.completed_at} /></td>
                <td className={`max-w-56 break-words px-2 py-3 ${job.error_message ? "font-medium text-[var(--color-danger)]" : "text-[var(--color-muted)]"}`} title={result !== "—" ? result : undefined}>{result}</td>
                <td className="px-2 py-3"><SoftwareJobCancelButton job={job} canCancel={canDeploy} /></td>
              </tr>;
            })}</tbody>
          </table>
        </div>
      )}
    </Panel>
    {admin?.role === "SUPER_ADMIN" && <SoftwareCatalogAdmin />}
    {confirmClearOpen && admin?.role === "SUPER_ADMIN" && (
      <div
        className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/45 p-4 backdrop-blur-sm"
        role="presentation"
        onClick={() => { if (!clearJobs.isPending) setConfirmClearOpen(false); }}
      >
        <section
          className="w-full max-w-md rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl"
          role="alertdialog"
          aria-modal="true"
          aria-labelledby="clear-jobs-confirm-title"
          aria-describedby="clear-jobs-confirm-description"
          onClick={(event) => event.stopPropagation()}
        >
          <div className="flex items-start gap-3">
            <span aria-hidden="true" className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-[var(--color-danger-soft)] text-[var(--color-danger)]">
              <Trash2 size={17} />
            </span>
            <div className="min-w-0">
              <h2 id="clear-jobs-confirm-title" className="text-base font-bold text-[var(--color-foreground)]">Clear finished jobs?</h2>
              <p id="clear-jobs-confirm-description" className="mt-1 text-[12px] leading-relaxed text-[var(--color-muted)]">
                Clear finished software job history across all devices? Active jobs will remain.
              </p>
              <p className="mt-2 rounded-lg bg-[var(--color-danger-soft)] px-2.5 py-2 text-[12px] font-medium text-[var(--color-danger)]">
                This permanently deletes the finished-job history and cannot be undone.
              </p>
            </div>
          </div>
          <div className="mt-5 flex flex-wrap justify-end gap-2">
            <span ref={clearCancelRef}>
              <Button disabled={clearJobs.isPending} onClick={() => setConfirmClearOpen(false)}>Cancel</Button>
            </span>
            <Button
              className="bg-[var(--color-danger)] text-white hover:opacity-90"
              disabled={clearJobs.isPending}
              onClick={() => clearJobs.mutate(undefined, { onSuccess: () => setConfirmClearOpen(false) })}
            >
              {clearJobs.isPending ? <><Spinner />Clearing…</> : <><Trash2 size={13} aria-hidden="true" />Clear finished jobs</>}
            </Button>
          </div>
        </section>
      </div>
    )}
    {selection && <div className="fixed inset-0 z-[100] grid place-items-center overflow-y-auto bg-slate-950/45 p-4 backdrop-blur-sm" role="presentation">
      <section className="my-auto w-full max-w-lg rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" role="alertdialog" aria-modal="true" aria-labelledby="direct-install-confirm-title">
        <div className="flex items-start gap-3">
          <IconChip><Package size={16} /></IconChip>
          <div className="min-w-0">
            <h2 id="direct-install-confirm-title" className="text-lg font-bold text-[var(--color-foreground)]">Confirm WinGet installation</h2>
            <p className="text-[12px] text-[var(--color-muted)]">Review the package and targets before queueing jobs.</p>
          </div>
        </div>
        {details.isLoading ? <Loading label="Verifying exact WinGet package…" /> : details.isError ? <QueryError error={details.error} /> : <>
          <dl className="mt-4 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1.5 rounded-xl bg-[var(--color-surface-subtle)] px-3 py-2.5 text-[12px]">
            <dt className="font-medium text-[var(--color-muted)]">Package</dt>
            <dd className="min-w-0 font-semibold text-[var(--color-foreground)]">{details.data?.display_name}</dd>
            <dt className="font-medium text-[var(--color-muted)]">Package ID</dt>
            <dd className="min-w-0 break-all text-[var(--color-foreground)]">{selection.pkg.package_id}</dd>
            <dt className="font-medium text-[var(--color-muted)]">Version</dt>
            <dd className="text-[var(--color-foreground)]">{selection.pkg.version || details.data?.version || "latest"}</dd>
            <dt className="font-medium text-[var(--color-muted)]">Publisher</dt>
            <dd className="text-[var(--color-foreground)]">{details.data?.publisher || "Publisher unavailable"}</dd>
            <dt className="font-medium text-[var(--color-muted)]">Source</dt>
            <dd className="text-[var(--color-foreground)]">{details.data?.source}</dd>
          </dl>
          <div className="mt-4 grid gap-3">
            <label className={labelClass}>
              Target type
              <select className={selectClass} aria-label="Deployment target type" value={targetMode} onChange={(event) => setTargetMode(event.target.value as "DEVICES" | "LAB")}><option value="DEVICES">Select individual PCs</option><option value="LAB">Entire lab</option></select>
            </label>
            {targetMode === "LAB" ? <div className="grid gap-2">
              <label className={labelClass}>
                Lab
                <select className={selectClass} aria-label="Deployment lab" value={roomId} onChange={(event) => setRoomId(event.target.value)}><option value="">Select a lab</option>{(rooms.data ?? []).map((room) => <option value={room.id} key={room.id}>{room.name}</option>)}</select>
              </label>
              {roomLayout.isLoading && roomId && <Loading label="Loading lab devices…" />}
              {roomLayout.isError && <QueryError error={roomLayout.error} />}
              {roomId && roomLayout.data && (
                <div className="rounded-lg bg-[var(--color-surface-subtle)] px-3 py-2.5">
                  <p className="text-[12px] text-[var(--color-muted)]"><strong className="font-semibold text-[var(--color-foreground)]">{targetDeviceIds.length} of {labDeviceIds.length} PCs</strong> in {roomLayout.data.room.name} are enabled and approved. Eligible devices will receive individual jobs.</p>
                  <span aria-hidden="true" className="mt-2 block h-1.5 overflow-hidden rounded-full bg-[var(--color-border)]">
                    <span className="block h-full rounded-full bg-[var(--color-primary)] transition-[width] motion-safe:duration-500" style={{ width: `${labDeviceIds.length ? Math.min(100, Math.round((targetDeviceIds.length / labDeviceIds.length) * 100)) : 0}%` }} />
                  </span>
                </div>
              )}
            </div> : (
              <div>
                <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                  <p className="text-[12px] text-[var(--color-muted)]">Select one or more enabled, approved PCs.</p>
                  {eligibleDevices.length > 0 && (
                    <span className="flex gap-1">
                      <button
                        type="button"
                        onClick={() => setSelectedDeviceIds(eligibleDevices.map((device) => device.id))}
                        className="rounded-md px-1.5 py-0.5 text-[11px] font-semibold text-[var(--color-primary)] outline-none transition hover:bg-[var(--color-primary-soft)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary-soft)] motion-safe:duration-150"
                      >
                        Select all {eligibleDevices.length}
                      </button>
                      <button
                        type="button"
                        onClick={() => setSelectedDeviceIds([])}
                        className="rounded-md px-1.5 py-0.5 text-[11px] font-semibold text-[var(--color-muted)] outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary-soft)] motion-safe:duration-150"
                      >
                        Clear
                      </button>
                    </span>
                  )}
                </div>
                <div className="max-h-40 overflow-auto rounded-lg border border-[var(--color-border)] p-1 scroll-px-1">
                  {eligibleDevices.map((device) => {
                    const checked = selectedDeviceIds.includes(device.id);
                    return (
                      <label
                        className={`flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 text-[12px] transition has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-[var(--color-primary-soft)] motion-safe:duration-150 ${checked ? "bg-[var(--color-primary-soft)] font-medium text-[var(--color-foreground)]" : "text-[var(--color-foreground)] hover:bg-[var(--color-surface-subtle)]"}`}
                        key={device.id}
                      >
                        <input type="checkbox" className="h-3.5 w-3.5 shrink-0 accent-[var(--color-primary)]" checked={checked} onChange={(event) => setSelectedDeviceIds((current) => event.target.checked ? [...current, device.id] : current.filter((id) => id !== device.id))} />
                        <Monitor size={12} aria-hidden="true" className="shrink-0 text-[var(--color-muted)]" />
                        <span className="min-w-0 truncate">{device.assigned_name || device.hostname}</span>
                      </label>
                    );
                  })}
                  {!eligibleDevices.length && <p className="px-2 py-1.5 text-[12px] text-[var(--color-muted)]">No enabled, approved devices are available.</p>}
                </div>
              </div>
            )}
            <div
              aria-live="polite"
              className={`rounded-lg px-3 py-2.5 text-[12px] ${targetDeviceIds.length ? "bg-[var(--color-primary-soft)] text-[var(--color-foreground)]" : "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"}`}
            >
              <p>
                <strong className="font-semibold">Selected targets: {targetDeviceIds.length}</strong>
                {" "}· 1 package · {scope === "MACHINE" ? "Machine" : "Current user"} scope
                {targetDeviceIds.length === 0 && " — choose at least one PC to continue."}
              </p>
              {targetDeviceIds.length > 0 && (
                <p className="mt-1.5 flex max-h-20 flex-wrap gap-1 overflow-auto p-1 scroll-px-1">
                  {targetDeviceIds.map((targetId) => (
                    <span key={targetId} className="inline-flex items-center gap-1 rounded-md bg-[var(--color-surface)] px-1.5 py-0.5 text-[11px] font-medium text-[var(--color-foreground)]">
                      <Monitor size={10} aria-hidden="true" className="text-[var(--color-muted)]" />
                      {names.get(targetId) ?? targetId}
                    </span>
                  ))}
                </p>
              )}
            </div>
            <label className={labelClass}>
              Installation scope
              <select className={selectClass} aria-label="Installation scope" value={scope} onChange={(event) => setScope(event.target.value as "MACHINE" | "USER")}><option value="MACHINE">Machine</option><option value="USER">Current user (foreground agent only)</option></select>
            </label>
          </div>
        </>}
        {createJob.isError && (
          <div role="alert" className="mt-3 flex items-start gap-1.5 rounded-lg bg-[var(--color-danger-soft)] px-2.5 py-2 text-[12px] font-medium text-[var(--color-danger)]">
            <AlertTriangle size={13} aria-hidden="true" className="mt-px shrink-0" />
            <span>{createJob.error.message}</span>
          </div>
        )}
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <Button disabled={createJob.isPending} onClick={() => setSelection(null)}>Cancel</Button>
          <Button className="bg-[var(--color-primary)] text-white hover:opacity-90" disabled={details.isLoading || details.isError || targetDeviceIds.length === 0 || (targetMode === "LAB" && (roomLayout.isLoading || roomLayout.isError)) || !canDeploy || createJob.isPending} onClick={() => createJob.mutate()}>
            {createJob.isPending ? <><Spinner />Submitting jobs…</> : `Confirm installation for ${targetDeviceIds.length} PC${targetDeviceIds.length === 1 ? "" : "s"}`}
          </Button>
        </div>
      </section>
    </div>}
  </>;
}
