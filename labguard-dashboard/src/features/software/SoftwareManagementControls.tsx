import { useEffect, useId, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Download, History, Inbox, Loader2, Package, PackageOpen, PackageSearch, Plus, Search, Trash2, X } from "lucide-react";
import { Link } from "react-router-dom";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import { useAuth } from "../auth/AuthProvider";
import { canManageLabs } from "../auth/api";
import type { SoftwareCatalogPackage } from "../../lib/types";
import { softwareApi } from "./api";
import { displayJobProgressMessage } from "./jobProgress";
import { SoftwareJobCancelButton } from "./SoftwareJobCancelButton";

type Selection = { action: "INSTALL"; pkg: SoftwareCatalogPackage };
const selectClass = "h-9 min-w-0 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px] text-[var(--color-foreground)] transition focus:border-[var(--color-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--color-primary-soft)] disabled:cursor-not-allowed disabled:opacity-60";
const FINISHED_JOB_STATES = ["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"];
const ACTIVE_JOB_STATES = new Set(["PENDING", "DISPATCHED", "RUNNING"]);

const STATUS_STYLES: Record<string, { badge: string; dot: string }> = {
  PENDING: { badge: "bg-[var(--color-warning-soft)] text-[var(--color-warning)]", dot: "bg-[var(--color-warning)]" },
  DISPATCHED: { badge: "bg-[var(--color-primary-soft)] text-[var(--color-primary)]", dot: "bg-[var(--color-primary)]" },
  RUNNING: { badge: "bg-[var(--color-primary-soft)] text-[var(--color-primary)]", dot: "bg-[var(--color-primary)]" },
  SUCCEEDED: { badge: "bg-[var(--color-success-soft)] text-[var(--color-success)]", dot: "bg-[var(--color-success)]" },
  FAILED: { badge: "bg-[var(--color-danger-soft)] text-[var(--color-danger)]", dot: "bg-[var(--color-danger)]" },
  CANCELLED: { badge: "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]", dot: "bg-[var(--color-muted)]" },
  EXPIRED: { badge: "bg-[var(--color-warning-soft)] text-[var(--color-warning)]", dot: "bg-[var(--color-warning)]" },
};

function StatusBadge({ status }: { status: string }) {
  const style = STATUS_STYLES[status] ?? { badge: "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]", dot: "bg-[var(--color-muted)]" };
  const active = ACTIVE_JOB_STATES.has(status);
  return <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-[10px] font-bold tracking-wide ${style.badge}`}>
    <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${style.dot} ${active ? "motion-safe:animate-pulse" : ""}`} aria-hidden="true" />
    {status}
  </span>;
}

function ActionBadge({ action }: { action: string }) {
  const install = action === "INSTALL";
  return <span className={`inline-flex items-center gap-1 whitespace-nowrap rounded-md px-1.5 py-0.5 text-[10px] font-bold tracking-wide ${install ? "bg-[var(--color-primary-soft)] text-[var(--color-primary)]" : "bg-[var(--color-warning-soft)] text-[var(--color-warning)]"}`}>
    {install ? <Download size={10} aria-hidden="true" /> : <Trash2 size={10} aria-hidden="true" />}
    {action}
  </span>;
}

function relativeTime(iso: string): string {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return new Date(iso).toLocaleString();
  const seconds = Math.round((Date.now() - then) / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 30) return `${days}d ago`;
  return new Date(then).toLocaleDateString();
}

export function SoftwareManagementControls({ id }: { id: string }) {
  const { admin } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const [repositorySearch, setRepositorySearch] = useState("");
  const [repositorySource, setRepositorySource] = useState("winget");
  const [importedPackages, setImportedPackages] = useState<Record<string, string>>({});
  const [manager, setManager] = useState<"ALL" | "WINGET" | "GUI">("ALL");
  const [selection, setSelection] = useState<Selection | null>(null);
  const [scope, setScope] = useState<"MACHINE" | "USER">("MACHINE");
  const [version, setVersion] = useState("");
  const [confirmClear, setConfirmClear] = useState(false);
  const clearTriggerRef = useRef<HTMLSpanElement>(null);
  const clearDismissRef = useRef<HTMLSpanElement>(null);
  const selectionDismissRef = useRef<HTMLSpanElement>(null);
  const clearTitleId = useId();
  const clearDescriptionId = useId();
  const catalog = useQuery({ queryKey: ["software-catalog", search, manager], queryFn: () => softwareApi.catalog({ search, approved: true, ...(manager === "ALL" ? {} : { package_manager: manager }) }) });
  const canDiscover = admin?.role === "SUPER_ADMIN";
  const wingetSources = useQuery({
    queryKey: ["winget-discovery-sources"],
    queryFn: softwareApi.wingetSources,
    enabled: canDiscover,
  });
  const searchRepository = useMutation({
    mutationFn: ({ query, source }: { query: string; source: string }) =>
      softwareApi.searchWingetRepository(query, source, id),
    onError: (error: Error) => toast("WinGet repository search failed. " + error.message, "error"),
  });
  const importDiscovered = useMutation({
    mutationFn: ({ package_id, source, discovery_id }: { package_id: string; source: string; discovery_id: string }) =>
      softwareApi.importWingetPackage({ package_id, source, discovery_id, supported_scopes: ["MACHINE"] }),
    onSuccess: (result) => {
      setImportedPackages((current) => ({ ...current, [result.package.package_id.toLowerCase()]: result.package.approval_status }));
      void qc.invalidateQueries({ queryKey: ["software-catalog"] });
      toast(result.created ? "WinGet package added for Super Admin approval. Review it in Software Deployment." : "This WinGet package is already in the catalog.");
    },
    onError: (error: Error) => toast("Package could not be imported. " + error.message, "error"),
  });
  const jobs = useQuery({ queryKey: ["software-jobs", id], queryFn: () => softwareApi.jobs(id), refetchInterval: 3000 });
  const clearJobs = useMutation({
    mutationFn: () => softwareApi.clearJobs(id),
    onSuccess: ({ deleted_count }) => {
      void qc.invalidateQueries({ queryKey: ["software-jobs", id] });
      void qc.invalidateQueries({ queryKey: ["software-jobs"] });
      toast(`Cleared ${deleted_count} finished software job${deleted_count === 1 ? "" : "s"}.`);
    },
    onError: (error: Error) => toast(`Could not clear software job history. ${error.message}`, "error"),
  });
  const createJob = useMutation({
    mutationFn: (body: Parameters<typeof softwareApi.createJob>[1]) => softwareApi.createJob(id, body),
    onSuccess: () => {
      toast("Software job queued. It will be delivered when the device is connected.");
      setSelection(null);
      setVersion("");
      void qc.invalidateQueries({ queryKey: ["software-jobs", id] });
      void qc.invalidateQueries({ queryKey: ["software-jobs"] });
    },
    onError: (error: Error) => toast("Software job was not queued. " + error.message, "error"),
  });
  const approved = catalog.data ?? [];
  const canManage = canManageLabs(admin?.role);
  const hasFinishedJobs = Boolean(jobs.data?.items.some((job) => FINISHED_JOB_STATES.includes(job.status)));
  const submit = () => {
    if (!selection) return;
    const body = {
      action: "INSTALL" as const, catalog_package_id: selection.pkg.id,
      installation_scope: scope,
      ...(selection.pkg.version_policy === "SELECTABLE" ? { version } : {}),
    };
    createJob.mutate(body);
  };

  const closeClearConfirm = () => {
    if (clearJobs.isPending) return;
    setConfirmClear(false);
    clearTriggerRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
  };

  // Focus the safe "Keep history" action when the clear dialog opens, and
  // the Cancel action when the install confirmation opens.
  useEffect(() => {
    if (confirmClear) clearDismissRef.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus();
  }, [confirmClear]);
  useEffect(() => {
    if (selection) selectionDismissRef.current?.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus();
  }, [selection]);

  // Escape dismisses whichever dialog is open, unless its mutation is
  // already in flight.
  useEffect(() => {
    if (!confirmClear && !selection) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (confirmClear) {
        if (!clearJobs.isPending) closeClearConfirm();
      } else if (selection && !createJob.isPending) {
        setSelection(null);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
    // closeClearConfirm only reads current state/refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [confirmClear, selection, clearJobs.isPending, createJob.isPending]);

  return <>
    <Panel className="mt-4">
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true">
          <Package size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <PanelTitle>Approved software catalog{catalog.data && <span className="ml-2 rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 align-middle text-[11px] font-semibold text-[var(--color-muted)]">{approved.length} shown</span>}</PanelTitle>
          <p className="mt-0.5 text-[12px] text-[var(--color-muted)]">Packages approved for installation on this device.</p>
        </div>
      </div>
      <div className="my-3 flex flex-wrap items-center gap-2">
        <label className="flex min-w-[220px] flex-1 items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2.5 transition focus-within:border-[var(--color-primary)] focus-within:ring-2 focus-within:ring-[var(--color-primary-soft)]">
          <Search size={14} className="shrink-0 text-[var(--color-muted)]" aria-hidden="true" />
          <input className="h-9 w-full min-w-0 bg-transparent text-[12px] text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)]" aria-label="Search approved packages" placeholder="Search approved packages" value={search} onChange={(event) => setSearch(event.target.value)} />
          {search && <button type="button" className="grid h-5 w-5 shrink-0 place-items-center rounded-full text-[var(--color-muted)] transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]" aria-label="Clear package search" onClick={() => setSearch("")}>
            <X size={12} aria-hidden="true" />
          </button>}
        </label>
        <select className={selectClass} aria-label="Filter package manager" value={manager} onChange={(event) => setManager(event.target.value as typeof manager)}><option value="ALL">All package managers</option><option value="WINGET">WinGet</option><option value="GUI">GUI installer</option></select>
      </div>
      {canDiscover && <section className="mb-4 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3 sm:p-4" aria-label="WinGet repository discovery">
        <div className="flex items-start gap-3">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true">
            <PackageSearch size={15} />
          </span>
          <div className="min-w-0">
            <h3 className="text-[12px] font-semibold text-[var(--color-foreground)]">Search WinGet Repository</h3>
            <p className="mt-0.5 text-[12px] leading-relaxed text-[var(--color-muted)]">This searches packages available from the server's WinGet source. Results are separate from the approved packages below.</p>
          </div>
        </div>
        {wingetSources.isLoading && <div className="py-3"><Loading label="Loading WinGet sources…" /></div>}
        {wingetSources.isError && <div className="mt-3"><QueryError error={wingetSources.error} /></div>}
        {wingetSources.data && <form className="mt-3 flex flex-wrap gap-2" onSubmit={(event) => {
          event.preventDefault();
          const sources = wingetSources.data?.sources ?? [];
          const source = sources.some((item) => item.name === repositorySource) ? repositorySource : sources[0]?.name ?? "winget";
          searchRepository.mutate({ query: repositorySearch.trim(), source });
        }}>
          <input className={`${selectClass} min-w-[220px] flex-1`} aria-label="WinGet repository search text" placeholder="Search available WinGet packages" value={repositorySearch} onChange={(event) => setRepositorySearch(event.target.value)} maxLength={128} required />
          <select className={selectClass} aria-label="WinGet repository source" value={repositorySource} onChange={(event) => setRepositorySource(event.target.value)}>
            {wingetSources.data.sources.map((source) => <option key={source.name} value={source.name}>{source.name}</option>)}
          </select>
          <Button className="transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60" disabled={!repositorySearch.trim() || searchRepository.isPending}>
            {searchRepository.isPending
              ? <Loader2 size={13} className="motion-safe:animate-spin" aria-hidden="true" />
              : <Search size={13} aria-hidden="true" />}
            {searchRepository.isPending ? "Searching…" : "Search WinGet Repository"}
          </Button>
        </form>}
        {searchRepository.isPending && <div className="py-3"><Loading label="Searching the WinGet repository…" /></div>}
        {searchRepository.isError && <div className="mt-3"><QueryError error={searchRepository.error} /></div>}
        {searchRepository.data && <div className="mt-3" aria-live="polite">
          <p className="flex flex-wrap items-center gap-1.5 text-[12px] text-[var(--color-muted)]">
            <span className="font-semibold text-[var(--color-foreground)]">{searchRepository.data.results.length} result(s)</span>
            <span>from</span>
            <span className="rounded-md bg-[var(--color-surface)] px-1.5 py-0.5 text-[11px] font-semibold text-[var(--color-foreground)]">{searchRepository.data.source}</span>
            <span aria-hidden="true">·</span>
            <span>WinGet {searchRepository.data.winget_version}</span>
          </p>
          {!searchRepository.data.results.length ? <div className="flex flex-col items-center gap-2 py-6 text-center">
              <span className="grid h-9 w-9 place-items-center rounded-full bg-[var(--color-surface)] text-[var(--color-muted)]" aria-hidden="true"><Inbox size={16} /></span>
              <p className="text-[12px] text-[var(--color-muted)]">No available packages matched that search.</p>
            </div> :
            <div className="mt-2 grid gap-2">{searchRepository.data.results.map((result) => {
              const importedStatus = importedPackages[result.package_id.toLowerCase()];
              const status = importedStatus ?? result.catalog_status;
              const importingThis = importDiscovered.isPending && importDiscovered.variables?.package_id === result.package_id && importDiscovered.variables?.source === result.source;
              return <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2.5 transition hover:border-[var(--color-primary)]" key={result.source + ":" + result.package_id}>
                <div className="min-w-0">
                  <strong className="block break-words text-[12px] text-[var(--color-foreground)]">{result.name}</strong>
                  <span className="break-all font-mono text-[11px] text-[var(--color-muted)]">{result.package_id}</span>
                  <span className="text-[12px] text-[var(--color-muted)]"> · {result.version ?? "Version unavailable"} · {result.source}</span>
                </div>
                {status ? <span className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-semibold ${importedStatus ? "bg-[var(--color-success-soft)] text-[var(--color-success)]" : "bg-[var(--color-surface-subtle)] text-[var(--color-muted)]"}`}>
                    {importedStatus && <CheckCircle2 size={11} aria-hidden="true" />}
                    {importedStatus ? "Added for approval" : "In catalog"} · {status}
                  </span> :
                  result.source.toLowerCase() !== "winget" ? <span className="inline-flex max-w-xs items-start gap-1.5 text-[12px] text-[var(--color-warning)]"><AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />Search only · client deployment currently uses the winget source</span> :
                    <Button className="transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60" disabled={importDiscovered.isPending} onClick={() => importDiscovered.mutate({ package_id: result.package_id, source: result.source, discovery_id: result.discovery_id })}>
                      {importingThis
                        ? <Loader2 size={13} className="motion-safe:animate-spin" aria-hidden="true" />
                        : <Plus size={13} aria-hidden="true" />}
                      {importingThis ? "Adding…" : "Add for approval"}
                    </Button>}
              </div>;
            })}</div>}
        </div>}
      </section>}
      {catalog.isError && <div className="mt-3"><QueryError error={catalog.error} /></div>}
      {catalog.isLoading ? <div className="py-6"><Loading label="Loading approved catalog…" /></div> : !approved.length ?
        <div className="flex min-h-[210px] flex-col items-center justify-center gap-2 px-4 text-center">
          <span className="grid h-11 w-11 place-items-center rounded-full bg-[var(--color-surface-subtle)] text-[var(--color-muted)]" aria-hidden="true"><PackageOpen size={19} /></span>
          <strong className="text-xs text-[var(--color-foreground)]">No approved packages found</strong>
          <span className="max-w-lg text-[12px] leading-relaxed text-[var(--color-muted)]">WinGet packages appear here after a Super Admin reviews and approves them.</span>
          {admin?.role === "SUPER_ADMIN" && <Link className="mt-1 rounded-lg text-[12px] font-semibold text-[var(--color-primary)] underline-offset-2 transition hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]" to="/deployment">Review software catalog</Link>}
        </div> :
        <div className="divide-y divide-[var(--color-border)]">{approved.map((pkg) => {
          const versionLabel = pkg.version_policy === "PINNED" ? pkg.approved_version : pkg.version_policy.toLowerCase();
          return <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg px-2 py-3 transition hover:bg-[var(--color-surface-subtle)]" key={pkg.id}>
            <div className="flex min-w-0 items-start gap-3">
              <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--color-surface-subtle)] text-[var(--color-muted)]" aria-hidden="true">
                <Package size={14} />
              </span>
              <div className="min-w-0">
                <strong className="block break-words text-[12px] text-[var(--color-foreground)]">{pkg.display_name}</strong>
                <span className="break-all font-mono text-[11px] text-[var(--color-muted)]">{pkg.package_id}</span>
                <span className="mt-1.5 flex flex-wrap items-center gap-1.5">
                  <span className="rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-muted)]">{pkg.package_manager}</span>
                  {versionLabel && <span className="rounded-md bg-[var(--color-primary-soft)] px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-primary)]">{versionLabel}</span>}
                </span>
                <span className="mt-1 block text-[12px] text-[var(--color-muted)]">{pkg.publisher || "Publisher unavailable"} · {pkg.source}</span>
              </div>
            </div>
            {canManage && <Button className="bg-[var(--color-primary)] text-white transition hover:brightness-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1" onClick={() => { setScope(pkg.supported_scopes[0] ?? "MACHINE"); setSelection({ action: "INSTALL", pkg }); }}>
              <Download size={13} aria-hidden="true" />Install
            </Button>}
          </div>;
        })}</div>}
    </Panel>
    <Panel className="mt-4">
      <div className="flex items-start gap-3">
        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true">
          <History size={16} />
        </span>
        <div className="min-w-0 flex-1">
          <PanelTitle aside={canManage ? <span ref={clearTriggerRef} className="inline-flex" title={!hasFinishedJobs && !clearJobs.isPending ? "No finished jobs to clear" : undefined}>
            <Button
              className="border-[var(--color-danger)] bg-[var(--color-danger-soft)] text-[var(--color-danger)] transition hover:brightness-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-danger)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-50"
              aria-haspopup="dialog"
              disabled={clearJobs.isPending || !hasFinishedJobs}
              onClick={() => setConfirmClear(true)}
            >
              {clearJobs.isPending
                ? <Loader2 size={13} className="motion-safe:animate-spin" aria-hidden="true" />
                : <Trash2 size={13} aria-hidden="true" />}
              {clearJobs.isPending ? "Clearing…" : "Clear finished jobs"}
            </Button>
          </span> : undefined}>Software jobs <span className="ml-1 rounded-full bg-[var(--color-surface-subtle)] px-2 py-0.5 align-middle text-[11px] font-semibold text-[var(--color-muted)]">{jobs.data?.total ?? 0}</span></PanelTitle>
          <p className="mt-0.5 text-[12px] text-[var(--color-muted)]">Install and uninstall jobs queued for this device.</p>
        </div>
      </div>
      {jobs.isError && <div className="mt-3"><QueryError error={jobs.error} /></div>}
      {jobs.isLoading ? <div className="py-6"><Loading label="Loading software jobs…" /></div> : !jobs.data?.items.length ?
        <div className="flex flex-col items-center gap-2 px-4 py-10 text-center">
          <span className="grid h-11 w-11 place-items-center rounded-full bg-[var(--color-surface-subtle)] text-[var(--color-muted)]" aria-hidden="true"><History size={19} /></span>
          <p className="text-[12px] font-semibold text-[var(--color-foreground)]">No software jobs for this device.</p>
          <p className="max-w-md text-[12px] text-[var(--color-muted)]">Jobs you queue for this device will appear here with their progress and result.</p>
        </div> :
        <div className="-mx-1 mt-2 overflow-x-auto p-1 scroll-px-1"><table className="w-full min-w-[760px] text-left text-[12px]">
          <thead><tr className="border-b border-[var(--color-border)] text-[var(--color-muted)]">{["Application", "Action", "Status", "Progress", "Started", "Result", ""].map((field, index) => <th scope="col" className={`sticky top-0 z-10 bg-[var(--color-surface)] px-2 py-2 text-[10px] font-bold uppercase tracking-wider ${index === 6 ? "text-right" : ""}`} key={field || index}>{field}</th>)}</tr></thead>
          <tbody>{jobs.data.items.map((job) => {
            const displayName = approved.find((pkg) => pkg.id === job.catalog_package_id)?.display_name;
            const percent = Math.min(100, Math.max(0, job.progress_percent));
            const barClass = ACTIVE_JOB_STATES.has(job.status)
              ? "bg-[var(--color-primary)]"
              : job.status === "SUCCEEDED"
                ? "bg-[var(--color-success)]"
                : job.status === "FAILED"
                  ? "bg-[var(--color-danger)]"
                  : "bg-[var(--color-muted)]";
            const result = job.error_message || job.result_summary || job.result_code || "—";
            return <tr className="border-b border-[var(--color-border)] align-top transition last:border-0 hover:bg-[var(--color-surface-subtle)]" key={job.id}>
              <td className="px-2 py-3">
                <span className="block break-words font-semibold text-[var(--color-foreground)]">{displayName ?? job.package_id}</span>
                {displayName && <span className="block break-all font-mono text-[11px] font-normal text-[var(--color-muted)]">{job.package_id}</span>}
              </td>
              <td className="px-2 py-3"><ActionBadge action={job.action} /></td>
              <td className="px-2 py-3"><StatusBadge status={job.status} /></td>
              <td className="px-2 py-3 text-[var(--color-muted)]">
                <span className="flex items-center gap-2">
                  <span className="h-1.5 w-24 shrink-0 overflow-hidden rounded-full bg-[var(--color-border)]" role="progressbar" aria-label={`Progress for ${job.package_id}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
                    <span className={`block h-full rounded-full transition-[width] motion-safe:duration-500 ${barClass}`} style={{ width: `${percent}%` }} />
                  </span>
                  <span className="font-semibold tabular-nums text-[var(--color-foreground)]">{job.progress_percent}%</span>
                </span>
                <span className="mt-1 block max-w-[240px] text-[11px] leading-snug">{displayJobProgressMessage(job.status, job.progress_message)}</span>
              </td>
              <td className="whitespace-nowrap px-2 py-3 text-[var(--color-muted)]">
                {job.started_at
                  ? <time dateTime={job.started_at} title={new Date(job.started_at).toLocaleString()}>
                      <span className="block font-medium text-[var(--color-foreground)]">{relativeTime(job.started_at)}</span>
                      <span className="block text-[11px]">{new Date(job.started_at).toLocaleDateString()}</span>
                    </time>
                  : <span className="italic" title="Not started yet">—</span>}
              </td>
              <td className="max-w-[240px] break-words px-2 py-3">
                {job.error_message
                  ? <span className="flex items-start gap-1.5 text-[var(--color-danger)]"><AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden="true" /><span>{result}</span></span>
                  : <span className="text-[var(--color-muted)]">{result}</span>}
              </td>
              <td className="px-2 py-3 text-right"><SoftwareJobCancelButton job={job} canCancel={canManage} /></td>
            </tr>;
          })}</tbody>
        </table></div>}
    </Panel>
    {confirmClear && <div className="fixed inset-0 z-[130] flex overflow-y-auto bg-slate-950/50 p-4 backdrop-blur-sm" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) closeClearConfirm(); }}>
      <section className="m-auto w-full max-w-md rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" role="alertdialog" aria-modal="true" aria-labelledby={clearTitleId} aria-describedby={clearDescriptionId}>
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-[var(--color-danger-soft)] text-[var(--color-danger)]" aria-hidden="true">
            <Trash2 size={18} />
          </span>
          <div className="min-w-0">
            <h2 id={clearTitleId} className="text-[15px] font-bold leading-snug text-[var(--color-foreground)]">Clear finished jobs?</h2>
            <p id={clearDescriptionId} className="mt-1.5 text-[12px] leading-relaxed text-[var(--color-muted)]">Clear finished software job history for this device? Active jobs will remain.</p>
          </div>
        </div>
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <span ref={clearDismissRef} className="inline-flex">
            <Button className="transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60" disabled={clearJobs.isPending} onClick={closeClearConfirm}>Keep history</Button>
          </span>
          <Button
            className="border-[var(--color-danger)] bg-[var(--color-danger)] text-white transition hover:brightness-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-danger)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60"
            disabled={clearJobs.isPending}
            onClick={() => clearJobs.mutate(undefined, { onSuccess: () => setConfirmClear(false) })}
          >
            {clearJobs.isPending
              ? <Loader2 size={13} className="motion-safe:animate-spin" aria-hidden="true" />
              : <Trash2 size={13} aria-hidden="true" />}
            {clearJobs.isPending ? "Clearing…" : "Clear finished jobs"}
          </Button>
        </div>
      </section>
    </div>}
    {selection && <div className="fixed inset-0 z-[100] flex overflow-y-auto bg-slate-950/50 p-4 backdrop-blur-sm" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !createJob.isPending) setSelection(null); }}>
      <section className="m-auto w-full max-w-lg rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" role="alertdialog" aria-modal="true" aria-labelledby="software-job-confirm-title">
        <div className="flex items-start gap-3">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-[var(--color-primary-soft)] text-[var(--color-primary)]" aria-hidden="true">
            <Download size={18} />
          </span>
          <h2 id="software-job-confirm-title" className="pt-1.5 text-lg font-bold text-[var(--color-foreground)]">Confirm {selection.action.toLowerCase()}</h2>
        </div>
        <p className="my-3 break-words text-[12px] leading-relaxed text-[var(--color-muted)]">This will run the approved package manager on this device. Target device: <strong className="break-all text-[var(--color-foreground)]">{id}</strong>. Package: <strong className="text-[var(--color-foreground)]">{selection.pkg.display_name} ({selection.pkg.package_id})</strong>.</p>
        {selection.action === "INSTALL" && <div className="grid gap-3 rounded-xl border border-[var(--color-border)] bg-[var(--color-surface-subtle)] p-3">
          {selection.pkg.supported_scopes.length > 1 && <label className="grid gap-1.5 text-[12px] font-medium text-[var(--color-muted)]">Installation scope <select className={`${selectClass} w-full`} value={scope} onChange={(event) => setScope(event.target.value as "MACHINE" | "USER")}>{selection.pkg.supported_scopes.map((value) => <option key={value}>{value}</option>)}</select></label>}
          <p className="flex flex-wrap items-center gap-1.5 text-[12px] text-[var(--color-muted)]">
            <span>Version policy:</span>
            <span className="rounded-md bg-[var(--color-primary-soft)] px-1.5 py-0.5 text-[10px] font-bold tracking-wide text-[var(--color-primary)]">{selection.pkg.version_policy}</span>
            {selection.pkg.approved_version && <span className="font-semibold text-[var(--color-foreground)]">· {selection.pkg.approved_version}</span>}
          </p>
          {selection.pkg.version_policy === "SELECTABLE" && <label className="grid gap-1.5 text-[12px] font-medium text-[var(--color-muted)]">Requested version <input className={`${selectClass} w-full`} value={version} onChange={(event) => setVersion(event.target.value)} placeholder="1.2.3" /></label>}
        </div>}
        {createJob.isError && <div role="alert" className="mt-3 flex items-start gap-2 rounded-lg bg-[var(--color-danger-soft)] px-3 py-2 text-[12px] text-[var(--color-danger)]"><AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" /><span className="break-words">{createJob.error.message}</span></div>}
        <div className="mt-5 flex flex-wrap justify-end gap-2">
          <span ref={selectionDismissRef} className="inline-flex">
            <Button className="transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60" disabled={createJob.isPending} onClick={() => setSelection(null)}>Cancel</Button>
          </span>
          <Button className="bg-[var(--color-primary)] text-white transition hover:brightness-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-60" disabled={createJob.isPending || (selection.pkg.version_policy === "SELECTABLE" && !version)} onClick={submit}>
            {createJob.isPending
              ? <Loader2 size={13} className="motion-safe:animate-spin" aria-hidden="true" />
              : <Download size={13} aria-hidden="true" />}
            {createJob.isPending ? "Submitting…" : "Confirm installation"}
          </Button>
        </div>
      </section>
    </div>}
  </>;
}
