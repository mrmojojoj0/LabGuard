import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Loading, Panel, PanelTitle, QueryError } from "../../components/ui";
import { useToast } from "../../components/Toast";
import type { FileUploadRecord, SoftwareCatalogPackage, WingetDiscoveryResult } from "../../lib/types";
import { filesApi } from "../files/api";
import { softwareApi } from "./api";
import { displayJobProgressMessage } from "./jobProgress";
import { SoftwareJobCancelButton } from "./SoftwareJobCancelButton";

type Selection =
  | { kind: "WINGET"; pkg: WingetDiscoveryResult }
  | { kind: "CHOCO"; pkg: SoftwareCatalogPackage }
  | { kind: "GUI_NEW"; file: File }
  | { kind: "GUI_UPLOADED"; file: FileUploadRecord };

const inputClass = "h-9 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-2 text-[12px] text-[var(--color-foreground)]";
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

export function DeviceSoftwareInstaller({ deviceId }: { deviceId: string }) {
  const toast = useToast();
  const qc = useQueryClient();
  const guiInstallerInput = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState("");
  const [searchedQuery, setSearchedQuery] = useState("");
  const [scope, setScope] = useState<"MACHINE" | "USER">("MACHINE");
  const [selection, setSelection] = useState<Selection | null>(null);
  const [submittedJobId, setSubmittedJobId] = useState<string | null>(null);
  const refreshHandled = useRef(false);
  const search = useMutation({
    mutationFn: (value: string) => softwareApi.searchWingetRepository(value, "winget"),
    onError: (error: Error) => toast(`WinGet search failed. ${error.message}`, "error"),
  });
  const chocolatey = useQuery({
    queryKey: ["software-catalog", "approved-chocolatey"],
    queryFn: () => softwareApi.catalog({ package_manager: "CHOCO", approved: true }),
  });
  const details = useQuery({
    queryKey: ["winget-package-details", selection?.kind === "WINGET" ? selection.pkg.package_id : null],
    queryFn: () => softwareApi.wingetPackageDetails((selection as Extract<Selection, { kind: "WINGET" }>).pkg.package_id),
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
  const createJob = useMutation({
    mutationFn: async () => {
      if (!selection) throw new Error("Choose an installer first.");
      if (selection.kind === "WINGET") return softwareApi.createJob(deviceId, {
        action: "INSTALL", package_manager: "WINGET", package_id: selection.pkg.package_id,
        source: "winget", installation_scope: scope,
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
      return softwareApi.createJob(deviceId, { action: "INSTALL", catalog_package_id: selection.pkg.id,
        installation_scope: "MACHINE" });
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

  return <>
    <Panel className="mb-4">
      <PanelTitle>Install software on this device</PanelTitle>
      <p className="mb-2 text-[12px] text-[var(--color-muted)]">Search WinGet, use an approved Chocolatey package, or run an uploaded installer in the logged-in Windows session. New installer screens require human approval.</p>
      <form className="my-3 flex flex-wrap gap-2" onSubmit={(event) => { event.preventDefault(); setSearchedQuery(query.trim()); search.mutate(query.trim()); }}>
        <input className={`${inputClass} min-w-64 flex-1`} aria-label="Device WinGet search" placeholder="Search package name" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={128} required />
        <Button disabled={!query.trim() || search.isPending}>{search.isPending ? "Searching…" : "Search WinGet"}</Button>
        {(query || search.data || search.isError) && <Button type="button" onClick={() => { setQuery(""); setSearchedQuery(""); search.reset(); }}>Clear</Button>}
      </form>
      {search.isError && <QueryError error={search.error} />}
      {search.data && <div className="divide-y divide-[var(--color-border)]" aria-live="polite">
        {!search.data.results.length ? <p className="py-2 text-[12px] text-[var(--color-muted)]">No packages found for “{searchedQuery}”.</p> : search.data.results.map((pkg) => <div className="flex flex-wrap items-center justify-between gap-3 py-2" key={`${pkg.source}:${pkg.package_id}`}>
          <span className="text-[12px] text-[var(--color-foreground)]">{pkg.name} <span className="text-[var(--color-muted)]">· {pkg.package_id} · {pkg.version || "Latest"}</span></span>
          <Button onClick={() => { setScope("MACHINE"); setSelection({ kind: "WINGET", pkg }); }}>Install</Button>
        </div>)}
      </div>}
      {chocolatey.isError && <QueryError error={chocolatey.error} />}
      {chocolatey.isLoading ? <Loading label="Loading approved Chocolatey packages…" /> : chocolatey.data?.length ? <div className="mt-2 divide-y divide-[var(--color-border)]">
        {chocolatey.data.map((pkg) => <div className="flex flex-wrap items-center justify-between gap-3 py-2" key={pkg.id}>
          <span className="text-[12px] text-[var(--color-foreground)]">{pkg.display_name} <span className="text-[var(--color-muted)]">· {pkg.package_id} · machine scope</span></span>
          <Button onClick={() => setSelection({ kind: "CHOCO", pkg })}>Install Chocolatey package</Button>
        </div>)}
      </div> : <p className="text-[12px] text-[var(--color-muted)]">No approved Chocolatey packages are available.</p>}
      <div className="mt-4 border-t border-[var(--color-border)] pt-3">
        <p className="mb-2 text-[12px] font-semibold text-[var(--color-foreground)]">Run a GUI installer</p>
        <p className="mb-2 text-[12px] text-[var(--color-muted)]">Choose a new installer from this computer or reuse an uploaded EXE, MSI, or MSIX. The installer opens visibly on the device; GUI uninstall is not supported.</p>
        <input ref={guiInstallerInput} className="hidden" type="file" accept=".exe,.msi,.msix"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0];
            event.currentTarget.value = "";
            if (file) setSelection({ kind: "GUI_NEW", file });
          }} />
        <Button onClick={() => guiInstallerInput.current?.click()}>Choose new installer</Button>
        <div className="mt-3 border-t border-[var(--color-border)] pt-3">
          <p className="mb-2 text-[12px] font-semibold text-[var(--color-foreground)]">Previously uploaded installers</p>
          {uploadedFiles.isError && <QueryError error={uploadedFiles.error} />}
          {uploadedFiles.isLoading ? <Loading label="Loading uploaded installers…" /> : availableInstallers.length ?
            <div className="max-h-52 divide-y divide-[var(--color-border)] overflow-y-auto">
              {availableInstallers.map((file) => <div className="flex flex-wrap items-center justify-between gap-2 py-2" key={file.id}>
                <span className="min-w-0 text-[12px] text-[var(--color-foreground)]">
                  <span className="block truncate" title={file.original_filename}>{file.original_filename}</span>
                  <span className="text-[12px] text-[var(--color-muted)]">{formatFileSize(file.file_size)} · uploaded {new Date(file.uploaded_at).toLocaleString()}</span>
                </span>
                <Button onClick={() => setSelection({ kind: "GUI_UPLOADED", file })}>Use this file</Button>
              </div>)}
            </div> : !uploadedFiles.isError && <p className="text-[12px] text-[var(--color-muted)]">No unexpired GUI installer uploads are available.</p>}
        </div>
      </div>
    </Panel>
    <Panel className="mb-4">
      <PanelTitle>Recent jobs for this device</PanelTitle>
      {jobs.isError && <QueryError error={jobs.error} />}
      {jobs.isLoading ? <Loading label="Loading device software jobs…" /> : !jobs.data?.items.length ? <p className="pt-2 text-[12px] text-[var(--color-muted)]">No software jobs for this device.</p> : <div className="divide-y divide-[var(--color-border)]">
        {jobs.data.items.slice(0, 5).map((job) => <div className="flex flex-wrap items-center justify-between gap-2 py-2 text-[12px]" key={job.id}>
          <span className="font-semibold text-[var(--color-foreground)]">{job.action} {job.source === "UPLOADED_INSTALLER" ? "uploaded installer" : job.package_id}</span>
          <span className="text-[var(--color-muted)]">{job.status} · {job.progress_percent}%{displayJobProgressMessage(job.status, job.progress_message) ? ` · ${displayJobProgressMessage(job.status, job.progress_message)}` : ""}{job.error_message ? ` · ${job.error_message}` : job.status === "SUCCEEDED" ? ` · ${job.result_summary ?? ""}` : ""}</span>
          <SoftwareJobCancelButton job={job} />
          {job.status === "FAILED" && job.result_summary && <span className="basis-full text-[var(--color-muted)]">{job.result_summary}</span>}
        </div>)}
      </div>}
    </Panel>
    {selection && <div className="fixed inset-0 z-[100] grid place-items-center bg-slate-950/45 p-4" role="presentation">
      <section className="w-full max-w-lg rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 shadow-2xl" role="alertdialog" aria-modal="true" aria-labelledby="device-install-title">
        <h2 id="device-install-title" className="text-lg font-bold text-[var(--color-foreground)]">Confirm installation</h2>
        {selection.kind === "GUI_NEW" && <p className="mt-2 text-[12px] text-[var(--color-muted)]">This installer will be uploaded before it is sent to the device.</p>}
        {selection.kind === "GUI_UPLOADED" && <p className="mt-2 text-[12px] text-[var(--color-muted)]">This existing upload will be reused; it will not be uploaded again.</p>}
        {selection.kind === "WINGET" && details.isLoading ? <Loading label="Verifying exact WinGet package?" /> : selection.kind === "WINGET" && details.isError ? <QueryError error={details.error} /> : <>
          <p className="my-3 text-[11px] text-[var(--color-muted)]">{selection.kind === "WINGET" ? `${details.data?.display_name} · ${selection.pkg.package_id} · ${selection.pkg.version || details.data?.version || "latest"}` : selection.kind === "CHOCO" ? `${selection.pkg.display_name} · ${selection.pkg.package_id} · ${selection.pkg.version_policy}` : selection.kind === "GUI_NEW" ? `${selection.file.name} · new installer upload` : `${selection.file.original_filename} · previously uploaded installer`}</p>
          {selection.kind === "WINGET" ? <label className="text-[12px] text-[var(--color-muted)]">Installation scope <select aria-label="Device installation scope" className={`${inputClass} ml-2`} value={scope} onChange={(event) => setScope(event.target.value as "MACHINE" | "USER")}><option value="MACHINE">Machine</option><option value="USER">Current user (foreground agent only)</option></select></label> : <p className="text-[12px] text-[var(--color-muted)]">GUI installers run in the current interactive Windows session.</p>}
        </>}
        {createJob.isError && <div role="alert" className="mt-3 text-[12px] text-red-700">{createJob.error.message}</div>}
        <div className="mt-5 flex justify-end gap-2"><Button disabled={createJob.isPending} onClick={() => setSelection(null)}>Cancel</Button><Button className="bg-[var(--color-primary)] text-white" disabled={(selection.kind === "WINGET" && (details.isLoading || details.isError)) || createJob.isPending} onClick={() => createJob.mutate()}>{createJob.isPending ? "Submitting…" : "Confirm installation"}</Button></div>
      </section>
    </div>}
  </>;
}
