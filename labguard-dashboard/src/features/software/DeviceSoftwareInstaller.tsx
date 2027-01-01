import { Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import type { FileUploadRecord, WingetDiscoveryResult } from "../../lib/types";
import { filesApi } from "../files/api";
import { softwareApi } from "./api";
import { displayJobProgressMessage } from "./jobProgress";
import { SoftwareJobCancelButton } from "./SoftwareJobCancelButton";

type Selection =
  | { kind: "WINGET"; pkg: WingetDiscoveryResult }
  | { kind: "GUI_NEW"; file: File }
  | { kind: "GUI_UPLOADED"; file: FileUploadRecord };

const inputClass = "h-9 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 text-[12px] text-[var(--color-foreground)] shadow-sm outline-none transition placeholder:text-[var(--color-muted)] focus:border-[var(--color-primary)] focus:ring-2 focus:ring-[var(--color-primary-soft)]";
const GUI_INSTALLER_EXTENSION = /\.(exe|msi|msix)$/i;

function formatFileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let size = bytes / 1024;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit++;
  }
  return `${size.toFixed(1)} ${units[unit]}`;
}

function relativeTime(value: string) {
  const then = Date.parse(value);
  if (Number.isNaN(then)) return value;
  const seconds = Math.round((then - Date.now()) / 1000);
  const abs = Math.abs(seconds);
  const [amount, unit]: [number, Intl.RelativeTimeFormatUnit] =
    abs < 60 ? [seconds, "second"]
    : abs < 3600 ? [Math.round(seconds / 60), "minute"]
    : abs < 86400 ? [Math.round(seconds / 3600), "hour"]
    : abs < 2592000 ? [Math.round(seconds / 86400), "day"]
    : [Math.round(seconds / 2592000), "month"];
  return new Intl.RelativeTimeFormat(undefined, { numeric: "auto" }).format(amount, unit);
}

function Spinner() {
  return <svg aria-hidden="true" className="h-3.5 w-3.5 shrink-0 motion-safe:animate-spin" viewBox="0 0 24 24" fill="none">
    <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" className="opacity-25" />
    <path d="M22 12a10 10 0 0 0-10-10v3a7 7 0 0 1 7 7h3Z" fill="currentColor" className="opacity-90" />
  </svg>;
}

function Icon({ d, className = "h-4 w-4" }: { d: string; className?: string }) {
  return <svg aria-hidden="true" className={`${className} shrink-0`} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={d} /></svg>;
}

const ICONS = {
  package: "M21 8 12 3 3 8v8l9 5 9-5V8ZM3 8l9 5 9-5M12 13v8",
  search: "m21 21-4.3-4.3M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16Z",
  upload: "M12 16V4m0 0 4 4m-4-4L8 8M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5ZM14 3v5h5",
  monitor: "M3 5a1 1 0 0 1 1-1h16a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5ZM9 21h6m-3-4v4",
  check: "m5 13 4 4L19 7",
  alert: "M12 3 2 20h20L12 3Zm0 7v4m0 3.5v.5",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Zm0-13v5l3 2",
  inbox: "M3 13h5l2 3h4l2-3h5M5 5h14l2 8v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5l2-8Z",
};

function statusTone(status: string) {
  if (status === "SUCCEEDED") return "border-[var(--color-success)]/30 bg-[var(--color-success-soft)] text-[var(--color-success)]";
  if (status === "FAILED" || status === "EXPIRED") return "border-[var(--color-danger)]/30 bg-[var(--color-danger-soft)] text-[var(--color-danger)]";
  if (status === "CANCELLED") return "border-[var(--color-border)] bg-[var(--color-surface-subtle)] text-[var(--color-muted)]";
  return "border-[var(--color-warning)]/30 bg-[var(--color-warning-soft)] text-[var(--color-warning)]";
}

function StatusBadge({ status }: { status: string }) {
  const active = !["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"].includes(status);
  return <span className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${statusTone(status)}`}>
    <span aria-hidden="true" className={`h-1.5 w-1.5 rounded-full bg-current ${active ? "motion-safe:animate-pulse" : ""}`} />
    {status}
  </span>;
}

function EmptyState({ icon, children }: { icon: string; children: ReactNode }) {
  return <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface-subtle)] px-4 py-6 text-center">
    <span className="grid h-9 w-9 place-items-center rounded-full bg-[var(--color-surface)] text-[var(--color-muted)] shadow-sm"><Icon d={icon} /></span>
    <p className="text-[12px] text-[var(--color-muted)]">{children}</p>
  </div>;
}

export function DeviceSoftwareInstaller({ deviceId }: { deviceId: string }) {
  const toast = useToast();
  const qc = useQueryClient();
  const guiInstallerInput = useRef<HTMLInputElement>(null);
  const cancelWrapRef = useRef<HTMLSpanElement>(null);
  const [query, setQuery] = useState("");
  const [searchedQuery, setSearchedQuery] = useState("");
  const [uploadedFilter, setUploadedFilter] = useState("");
  const [scope, setScope] = useState<"MACHINE" | "USER">("MACHINE");
  const [selection, setSelection] = useState<Selection | null>(null);
  const [submittedJobId, setSubmittedJobId] = useState<string | null>(null);
  const refreshHandled = useRef(false);
  const search = useMutation({
    mutationFn: (value: string) => softwareApi.searchWingetRepository(value, "winget", deviceId),
    onError: (error: Error) => toast(`WinGet search failed. ${error.message}`, "error"),
  });
  const details = useQuery({
    queryKey: ["winget-package-details", selection?.kind === "WINGET" ? selection.pkg.package_id : null, deviceId],
    queryFn: () => {
      const pkg = (selection as Extract<Selection, { kind: "WINGET" }>).pkg;
      return softwareApi.wingetPackageDetails(pkg.package_id, pkg.discovery_id, deviceId);
    },
    enabled: selection?.kind === "WINGET",
    retry: false,
  });
  const jobs = useQuery({
    queryKey: ["software-jobs", deviceId],
    queryFn: () => softwareApi.jobs(deviceId),
    refetchInterval: 3000,
  });
  const uploadedFiles = useQuery({ queryKey: ["files"], queryFn: filesApi.list });
  const availableInstallers = (uploadedFiles.data ?? []).filter((file) =>
    file.status === "UPLOADED"
    && GUI_INSTALLER_EXTENSION.test(file.original_filename)
    && Date.parse(file.expires_at) > Date.now());
  const visibleInstallers = availableInstallers.filter((file) =>
    file.original_filename.toLowerCase().includes(uploadedFilter.trim().toLowerCase()));
  const createJob = useMutation({
    mutationFn: async () => {
      if (!selection) throw new Error("Choose an installer first.");
      if (selection.kind === "WINGET") return softwareApi.createJob(deviceId, {
        action: "INSTALL", package_manager: "WINGET", package_id: selection.pkg.package_id,
        source: "winget", installation_scope: scope,
        discovery_id: selection.pkg.discovery_id,
        ...(selection.pkg.version ? { version: selection.pkg.version } : {}),
      });
      if (selection.kind === "GUI_NEW") {
        const [upload] = await filesApi.upload([selection.file], () => {});
        if (!upload || upload.status !== "UPLOADED" || !upload.id) {
          throw new Error(upload?.message ?? upload?.error_code ?? "Installer upload did not complete.");
        }
        return softwareApi.createJob(deviceId, {
          action: "INSTALL", installer_file_id: upload.id, installation_scope: "MACHINE",
        });
      }
      if (selection.kind === "GUI_UPLOADED") return softwareApi.createJob(deviceId, {
        action: "INSTALL", installer_file_id: selection.file.id, installation_scope: "MACHINE",
      });
      throw new Error("Unsupported installer selection.");
    },
    onSuccess: (job) => {
      refreshHandled.current = false;
      setSubmittedJobId(job.id);
      setSelection(null);
      toast("Installation queued for this device.");
      void qc.invalidateQueries({ queryKey: ["software-jobs", deviceId] });
      void qc.invalidateQueries({ queryKey: ["files"] });
    },
    onError: (error: Error) => {
      void qc.invalidateQueries({ queryKey: ["files"] });
      toast(`Installation was not queued. ${error.message}`, "error");
    },
  });
  const submittedJob = jobs.data?.items.find((job) => job.id === submittedJobId);

  useEffect(() => {
    if (submittedJob?.status === "SUCCEEDED" && !refreshHandled.current) {
      refreshHandled.current = true;
      void softwareApi.refresh(deviceId).then(() => {
        void qc.invalidateQueries({ queryKey: ["device-software", deviceId] });
        toast("Installation complete; inventory refresh requested.");
      }).catch((error: Error) => toast(`Installed, but inventory refresh failed. ${error.message}`, "error"));
    }
  }, [submittedJob?.status, deviceId, qc, toast]);

  useEffect(() => {
    if (!selection) return;
    cancelWrapRef.current?.querySelector<HTMLElement>("button")?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !createJob.isPending) setSelection(null);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [selection, createJob.isPending]);

  const selectionName = !selection ? ""
    : selection.kind === "WINGET" ? (details.data?.display_name ?? selection.pkg.name)
    : selection.kind === "GUI_NEW" ? selection.file.name
    : selection.file.original_filename;
  const selectionMeta: [string, string][] = !selection ? []
    : selection.kind === "WINGET" ? [
        ["Package ID", selection.pkg.package_id],
        ["Version", selection.pkg.version || details.data?.version || "latest"],
        ["Source", selection.pkg.source || "winget"],
      ]
    : selection.kind === "GUI_NEW" ? [
        ["File", selection.file.name],
        ["Size", formatFileSize(selection.file.size)],
        ["Type", "new installer upload"],
      ]
    : [
        ["File", selection.file.original_filename],
        ["Size", formatFileSize(selection.file.file_size)],
        ["Type", "previously uploaded installer"],
      ];

  return <>
    <Panel className="mb-4">
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]"><Icon d={ICONS.package} className="h-5 w-5" /></span>
        <div className="min-w-0">
          <PanelTitle>Install software on this device</PanelTitle>
          <p className="mt-0.5 text-[12px] leading-relaxed text-[var(--color-muted)]">Search WinGet or run an uploaded installer in the logged-in Windows session. New installer screens require human approval.</p>
        </div>
      </div>

      <form className="my-4" onSubmit={(event) => { event.preventDefault(); setSearchedQuery(query.trim()); search.mutate(query.trim()); }}>
        <label htmlFor="device-winget-search" className="mb-1.5 block text-[12px] font-semibold text-[var(--color-foreground)]">Search WinGet packages</label>
        <div className="flex flex-wrap gap-2">
          <span className="relative min-w-64 flex-1">
            <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]"><Icon d={ICONS.search} className="h-3.5 w-3.5" /></span>
            <input id="device-winget-search" className={`${inputClass} w-full pl-8`} aria-label="Device WinGet search" aria-describedby="device-winget-search-help" placeholder="Search package name" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={128} required />
          </span>
          <Button className="bg-[var(--color-primary)] text-white shadow-sm transition hover:opacity-90" disabled={!query.trim() || search.isPending}>
            <span className="inline-flex items-center gap-1.5">{search.isPending && <Spinner />}{search.isPending ? "Searching…" : "Search WinGet"}</span>
          </Button>
          {(query || search.data || search.isError) && <Button type="button" onClick={() => { setQuery(""); setSearchedQuery(""); search.reset(); }}>Clear</Button>}
        </div>
        <p id="device-winget-search-help" className="mt-1.5 text-[11px] text-[var(--color-muted)]">Pick a result below to review the exact package before anything is installed.</p>
      </form>

      {search.isError && <QueryError error={search.error} />}
      {search.data && <div aria-live="polite">
        {!search.data.results.length
          ? <EmptyState icon={ICONS.search}>No packages found for “{searchedQuery}”.</EmptyState>
          : <>
            <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-[var(--color-muted)]">
              {search.data.results.length} package{search.data.results.length === 1 ? "" : "s"} for “{searchedQuery}”
            </p>
            <div className="-m-1">
              <div className="max-h-80 space-y-2 overflow-y-auto p-1 scroll-px-1" aria-label="WinGet search results">
                {search.data.results.map((pkg) => {
                  const selected = selection?.kind === "WINGET" && selection.pkg.package_id === pkg.package_id && selection.pkg.source === pkg.source;
                  return <button type="button" aria-pressed={selected} key={`${pkg.source}:${pkg.package_id}`}
                    onClick={() => { setScope("MACHINE"); setSelection({ kind: "WINGET", pkg }); }}
                    className={`flex w-full flex-wrap items-center gap-3 rounded-xl border p-3 text-left shadow-sm outline-none transition focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] ${selected
                      ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)]"
                      : "border-[var(--color-border)] bg-[var(--color-surface)] hover:border-[var(--color-primary)]/50 hover:bg-[var(--color-surface-subtle)]"}`}>
                    <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-lg ${selected ? "bg-[var(--color-primary)] text-white" : "bg-[var(--color-primary-soft)] text-[var(--color-primary)]"}`}>
                      <Icon d={selected ? ICONS.check : ICONS.package} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] font-semibold text-[var(--color-foreground)]" title={pkg.name}>{pkg.name}</span>
                      <span className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--color-muted)]">
                        <span className="rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5 font-mono">{pkg.package_id}</span>
                        <span className="rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5">v{pkg.version || "Latest"}</span>
                        {pkg.source && <span className="rounded-md bg-[var(--color-surface-subtle)] px-1.5 py-0.5">{pkg.source}</span>}
                      </span>
                    </span>
                    <span className="shrink-0 rounded-lg bg-[var(--color-primary)] px-3 py-1.5 text-[12px] font-semibold text-white shadow-sm">Install</span>
                  </button>;
                })}
              </div>
            </div>
          </>}
      </div>}

      <div className="mt-5 border-t border-[var(--color-border)] pt-4">
        <div className="flex items-start gap-3">
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-[var(--color-warning-soft)] text-[var(--color-warning)]"><Icon d={ICONS.monitor} className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-[13px] font-semibold text-[var(--color-foreground)]">Run a GUI installer</p>
            <p className="mt-0.5 text-[12px] leading-relaxed text-[var(--color-muted)]">Choose a new installer from this computer or reuse an uploaded EXE, MSI, or MSIX. The installer opens visibly on the device; GUI uninstall is not supported.</p>
          </div>
        </div>
        <input ref={guiInstallerInput} className="hidden" type="file" accept=".exe,.msi,.msix"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) setSelection({ kind: "GUI_NEW", file });
          }} />
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded-xl border border-dashed border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
          <Button onClick={() => guiInstallerInput.current?.click()}>
            <span className="inline-flex items-center gap-1.5"><Icon d={ICONS.upload} className="h-3.5 w-3.5" />Choose new installer</span>
          </Button>
          <span className="flex gap-1.5" aria-hidden="true">
            {["EXE", "MSI", "MSIX"].map((ext) => <span key={ext} className="rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-muted)]">{ext}</span>)}
          </span>
          <span className="text-[11px] text-[var(--color-muted)]">Uploaded first, then sent to the device for approval.</span>
        </div>

        <div className="mt-4">
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <p className="text-[12px] font-semibold text-[var(--color-foreground)]">
              Previously uploaded installers
              {availableInstallers.length > 0 && <span className="ml-2 rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 text-[11px] font-semibold text-[var(--color-muted)]">{availableInstallers.length}</span>}
            </p>
            {availableInstallers.length > 1 && <span className="relative">
              <span className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--color-muted)]"><Icon d={ICONS.search} className="h-3.5 w-3.5" /></span>
              <input className={`${inputClass} w-52 pl-8`} aria-label="Filter uploaded installers" placeholder="Filter by file name" value={uploadedFilter} onChange={(event) => setUploadedFilter(event.target.value)} />
            </span>}
          </div>
          {uploadedFiles.isError && <QueryError error={uploadedFiles.error} />}
          {uploadedFiles.isLoading ? <Loading label="Loading uploaded installers…" />
            : availableInstallers.length && !visibleInstallers.length
              ? <EmptyState icon={ICONS.search}>No uploaded installers match “{uploadedFilter.trim()}”.</EmptyState>
            : visibleInstallers.length ?
            <div className="-m-1">
              <div className="max-h-52 space-y-2 overflow-y-auto p-1 scroll-px-1" aria-label="Previously uploaded installers">
                {visibleInstallers.map((file) => {
                  const selected = selection?.kind === "GUI_UPLOADED" && selection.file.id === file.id;
                  return <div key={file.id} aria-current={selected || undefined}
                    className={`flex flex-wrap items-center gap-3 rounded-xl border p-3 shadow-sm transition ${selected
                      ? "border-[var(--color-primary)] bg-[var(--color-primary-soft)]"
                      : "border-[var(--color-border)] bg-[var(--color-surface)] hover:bg-[var(--color-surface-subtle)]"}`}>
                    <span className={`grid h-9 w-9 shrink-0 place-items-center rounded-lg ${selected ? "bg-[var(--color-primary)] text-white" : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"}`}>
                      <Icon d={selected ? ICONS.check : ICONS.file} />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] font-semibold text-[var(--color-foreground)]" title={file.original_filename}>{file.original_filename}</span>
                      <span className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-[var(--color-muted)]">
                        <span>{formatFileSize(file.file_size)}</span>
                        <span aria-hidden="true">·</span>
                        <span title={new Date(file.uploaded_at).toLocaleString()}>uploaded {relativeTime(file.uploaded_at)}</span>
                        <span aria-hidden="true">·</span>
                        <span title={new Date(file.expires_at).toLocaleString()}>expires {relativeTime(file.expires_at)}</span>
                      </span>
                    </span>
                    <Button onClick={() => setSelection({ kind: "GUI_UPLOADED", file })}>Use this file</Button>
                  </div>;
                })}
              </div>
            </div> : !uploadedFiles.isError && <EmptyState icon={ICONS.inbox}>No unexpired GUI installer uploads are available.</EmptyState>}
        </div>
      </div>
    </Panel>

    <Panel className="mb-4">
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"><Icon d={ICONS.clock} className="h-5 w-5" /></span>
        <div className="min-w-0">
          <PanelTitle>Recent jobs for this device</PanelTitle>
          <p className="mt-0.5 text-[12px] text-[var(--color-muted)]">Live status for the latest install and uninstall jobs.</p>
        </div>
      </div>
      <div className="mt-3">
        {jobs.isError && <QueryError error={jobs.error} />}
        {jobs.isLoading ? <Loading label="Loading device software jobs…" />
          : !jobs.data?.items.length ? <EmptyState icon={ICONS.inbox}>No software jobs for this device.</EmptyState>
          : <div className="space-y-2">
            {jobs.data.items.slice(0, 5).map((job) => {
              const progressMessage = displayJobProgressMessage(job.status, job.progress_message);
              const active = !["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"].includes(job.status);
              const percent = Math.min(100, Math.max(0, job.progress_percent ?? 0));
              return <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3 shadow-sm" key={job.id}>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="min-w-0 flex-1 truncate text-[12px] font-semibold text-[var(--color-foreground)]" title={job.source === "UPLOADED_INSTALLER" ? "uploaded installer" : job.package_id}>
                    {job.action} {job.source === "UPLOADED_INSTALLER" ? "uploaded installer" : job.package_id}
                  </span>
                  <StatusBadge status={job.status} />
                  <span className="text-[12px] font-semibold tabular-nums text-[var(--color-muted)]">{job.progress_percent}%</span>
                  <SoftwareJobCancelButton job={job} />
                </div>
                {active && <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-[var(--color-surface-subtle)]" role="progressbar" aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100} aria-label={`${job.action} progress`}>
                  <div className="h-full rounded-full bg-[var(--color-primary)] transition-[width] duration-500 motion-reduce:transition-none" style={{ width: `${percent}%` }} />
                </div>}
                {(progressMessage || job.error_message || (job.status === "SUCCEEDED" && job.result_summary)) && <p className={`mt-2 flex items-start gap-1.5 text-[12px] leading-relaxed ${job.error_message ? "text-[var(--color-danger)]" : "text-[var(--color-muted)]"}`}>
                  {job.error_message && <Icon d={ICONS.alert} className="mt-0.5 h-3.5 w-3.5" />}
                  <span>{[progressMessage, job.error_message || (job.status === "SUCCEEDED" ? job.result_summary : "")].filter(Boolean).join(" · ")}</span>
                </p>}
                {job.status === "FAILED" && job.result_summary && <p className="mt-1.5 rounded-lg bg-[var(--color-danger-soft)] px-2.5 py-1.5 text-[12px] leading-relaxed text-[var(--color-danger)]">{job.result_summary}</p>}
              </div>;
            })}
          </div>}
      </div>
    </Panel>

    {selection && <div className="fixed inset-0 z-[100] grid place-items-center overflow-y-auto bg-slate-950/45 p-4 backdrop-blur-sm" role="presentation">
      <section className="w-full max-w-lg rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl " role="alertdialog" aria-modal="true" aria-labelledby="device-install-title" aria-describedby="device-install-description">
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-xl bg-[var(--color-primary-soft)] text-[var(--color-primary)]"><Icon d={ICONS.package} className="h-5 w-5" /></span>
          <div className="min-w-0">
            <h2 id="device-install-title" className="text-lg font-bold leading-tight text-[var(--color-foreground)]">Confirm installation</h2>
            <p id="device-install-description" className="mt-0.5 text-[12px] leading-relaxed text-[var(--color-muted)]">
              {selection.kind === "GUI_NEW" && "This installer will be uploaded before it is sent to the device."}
              {selection.kind === "GUI_UPLOADED" && "This existing upload will be reused; it will not be uploaded again."}
              {selection.kind === "WINGET" && "Review the exact WinGet package before queueing the install."}
            </p>
          </div>
        </div>

        {selection.kind === "WINGET" && details.isLoading ? <div className="mt-4"><Loading label="Verifying exact WinGet package?" /></div>
          : selection.kind === "WINGET" && details.isError ? <div className="mt-4"><QueryError error={details.error} /></div>
          : <>
            <div className="mt-4 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3.5">
              <p className="truncate text-[14px] font-semibold text-[var(--color-foreground)]" title={selectionName}>{selectionName}</p>
              <dl className="mt-2.5 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[12px]">
                {selectionMeta.map(([label, value]) => <Fragment key={label}>
                  <dt className="font-medium text-[var(--color-muted)]">{label}</dt>
                  <dd className="min-w-0 truncate font-medium text-[var(--color-foreground)]" title={value}>{value}</dd>
                </Fragment>)}
              </dl>
              <p className="sr-only">{selection.kind === "WINGET" ? `${details.data?.display_name} · ${selection.pkg.package_id} · ${selection.pkg.version || details.data?.version || "latest"}` : selection.kind === "GUI_NEW" ? `${selection.file.name} · new installer upload` : `${selection.file.original_filename} · previously uploaded installer`}</p>
            </div>
            {selection.kind === "WINGET"
              ? <div className="mt-4">
                  <label htmlFor="device-install-scope" className="mb-1.5 block text-[12px] font-semibold text-[var(--color-foreground)]">Installation scope</label>
                  <select id="device-install-scope" aria-label="Device installation scope" aria-describedby="device-install-scope-help" className={`${inputClass} w-full`} value={scope} onChange={(event) => setScope(event.target.value as "MACHINE" | "USER")}>
                    <option value="MACHINE">Machine</option>
                    <option value="USER">Current user (foreground agent only)</option>
                  </select>
                  <p id="device-install-scope-help" className="mt-1.5 text-[11px] leading-relaxed text-[var(--color-muted)]">Machine installs for everyone on the device. Current user installs only for the signed-in user and needs the foreground agent.</p>
                </div>
              : <p className="mt-4 flex items-start gap-2 rounded-xl border border-[var(--color-warning)]/30 bg-[var(--color-warning-soft)] px-3 py-2.5 text-[12px] leading-relaxed text-[var(--color-warning)]">
                  <Icon d={ICONS.monitor} className="mt-0.5 h-4 w-4" />
                  <span>GUI installers run in the current interactive Windows session.</span>
                </p>}
          </>}

        {createJob.isError && <div role="alert" className="mt-4 flex items-start gap-2 rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger-soft)] px-3 py-2.5 text-[12px] leading-relaxed text-[var(--color-danger)]">
          <Icon d={ICONS.alert} className="mt-0.5 h-4 w-4" /><span>{createJob.error.message}</span>
        </div>}
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <span ref={cancelWrapRef}><Button disabled={createJob.isPending} onClick={() => setSelection(null)}>Cancel</Button></span>
          <Button className="bg-[var(--color-primary)] text-white shadow-sm transition hover:opacity-90 disabled:opacity-60" disabled={(selection.kind === "WINGET" && (details.isLoading || details.isError)) || createJob.isPending} onClick={() => createJob.mutate()}>
            <span className="inline-flex items-center gap-1.5">{createJob.isPending && <Spinner />}{createJob.isPending ? "Submitting…" : "Confirm installation"}</span>
          </Button>
        </div>
      </section>
    </div>}
  </>;
}
